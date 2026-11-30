"""Nivo V5.1 Phase 2 外部客户自助门户端到端测试：
1. client_portal 独立账号开通、/portal/auth/login 独立 Cookie 签发与停用拦截
2. 企业老板视角（月度经营与纳税预估简报）vs 往来客户视角（严格 counterparty_id 隔离）
3. 客户票据 multipart 上传、扩展名/体积校验、跨客户越权下载拦截、会计入账/退回审核流
4. 在线账单/对账单电子签认与异议自动建加急工单
5. 工单对话状态机（open -> in_progress -> resolved -> reopened -> closed）与跨客户隔离
6. PostgreSQL 标准 DDL 编译验证与存量 SQLite 二期幂等平滑升级
（全程独立临时 SQLite + 临时上传目录，绝不污染生产数据）
"""
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.models.schema_upgrade import ensure_customer_backend_schema
from app.routes import register_routes
from app.services import (
    ArApService,
    AuthService,
    CounterpartyService,
    LedgerService,
    PortalService,
    VoucherService,
)
from scripts.migrate_db import dump_postgres_ddl
from tests.test_cross_form_burnin import IsolatedBurnInTestCase


class PortalPhase2EndToEndTests(IsolatedBurnInTestCase):
    """二期外部客户自助门户完整闭环与安全隔离测试"""

    def setUp(self):
        super().setUp()
        self._upload_tmp = tempfile.TemporaryDirectory()
        self._env_patch = patch.dict(os.environ, {"NIVO_UPLOAD_DIR": self._upload_tmp.name})
        self._env_patch.start()

        self.app = FastAPI()
        register_routes(self.app)
        self.client = TestClient(self.app)

        self.lid1 = self._bootstrap_ledger("门户测试账套A")
        self.lid2 = LedgerService.create(
            name="门户测试账套B",
            company="另一家公司",
            currency="CNY",
            fiscal_start="2026-01-01",
            fiscal_end="2026-12-31",
        )
        LedgerService.set_opening_balance(self.lid1, "1002", 2026, 1, 50000.0)
        LedgerService.set_opening_balance(self.lid1, "3001", 2026, 1, 50000.0)

        AuthService.create("admin_p2", "Admin@123", role="admin", ledger_id=None)
        AuthService.create("acc_p2", "Acc@123", role="accountant", ledger_id=self.lid1)

        self.cp_a = CounterpartyService.create(
            self.lid1, code="P-C01", name="甲客户科技", role_type="customer", payment_term_days=30,
        )
        self.cp_b = CounterpartyService.create(
            self.lid1, code="P-C02", name="乙客户贸易", role_type="customer", payment_term_days=30,
        )

    def tearDown(self):
        try:
            self.client.close()
        finally:
            self._env_patch.stop()
            self._upload_tmp.cleanup()
            super().tearDown()

    def _internal_headers(self, username: str, password: str) -> dict:
        r = self.client.post("/api/v1/auth/login", json={"username": username, "password": password})
        self.assertEqual(r.status_code, 200, r.text)
        return {"Authorization": f"Bearer {r.json()['access_token']}"}

    def _portal_headers(self, username: str, password: str) -> dict:
        r = self.client.post("/api/v1/portal/auth/login", json={"username": username, "password": password})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("nivo_portal_sess", r.cookies)
        return {"Authorization": f"Bearer {r.json()['access_token']}"}

    def test_01_portal_account_provisioning_login_and_isolation(self):
        acc_h = self._internal_headers("acc_p2", "Acc@123")

        # 会计开通客户账号（绑定甲客户）
        r_create = self.client.post(
            "/api/v1/portal/accounts",
            headers=acc_h,
            json={
                "ledger_id": self.lid1,
                "username": "portal_a",
                "password": "Client@123",
                "display_name": "甲客户张总",
                "phone": "13800001111",
                "counterparty_id": self.cp_a["id"],
            },
        )
        self.assertEqual(r_create.status_code, 200, r_create.text)
        uid = r_create.json()["data"]["id"]

        # 内部普通会计不可从客户门户入口登录
        r_acc_portal = self.client.post("/api/v1/portal/auth/login", json={"username": "acc_p2", "password": "Acc@123"})
        self.assertEqual(r_acc_portal.status_code, 403)

        # 客户成功登录门户，但严禁访问内部管理与财务接口
        p_h = self._portal_headers("portal_a", "Client@123")
        self.assertEqual(self.client.get(f"/api/v1/portal/accounts?ledger_id={self.lid1}", headers=p_h).status_code, 403)
        self.assertEqual(self.client.get(f"/api/v1/counterparties?ledger_id={self.lid1}", headers=p_h).status_code, 403)
        self.assertEqual(self.client.get(f"/api/v3/fa/list?ledger_id={self.lid1}", headers=p_h).status_code, 403)

        # 停用账号后立即无法登录
        r_off = self.client.post(
            f"/api/v1/portal/accounts/{uid}/toggle?ledger_id={self.lid1}",
            headers=acc_h,
            json={"is_active": False},
        )
        self.assertEqual(r_off.status_code, 200)
        self.assertFalse(r_off.json()["data"]["is_active"])
        r_login_off = self.client.post("/api/v1/portal/auth/login", json={"username": "portal_a", "password": "Client@123"})
        self.assertEqual(r_login_off.status_code, 401)

    def test_02_enterprise_briefing_vs_counterparty_strict_isolation(self):
        # 构造一条已过账应收单（甲客户 ¥10,000）与乙客户应收单（¥8,000）
        b_a = ArApService.create_bill(
            self.lid1, bill_type="receivable", counterparty_id=self.cp_a["id"],
            bill_date="2026-05-05", total_amount_fen=1000000, summary="甲客户项目款",
        )
        ArApService.confirm_bill(self.lid1, b_a["id"], auto_voucher=True, direct_post=True)

        b_b = ArApService.create_bill(
            self.lid1, bill_type="receivable", counterparty_id=self.cp_b["id"],
            bill_date="2026-05-06", total_amount_fen=800000, summary="乙客户项目款",
        )
        ArApService.confirm_bill(self.lid1, b_b["id"], auto_voucher=True, direct_post=True)

        PortalService.create_account(self.lid1, "boss_l1", "Boss@123", display_name="企业老板", counterparty_id=None)
        PortalService.create_account(self.lid1, "cust_a", "CustA@123", display_name="甲客户", counterparty_id=self.cp_a["id"])

        # 1) 企业老板视角：看到真实月度经营简报（营收 ¥18,000，资金 ¥50,000）
        boss_h = self._portal_headers("boss_l1", "Boss@123")
        r_boss = self.client.get("/api/v1/portal/summary?year=2026&month=5", headers=boss_h)
        self.assertEqual(r_boss.status_code, 200, r_boss.text)
        bdata = r_boss.json()["data"]
        self.assertEqual(bdata["mode"], "enterprise")
        self.assertAlmostEqual(bdata["briefing"]["revenue"], 18000.0, places=2)
        self.assertAlmostEqual(bdata["briefing"]["cash_balance"], 50000.0, places=2)

        # 2) 甲客户视角：briefing 必须为 None，仅看到甲客户自己的 ¥10,000 账单
        ca_h = self._portal_headers("cust_a", "CustA@123")
        r_ca = self.client.get("/api/v1/portal/summary?year=2026&month=5", headers=ca_h)
        self.assertEqual(r_ca.status_code, 200, r_ca.text)
        cdata = r_ca.json()["data"]
        self.assertEqual(cdata["mode"], "counterparty")
        self.assertIsNone(cdata["briefing"])
        self.assertEqual(cdata["bills"]["receivable_remaining_fen"], 1000000)

        # 甲客户试图越权传入乙客户 counterparty_id 或账套 B 均被 403 拦截
        self.assertEqual(
            self.client.get(f"/api/v1/portal/summary?counterparty_id={self.cp_b['id']}", headers=ca_h).status_code, 403
        )
        self.assertEqual(
            self.client.get(f"/api/v1/portal/summary?ledger_id={self.lid2}", headers=ca_h).status_code, 403
        )

    def test_03_document_upload_download_isolation_and_accountant_review(self):
        PortalService.create_account(self.lid1, "cust_doc_a", "Pass@123", counterparty_id=self.cp_a["id"])
        PortalService.create_account(self.lid1, "cust_doc_b", "Pass@123", counterparty_id=self.cp_b["id"])

        ca_h = self._portal_headers("cust_doc_a", "Pass@123")
        cb_h = self._portal_headers("cust_doc_b", "Pass@123")
        acc_h = self._internal_headers("acc_p2", "Acc@123")

        # 禁止非法扩展名和 0 字节文件
        r_bad = self.client.post(
            "/api/v1/portal/documents",
            headers=ca_h,
            files={"file": ("malware.exe", b"MZ123456", "application/octet-stream")},
            data={"doc_category": "invoice"},
        )
        self.assertEqual(r_bad.status_code, 400)

        # 甲客户正常上传 PDF 发票
        pdf_bytes = b"%PDF-1.4\n%Nivo test invoice\n%%EOF"
        r_up = self.client.post(
            "/api/v1/portal/documents",
            headers=ca_h,
            files={"file": ("202605_rent_invoice.pdf", pdf_bytes, "application/pdf")},
            data={"doc_category": "invoice", "client_note": "5月房租专票"},
        )
        self.assertEqual(r_up.status_code, 200, r_up.text)
        doc_id = r_up.json()["data"]["id"]
        self.assertEqual(r_up.json()["data"]["review_status"], "pending")

        # 乙客户无法看到也无法下载甲客户的票据
        self.assertEqual(self.client.get("/api/v1/portal/documents", headers=cb_h).json()["count"], 0)
        self.assertEqual(self.client.get(f"/api/v1/portal/documents/{doc_id}/download", headers=cb_h).status_code, 404)

        # 甲客户可下载自己的文件且内容一致
        r_dl = self.client.get(f"/api/v1/portal/documents/{doc_id}/download", headers=ca_h)
        self.assertEqual(r_dl.status_code, 200)
        self.assertEqual(r_dl.content, pdf_bytes)

        # 甲客户不能自行审核入账
        self.assertEqual(
            self.client.post(f"/api/v1/portal/documents/{doc_id}/review", headers=ca_h, json={"action": "booked"}).status_code,
            403,
        )

        # 会计退回未填原因 -> 400；填原因 -> rejected；随后审核入账 -> booked + 关联凭证号
        self.assertEqual(
            self.client.post(
                f"/api/v1/portal/documents/{doc_id}/review?ledger_id={self.lid1}",
                headers=acc_h,
                json={"action": "rejected", "review_note": ""},
            ).status_code,
            400,
        )
        r_rej = self.client.post(
            f"/api/v1/portal/documents/{doc_id}/review?ledger_id={self.lid1}",
            headers=acc_h,
            json={"action": "rejected", "review_note": "二维码模糊，请重拍"},
        )
        self.assertEqual(r_rej.status_code, 200)
        self.assertEqual(r_rej.json()["data"]["review_status"], "rejected")

        r_book = self.client.post(
            f"/api/v1/portal/documents/{doc_id}/review?ledger_id={self.lid1}",
            headers=acc_h,
            json={"action": "booked", "linked_voucher_no": "PZ01000008", "review_note": "已入账"},
        )
        self.assertEqual(r_book.status_code, 200)
        self.assertEqual(r_book.json()["data"]["review_status"], "booked")
        self.assertEqual(r_book.json()["data"]["linked_voucher_no"], "PZ01000008")

    def test_04_online_statement_confirm_dispute_and_ticket_messaging(self):
        b1 = ArApService.create_bill(
            self.lid1, bill_type="receivable", counterparty_id=self.cp_a["id"],
            bill_date="2026-06-05", total_amount_fen=300000, summary="咨询服务费",
        )
        ArApService.confirm_bill(self.lid1, b1["id"], auto_voucher=False)

        PortalService.create_account(self.lid1, "cust_rec_a", "Pass@123", counterparty_id=self.cp_a["id"])
        PortalService.create_account(self.lid1, "cust_rec_b", "Pass@123", counterparty_id=self.cp_b["id"])
        ca_h = self._portal_headers("cust_rec_a", "Pass@123")
        cb_h = self._portal_headers("cust_rec_b", "Pass@123")
        acc_h = self._internal_headers("acc_p2", "Acc@123")

        # 乙客户不能签认甲客户账单
        self.assertEqual(self.client.post(f"/api/v1/portal/bills/{b1['id']}/confirm", headers=cb_h).status_code, 404)

        # 甲客户在线确认对账单 -> 同步给单据盖电子签认章
        r_stmt = self.client.get("/api/v1/portal/statement?start_date=2026-06-01&end_date=2026-06-30", headers=ca_h)
        self.assertEqual(r_stmt.status_code, 200)
        self.assertEqual(r_stmt.json()["data"]["closing_balance_fen"], 300000)

        r_ok = self.client.post(
            "/api/v1/portal/statements/confirm",
            headers=ca_h,
            json={
                "bill_type": "receivable",
                "start_date": "2026-06-01",
                "end_date": "2026-06-30",
                "status": "confirmed",
                "client_comment": "金额核对一致",
            },
        )
        self.assertEqual(r_ok.status_code, 200, r_ok.text)
        bill_after = ArApService.get_bill(self.lid1, b1["id"])
        self.assertTrue(bill_after["portal_confirmed_at"])

        # 甲客户提交对账异议（空说明 -> 400；有说明 -> 自动建加急工单）
        self.assertEqual(
            self.client.post(
                "/api/v1/portal/statements/confirm",
                headers=ca_h,
                json={"bill_type": "receivable", "start_date": "2026-06-01", "end_date": "2026-06-30", "status": "disputed", "client_comment": ""},
            ).status_code,
            400,
        )
        r_disp = self.client.post(
            "/api/v1/portal/statements/confirm",
            headers=ca_h,
            json={
                "bill_type": "receivable",
                "start_date": "2026-06-01",
                "end_date": "2026-06-30",
                "status": "disputed",
                "client_comment": "已于6月28日网银转款1000元尚未入账",
            },
        )
        self.assertEqual(r_disp.status_code, 200, r_disp.text)
        tk_id = r_disp.json()["data"]["linked_ticket_id"]
        self.assertIsNotNone(tk_id)

        # 乙客户无法查看或回复甲客户工单
        self.assertEqual(self.client.get(f"/api/v1/portal/tickets/{tk_id}", headers=cb_h).status_code, 404)
        self.assertEqual(
            self.client.post(f"/api/v1/portal/tickets/{tk_id}/messages", headers=cb_h, json={"body": "偷看"}).status_code,
            404,
        )

        # 会计回复工单 -> 自动从 open 转为 in_progress -> 标记 resolved -> 客户再回复自动重开 -> 会计关闭后禁止再发
        r_rep = self.client.post(
            f"/api/v1/portal/tickets/{tk_id}/messages?ledger_id={self.lid1}",
            headers=acc_h,
            json={"body": "已查收银行流水，今日内完成核销"},
        )
        self.assertEqual(r_rep.status_code, 200, r_rep.text)
        self.assertEqual(r_rep.json()["data"]["ticket_status"], "in_progress")

        self.assertEqual(
            self.client.post(
                f"/api/v1/portal/tickets/{tk_id}/status?ledger_id={self.lid1}",
                headers=acc_h,
                json={"status": "resolved"},
            ).status_code,
            200,
        )
        r_reopen = self.client.post(
            f"/api/v1/portal/tickets/{tk_id}/messages",
            headers=ca_h,
            json={"body": "好的，请顺便重发电子收据"},
        )
        self.assertEqual(r_reopen.status_code, 200)
        self.assertEqual(r_reopen.json()["data"]["ticket_status"], "in_progress")

        self.client.post(
            f"/api/v1/portal/tickets/{tk_id}/status?ledger_id={self.lid1}",
            headers=acc_h,
            json={"status": "closed"},
        )
        self.assertEqual(
            self.client.post(f"/api/v1/portal/tickets/{tk_id}/messages", headers=ca_h, json={"body": "关闭后留言"}).status_code,
            403,
        )


class PostgresAndPhase2MigrationTests(unittest.TestCase):
    """验证 PostgreSQL 全表 DDL 编译与存量 SQLite 二期无损升级"""

    def test_postgres_ddl_compilation_includes_all_phase1_and_phase2_tables(self):
        ddl = dump_postgres_ddl()
        for tbl in (
            "counterparties",
            "ar_ap_bills",
            "ar_ap_settlements",
            "portal_tickets",
            "portal_messages",
            "portal_statement_confirmations",
        ):
            self.assertIn(f"CREATE TABLE {tbl}", ddl, f"PostgreSQL DDL 缺少表 {tbl}")

    def test_phase2_legacy_sqlite_migration_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            legacy = os.path.join(tmp, "legacy_p2.db")
            conn = sqlite3.connect(legacy)
            conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT, password_hash TEXT, role TEXT)")
            conn.execute("CREATE TABLE invoices (id INTEGER PRIMARY KEY, ledger_id INTEGER, invoice_no TEXT)")
            conn.execute("CREATE TABLE documents (id INTEGER PRIMARY KEY, ledger_id INTEGER, file_name TEXT)")
            conn.commit()
            conn.close()

            r1 = ensure_customer_backend_schema(db_path=legacy)
            for col in ("documents.counterparty_id", "documents.review_note", "documents.reviewed_by", "documents.reviewed_at"):
                self.assertIn(col, r1["added_columns"])

            r2 = ensure_customer_backend_schema(db_path=legacy)
            self.assertEqual(r2["added_columns"], [])


if __name__ == "__main__":
    unittest.main()
