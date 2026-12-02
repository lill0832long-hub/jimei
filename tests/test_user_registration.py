"""Nivo V2.1 用户注册体系全链路测试（方案 C：SaaS 企业多租户公开注册 + 方案 A：客户门户邀请码 & 自主申请审批 + 短信验证码）"""
import os
import sqlite3
import tempfile
import unittest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routes import register_routes
from app.security import login_rate_limiter
from app.services import AuthService, CounterpartyService, SmsService
from scripts.migrate_db import (
    dump_postgres_ddl,
    get_current_revision,
    run_downgrade,
    run_upgrade,
)
from tests.test_cross_form_burnin import IsolatedBurnInTestCase


class UserRegistrationEndToEndTests(IsolatedBurnInTestCase):
    """覆盖短信防刷、SaaS 多租户隔离注册、门户邀请码注册、自主申请待审绑定"""

    def setUp(self):
        super().setUp()
        login_rate_limiter.reset_all()
        self.app = FastAPI()
        register_routes(self.app)
        self.client = TestClient(self.app)

        self.lid1 = self._bootstrap_ledger("代账机构主账套")
        AuthService.create("acc_reg", "Acc@1234", role="accountant", ledger_id=self.lid1)
        self.cp_a = CounterpartyService.create(
            self.lid1, code="REG-A", name="已有签约客户甲", role_type="customer", payment_term_days=30,
        )
        self.cp_b = CounterpartyService.create(
            self.lid1, code="REG-B", name="已有签约客户乙", role_type="customer", payment_term_days=30,
        )

    def tearDown(self):
        login_rate_limiter.reset_all()
        try:
            self.client.close()
        finally:
            super().tearDown()

    def _acc_headers(self) -> dict:
        r = self.client.post("/api/v1/auth/login", json={"username": "acc_reg", "password": "Acc@1234"})
        self.assertEqual(r.status_code, 200, r.text)
        return {"Authorization": f"Bearer {r.json()['access_token']}"}

    def test_01_sms_validation_cooldown_and_max_attempts(self):
        # 非法手机号被拒（过短由 Pydantic 返回 422，非法号段由服务层返回 400）
        r_short = self.client.post("/api/v1/auth/sms/send", json={"phone": "12345", "purpose": "saas_register"})
        self.assertEqual(r_short.status_code, 422)
        r_bad = self.client.post("/api/v1/auth/sms/send", json={"phone": "12345678901", "purpose": "saas_register"})
        self.assertEqual(r_bad.status_code, 400)

        # 正常发送（本地 mock 模式返回 6 位 debug_code）
        r_ok = self.client.post("/api/v1/auth/sms/send", json={"phone": "13800138001", "purpose": "saas_register"})
        self.assertEqual(r_ok.status_code, 200, r_ok.text)
        code = r_ok.json()["data"]["debug_code"]
        self.assertEqual(len(code), 6)

        # 60 秒冷却期内重发 -> 429
        r_cd = self.client.post("/api/v1/auth/sms/send", json={"phone": "13800138001", "purpose": "saas_register"})
        self.assertEqual(r_cd.status_code, 429)

        # 连续输错 5 次后锁定
        for _ in range(5):
            with self.assertRaises(ValueError):
                SmsService.verify_code("13800138001", "saas_register", "000000")
        with self.assertRaises(PermissionError):
            SmsService.verify_code("13800138001", "saas_register", code)

    def test_02_saas_enterprise_register_and_strict_tenant_isolation(self):
        sms_r = self.client.post("/api/v1/auth/sms/send", json={"phone": "13900139001", "purpose": "saas_register"})
        code = sms_r.json()["data"]["debug_code"]

        # 弱密码（无字母）被拒
        r_weak = self.client.post(
            "/api/v1/auth/register",
            json={
                "company_name": "星辰数科",
                "username": "boss_star",
                "password": "12345678",
                "phone": "13900139001",
                "sms_code": code,
            },
        )
        self.assertEqual(r_weak.status_code, 400)

        # 正式 SaaS 企业公开注册 -> 自动新建隔离账套 + tenant_admin + 直接签发 JWT 与 Cookie
        r_reg = self.client.post(
            "/api/v1/auth/register",
            json={
                "company_name": "星辰数科有限公司",
                "username": "boss_star",
                "password": "Star@2026",
                "phone": "13900139001",
                "sms_code": code,
                "accounting_standard": "small_business",
            },
        )
        self.assertEqual(r_reg.status_code, 200, r_reg.text)
        self.assertIn("nivo_sess", r_reg.cookies)
        body = r_reg.json()
        new_lid = body["ledger"]["id"]
        self.assertNotEqual(new_lid, self.lid1)
        self.assertEqual(body["user"]["role"], "tenant_admin")
        self.assertEqual(body["user"]["ledger_id"], new_lid)

        h_new = {"Authorization": f"Bearer {body['access_token']}"}
        # 新租户可自由操作自己账套的往来主档与应收应付
        r_own = self.client.post(
            "/api/v1/counterparties",
            headers=h_new,
            json={"ledger_id": new_lid, "code": "S01", "name": "自有客户", "role_type": "customer"},
        )
        self.assertEqual(r_own.status_code, 200, r_own.text)

        # 新租户严禁访问原账套（self.lid1）—— /api/v1/* 与 /api/v3/* 均必须 403
        self.assertEqual(
            self.client.get(f"/api/v1/counterparties?ledger_id={self.lid1}", headers=h_new).status_code, 403
        )
        self.assertEqual(
            self.client.get(f"/api/v3/fa/list?ledger_id={self.lid1}", headers=h_new).status_code, 403
        )
        # /api/v1/auth/me 仅返回自己的账套
        me = self.client.get("/api/v1/auth/me", headers=h_new).json()
        self.assertEqual([l["id"] for l in me["ledgers"]], [new_lid])

        # 已消费验证码不可重用
        r_reuse = self.client.post(
            "/api/v1/auth/register",
            json={
                "company_name": "第二家公司",
                "username": "boss_star2",
                "password": "Star@2026",
                "phone": "13900139001",
                "sms_code": code,
            },
        )
        self.assertEqual(r_reuse.status_code, 400)

    def test_03_portal_invite_code_lifecycle_and_self_registration(self):
        acc_h = self._acc_headers()

        # 会计生成一次性邀请码（绑定客户甲）
        r_inv = self.client.post(
            f"/api/v1/portal/invites?ledger_id={self.lid1}",
            headers=acc_h,
            json={"counterparty_id": self.cp_a["id"], "expire_days": 7, "max_uses": 1, "note": "发给客户甲财务"},
        )
        self.assertEqual(r_inv.status_code, 200, r_inv.text)
        code = r_inv.json()["data"]["invite_code"]
        self.assertEqual(r_inv.json()["data"]["invite_url"], f"/?invite={code}")

        # 公开接口校验邀请码有效
        r_chk = self.client.get(f"/api/v1/portal/invites/verify/{code}")
        self.assertEqual(r_chk.status_code, 200, r_chk.text)
        self.assertEqual(r_chk.json()["data"]["counterparty_name"], "已有签约客户甲")

        # 客户获取短信码并凭邀请码自助设密注册 -> 直接拿到统一入口 Cookie (nivo_sess) 与 JWT
        sms_code = self.client.post(
            "/api/v1/auth/sms/send", json={"phone": "13700137001", "purpose": "portal_invite"}
        ).json()["data"]["debug_code"]

        r_reg = self.client.post(
            "/api/v1/portal/auth/register-invite",
            json={
                "invite_code": code,
                "username": "client_a_self",
                "password": "Client@2026",
                "phone": "13700137001",
                "sms_code": sms_code,
            },
        )
        self.assertEqual(r_reg.status_code, 200, r_reg.text)
        self.assertIn("nivo_sess", r_reg.cookies)
        self.assertIn("nivo_portal_sess", r_reg.cookies)
        p_h = {"Authorization": f"Bearer {r_reg.json()['access_token']}"}

        # 统一登录入口 (/api/v1/auth/login) 支持外部客户直接登录并签发 nivo_sess，且依然严禁访问内部会计 API
        c_uni = TestClient(self.app)
        try:
            r_uni = c_uni.post("/api/v1/auth/login", json={"username": "client_a_self", "password": "Client@2026"})
            self.assertEqual(r_uni.status_code, 200, r_uni.text)
            self.assertIn("nivo_sess", r_uni.cookies)
            self.assertEqual(r_uni.json()["user"]["role"], "client_portal")
            # 仅凭统一入口 Cookie 即可直接访问客户自助工作台数据
            s_cookie = c_uni.get("/api/v1/portal/summary")
            self.assertEqual(s_cookie.status_code, 200, s_cookie.text)
            self.assertEqual(s_cookie.json()["data"]["counterparty"]["id"], self.cp_a["id"])
            # 严禁访问任何内部会计工作台接口
            self.assertEqual(c_uni.get(f"/api/v1/counterparties?ledger_id={self.lid1}").status_code, 403)
            self.assertEqual(c_uni.get(f"/api/v3/fa/list?ledger_id={self.lid1}").status_code, 403)
        finally:
            c_uni.close()

        # 严格隔离在客户甲视角（无法看客户乙）
        s_ok = self.client.get("/api/v1/portal/summary", headers=p_h)
        self.assertEqual(s_ok.status_code, 200)
        self.assertEqual(s_ok.json()["data"]["counterparty"]["id"], self.cp_a["id"])
        self.assertEqual(
            self.client.get(f"/api/v1/portal/summary?counterparty_id={self.cp_b['id']}", headers=p_h).status_code,
            403,
        )

        # 已用完的邀请码不可再注册
        self.assertEqual(self.client.get(f"/api/v1/portal/invites/verify/{code}").status_code, 403)

        # 生成第二个邀请码并撤销 -> 立刻不可用
        inv2 = self.client.post(
            f"/api/v1/portal/invites?ledger_id={self.lid1}",
            headers=acc_h,
            json={"counterparty_id": self.cp_b["id"], "max_uses": 5},
        ).json()["data"]
        self.assertEqual(
            self.client.post(f"/api/v1/portal/invites/{inv2['id']}/revoke?ledger_id={self.lid1}", headers=acc_h).status_code,
            200,
        )
        self.assertEqual(self.client.get(f"/api/v1/portal/invites/verify/{inv2['invite_code']}").status_code, 403)

    def test_04_portal_public_application_and_accountant_approval_flow(self):
        acc_h = self._acc_headers()

        # 陌生客户自主提交开通申请
        sms1 = self.client.post(
            "/api/v1/auth/sms/send", json={"phone": "13600136001", "purpose": "portal_apply"}
        ).json()["data"]["debug_code"]
        r_app = self.client.post(
            "/api/v1/portal/auth/apply",
            json={
                "company_name": "云翼物流有限公司",
                "tax_no": "91310115MA1K999988",
                "contact_name": "李财务",
                "phone": "13600136001",
                "sms_code": sms1,
                "desired_username": "yunyi_fin",
                "password": "Yunyi@2026",
                "ledger_id": self.lid1,
            },
        )
        self.assertEqual(r_app.status_code, 200, r_app.text)
        req_id = r_app.json()["data"]["id"]

        # 审批前账号尚未激活，不可登录 /portal
        self.assertEqual(
            self.client.post("/api/v1/portal/auth/login", json={"username": "yunyi_fin", "password": "Yunyi@2026"}).status_code,
            401,
        )

        # 顶部实时通知中心立即可见待审申请计数
        notif = self.client.get(f"/api/v1/portal/notifications?ledger_id={self.lid1}", headers=acc_h).json()["data"]
        self.assertEqual(notif["counts"]["pending_registrations_count"], 1)

        # 会计审批通过并自动按企业名与税号新建往来单位
        r_ok = self.client.post(
            f"/api/v1/portal/registrations/{req_id}/review?ledger_id={self.lid1}",
            headers=acc_h,
            json={"action": "approve", "auto_create_counterparty": True, "review_note": "核对税号无误"},
        )
        self.assertEqual(r_ok.status_code, 200, r_ok.text)
        new_cp_id = r_ok.json()["data"]["bound_counterparty_id"]
        self.assertIsNotNone(new_cp_id)

        # 客户现可成功登录 /portal 并看到自动绑定的往来公司
        r_login = self.client.post("/api/v1/portal/auth/login", json={"username": "yunyi_fin", "password": "Yunyi@2026"})
        self.assertEqual(r_login.status_code, 200, r_login.text)
        self.assertEqual(r_login.json()["user"]["counterparty_id"], new_cp_id)

        # 第二份申请被会计拒绝（不填原因 -> 400；填原因 -> rejected 且不可登录）
        sms2 = self.client.post(
            "/api/v1/auth/sms/send", json={"phone": "13600136002", "purpose": "portal_apply"}
        ).json()["data"]["debug_code"]
        req2 = self.client.post(
            "/api/v1/portal/auth/apply",
            json={
                "company_name": "未知测试公司",
                "phone": "13600136002",
                "sms_code": sms2,
                "desired_username": "unknown_u",
                "password": "Unknown@2026",
                "ledger_id": self.lid1,
            },
        ).json()["data"]
        self.assertEqual(
            self.client.post(
                f"/api/v1/portal/registrations/{req2['id']}/review?ledger_id={self.lid1}",
                headers=acc_h,
                json={"action": "reject", "review_note": ""},
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(
                f"/api/v1/portal/registrations/{req2['id']}/review?ledger_id={self.lid1}",
                headers=acc_h,
                json={"action": "reject", "review_note": "非本司签约客户"},
            ).status_code,
            200,
        )
        self.assertEqual(
            self.client.post("/api/v1/portal/auth/login", json={"username": "unknown_u", "password": "Unknown@2026"}).status_code,
            401,
        )


class Migration0002Tests(unittest.TestCase):
    """验证 0001 -> 0002 多版本连续升级、单步回滚与 PG DDL"""

    def test_05_multi_revision_upgrade_downgrade_and_pg_ddl(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "mig0002.db")
            conn = sqlite3.connect(db)
            conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT, password_hash TEXT, role TEXT)")
            conn.execute("CREATE TABLE invoices (id INTEGER PRIMARY KEY, ledger_id INTEGER, invoice_no TEXT)")
            conn.execute("CREATE TABLE documents (id INTEGER PRIMARY KEY, ledger_id INTEGER, file_name TEXT)")
            conn.commit()
            conn.close()

            r = run_upgrade(db_path=db)
            self.assertEqual(
                r["applied"],
                ["0001_customer_backend_p1_p2", "0002_user_registration_and_sms", "0003_perf_indexes"],
            )
            self.assertEqual(get_current_revision(db_path=db), "0003_perf_indexes")

            # 回滚 0003 -> 0002 -> 0001
            rd3 = run_downgrade(db_path=db)
            self.assertEqual(rd3["downgraded"], "0003_perf_indexes")
            self.assertEqual(rd3["current"], "0002_user_registration_and_sms")
            rd = run_downgrade(db_path=db)
            self.assertEqual(rd["downgraded"], "0002_user_registration_and_sms")
            self.assertEqual(rd["current"], "0001_customer_backend_p1_p2")
            self.assertIn("portal_invites", rd["dropped_tables"])
            self.assertEqual(get_current_revision(db_path=db), "0001_customer_backend_p1_p2")

            # 再次升级 -> 应用 0002 与 0003
            r2 = run_upgrade(db_path=db)
            self.assertEqual(r2["applied"], ["0002_user_registration_and_sms", "0003_perf_indexes"])

        ddl = dump_postgres_ddl()
        for tbl in ("sms_verification_codes", "portal_invites", "portal_registration_requests"):
            self.assertIn(f"CREATE TABLE {tbl}", ddl)


if __name__ == "__main__":
    unittest.main()
