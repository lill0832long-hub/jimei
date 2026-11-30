"""Nivo V2.1 客户系统后端（Phase 1）端到端测试：
1. 纯标准库 HS256 JWT + HMAC 签名 Cookie + TenantGuard 多租户隔离
2. 往来主档 CRUD + 辅助核算双向自动同步 + 发票 counterparty_id 联动
3. 轻量 AR/AP 业财闭环（确认生单 + 辅助核算挂接 + 幂等核销 + 6 档账龄 + 对账单）
4. FastAPI /api/v1/* 与 /api/v3/* 安全加固端到端 HTTP 验证
5. 存量 SQLite 幂等平滑升级脚本验证
（全程使用独立临时 SQLite，绝不触碰生产库）
"""
import os
import sqlite3
import tempfile
import unittest

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.models.auxiliary import AuxiliaryCategory, VoucherEntryAuxiliary
from app.models.base import get_db
from app.models.schema_upgrade import ensure_customer_backend_schema
from app.models.voucher import JournalEntry, Voucher
from app.routes import register_routes
from app.security import (
    create_access_token,
    create_refresh_token,
    decode_jwt,
    enforce_ledger_access,
    sign_session_cookie,
    verify_session_cookie,
)
from app.services import (
    AccountService,
    ArApService,
    AuthService,
    CounterpartyService,
    InvoiceService,
    LedgerService,
    ReportService,
    VoucherService,
)
from app.services._utils import run_async
from tests.test_cross_form_burnin import IsolatedBurnInTestCase


class SecurityAndAuthUnitTests(unittest.TestCase):
    """纯标准库 HS256 JWT、签名 Cookie 与 TenantGuard 单元测试"""

    def test_jwt_lifecycle_tamper_and_expiry(self):
        user = {"id": 7, "username": "alice", "role": "accountant", "ledger_id": 2}
        access = create_access_token(user, ttl_seconds=120)
        refresh = create_refresh_token(user, ttl_seconds=600)

        claims = decode_jwt(access, expected_type="access")
        self.assertEqual(claims["id"], 7)
        self.assertEqual(claims["username"], "alice")
        self.assertEqual(claims["ledger_id"], 2)

        # 类型不匹配应拒绝
        with self.assertRaises(PermissionError):
            decode_jwt(refresh, expected_type="access")
        self.assertEqual(decode_jwt(refresh, expected_type="refresh")["username"], "alice")

        # 篡改载荷或签名应拒绝
        h, p, s = access.split(".")
        tampered = f"{h}.{p}.{'A' * len(s)}"
        with self.assertRaises(PermissionError):
            decode_jwt(tampered, expected_type="access")

        # 过期令牌应拒绝
        expired = create_access_token(user, ttl_seconds=-5)
        with self.assertRaises(PermissionError):
            decode_jwt(expired, expected_type="access")

    def test_signed_session_cookie_roundtrip_and_tamper(self):
        user = {"id": 1, "username": "admin", "role": "admin", "ledger_id": None}
        tok = sign_session_cookie(user, ttl_seconds=300)
        verified = verify_session_cookie(tok)
        self.assertIsNotNone(verified)
        self.assertEqual(verified["username"], "admin")
        self.assertEqual(verified["role"], "admin")

        # 明文 JSON 或篡改值均不可通过校验
        self.assertIsNone(verify_session_cookie('{"id":1,"username":"admin","role":"admin"}'))
        self.assertIsNone(verify_session_cookie(tok + "x"))

    def test_tenant_guard_boundaries(self):
        admin = {"id": 1, "username": "admin", "role": "admin", "ledger_id": None}
        acc_l1 = {"id": 2, "username": "acc1", "role": "accountant", "ledger_id": 1}
        portal_u = {"id": 3, "username": "client1", "role": "client_portal", "ledger_id": 1, "counterparty_id": 9}

        # Admin 可访问任意账套
        enforce_ledger_access(admin, 1)
        enforce_ledger_access(admin, 99)

        # 账套会计仅可访问所属账套，跨账套触发 403
        enforce_ledger_access(acc_l1, 1)
        with self.assertRaises(HTTPException) as ctx:
            enforce_ledger_access(acc_l1, 2)
        self.assertEqual(ctx.exception.status_code, 403)

        # 外部客户账号默认被挡在内部财务接口之外
        with self.assertRaises(HTTPException) as ctx2:
            enforce_ledger_access(portal_u, 1, allow_portal=False)
        self.assertEqual(ctx2.exception.status_code, 403)
        enforce_ledger_access(portal_u, 1, allow_portal=True)


class CounterpartyAndArApDomainTests(IsolatedBurnInTestCase):
    """往来主档、辅助核算双向同步、AR/AP 业财闭环与账龄对账单领域测试"""

    def test_counterparty_aux_sync_and_open_bill_delete_guard(self):
        lid = self._bootstrap_ledger("往来主档测试账套")

        cp = CounterpartyService.create(
            lid,
            code="C001",
            name="星辰科技有限公司",
            role_type="both",
            tax_no="91310000MA1K88888X",
            credit_limit_fen=5000000,
            payment_term_days=45,
        )
        self.assertTrue(cp["aux_customer_id"] > 0)
        self.assertTrue(cp["aux_supplier_id"] > 0)

        # 验证 auxiliary_categories 自动写入了「客户」与「供应商」两条记录
        async def _get_aux_rows():
            async with get_db() as s:
                res = await s.execute(select(AuxiliaryCategory).where(AuxiliaryCategory.ledger_id == lid))
                return list(res.scalars().all())

        aux_rows = run_async(_get_aux_rows())
        by_type = {r.aux_type: r for r in aux_rows}
        self.assertIn("客户", by_type)
        self.assertIn("供应商", by_type)
        self.assertEqual(by_type["客户"].name, "星辰科技有限公司")
        self.assertEqual(by_type["供应商"].code, "C001")

        # 修改名称应同步更新辅助核算档案
        updated = CounterpartyService.update(lid, cp["id"], name="星辰智能科技集团")
        self.assertEqual(updated["name"], "星辰智能科技集团")
        aux_rows2 = run_async(_get_aux_rows())
        self.assertTrue(all(r.name == "星辰智能科技集团" for r in aux_rows2))

        # 发票录入关联 counterparty_id 持久化验证
        inv = InvoiceService.create(
            lid,
            invoice_type="output",
            invoice_no="INV20260001",
            invoice_date="2026-06-01",
            buyer_name=updated["name"],
            buyer_tax_no=updated["tax_no"],
            total_amount=10000.0,
            tax_amount=600.0,
            total_with_tax=10600.0,
            counterparty_id=cp["id"],
        )
        self.assertEqual(inv.get("counterparty_id"), cp["id"])

        # 存在未结清应收单时，停用/删除往来单位应被阻止
        bill = ArApService.create_bill(
            lid,
            bill_type="receivable",
            counterparty_id=cp["id"],
            bill_date="2026-06-01",
            total_amount_fen=100000,
        )
        self.assertEqual(bill["due_date"], "2026-07-16")  # 2026-06-01 + 45 天
        ArApService.confirm_bill(lid, bill["id"], auto_voucher=True, direct_post=False)

        with self.assertRaises(PermissionError):
            CounterpartyService.delete(lid, cp["id"])

        # 结清后允许软删除
        ArApService.settle_bill(lid, bill["id"], amount_fen=100000, settlement_date="2026-06-15", auto_voucher=False)
        self.assertTrue(CounterpartyService.delete(lid, cp["id"]))

    def test_full_ar_ap_voucher_loop_idempotency_and_accounting_identity(self):
        lid = self._bootstrap_ledger("业财闭环平衡账套")
        # 设立合理期初现金与实收资本（¥5,000），避免库存现金出现负余额
        LedgerService.set_opening_balance(lid, "1001", 2026, 1, 5000.0)
        LedgerService.set_opening_balance(lid, "3001", 2026, 1, 5000.0)
        cust = CounterpartyService.create(
            lid, code="CUS01", name="华东渠道客户", role_type="customer", payment_term_days=30,
        )
        supp = CounterpartyService.create(
            lid, code="SUP01", name="云端算力供应商", role_type="supplier", payment_term_days=15,
        )

        # 1. 应收单：创建 → 确认（生成草稿凭证 + 挂接客户辅助核算）→ 部分核销（幂等防重）→ 全额结清（直接过账）
        ar = ArApService.create_bill(
            lid,
            bill_type="receivable",
            counterparty_id=cust["id"],
            bill_date="2026-05-01",
            total_amount_fen=1000000,  # ¥10,000.00
            contract_no="HT-2026-01",
            summary="软件年度订阅费",
        )
        ar_confirmed = ArApService.confirm_bill(lid, ar["id"], auto_voucher=True, direct_post=False)
        self.assertEqual(ar_confirmed["status"], "open")
        self.assertTrue(ar_confirmed["voucher_no"])

        # 验证草稿凭证已挂接「客户」辅助核算
        async def _fetch_voucher_aux(vno):
            async with get_db() as s:
                v = (await s.execute(select(Voucher).where(Voucher.voucher_no == vno))).scalar_one()
                entries = list((await s.execute(select(JournalEntry).where(JournalEntry.voucher_id == v.id))).scalars().all())
                eids = [e.id for e in entries]
                auxs = list((await s.execute(select(VoucherEntryAuxiliary).where(VoucherEntryAuxiliary.entry_id.in_(eids)))).scalars().all())
                return v, entries, auxs

        v_ar, entries_ar, auxs_ar = run_async(_fetch_voucher_aux(ar_confirmed["voucher_no"]))
        self.assertEqual(v_ar.status, "draft")
        self.assertAlmostEqual(v_ar.total_debit, 10000.0, places=2)
        self.assertAlmostEqual(v_ar.total_credit, 10000.0, places=2)
        self.assertEqual(len(auxs_ar), 1)
        self.assertEqual(auxs_ar[0].aux_type, "客户")
        self.assertEqual(auxs_ar[0].aux_id, cust["aux_customer_id"])

        # 过账该草稿凭证
        VoucherService.approve_and_post(lid, ar_confirmed["voucher_no"])

        # 部分收款 ¥4,000（带 Idempotency-Key）
        stl1 = ArApService.settle_bill(
            lid, ar["id"], amount_fen=400000, settlement_date="2026-05-10",
            payment_method="bank", auto_voucher=True, direct_post=True,
            idempotency_key="idem-ar-001", remark="首期款",
        )
        self.assertFalse(stl1["idempotent_replay"])
        self.assertEqual(stl1["bill"]["status"], "partial")
        self.assertEqual(stl1["bill"]["remaining_amount_fen"], 600000)

        # 同一 Idempotency-Key 重复提交不应重复扣减
        stl1_replay = ArApService.settle_bill(
            lid, ar["id"], amount_fen=400000, settlement_date="2026-05-10",
            payment_method="bank", auto_voucher=True, direct_post=True,
            idempotency_key="idem-ar-001", remark="重复请求",
        )
        self.assertTrue(stl1_replay["idempotent_replay"])
        self.assertEqual(stl1_replay["settlement"]["id"], stl1["settlement"]["id"])
        self.assertEqual(stl1_replay["bill"]["remaining_amount_fen"], 600000)

        # 超额核销必须报错
        with self.assertRaises(ValueError):
            ArApService.settle_bill(lid, ar["id"], amount_fen=700000, settlement_date="2026-05-15")

        # 结清尾款 ¥6,000
        stl2 = ArApService.settle_bill(
            lid, ar["id"], amount_fen=600000, settlement_date="2026-05-20",
            payment_method="bank", auto_voucher=True, direct_post=True,
        )
        self.assertEqual(stl2["bill"]["status"], "settled")
        self.assertEqual(stl2["bill"]["remaining_amount_fen"], 0)

        # 2. 应付单：创建 → 确认并直接过账 → 现金付款核销（挂接供应商辅助核算）
        ap = ArApService.create_bill(
            lid,
            bill_type="payable",
            counterparty_id=supp["id"],
            bill_date="2026-05-05",
            total_amount_fen=300000,  # ¥3,000.00
            summary="服务器托管费",
        )
        ap_conf = ArApService.confirm_bill(lid, ap["id"], auto_voucher=True, direct_post=True)
        _, _, auxs_ap = run_async(_fetch_voucher_aux(ap_conf["voucher_no"]))
        self.assertEqual(len(auxs_ap), 1)
        self.assertEqual(auxs_ap[0].aux_type, "供应商")
        self.assertEqual(auxs_ap[0].aux_id, supp["aux_supplier_id"])

        ArApService.settle_bill(
            lid, ap["id"], amount_fen=150000, settlement_date="2026-05-18",
            payment_method="cash", auto_voucher=True, direct_post=True,
        )

        # 3. 全报表恒等式核验（科目余额表 == 资产负债表、资产 == 负债 + 权益、利润表与现金流一致）
        _, bs, inc, _, _ = self._assert_accounting_identity(lid, 2026, 5, "AR/AP 闭环")
        self.assertAlmostEqual(inc["total_revenue"], 10000.0, places=2)
        self.assertAlmostEqual(inc["total_expense"], 3000.0, places=2)
        self.assertAlmostEqual(bs["total_liab"], 1500.0, places=2)  # 应付 ¥3,000 - 已付 ¥1,500 = ¥1,500

    def test_aging_six_buckets_over_credit_and_statement(self):
        lid = self._bootstrap_ledger("账龄与对账单账套")
        cp = CounterpartyService.create(
            lid, code="AGE01", name="账龄样本客户", role_type="customer",
            credit_limit_fen=500000,  # 授信 ¥5,000
            payment_term_days=0,
        )
        # 基准日 2026-08-01：构造横跨全部 6 个账龄档位的 6 张单据（合计 ¥6,000 > 授信 ¥5,000）
        specs = [
            ("2026-07-25", "2026-08-15", 100000),  # 未到期 (-14d)
            ("2026-07-01", "2026-07-20", 100000),  # 1-30天 (12d)
            ("2026-06-01", "2026-06-15", 100000),  # 31-60天 (47d)
            ("2026-05-01", "2026-05-15", 100000),  # 61-90天 (78d)
            ("2026-03-01", "2026-03-15", 100000),  # 91-180天 (139d)
            ("2025-12-01", "2026-01-01", 100000),  # 180天+ (212d)
        ]
        for bdate, ddate, amt in specs:
            b = ArApService.create_bill(
                lid, bill_type="receivable", counterparty_id=cp["id"],
                bill_date=bdate, due_date=ddate, total_amount_fen=amt,
            )
            ArApService.confirm_bill(lid, b["id"], auto_voucher=False)

        aging = ArApService.get_aging_report(lid, bill_type="receivable", as_of_date="2026-08-01")
        self.assertEqual(aging["summary"]["total_remaining_fen"], 600000)
        self.assertEqual(aging["summary"]["not_due_fen"], 100000)
        self.assertEqual(aging["summary"]["overdue_fen"], 500000)
        self.assertEqual(aging["summary"]["over_credit_count"], 1)

        row = aging["rows"][0]
        self.assertTrue(row["over_credit"])
        self.assertEqual(row["not_due_fen"], 100000)
        self.assertEqual(row["d1_30_fen"], 100000)
        self.assertEqual(row["d31_60_fen"], 100000)
        self.assertEqual(row["d61_90_fen"], 100000)
        self.assertEqual(row["d91_180_fen"], 100000)
        self.assertEqual(row["d180_plus_fen"], 100000)

        # 对账单：查询 2026-05-01 ~ 2026-08-01（之前两笔 2025-12-01 & 2026-03-01 应计入期初 ¥2,000）
        stmt = ArApService.get_statement(
            lid, cp["id"], bill_type="receivable", start_date="2026-05-01", end_date="2026-08-01",
        )
        self.assertEqual(stmt["opening_balance_fen"], 200000)
        self.assertEqual(stmt["period_billed_fen"], 400000)
        self.assertEqual(stmt["period_settled_fen"], 0)
        self.assertEqual(stmt["closing_balance_fen"], 600000)
        self.assertEqual(
            stmt["opening_balance_fen"] + stmt["period_billed_fen"] - stmt["period_settled_fen"],
            stmt["closing_balance_fen"],
        )

        # 非法日期区间应报错
        with self.assertRaises(ValueError):
            ArApService.get_statement(lid, cp["id"], start_date="2026-08-10", end_date="2026-08-01")


class RestApiV1AndV3SecurityTests(IsolatedBurnInTestCase):
    """FastAPI /api/v1/* 与 /api/v3/* 端到端认证、多租户防越权与业财接口测试"""

    def setUp(self):
        super().setUp()
        self.app = FastAPI()
        register_routes(self.app)
        self.client = TestClient(self.app)

        self.lid1 = self._bootstrap_ledger("租户账套A")
        self.lid2 = LedgerService.create(
            name="租户账套B",
            company="租户B有限公司",
            currency="CNY",
            fiscal_start="2026-01-01",
            fiscal_end="2026-12-31",
        )

        AuthService.create("admin_test", "Admin@123", role="admin", ledger_id=None)
        AuthService.create("acc_l1", "Acc@123", role="accountant", ledger_id=self.lid1)
        AuthService.create("portal_c1", "Portal@123", role="client_portal", ledger_id=self.lid1, counterparty_id=1)

    def tearDown(self):
        try:
            self.client.close()
        finally:
            super().tearDown()

    def _login(self, username: str, password: str) -> dict:
        r = self.client.post("/api/v1/auth/login", json={"username": username, "password": password})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_auth_login_refresh_me_and_v3_hardening(self):
        # 1. 未认证访问 /api/v3/* 与 /api/v1/* 均返回 401
        self.assertEqual(self.client.get(f"/api/v3/fa/list?ledger_id={self.lid1}").status_code, 401)
        self.assertEqual(self.client.get(f"/api/v1/counterparties?ledger_id={self.lid1}").status_code, 401)

        # 2. 登录签发 JWT + HttpOnly 签名 Cookie
        login_res = self.client.post("/api/v1/auth/login", json={"username": "admin_test", "password": "Admin@123"})
        self.assertEqual(login_res.status_code, 200)
        body = login_res.json()
        self.assertTrue(body["access_token"])
        self.assertTrue(body["refresh_token"])
        self.assertIn("nivo_sess", login_res.cookies)

        # 3. 刷新 Access Token
        ref_res = self.client.post("/api/v1/auth/refresh", json={"refresh_token": body["refresh_token"]})
        self.assertEqual(ref_res.status_code, 200)
        new_access = ref_res.json()["access_token"]

        # 4. Bearer JWT 访问 /api/v1/auth/me 与 /api/v3/fa/list 成功
        headers = {"Authorization": f"Bearer {new_access}"}
        me = self.client.get("/api/v1/auth/me", headers=headers)
        self.assertEqual(me.status_code, 200)
        self.assertEqual(me.json()["user"]["username"], "admin_test")

        v3_ok = self.client.get(f"/api/v3/fa/list?ledger_id={self.lid1}", headers=headers)
        self.assertEqual(v3_ok.status_code, 200)
        self.assertTrue(v3_ok.json()["success"])

    def test_cross_ledger_idor_and_portal_role_isolation(self):
        acc_tok = self._login("acc_l1", "Acc@123")["access_token"]
        acc_headers = {"Authorization": f"Bearer {acc_tok}"}

        # 账套 A 会计访问账套 A 允许，访问账套 B 在 v1 & v3 均返回 403
        self.assertEqual(
            self.client.get(f"/api/v1/counterparties?ledger_id={self.lid1}", headers=acc_headers).status_code, 200
        )
        self.assertEqual(
            self.client.get(f"/api/v1/counterparties?ledger_id={self.lid2}", headers=acc_headers).status_code, 403
        )
        self.assertEqual(
            self.client.get(f"/api/v3/fa/list?ledger_id={self.lid2}", headers=acc_headers).status_code, 403
        )

        # 外部客户账号访问内部 v1 & v3 财务接口均返回 403
        portal_tok = self._login("portal_c1", "Portal@123")["access_token"]
        portal_headers = {"Authorization": f"Bearer {portal_tok}"}
        self.assertEqual(
            self.client.get(f"/api/v1/counterparties?ledger_id={self.lid1}", headers=portal_headers).status_code, 403
        )
        self.assertEqual(
            self.client.get(f"/api/v3/fa/list?ledger_id={self.lid1}", headers=portal_headers).status_code, 403
        )

    def test_http_end_to_end_counterparty_arap_and_idempotency_header(self):
        tok = self._login("admin_test", "Admin@123")["access_token"]
        headers = {"Authorization": f"Bearer {tok}"}

        # 1. 新建往来单位
        r_cp = self.client.post(
            "/api/v1/counterparties",
            headers=headers,
            json={
                "ledger_id": self.lid1,
                "code": "API-C01",
                "name": "蓝海云数据有限公司",
                "role_type": "customer",
                "tax_no": "91110108MA01999999",
                "credit_limit_fen": 2000000,
                "payment_term_days": 30,
            },
        )
        self.assertEqual(r_cp.status_code, 200, r_cp.text)
        cp_id = r_cp.json()["data"]["id"]

        # 2. 新建应收单
        r_bill = self.client.post(
            "/api/v1/arap/bills",
            headers=headers,
            json={
                "ledger_id": self.lid1,
                "bill_type": "receivable",
                "counterparty_id": cp_id,
                "bill_date": "2026-07-01",
                "total_amount_fen": 500000,
                "contract_no": "API-HT-01",
                "summary": "API 集成服务",
            },
        )
        self.assertEqual(r_bill.status_code, 200, r_bill.text)
        bill_id = r_bill.json()["data"]["id"]

        # 3. 确认生单
        r_conf = self.client.post(
            f"/api/v1/arap/bills/{bill_id}/confirm?ledger_id={self.lid1}",
            headers=headers,
            json={"auto_voucher": True, "direct_post": False},
        )
        self.assertEqual(r_conf.status_code, 200, r_conf.text)
        self.assertEqual(r_conf.json()["data"]["status"], "open")
        self.assertTrue(r_conf.json()["data"]["voucher_no"])

        # 4. 收款核销（携带 Idempotency-Key HTTP Header 重放）
        stl_headers = {**headers, "Idempotency-Key": "http-idem-xyz-001"}
        r_stl1 = self.client.post(
            f"/api/v1/arap/bills/{bill_id}/settle?ledger_id={self.lid1}",
            headers=stl_headers,
            json={"amount_fen": 200000, "settlement_date": "2026-07-10", "payment_method": "bank"},
        )
        self.assertEqual(r_stl1.status_code, 200, r_stl1.text)
        self.assertFalse(r_stl1.json()["data"]["idempotent_replay"])
        self.assertEqual(r_stl1.json()["data"]["bill"]["remaining_amount_fen"], 300000)

        r_stl2 = self.client.post(
            f"/api/v1/arap/bills/{bill_id}/settle?ledger_id={self.lid1}",
            headers=stl_headers,
            json={"amount_fen": 200000, "settlement_date": "2026-07-10", "payment_method": "bank"},
        )
        self.assertEqual(r_stl2.status_code, 200, r_stl2.text)
        self.assertTrue(r_stl2.json()["data"]["idempotent_replay"])
        self.assertEqual(r_stl2.json()["data"]["bill"]["remaining_amount_fen"], 300000)

        # 5. 查询账龄与对账单
        r_age = self.client.get(
            f"/api/v1/arap/aging?ledger_id={self.lid1}&bill_type=receivable&as_of_date=2026-08-15",
            headers=headers,
        )
        self.assertEqual(r_age.status_code, 200)
        self.assertEqual(r_age.json()["data"]["summary"]["overdue_fen"], 300000)

        r_stmt = self.client.get(
            f"/api/v1/arap/statement/{cp_id}?ledger_id={self.lid1}&bill_type=receivable&start_date=2026-07-01&end_date=2026-07-31",
            headers=headers,
        )
        self.assertEqual(r_stmt.status_code, 200)
        self.assertEqual(r_stmt.json()["data"]["closing_balance_fen"], 300000)


class SchemaUpgradeMigrationTests(unittest.TestCase):
    """验证存量 SQLite 数据库的幂等平滑升级脚本"""

    def test_idempotent_schema_upgrade_on_legacy_sqlite(self):
        with tempfile.TemporaryDirectory() as tmp:
            legacy_db = os.path.join(tmp, "legacy.db")
            conn = sqlite3.connect(legacy_db)
            conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT, password_hash TEXT, role TEXT)")
            conn.execute("CREATE TABLE invoices (id INTEGER PRIMARY KEY, ledger_id INTEGER, invoice_no TEXT)")
            conn.execute("CREATE TABLE documents (id INTEGER PRIMARY KEY, ledger_id INTEGER, file_name TEXT)")
            conn.commit()
            conn.close()

            # 首次升级应补齐 3 张新表 + 所有新增列
            res1 = ensure_customer_backend_schema(db_path=legacy_db)
            self.assertIn("invoices.counterparty_id", res1["added_columns"])
            self.assertIn("users.counterparty_id", res1["added_columns"])
            self.assertIn("documents.review_status", res1["added_columns"])

            # 二次执行必须完全幂等（无报错、无重复加列）
            res2 = ensure_customer_backend_schema(db_path=legacy_db)
            self.assertEqual(res2["added_columns"], [])


if __name__ == "__main__":
    unittest.main()
