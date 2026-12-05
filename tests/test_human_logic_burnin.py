"""Nivo V2.1 人为使用逻辑与后端进退状态机高强度烧机回归测试套件（HLB-BE-01 ~ HLB-BE-12）。

全程运行于独立 `%TEMP%` SQLite 隔离库（零触碰 `finance_v2.db`），严格通过 `-W error::ResourceWarning` 门禁，
逐项验证：
1. 删草稿后再建凭证与发票生凭证 `MAX(seq)+1` 绝不撞号（`HLB-BE-01` / `HLB-BE-12`）；
2. `VoucherService.create(idempotency_key=...)` 防连点单飞去重及 `update`/`delete` 默认状态强守卫（`HLB-BR-01` / `HLB-BE-09`）；
3. 银行流水导入频次去重防连点与保留单文件同日真实等额多笔（`HLB-BE-02`）；
4. 客户门户传票一键转凭证/转发票防重转与结账期零孤儿发票原子性（`HLB-BE-03`）；
5. 固定资产处置防重复/防跨账套及折旧串行防重（`HLB-BE-04`）；
6. 应收应付单确认/核销 `_create_linked_voucher` 已结账硬锁拦截与作废防重（`HLB-BE-05`）；
7. 期末结账防重复/拦截当期未过账草稿、开放期反结账返回 `success=False`（`HLB-BE-08`）；
8. AI 副驾驶草稿卡、回单生凭证与定时凭证短窗防连点及结账期硬锁（`HLB-BE-10` / `HLB-BE-11`）；
9. 会计↔门户 Cookie 清扫、`Cache-Control: no-store` 防后退缓存与直达路由 302 跳转（`HLB-BE-06` / `HLB-BE-07`）。
"""
from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.responses import PlainTextResponse
from fastapi.testclient import TestClient

import database.connection as db_conn
from app.routes import register_routes
from app.security import (
    LEGACY_COOKIE_NAME,
    PORTAL_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    create_cookie_exchange_token,
)
from app.services import (
    AccountService,
    ArApService,
    AuthService,
    CounterpartyService,
    FixedAssetService,
    InvoiceService,
    LedgerService,
    PortalService,
    VoucherService,
)
from app.services.ai_copilot_service import copilot_service
from app.services.einvoice_parser import create_voucher_from_receipt
from tests.test_cross_form_burnin import IsolatedBurnInTestCase


def _std_entries(amount: float = 1000.0, summary: str = "测试分录") -> list[dict]:
    """构造一组标准平衡借贷分录供高强度状态机测试复用。"""
    return [
        {"account_code": "1002", "account_name": "银行存款", "debit": amount, "credit": 0.0, "summary": summary},
        {"account_code": "6001", "account_name": "主营业务收入", "debit": 0.0, "credit": amount, "summary": summary},
    ]


class HumanLogicBurnInTests(IsolatedBurnInTestCase):
    """覆盖全部后端人为操作进退逻辑、状态机守卫、幂等防连点与 Cookie 隔离的集成回归测试。"""

    def setUp(self):
        """初始化隔离账套、隔离 raw SQLite 路径与独立上传目录（零触碰 finance_v2.db）。"""
        super().setUp()
        self._db_file = os.path.join(self._tmp_dir.name, "burnin.db")
        self._db_path_patch = patch.object(db_conn, "DB_PATH", self._db_file)
        self._db_path_patch.start()
        self._upload_tmp = tempfile.TemporaryDirectory(prefix="nivo_hlb_uploads_")
        self._env_patch = patch.dict(
            os.environ,
            {
                "NIVO_DB_PATH": self._db_file,
                "NIVO_UPLOAD_DIR": self._upload_tmp.name,
                "LLM_API_KEY": "",
                "OPENAI_API_KEY": "",
            },
            clear=False,
        )
        self._env_patch.start()
        self.lid = self._bootstrap_ledger("人为逻辑烧机测试账套")

    def tearDown(self):
        """清理隔离上传临时目录并恢复环境与隔离数据库。"""
        try:
            self._env_patch.stop()
            self._upload_tmp.cleanup()
            self._db_path_patch.stop()
        finally:
            super().tearDown()

    def test_01_voucher_numbering_after_delete_and_invoice_sync(self):
        """验证删除草稿凭证后再建新凭证与发票生凭证均采用 MAX+1 绝不发生凭证号唯一索引碰撞。"""
        v1 = VoucherService.create(self.lid, "2026-05-01", "草稿一", _std_entries(100.0), status="draft")
        v2 = VoucherService.create(self.lid, "2026-05-02", "草稿二", _std_entries(200.0), status="draft")
        v3 = VoucherService.create(self.lid, "2026-05-03", "已过账三", _std_entries(300.0), status="posted")

        # 删除前两张草稿制造跳号缺口
        self.assertTrue(VoucherService.delete(v1.voucher_no, ledger_id=self.lid))
        self.assertTrue(VoucherService.delete(v2.voucher_no, ledger_id=self.lid))

        # 再次创建凭证不得碰撞 v3.voucher_no
        v4 = VoucherService.create(self.lid, "2026-05-04", "删后新建四", _std_entries(400.0), status="draft")
        self.assertNotEqual(v4.voucher_no, v3.voucher_no)
        self.assertGreater(v4.voucher_no, v3.voucher_no)

        # 通过发票生成凭证同样应递增发号零碰撞
        inv = InvoiceService.create(
            self.lid,
            invoice_type="output",
            invoice_no="HLB2026050001",
            invoice_date="2026-05-05",
            buyer_name="烧机客户",
            total_amount=1000.0,
            tax_amount=60.0,
            total_with_tax=1060.0,
        )
        gen = InvoiceService.generate_voucher(
            self.lid,
            int(inv["id"]),
            primary_account_code="6001",
            primary_account_name="主营业务收入",
            settlement_account_code="1122",
            settlement_account_name="应收账款",
            deductible_tax=False,
        )
        self.assertTrue(gen["voucher_no"])
        self.assertGreater(gen["voucher_no"], v4.voucher_no)

    def test_02_voucher_idempotency_key_and_default_status_guards(self):
        """验证表单幂等键三连击仅落库 1 张凭证，且未传 ledger_id 时 update/delete 仍严守草稿状态锁。"""
        idem = "form-hlb-double-click-001"
        r1 = VoucherService.create(self.lid, "2026-05-06", "连点防重测试", _std_entries(500.0), status="draft", idempotency_key=idem)
        r2 = VoucherService.create(self.lid, "2026-05-06", "连点防重测试", _std_entries(500.0), status="draft", idempotency_key=idem)
        r3 = VoucherService.create(self.lid, "2026-05-06", "连点防重测试", _std_entries(500.0), status="draft", idempotency_key=idem)
        self.assertEqual(r1.voucher_no, r2.voucher_no)
        self.assertEqual(r2.voucher_no, r3.voucher_no)

        # 未传幂等键的正常连建两张凭证仍完全允许（100% 兼容既有单测）
        n1 = VoucherService.create(self.lid, "2026-05-06", "正常独立凭证", _std_entries(500.0), status="posted")
        n2 = VoucherService.create(self.lid, "2026-05-06", "正常独立凭证", _std_entries(500.0), status="posted")
        self.assertNotEqual(n1.voucher_no, n2.voucher_no)
        self.assertEqual(VoucherService.count(self.lid), 3)

        # 未传 ledger_id 调用 update / delete 也不得绕过已过账状态锁
        with self.assertRaises(PermissionError):
            VoucherService.update(n1.voucher_no, description="尝试无 ledger_id 篡改已过账")
        with self.assertRaises(PermissionError):
            VoucherService.delete(n1.voucher_no)

    def test_03_bank_statement_import_dedup_and_genuine_same_day_rows(self):
        """验证银行流水导入按频次精准去重：同文件内真实双笔等额保留，连点重导返回 0 条增量。"""
        bank = AccountService.create_bank_account(
            self.lid,
            bank_name="招商银行",
            account_no="75590011223344",
            account_name="烧机基本户",
        )
        bank_id = int(bank["id"])
        batch = [
            {"transaction_date": "2026-05-02", "summary": "收服务费", "debit": 50000, "credit": 0, "reference_no": ""},
            {"transaction_date": "2026-05-02", "summary": "收服务费", "debit": 50000, "credit": 0, "reference_no": ""},
            {"transaction_date": "2026-05-03", "summary": "付房租", "debit": 0, "credit": 300000, "reference_no": "REF001"},
        ]
        # 首次导入：3 条全入（含同日两笔真实等额转账）
        c1 = AccountService.import_bank_statement(self.lid, bank_id, batch)
        self.assertEqual(c1, 3)
        # 连点/重复导入同文件：精确拦截 0 条增量
        c2 = AccountService.import_bank_statement(self.lid, bank_id, batch)
        self.assertEqual(c2, 0)
        # 增量文件（原 3 条 + 1 条新流水）：仅补录 1 条
        batch_plus = batch + [
            {"transaction_date": "2026-05-04", "summary": "付电费", "debit": 0, "credit": 12000, "reference_no": "REF002"},
        ]
        c3 = AccountService.import_bank_statement(self.lid, bank_id, batch_plus)
        self.assertEqual(c3, 1)
        self.assertEqual(len(AccountService.get_bank_statements(self.lid, bank_id)), 4)

    def test_04_portal_document_convert_anti_double_and_closed_period_atomic(self):
        """验证客户传票一键转凭证/转发票防连点重转，且已结账期间转发票绝不留孤儿发票。"""
        # 准备已结账的 2026-03 期间
        VoucherService.create(self.lid, "2026-03-10", "三月收入", _std_entries(3000.0), status="posted")
        self.assertTrue(LedgerService.close_period(self.lid, 2026, 3))

        cp = CounterpartyService.create(self.lid, code="CP_HLB1", name="门户烧机客户公司", role_type="customer")
        doc1 = PortalService.upload_document(
            ledger_id=self.lid,
            file_name="slip1.pdf",
            content=b"%PDF-1.4\n%hlb1\n",
            doc_category="bank_slip",
            counterparty_id=cp["id"],
        )
        res1 = PortalService.convert_document_to_voucher(
            ledger_id=self.lid,
            doc_id=int(doc1["id"]),
            voucher_date="2026-05-10",
            amount_yuan=1200.0,
            debit_code="1002",
            credit_code="6001",
            summary="门户传票入账",
            direct_post=True,
        )
        self.assertTrue(res1["voucher_no"])
        # 重复点击一键转凭证必须拦截
        with self.assertRaises(ValueError):
            PortalService.convert_document_to_voucher(
                ledger_id=self.lid,
                doc_id=int(doc1["id"]),
                voucher_date="2026-05-10",
                amount_yuan=1200.0,
                debit_code="1002",
                credit_code="6001",
            )

        # 已结账 2026-03 转发票并自动生凭证 -> 原子阻断，0 孤儿发票且票据仍保持 pending
        doc2 = PortalService.upload_document(
            ledger_id=self.lid,
            file_name="inv_closed.pdf",
            content=b"%PDF-1.4\n%hlb2\n",
            doc_category="invoice",
            counterparty_id=cp["id"],
        )
        with self.assertRaises(PermissionError):
            PortalService.convert_document_to_invoice(
                ledger_id=self.lid,
                doc_id=int(doc2["id"]),
                invoice_type="input",
                invoice_no="HLB_CLOSED_001",
                invoice_date="2026-03-15",
                total_amount=500.0,
                tax_amount=30.0,
                auto_voucher=True,
            )
        all_invs = InvoiceService.get_all(self.lid) or []
        self.assertFalse(any(i.get("invoice_no") == "HLB_CLOSED_001" for i in all_invs), "结账期失败不得残留孤儿发票")
        doc2_after = PortalService.get_document(self.lid, int(doc2["id"]))
        self.assertEqual(doc2_after["review_status"], "pending")

        # 改在开放期 2026-05 转换成功，随后二次转换被拦截
        inv_res = PortalService.convert_document_to_invoice(
            ledger_id=self.lid,
            doc_id=int(doc2["id"]),
            invoice_type="input",
            invoice_no="HLB_OPEN_002",
            invoice_date="2026-05-15",
            total_amount=500.0,
            tax_amount=30.0,
            auto_voucher=True,
        )
        self.assertTrue(inv_res["voucher_no"])
        with self.assertRaises(ValueError):
            PortalService.convert_document_to_invoice(
                ledger_id=self.lid,
                doc_id=int(doc2["id"]),
                invoice_type="input",
                invoice_no="HLB_OPEN_003",
                invoice_date="2026-05-15",
                total_amount=500.0,
                tax_amount=30.0,
                auto_voucher=True,
            )

    def test_05_fixed_asset_dispose_and_depreciation_guards(self):
        """验证固定资产跨账套处置拦截、已处置防重以及同月折旧防重。"""
        fa = FixedAssetService.create(
            self.lid,
            asset_code="FA-HLB-01",
            asset_name="高配工作站",
            original_value=1200000,
            useful_life_months=36,
        )
        aid = int(fa.id)
        dep1 = FixedAssetService.calculate_depreciation(aid, 2026, 5)
        self.assertGreater(dep1, 0)
        with self.assertRaises(ValueError):
            FixedAssetService.calculate_depreciation(aid, 2026, 5)

        # 跨账套处置拦截
        with self.assertRaises(PermissionError):
            FixedAssetService.dispose(aid, "scrap", proceeds=0, ledger_id=self.lid + 99)

        # 首次处置成功，二次处置必须拒绝
        disp = FixedAssetService.dispose(aid, "scrap", proceeds=100000, ledger_id=self.lid)
        self.assertEqual(disp["asset_id"], aid)
        with self.assertRaises(ValueError):
            FixedAssetService.dispose(aid, "scrap", proceeds=100000, ledger_id=self.lid)

    def test_06_arap_confirm_and_settle_closed_period_and_void_guard(self):
        """验证应收应付确认与核销自动生凭证严格遵守已结账期硬锁，作废防重。"""
        VoucherService.create(self.lid, "2026-03-10", "三月收入", _std_entries(5000.0), status="posted")
        self.assertTrue(LedgerService.close_period(self.lid, 2026, 3))

        cp = CounterpartyService.create(self.lid, code="CP_ARAP", name="往来锁测企业", role_type="customer")
        closed_bill = ArApService.create_bill(
            self.lid,
            counterparty_id=cp["id"],
            bill_type="receivable",
            bill_date="2026-03-18",
            due_date="2026-04-18",
            total_amount_fen=200000,
        )
        with self.assertRaises(PermissionError):
            ArApService.confirm_bill(self.lid, closed_bill["id"], auto_voucher=True)

        open_bill = ArApService.create_bill(
            self.lid,
            counterparty_id=cp["id"],
            bill_type="receivable",
            bill_date="2026-05-05",
            due_date="2026-06-05",
            total_amount_fen=200000,
        )
        confirmed = ArApService.confirm_bill(self.lid, open_bill["id"], auto_voucher=True)
        self.assertEqual(confirmed["status"], "open")
        with self.assertRaises(PermissionError):
            ArApService.settle_bill(
                self.lid,
                open_bill["id"],
                amount_fen=100000,
                settlement_date="2026-03-20",
                auto_voucher=True,
            )

        # 未核销单据作废一次成功、二次报错
        voided = ArApService.void_bill(self.lid, open_bill["id"])
        self.assertEqual(voided["status"], "void")
        with self.assertRaises(ValueError):
            ArApService.void_bill(self.lid, open_bill["id"])

    def test_07_period_close_draft_block_and_open_reverse_false(self):
        """验证开放期反结账返回 success=False、当期含未过账草稿禁止结账、已结账防重结账。"""
        # 开放期反结账不得返回假成功
        r_open = LedgerService.reverse_close_period(self.lid, 2026, 5)
        self.assertFalse(r_open["success"])
        self.assertIn("尚未结账", r_open["message"])

        # 存在当期草稿时结账被拦截
        VoucherService.create(self.lid, "2026-05-05", "五月已过账", _std_entries(4000.0), status="posted")
        v_draft = VoucherService.create(self.lid, "2026-05-08", "五月未过账草稿", _std_entries(500.0), status="draft")
        with self.assertRaises(ValueError):
            LedgerService.close_period(self.lid, 2026, 5)

        # 删除草稿后结账成功，再次结账被拒，反结账一次成功，二次返回 False
        VoucherService.delete(v_draft.voucher_no, ledger_id=self.lid)
        close_vno = LedgerService.close_period(self.lid, 2026, 5)
        self.assertTrue(close_vno)
        with self.assertRaises(ValueError):
            LedgerService.close_period(self.lid, 2026, 5)
        r_ok = LedgerService.reverse_close_period(self.lid, 2026, 5)
        self.assertTrue(r_ok["success"])
        r_again = LedgerService.reverse_close_period(self.lid, 2026, 5)
        self.assertFalse(r_again["success"])

    def test_08_ai_card_receipt_and_scheduled_voucher_dedup_and_lock(self):
        """验证 AI 草稿卡、回单生凭证与定时凭证 5s/10s 短窗防连点及已结账期硬锁。"""
        card = {
            "date": "2026-05-12",
            "description": "AI 副驾驶防连点草稿",
            "entries": _std_entries(880.0, "AI 草稿"),
        }
        c1 = copilot_service.save_draft_voucher_from_card(self.lid, card)
        c2 = copilot_service.save_draft_voucher_from_card(self.lid, card)
        self.assertFalse(c1["deduplicated"])
        self.assertTrue(c2["deduplicated"])
        self.assertEqual(c1["voucher_no"], c2["voucher_no"])

        receipt = {
            "transaction_date": "2026-05-13",
            "amount": 660.0,
            "summary": "银行回单防连点测试",
            "debit_account_code": "6602",
            "debit_account_name": "管理费用",
            "credit_account_code": "1002",
            "credit_account_name": "银行存款",
        }
        rc1 = create_voucher_from_receipt(self.lid, receipt)
        rc2 = create_voucher_from_receipt(self.lid, receipt)
        self.assertFalse(rc1["deduplicated"])
        self.assertTrue(rc2["deduplicated"])
        self.assertEqual(rc1["voucher_no"], rc2["voucher_no"])

        # 定时凭证执行校验结账硬锁 + 10s 防连点
        VoucherService.create(self.lid, "2026-03-10", "三月收入", _std_entries(2000.0), status="posted")
        self.assertTrue(LedgerService.close_period(self.lid, 2026, 3))
        tpl = VoucherService.create_template(
            self.lid, "月度房租模板", "测试定时模板", _std_entries(1500.0, "定时房租")
        )
        sv = VoucherService.add_scheduled(
            self.lid, name="定时房租任务", cron_expression="0 9 1 * *", template_id=int(tpl["id"])
        )
        with self.assertRaises(PermissionError):
            VoucherService.run_scheduled(int(sv["id"]), ledger_id=self.lid, run_date="2026-03-15")
        s1 = VoucherService.run_scheduled(int(sv["id"]), ledger_id=self.lid, run_date="2026-05-18")
        s2 = VoucherService.run_scheduled(int(sv["id"]), ledger_id=self.lid, run_date="2026-05-18")
        self.assertEqual(s1, s2)

    def test_09_auth_cookie_cleanup_no_store_headers_and_direct_redirects(self):
        """验证门户登出全量清扫 Cookie、非门户登录清门户 Cookie、`Cache-Control: no-store` 与直达 302 跳转。"""
        fa = FastAPI()
        register_routes(fa)

        @fa.get("/static/probe.css")
        def _static_probe():
            """模拟静态样式响应以验证 `/static/*` 不被强制覆写为 `no-store`。"""
            return PlainTextResponse("body{}", headers={"Cache-Control": "public, max-age=3600"})

        AuthService.create("hlb_admin", "AdminPass#2026", role="admin", ledger_id=self.lid)
        cp = CounterpartyService.create(self.lid, code="CP_AUTH", name="认证隔离测试客户", role_type="customer")
        portal_u = PortalService.create_account(
            self.lid, username="hlb_portal", password="PortalPass#2026", counterparty_id=cp["id"]
        )

        with TestClient(fa) as client:
            # 0) 静态资源保留长效缓存，不覆写为 no-store
            r_static = client.get("/static/probe.css")
            self.assertEqual(r_static.status_code, 200)
            self.assertNotIn("no-store", (r_static.headers.get("cache-control") or "").lower())

            # 1) 门户退出必须清除 nivo_portal_sess、nivo_sess 与 sess 全部 3 枚 Cookie 且响应带 no-store
            r_plogout = client.post("/api/v1/portal/auth/logout")
            self.assertEqual(r_plogout.status_code, 200)
            cc = (r_plogout.headers.get("cache-control") or "").lower()
            self.assertIn("no-store", cc)
            self.assertEqual((r_plogout.headers.get("pragma") or "").lower(), "no-cache")
            set_cookies = "\n".join(r_plogout.headers.get_list("set-cookie"))
            self.assertIn(f"{PORTAL_COOKIE_NAME}=", set_cookies)
            self.assertIn(f"{SESSION_COOKIE_NAME}=", set_cookies)
            self.assertIn(f"{LEGACY_COOKIE_NAME}=", set_cookies)

            # 2) 会计账号通过 login / exchange-cookie 登录必须顺手清理残留的 nivo_portal_sess
            r_login = client.post("/api/v1/auth/login", json={"username": "hlb_admin", "password": "AdminPass#2026"})
            self.assertEqual(r_login.status_code, 200)
            login_sc = "\n".join(r_login.headers.get_list("set-cookie"))
            self.assertIn(f"{SESSION_COOKIE_NAME}=", login_sc)
            self.assertIn(f"{PORTAL_COOKIE_NAME}=", login_sc)

            ex_tok = create_cookie_exchange_token({"id": int(portal_u["id"]), "username": "hlb_portal", "role": "client_portal", "ledger_id": self.lid, "counterparty_id": cp["id"]})
            r_ex_portal = client.post("/api/v1/auth/exchange-cookie", json={"token": ex_tok})
            self.assertEqual(r_ex_portal.status_code, 200)
            ex_sc = "\n".join(r_ex_portal.headers.get_list("set-cookie"))
            self.assertIn(f"{PORTAL_COOKIE_NAME}=", ex_sc)
            self.assertIn(f"{SESSION_COOKIE_NAME}=", ex_sc)

        # 3) 校验根目录 app.py 全部常用直达路径函数返回精确 302 跳转至 /?page=...（屏蔽启动 DDL 与后台备份线程）
        import importlib.util

        app_py_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app.py"))
        spec = importlib.util.spec_from_file_location("_nivo_app_entry_probe", app_py_path)
        main_app = importlib.util.module_from_spec(spec)
        with (
            patch.object(db_conn, "init_db", return_value=None),
            patch.object(db_conn, "init_v3_tables", return_value=None),
            patch.object(db_conn, "init_system_templates", return_value=None),
            patch("app.models.schema_upgrade.ensure_customer_backend_schema", return_value=None),
            patch("app.services.backup.start_auto_backup", return_value=None),
        ):
            spec.loader.exec_module(main_app)

        expected_redirects = [
            (main_app.login_redirect, "/"),
            (main_app.ai_redirect, "/?page=ai_assistant"),
            (main_app.journal_redirect, "/?page=journal"),
            (main_app.invoices_redirect, "/?page=invoices"),
            (main_app.bank_reconciliation_redirect, "/?page=bank_reconciliation"),
            (main_app.portal_redirect, "/"),
        ]
        for fn, expected_url in expected_redirects:
            resp = fn()
            self.assertEqual(resp.status_code, 302)
            self.assertEqual(resp.headers.get("location"), expected_url)


if __name__ == "__main__":
    unittest.main()
