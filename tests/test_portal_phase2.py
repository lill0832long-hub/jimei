"""Nivo V2.1 Phase 2 外部客户自助门户端到端测试：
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
        self.assertEqual(self.client.get(f"/api/v1/arap/bills?ledger_id={self.lid1}", headers=p_h).status_code, 403)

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

    def test_05_universal_idempotency_key_bills_confirm_and_invoices(self):
        acc_h = self._internal_headers("acc_p2", "Acc@123")

        # 1. 新建应收单通用 Idempotency-Key：同参重放返回同一单据，异参冲突返回 409
        bill_payload = {
            "ledger_id": self.lid1,
            "bill_type": "receivable",
            "counterparty_id": self.cp_a["id"],
            "bill_date": "2026-06-10",
            "total_amount_fen": 450000,
            "summary": "幂等建单测试",
        }
        r1 = self.client.post("/api/v1/arap/bills", headers={**acc_h, "Idempotency-Key": "bill-idem-001"}, json=bill_payload)
        self.assertEqual(r1.status_code, 200, r1.text)
        self.assertFalse(r1.json()["idempotent_replay"])
        bill_id = r1.json()["data"]["id"]

        r2 = self.client.post("/api/v1/arap/bills", headers={**acc_h, "Idempotency-Key": "bill-idem-001"}, json=bill_payload)
        self.assertEqual(r2.status_code, 200, r2.text)
        self.assertTrue(r2.json()["idempotent_replay"])
        self.assertEqual(r2.json()["data"]["id"], bill_id)

        r_conflict = self.client.post(
            "/api/v1/arap/bills",
            headers={**acc_h, "Idempotency-Key": "bill-idem-001"},
            json={**bill_payload, "total_amount_fen": 999999},
        )
        self.assertEqual(r_conflict.status_code, 409)

        # 2. 确认单据幂等重放
        c1 = self.client.post(
            f"/api/v1/arap/bills/{bill_id}/confirm?ledger_id={self.lid1}",
            headers={**acc_h, "Idempotency-Key": "conf-idem-001"},
            json={"auto_voucher": True, "direct_post": False},
        )
        self.assertEqual(c1.status_code, 200, c1.text)
        c2 = self.client.post(
            f"/api/v1/arap/bills/{bill_id}/confirm?ledger_id={self.lid1}",
            headers={**acc_h, "Idempotency-Key": "conf-idem-001"},
            json={"auto_voucher": True, "direct_post": False},
        )
        self.assertEqual(c2.status_code, 200, c2.text)
        self.assertTrue(c2.json()["idempotent_replay"])
        self.assertEqual(c2.json()["data"]["voucher_no"], c1.json()["data"]["voucher_no"])

        # 3. /api/v1/invoices 开票幂等重放 + 冲突 409
        inv_payload = {
            "ledger_id": self.lid1,
            "invoice_type": "output",
            "invoice_no": "IDEM-INV-202601",
            "invoice_date": "2026-06-12",
            "buyer_name": self.cp_a["name"],
            "total_amount": 5000.0,
            "tax_amount": 300.0,
            "counterparty_id": self.cp_a["id"],
        }
        i1 = self.client.post("/api/v1/invoices", headers={**acc_h, "Idempotency-Key": "inv-idem-001"}, json=inv_payload)
        self.assertEqual(i1.status_code, 200, i1.text)
        i2 = self.client.post("/api/v1/invoices", headers={**acc_h, "Idempotency-Key": "inv-idem-001"}, json=inv_payload)
        self.assertEqual(i2.status_code, 200, i2.text)
        self.assertTrue(i2.json()["idempotent_replay"])
        self.assertEqual(i2.json()["data"]["id"], i1.json()["data"]["id"])

        i_conf = self.client.post(
            "/api/v1/invoices",
            headers={**acc_h, "Idempotency-Key": "inv-idem-001"},
            json={**inv_payload, "total_amount": 8888.0},
        )
        self.assertEqual(i_conf.status_code, 409)

    def test_06_ticket_message_attachments_and_password_flows(self):
        acc_h = self._internal_headers("acc_p2", "Acc@123")
        u_a = PortalService.create_account(self.lid1, "pwd_cust_a", "Init@123", counterparty_id=self.cp_a["id"])
        PortalService.create_account(self.lid1, "pwd_cust_b", "Init@123", counterparty_id=self.cp_b["id"])
        ca_h = self._portal_headers("pwd_cust_a", "Init@123")
        cb_h = self._portal_headers("pwd_cust_b", "Init@123")

        # 1. 工单消息附件上传与行级隔离下载
        tk = self.client.post("/api/v1/portal/tickets", headers=ca_h, json={"title": "银行回单确认", "body": "请查收附件"}).json()["data"]
        png_bytes = b"\x89PNG\r\n\x1a\nNIVO_RECEIPT"
        r_att = self.client.post(
            f"/api/v1/portal/tickets/{tk['id']}/messages/upload",
            headers=ca_h,
            files={"file": ("bank_slip.png", png_bytes, "image/png")},
            data={"body": "附上招行回单"},
        )
        self.assertEqual(r_att.status_code, 200, r_att.text)
        msg_id = r_att.json()["data"]["id"]
        self.assertEqual(r_att.json()["data"]["attachment_name"], "bank_slip.png")

        # 甲客户与会计均可下载，乙客户 404 拦截
        self.assertEqual(self.client.get(f"/api/v1/portal/messages/{msg_id}/attachment", headers=ca_h).content, png_bytes)
        self.assertEqual(self.client.get(f"/api/v1/portal/messages/{msg_id}/attachment?ledger_id={self.lid1}", headers=acc_h).content, png_bytes)
        self.assertEqual(self.client.get(f"/api/v1/portal/messages/{msg_id}/attachment", headers=cb_h).status_code, 404)

        # 2. 会计重置客户密码
        r_rst = self.client.post(
            f"/api/v1/portal/accounts/{u_a['id']}/reset-password?ledger_id={self.lid1}",
            headers=acc_h,
            json={"new_password": "Reset@456"},
        )
        self.assertEqual(r_rst.status_code, 200, r_rst.text)
        self.assertEqual(self.client.post("/api/v1/portal/auth/login", json={"username": "pwd_cust_a", "password": "Init@123"}).status_code, 401)
        ca_h2 = self._portal_headers("pwd_cust_a", "Reset@456")

        # 3. 客户在 /portal 自助改密（错原密码 -> 400；正确改密 -> 新密码可登录）
        self.assertEqual(
            self.client.post("/api/v1/portal/auth/change-password", headers=ca_h2, json={"old_password": "Wrong", "new_password": "Self@789"}).status_code,
            400,
        )
        r_chg = self.client.post(
            "/api/v1/portal/auth/change-password",
            headers=ca_h2,
            json={"old_password": "Reset@456", "new_password": "Self@789"},
        )
        self.assertEqual(r_chg.status_code, 200, r_chg.text)
        self._portal_headers("pwd_cust_a", "Self@789")

    def test_07_bill_portal_visibility_toggle(self):
        acc_h = self._internal_headers("acc_p2", "Acc@123")
        PortalService.create_account(self.lid1, "vis_cust_a", "Pass@123", counterparty_id=self.cp_a["id"])
        ca_h = self._portal_headers("vis_cust_a", "Pass@123")

        # 建一张对门户隐藏的内部暂估单并确认
        r_b = self.client.post(
            "/api/v1/arap/bills",
            headers=acc_h,
            json={
                "ledger_id": self.lid1,
                "bill_type": "receivable",
                "counterparty_id": self.cp_a["id"],
                "bill_date": "2026-06-15",
                "total_amount_fen": 220000,
                "portal_visible": False,
            },
        )
        bid = r_b.json()["data"]["id"]
        self.assertFalse(r_b.json()["data"]["portal_visible"])
        ArApService.confirm_bill(self.lid1, bid, auto_voucher=False)

        # 客户门户不可见
        self.assertEqual(self.client.get("/api/v1/portal/bills", headers=ca_h).json()["count"], 0)

        # 会计切换为门户可见 -> 客户立即可见
        r_show = self.client.post(
            f"/api/v1/arap/bills/{bid}/visibility?ledger_id={self.lid1}",
            headers=acc_h,
            json={"portal_visible": True},
        )
        self.assertEqual(r_show.status_code, 200)
        self.assertTrue(r_show.json()["data"]["portal_visible"])
        self.assertEqual(self.client.get("/api/v1/portal/bills", headers=ca_h).json()["count"], 1)

    def test_08_document_one_click_convert_to_voucher_and_invoice(self):
        admin_h = self._internal_headers("admin_p2", "Admin@123")
        PortalService.create_account(self.lid1, "conv_cust_a", "Pass@123", counterparty_id=self.cp_a["id"])
        ca_h = self._portal_headers("conv_cust_a", "Pass@123")

        # 1. 客户传票 -> 一键生成已过账凭证并自动回填 booked + voucher_no
        d1 = self.client.post(
            "/api/v1/portal/documents",
            headers=ca_h,
            files={"file": ("fee_receipt.pdf", b"%PDF-1.4\n%%EOF", "application/pdf")},
            data={"doc_category": "bank_slip", "client_note": "办公费用回单"},
        ).json()["data"]

        r_cv = self.client.post(
            f"/api/v1/portal/documents/{d1['id']}/convert?ledger_id={self.lid1}",
            headers=admin_h,
            json={
                "mode": "voucher",
                "voucher_date": "2026-06-20",
                "amount_yuan": 1200.0,
                "debit_code": "5602",
                "credit_code": "1002",
                "summary": "一键转凭证测试",
                "direct_post": True,
            },
        )
        self.assertEqual(r_cv.status_code, 200, r_cv.text)
        vno = r_cv.json()["data"]["voucher_no"]
        self.assertTrue(vno)
        self.assertEqual(r_cv.json()["data"]["document"]["review_status"], "booked")
        self.assertEqual(r_cv.json()["data"]["document"]["linked_voucher_no"], vno)

        # 2. 客户传票 -> 一键转入发票台账并自动生成草稿凭证
        d2 = self.client.post(
            "/api/v1/portal/documents",
            headers=ca_h,
            files={"file": ("vat_invoice.pdf", b"%PDF-1.4\n%%EOF", "application/pdf")},
            data={"doc_category": "invoice", "client_note": "销项专票"},
        ).json()["data"]

        r_ci = self.client.post(
            f"/api/v1/portal/documents/{d2['id']}/convert?ledger_id={self.lid1}",
            headers=admin_h,
            json={
                "mode": "invoice",
                "invoice_type": "output",
                "invoice_no": "CONV-INV-9001",
                "invoice_date": "2026-06-21",
                "total_amount": 10000.0,
                "tax_amount": 600.0,
                "auto_voucher": True,
            },
        )
        self.assertEqual(r_ci.status_code, 200, r_ci.text)
        ci_data = r_ci.json()["data"]
        self.assertEqual(ci_data["invoice"]["counterparty_id"], self.cp_a["id"])
        self.assertTrue(ci_data["voucher_no"])
        self.assertEqual(ci_data["document"]["review_status"], "booked")
        self.assertEqual(ci_data["document"]["linked_voucher_no"], ci_data["voucher_no"])

    def test_09_notification_center_and_overdue_dunning(self):
        acc_h = self._internal_headers("acc_p2", "Acc@123")
        CounterpartyService.update(self.lid1, self.cp_a["id"], credit_limit_fen=100000)  # 授信 ¥1,000
        PortalService.create_account(self.lid1, "dun_cust_a", "Pass@123", counterparty_id=self.cp_a["id"])
        ca_h = self._portal_headers("dun_cust_a", "Pass@123")

        # 制造：1 笔逾期+超授信应收单（¥3,000）+ 1 份待审票据
        b_over = ArApService.create_bill(
            self.lid1, bill_type="receivable", counterparty_id=self.cp_a["id"],
            bill_date="2025-01-01", due_date="2025-01-31", total_amount_fen=300000, summary="历史逾期款",
        )
        ArApService.confirm_bill(self.lid1, b_over["id"], auto_voucher=False)
        self.client.post(
            "/api/v1/portal/documents",
            headers=ca_h,
            files={"file": ("pending_doc.pdf", b"%PDF-1.4\n%%EOF", "application/pdf")},
            data={"doc_category": "invoice"},
        )

        # 实时待办通知中心应准确聚合
        r_notif = self.client.get(f"/api/v1/portal/notifications?ledger_id={self.lid1}", headers=acc_h)
        self.assertEqual(r_notif.status_code, 200, r_notif.text)
        ndata = r_notif.json()["data"]
        self.assertGreaterEqual(ndata["counts"]["pending_docs_count"], 1)
        self.assertEqual(ndata["counts"]["overdue_bills_count"], 1)
        self.assertEqual(ndata["counts"]["over_credit_count"], 1)
        self.assertGreaterEqual(ndata["total_badge"], 3)

        # 会计一键发送逾期催收提醒 -> 客户在 /portal/tickets 立刻收到加急催收单
        r_dun = self.client.post(
            f"/api/v1/portal/dunning/{self.cp_a['id']}?ledger_id={self.lid1}",
            headers=acc_h,
            json={"custom_note": "请于本周内完成回款"},
        )
        self.assertEqual(r_dun.status_code, 200, r_dun.text)
        self.assertEqual(r_dun.json()["data"]["overdue_amount_fen"], 300000)

        tks = self.client.get("/api/v1/portal/tickets", headers=ca_h).json()["data"]
        self.assertTrue(any("逾期应收催收提醒" in t["title"] and t["priority"] == "urgent" for t in tks))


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
            "api_idempotency_records",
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
