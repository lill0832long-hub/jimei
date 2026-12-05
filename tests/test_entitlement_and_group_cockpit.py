"""Nivo V2.1 商业化套餐卡密权益体系、多公司集团总览驾驶舱与云部署内测包专项回归测试。

全程运行于独立 `%TEMP%` SQLite 隔离库（显式覆盖 `DATABASE_URL` / `NIVO_DB_PATH`，绝不触碰 `finance_v2.db`），
严格通过 `-W error::ResourceWarning` 门禁，全面验证：
1. 新企业自助注册自动赠送 14 天多公司体验版、到期平滑转为只读可导出保护模式（拦全部写入、放行全部查表与导出）；
2. 账套上限、活跃成员上限、月度 OCR 识别上限与功能开关强门禁，升级套餐即时扩容与 `admin` 全开免限；
3. HMAC-SHA256 激活卡密生成（库内零明文仅存 SHA-256 哈希与脱敏前缀）、篡改拦截、作废拦截、10 线程并发双兑重放防重、
   同档续费天数叠加与非 admin 调用管理接口 100% 403；
4. 多公司集团总览驾驶舱精准聚合（资金/营收/费用/净利润/逾期应收/风险预警/近 6 月趋势）、严格跨租户零泄露、
   外部客户门户 403 拦截与纯内存 3-Sheet Excel 导出；
5. 种子内测批开脚本 `scripts/seed_beta_tenants.py`（`--dry-run` + 隔离实库开户与卡密闭环）及
   `deploy/install_linux_vps.sh` / `deploy/backup_to_remote.sh` 纯 LF 换行符与 `bash -n` 语法检查。
"""
from __future__ import annotations

import concurrent.futures
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import openpyxl

import database.connection as db_conn
from app.models.schema_upgrade import ensure_customer_backend_schema
from app.routes import register_routes
from app.security import clear_auth_live_cache, login_rate_limiter
from app.services import (
    ArApService,
    AuthService,
    CounterpartyService,
    EntitlementService,
    GroupCockpitService,
    LedgerService,
    PortalService,
    ReportService,
    SmsService,
    VoucherService,
)
from app.services.ai_copilot_service import copilot_service
from app.services.auth_service import (
    ROLE_ADMIN,
    ROLE_BOSS,
    ROLE_VIEWER,
)
from tests.test_cross_form_burnin import IsolatedBurnInTestCase

_REPO_ROOT = Path(__file__).resolve().parent.parent


def _balanced_entries(amount: float = 1000.0, dr_code: str = "1002", dr_name: str = "银行存款",
                      cr_code: str = "6001", cr_name: str = "主营业务收入", summary: str = "集团测试分录") -> list[dict]:
    """构造标准借贷平衡分录数组供商业权益写门禁与集团聚合测试使用。"""
    return [
        {"account_code": dr_code, "account_name": dr_name, "debit": amount, "credit": 0.0, "summary": summary},
        {"account_code": cr_code, "account_name": cr_name, "debit": 0.0, "credit": amount, "summary": summary},
    ]


class EntitlementAndGroupCockpitTests(IsolatedBurnInTestCase):
    """商业套餐卡密权益体系、多公司集团总览驾驶舱与精简云部署包综合测试套件。"""

    def setUp(self):
        """初始化隔离 SQLite 库、显式锁定 DATABASE_URL 与 FastAPI 测试客户端。"""
        super().setUp()
        clear_auth_live_cache()
        login_rate_limiter.reset_all()
        self._db_file = os.path.join(self._tmp_dir.name, "burnin.db")
        self._db_path_patch = patch.object(db_conn, "DB_PATH", self._db_file)
        self._db_path_patch.start()
        self._upload_tmp = tempfile.TemporaryDirectory(prefix="nivo_ent_uploads_")
        self._kb_tmp = tempfile.TemporaryDirectory(prefix="nivo_ent_kb_")
        self._env_patch = patch.dict(
            os.environ,
            {
                "DATABASE_URL": f"sqlite+aiosqlite:///{Path(self._db_file).as_posix()}",
                "NIVO_DB_PATH": self._db_file,
                "NIVO_UPLOAD_DIR": self._upload_tmp.name,
                "NIVO_KB_DIR": self._kb_tmp.name,
                "NIVO_ALLOW_PUBLIC_SAAS_REGISTER": "true",
                "NIVO_SMS_PROVIDER": "mock",
                "NIVO_SMS_RETURN_DEBUG_CODE": "true",
                "LLM_API_KEY": "",
                "OPENAI_API_KEY": "",
            },
            clear=False,
        )
        self._env_patch.start()

        self.lid1 = self._bootstrap_ledger("集团总公司账套")
        self.lid2 = LedgerService.create(
            name="华南子公司账套", company="华南子公司", currency="CNY",
            fiscal_start="2026-01-01", fiscal_end="2026-12-31",
        )
        self.lid3 = LedgerService.create(
            name="隔离竞争对手账套", company="竞争对手保密公司", currency="CNY",
            fiscal_start="2026-01-01", fiscal_end="2026-12-31",
        )
        ensure_customer_backend_schema(db_path=self._db_file)

        AuthService.create("plat_admin", "Admin@2026", role=ROLE_ADMIN, ledger_id=None)
        self.admin_user = AuthService.authenticate("plat_admin", "Admin@2026")

        self.app = FastAPI()
        register_routes(self.app)
        self._client_cm = TestClient(self.app)
        self.client = self._client_cm.__enter__()

    def tearDown(self):
        """释放客户端、连接池与临时目录，严格保证 0 ResourceWarning。"""
        try:
            self._client_cm.__exit__(None, None, None)
        finally:
            clear_auth_live_cache()
            login_rate_limiter.reset_all()
            db_conn.close_pooled_connections()
            self._env_patch.stop()
            self._db_path_patch.stop()
            self._upload_tmp.cleanup()
            self._kb_tmp.cleanup()
            super().tearDown()

    def _login_headers(self, username: str, password: str, portal: bool = False) -> dict:
        """登录指定账号并返回 Bearer Authorization 请求头。"""
        url = "/api/v1/portal/auth/login" if portal else "/api/v1/auth/login"
        r = self.client.post(url, json={"username": username, "password": password})
        self.assertEqual(r.status_code, 200, f"login failed for {username}: {r.text}")
        return {"Authorization": f"Bearer {r.json()['access_token']}"}

    def test_01_auto_trial_grant_and_expired_readonly_protection(self):
        """验证新企业注册自动赠送 14 天多公司体验版，到期平滑转只读拦写但绝不锁死查表与导出。"""
        phone = "13911110001"
        code = SmsService.send_code(phone, "saas_register", client_ip="127.0.0.1")["debug_code"]
        r_reg = self.client.post(
            "/api/v1/auth/register",
            json={
                "username": "trial_owner_01",
                "password": "Trial@2026",
                "phone": phone,
                "sms_code": code,
                "account_mode": "multi",
                "account_role": "tenant_admin",
                "ledgers": [
                    {"company_name": "体验母公司", "ledger_name": "体验母公司账套"},
                    {"company_name": "体验子公司", "ledger_name": "体验子公司账套"},
                ],
            },
        )
        self.assertEqual(r_reg.status_code, 200, r_reg.text)
        reg_body = r_reg.json()
        ent = reg_body["entitlement"]
        self.assertEqual(ent["plan_code"], "trial")
        self.assertEqual(ent["status"], "active")
        self.assertFalse(ent["is_readonly"])
        self.assertEqual(ent["days_remaining"], 14)
        self.assertEqual(ent["max_ledgers"], 5)
        self.assertEqual(ent["max_members"], 10)
        self.assertEqual(ent["max_ocr_per_month"], 200)
        self.assertTrue(ent["allow_portal"] and ent["allow_ai_write"] and ent["allow_mcp"] and ent["allow_group_cockpit"])

        owner_h = {"Authorization": f"Bearer {reg_body['access_token']}"}
        r_me = self.client.get("/api/v1/entitlement/me", headers=owner_h)
        self.assertEqual(r_me.status_code, 200)
        self.assertEqual(r_me.json()["data"]["plan_code"], "trial")
        self.assertEqual(len(r_me.json()["plans"]), 5)

        owner_dict = AuthService.authenticate("trial_owner_01", "Trial@2026")
        lid_a = int(reg_body["ledgers"][0]["id"])
        # 体验期内正常制单与建往来
        v1 = VoucherService.create(lid_a, "2026-05-10", "体验期正常营收", _balanced_entries(2000), status="posted", actor=owner_dict)
        self.assertTrue(v1.voucher_no)
        cp = CounterpartyService.create(lid_a, code="TR01", name="体验客户甲", role_type="customer")

        # 管理员模拟套餐过期 -> 自动进入 expired_readonly 只读可导出保护模式
        exp_ent = EntitlementService.admin_assign_plan(
            self.admin_user, owner_dict["id"], "trial", duration_days=-1, note="模拟体验到期",
        )
        self.assertEqual(exp_ent["status"], "expired_readonly")
        self.assertTrue(exp_ent["is_readonly"])
        self.assertEqual(exp_ent["days_remaining"], 0)

        # 全部写操作严格拦截
        with self.assertRaises(PermissionError) as ctx_v:
            VoucherService.create(lid_a, "2026-05-12", "到期禁写", _balanced_entries(500), status="draft", actor=owner_dict)
        self.assertIn("只读", str(ctx_v.exception))

        with self.assertRaises(PermissionError):
            LedgerService.close_period(lid_a, 2026, 5, actor=owner_dict)

        with self.assertRaises(PermissionError):
            copilot_service.save_draft_voucher_from_card(
                lid_a, {"date": "2026-05-12", "description": "AI草稿", "entries": _balanced_entries(100)}, actor=owner_dict,
            )

        self.assertEqual(
            self.client.post(
                "/api/v1/counterparties", headers=owner_h,
                json={"ledger_id": lid_a, "code": "EXP02", "name": "到期禁建"},
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                "/api/v1/arap/bills", headers=owner_h,
                json={"ledger_id": lid_a, "bill_type": "receivable", "counterparty_id": cp["id"], "bill_date": "2026-05-12", "total_amount_fen": 1000},
            ).status_code,
            403,
        )

        # 全部只读查账、报表与 Excel 导出绝对放行（绝不锁死历史账）
        self.assertIsInstance(ReportService.get_balance_sheet(lid_a, 2026, 5), dict)
        self.assertIsInstance(ReportService.get_income_statement(lid_a, 2026, 5), dict)
        self.assertGreaterEqual(len(VoucherService.get_all(lid_a, year=2026, month=5)), 1)
        self.assertEqual(self.client.get(f"/api/v1/counterparties?ledger_id={lid_a}", headers=owner_h).status_code, 200)
        xlsx_bytes, fname = GroupCockpitService.export_group_excel_bytes(owner_dict, 2026, 5)
        self.assertTrue(xlsx_bytes.startswith(b"PK\x03\x04"))
        self.assertTrue(fname.endswith(".xlsx"))

    def test_02_quotas_ledgers_members_and_monthly_ocr_cap(self):
        """验证账套数、活跃成员数、月度 OCR 额度与功能开关强门禁，以及升级扩容与 admin 免限。"""
        AuthService.create(
            "quota_boss", "Quota@2026", role=ROLE_BOSS, account_mode="multi",
            ledger_id=self.lid1, ledger_ids=[self.lid1],
        )
        boss = AuthService.authenticate("quota_boss", "Quota@2026")

        # 分配受限免费版：1 套账套 / 1 成员 / 2 次月 OCR / 无集团驾驶舱
        EntitlementService.admin_assign_plan(
            self.admin_user, boss["id"], "free", duration_days=0,
            max_ledgers=1, max_members=1, max_ocr_per_month=2,
        )

        # 账套上限拦截（已用 1/1）
        with self.assertRaises(PermissionError) as ctx_l:
            AuthService.create_own_ledger(boss, name="超额第二套", company="超额公司")
        self.assertIn("最多支持 1 套", str(ctx_l.exception))

        # 成员上限拦截（已用 1/1）
        with self.assertRaises(PermissionError) as ctx_m:
            AuthService.create_for_actor(boss, "extra_acc_1", "Mem@2026", role="accountant_cashier", ledger_ids=[self.lid1])
        self.assertIn("最多支持 1 名", str(ctx_m.exception))

        # 功能开关拦截（free 无集团总览与客户门户）
        with self.assertRaises(PermissionError):
            EntitlementService.assert_feature_allowed(boss, "group_cockpit", ledger_id=self.lid1)
        with self.assertRaises(PermissionError):
            EntitlementService.assert_feature_allowed(boss, "portal", ledger_id=self.lid1)

        # 月度 OCR 额度：前 2 次成功，第 3 次拦截
        q1 = EntitlementService.consume_ocr_quota(boss, ledger_id=self.lid1)
        q2 = EntitlementService.consume_ocr_quota(boss, ledger_id=self.lid1)
        self.assertEqual(q1["ocr_used_count"], 1)
        self.assertEqual(q2["remaining"], 0)
        with self.assertRaises(PermissionError) as ctx_ocr:
            EntitlementService.consume_ocr_quota(boss, ledger_id=self.lid1)
        self.assertIn("OCR 识别额度已用完", str(ctx_ocr.exception))

        # 升级至多公司集团版（5 套 / 10 人 / -1 不限 OCR）-> 全部立即放行
        EntitlementService.admin_assign_plan(self.admin_user, boss["id"], "business", duration_days=365)
        new_lg = AuthService.create_own_ledger(boss, name="扩容第二子公司", company="扩容第二子公司")
        self.assertGreater(new_lg["id"], 0)
        mem = AuthService.create_for_actor(boss, "upgraded_acc", "Mem@2026", role="accountant_cashier", ledger_ids=[self.lid1])
        self.assertGreater(mem.id, 0)
        q_unlim = EntitlementService.consume_ocr_quota(boss, ledger_id=self.lid1)
        self.assertEqual(q_unlim["remaining"], -1)

        # 平台 admin 恒享免限
        adm_sum = EntitlementService.get_entitlement_summary(self.admin_user)
        self.assertTrue(adm_sum["is_admin_exempt"])
        self.assertEqual(adm_sum["max_ledgers"], -1)

    def test_03_hmac_license_keys_crypto_atomic_replay_revoke_and_rbac(self):
        """验证 HMAC 卡密哈希落库零明文、篡改/作废拦截、10 线程并发防双兑、同档续期叠加与非 admin 403。"""
        AuthService.create("lic_boss", "Lic@2026", role=ROLE_BOSS, ledger_id=self.lid1, ledger_ids=[self.lid1])
        AuthService.create("lic_vw", "Lic@2026", role=ROLE_VIEWER, ledger_id=self.lid1, ledger_ids=[self.lid1])
        boss_dict = AuthService.authenticate("lic_boss", "Lic@2026")
        h_admin = self._login_headers("plat_admin", "Admin@2026")
        h_boss = self._login_headers("lic_boss", "Lic@2026")
        h_vw = self._login_headers("lic_vw", "Lic@2026")

        # 非 admin 调用全部管理员发卡/权益接口必返 403
        for hdr in (h_boss, h_vw):
            self.assertEqual(self.client.get("/api/v1/admin/license-keys", headers=hdr).status_code, 403)
            self.assertEqual(
                self.client.post("/api/v1/admin/license-keys", headers=hdr, json={"plan_code": "business", "duration_days": 365, "count": 1}).status_code,
                403,
            )
            self.assertEqual(self.client.get("/api/v1/admin/entitlements", headers=hdr).status_code, 403)
            self.assertEqual(
                self.client.post("/api/v1/admin/entitlements", headers=hdr, json={"owner_user_id": boss_dict["id"], "plan_code": "agency"}).status_code,
                403,
            )

        # 管理员批量生成 3 张 business(365天) 卡密
        r_gen = self.client.post(
            "/api/v1/admin/license-keys",
            headers=h_admin,
            json={"plan_code": "business", "duration_days": 365, "count": 3, "batch_note": "内测批次A"},
        )
        self.assertEqual(r_gen.status_code, 200, r_gen.text)
        keys = r_gen.json()["data"]
        self.assertEqual(len(keys), 3)
        k1, k2, k3 = keys[0], keys[1], keys[2]
        self.assertTrue(k1["code"].startswith("NIVO-BIZ-"))

        # 验证数据库绝对不存明文卡密，且 list 接口仅返回脱敏前缀
        con = sqlite3.connect(self._db_file)
        db_dump = str(con.execute("SELECT code_hash, code_prefix, batch_note FROM license_keys").fetchall())
        con.close()
        self.assertNotIn(k1["code"], db_dump)
        r_list = self.client.get("/api/v1/admin/license-keys", headers=h_admin)
        self.assertEqual(r_list.status_code, 200)
        self.assertNotIn(k1["code"], r_list.text)
        self.assertIn("****", r_list.json()["data"][0]["code_prefix"])

        # 篡改 1 位校验段 -> HMAC 拦截 400
        tampered = k1["code"][:-1] + ("0" if not k1["code"].endswith("0") else "1")
        self.assertEqual(self.client.post("/api/v1/entitlement/redeem", headers=h_boss, json={"code": tampered}).status_code, 400)

        # 管理员作废 k2 -> 兑换被拦截 400
        self.assertEqual(self.client.post(f"/api/v1/admin/license-keys/{k2['id']}/revoke", headers=h_admin).status_code, 200)
        self.assertEqual(self.client.post("/api/v1/entitlement/redeem", headers=h_boss, json={"code": k2["code"]}).status_code, 400)

        # 只读顾问无权兑换卡密 -> 403
        self.assertEqual(self.client.post("/api/v1/entitlement/redeem", headers=h_vw, json={"code": k1["code"]}).status_code, 403)

        # 10 线程并发竞争兑换同一张卡密 k1 -> 严格仅 1 线程成功，9 线程失败（零双兑重放）
        barrier = threading.Barrier(10)

        def _race_redeem(_idx: int) -> bool:
            """并发兑换卡密线程：等待栅栏对齐后竞争核销同一卡密。"""
            barrier.wait(timeout=10)
            try:
                EntitlementService.redeem_license_key(boss_dict, k1["code"])
                return True
            except ValueError:
                return False

        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
            wins = [f.result(timeout=30) for f in [pool.submit(_race_redeem, i) for i in range(10)]]
        self.assertEqual(sum(1 for w in wins if w), 1, f"Concurrent license redeem expected 1 winner, got {wins}")

        # 再兑换同档 k3（365天）-> 剩余天数自动叠加（>= 729 天）
        r_stack = self.client.post("/api/v1/entitlement/redeem", headers=h_boss, json={"code": k3["code"]})
        self.assertEqual(r_stack.status_code, 200, r_stack.text)
        stacked_ent = r_stack.json()["data"]["entitlement"]
        self.assertEqual(stacked_ent["plan_code"], "business")
        self.assertGreaterEqual(stacked_ent["days_remaining"], 729)

    def test_04_group_cockpit_aggregation_strict_isolation_and_excel_export(self):
        """验证多公司集团总览精准合并资金/营收/利润/逾期/6月趋势、严格跨租户零泄露与纯内存 Excel 导出。"""
        # 账套 1（总公司）：收入 30,000、费用 10,000（净利 20,000），3 张未过账草稿，1 笔逾期应收 5,000
        VoucherService.create(self.lid1, "2026-05-05", "总公司销售收款", _balanced_entries(30000, "1002", "银行存款", "6001", "主营业务收入"), status="posted")
        VoucherService.create(self.lid1, "2026-05-08", "总公司房租办公", _balanced_entries(10000, "6602", "管理费用", "1002", "银行存款"), status="posted")
        for i in range(3):
            VoucherService.create(self.lid1, f"2026-05-1{i}", f"总公司草稿{i}", _balanced_entries(500), status="draft")
        cp1 = CounterpartyService.create(self.lid1, code="GC-C1", name="逾期客户甲", role_type="customer", payment_term_days=10)
        bill_over = ArApService.create_bill(
            self.lid1, bill_type="receivable", counterparty_id=cp1["id"],
            bill_date="2026-03-01", due_date="2026-03-15", total_amount_fen=500000, summary="历史逾期应收",
        )
        ArApService.confirm_bill(self.lid1, bill_over["id"], auto_voucher=False)

        # 账套 2（子公司）：收入 10,000、费用 15,000（亏损 -5,000）
        VoucherService.create(self.lid2, "2026-05-06", "子公司销售", _balanced_entries(10000, "1002", "银行存款", "6001", "主营业务收入"), status="posted")
        VoucherService.create(self.lid2, "2026-05-09", "子公司研发费用", _balanced_entries(15000, "6602", "管理费用", "1002", "银行存款"), status="posted")

        # 账套 3（隔离第三方公司）：巨额营收 999,999，绝不可泄露给集团老板
        VoucherService.create(self.lid3, "2026-05-07", "第三方机密营收", _balanced_entries(999999, "1002", "银行存款", "6001", "主营业务收入"), status="posted")

        AuthService.create(
            "grp_boss", "Group@2026", role=ROLE_BOSS, account_mode="multi",
            ledger_id=self.lid1, ledger_ids=[self.lid1, self.lid2],
        )
        grp_boss = AuthService.authenticate("grp_boss", "Group@2026")
        h_boss = self._login_headers("grp_boss", "Group@2026")

        r_ov = self.client.get("/api/v1/group/overview?year=2026&month=5", headers=h_boss)
        self.assertEqual(r_ov.status_code, 200, r_ov.text)
        ov = r_ov.json()["data"]
        s = ov["summary"]
        self.assertEqual(s["ledger_count"], 2)
        self.assertAlmostEqual(s["total_revenue"], 40000.0, places=2)
        self.assertAlmostEqual(s["total_expense"], 25000.0, places=2)
        self.assertAlmostEqual(s["total_profit"], 15000.0, places=2)
        self.assertAlmostEqual(s["overdue_ar_amount"], 5000.0, places=2)
        self.assertEqual(s["unposted_drafts"], 3)
        self.assertEqual(len(ov["trend_6m"]), 6)
        self.assertEqual(ov["trend_6m"][-1]["period"], "2026-05")
        self.assertAlmostEqual(ov["trend_6m"][-1]["revenue"], 40000.0, places=2)

        # 严格跨租户零泄露校验
        comp_ids = {c["ledger_id"] for c in ov["companies"]}
        self.assertEqual(comp_ids, {self.lid1, self.lid2})
        self.assertNotIn(self.lid3, comp_ids)
        self.assertNotIn("竞争对手", json.dumps(ov, ensure_ascii=False))
        self.assertTrue(any(a["category"] == "应收逾期" for a in ov["alerts"]))

        # 外部客户门户禁止调用集团总览 -> 403
        PortalService.create_account(self.lid1, "grp_portal_u", "Port@2026", counterparty_id=cp1["id"])
        h_portal = self._login_headers("grp_portal_u", "Port@2026", portal=True)
        self.assertEqual(self.client.get("/api/v1/group/overview?year=2026&month=5", headers=h_portal).status_code, 403)

        # 纯内存 Excel 导出校验 3 个 Sheet 且不污染 app/pages/exports
        raw_xlsx, fname = GroupCockpitService.export_group_excel_bytes(grp_boss, 2026, 5)
        self.assertEqual(fname, "Nivo_集团财务总览_2026年05月.xlsx")
        wb = openpyxl.load_workbook(io.BytesIO(raw_xlsx))
        self.assertEqual(wb.sheetnames, ["集团汇总", "各公司经营对比", "跨公司风险预警"])
        wb.close()
        self.assertFalse((_REPO_ROOT / "app" / "pages" / "exports").exists())

    def test_05_beta_seeder_and_deploy_scripts_verification(self):
        """验证内测批开工具 dry-run/隔离实库闭环及 Ubuntu/Debian 精简部署与备份脚本 LF 换行符与语法。"""
        # 1) scripts/seed_beta_tenants.py --dry-run
        env = dict(os.environ)
        env["PYTHONUTF8"] = "1"
        env["PYTHONPATH"] = f"{_REPO_ROOT}{os.pathsep}{_REPO_ROOT / '.pip-packages'}"
        p_dry = subprocess.run(
            [sys.executable, "-B", str(_REPO_ROOT / "scripts" / "seed_beta_tenants.py"), "--dry-run", "--count", "4", "--json"],
            env=env, cwd=str(_REPO_ROOT), text=True, encoding="utf-8", capture_output=True, check=False, timeout=30,
        )
        self.assertEqual(p_dry.returncode, 0, p_dry.stderr)
        dry_data = json.loads(p_dry.stdout)
        self.assertTrue(dry_data["dry_run"])
        self.assertEqual(dry_data["count"], 4)

        # 2) scripts/seed_beta_tenants.py 隔离实库开户 3 家并验证生成卡密可真实兑换
        beta_tmp = Path(tempfile.mkdtemp(prefix="nivo_beta_seed_"))
        try:
            beta_db = beta_tmp / "beta.db"
            p_real = subprocess.run(
                [
                    sys.executable, "-B", str(_REPO_ROOT / "scripts" / "seed_beta_tenants.py"),
                    "--db-path", str(beta_db), "--count", "3", "--json",
                ],
                env=env, cwd=str(_REPO_ROOT), text=True, encoding="utf-8", capture_output=True, check=False, timeout=60,
            )
            self.assertEqual(p_real.returncode, 0, p_real.stderr)
            real_data = json.loads(p_real.stdout)
            self.assertEqual(real_data["count"], 3)
            self.assertTrue(real_data["records"][0]["backup_license_key"].startswith("NIVO-"))
            con = sqlite3.connect(str(beta_db))
            ent_cnt = con.execute("SELECT COUNT(*) FROM tenant_entitlements").fetchone()[0]
            key_cnt = con.execute("SELECT COUNT(*) FROM license_keys").fetchone()[0]
            con.close()
            self.assertEqual(ent_cnt, 3)
            self.assertEqual(key_cnt, 3)
        finally:
            shutil.rmtree(beta_tmp, ignore_errors=True)

        # 3) 部署与热备 Shell 脚本纯 LF 检查 + 关键指令覆盖 + bash -n 语法检查
        for rel in ("deploy/install_linux_vps.sh", "deploy/backup_to_remote.sh"):
            fpath = _REPO_ROOT / rel
            self.assertTrue(fpath.is_file(), f"Missing {rel}")
            raw = fpath.read_bytes()
            self.assertNotIn(b"\r\n", raw, f"{rel} 必须使用纯 LF 换行符")
            txt = raw.decode("utf-8")
            self.assertIn("--dry-run", txt)
            self.assertIn("set -euo pipefail", txt)

        # 确认按 #321 精简要求未生成多余容器/隧道脚本
        for cancelled in (
            "deploy/Dockerfile",
            "deploy/docker-compose.prod.yml",
            "deploy/start_cloudflare_tunnel.bat",
            "deploy/start_cloudflare_tunnel.sh",
        ):
            self.assertFalse((_REPO_ROOT / cancelled).exists(), f"不应存在已取消文件 {cancelled}")

        bash_bin = shutil.which("bash")
        if bash_bin:
            for rel in ("deploy/install_linux_vps.sh", "deploy/backup_to_remote.sh"):
                chk = subprocess.run(
                    [bash_bin, "-n", str(_REPO_ROOT / rel)],
                    capture_output=True, text=True, check=False, timeout=15,
                )
                self.assertEqual(chk.returncode, 0, f"bash -n failed for {rel}: {chk.stderr}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
