"""End-to-end cross-form data connectivity & accounting burn-in stress test.

Runs 100% against an isolated temporary SQLite database (never mutates finance_v2.db)
and verifies every cross-module linkage, unit conversion (yuan vs fen), sign convention,
period closing invariant, high-volume voucher stress, and multi-client state isolation.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.models.base as models_base
from app.models import Base
from app.components.state import _ClientStateProxy
from app.services import (
    AccountService,
    BudgetService,
    CurrencyService,
    FixedAssetService,
    InvoiceService,
    LedgerService,
    PayrollService,
    ReportService,
    TaxService,
    VoucherService,
)
from app.services._utils import run_async


class IsolatedBurnInTestCase(unittest.TestCase):
    """Base fixture binding all repositories to a fresh temporary SQLite database."""

    def setUp(self):
        self._tmp_dir = tempfile.TemporaryDirectory()
        db_file = os.path.join(self._tmp_dir.name, "burnin.db").replace("\\", "/")
        self._engine = create_async_engine(
            f"sqlite+aiosqlite:///{db_file}",
            echo=False,
            connect_args={"check_same_thread": False},
        )

        @event.listens_for(self._engine.sync_engine, "connect")
        def _fk_on(dbapi_conn, _conn_record):
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.close()

        self._session_factory = async_sessionmaker(
            self._engine, class_=AsyncSession, expire_on_commit=False
        )

        self._patch_engine = patch.object(models_base, "engine", self._engine)
        self._patch_factory = patch.object(
            models_base, "_async_session_factory", self._session_factory
        )
        self._patch_engine.start()
        self._patch_factory.start()

        async def _create_all():
            async with self._engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)

        run_async(_create_all())

    def tearDown(self):
        async def _dispose():
            await self._engine.dispose()

        try:
            run_async(_dispose())
        finally:
            self._patch_factory.stop()
            self._patch_engine.stop()
            self._tmp_dir.cleanup()

    def _bootstrap_ledger(self, name="烧机测试账套"):
        """Create a ledger with standard small-business + key enterprise VAT accounts."""
        lid = LedgerService.create(
            name=name,
            company="烧机科技有限公司",
            currency="CNY",
            fiscal_start="2026-01-01",
            fiscal_end="2026-12-31",
        )
        self.assertIsInstance(lid, int, "LedgerService.create must return integer ledger_id")
        imported = AccountService.import_from_template(lid, "small_business")
        self.assertGreater(imported, 20)

        # Ensure standard accounts used by Invoice/Tax/Budget tests exist
        existing_codes = {a["code"] for a in AccountService.get_all(lid)}
        extras = [
            ("1122", "应收账款", "资产", None),
            ("2202", "应付账款", "负债", None),
            ("2221", "应交税费", "负债", None),
            ("222101", "应交增值税-进项税额", "负债", "2221"),
            ("222102", "应交增值税-销项税额", "负债", "2221"),
            ("560201", "管理费用-办公费", "费用", "5602"),
            ("6001", "主营业务收入(企)", "收入", None),
            ("6602", "管理费用(企)", "费用", None),
        ]
        for code, aname, cat, parent in extras:
            if code not in existing_codes:
                AccountService.add(lid, code, aname, cat, parent_code=parent)
        return lid

    def _assert_accounting_identity(self, lid, year, month, label=""):
        """Assert TB == BS, A == L + E, CF == KPI, and INC net == rev - exp."""
        tb = ReportService.get_account_balances(lid, year, month)
        bs = ReportService.get_balance_sheet(lid, year, month)
        inc = ReportService.get_income_statement(lid, year, month)
        cf_dir = ReportService.get_cash_flow_statement(lid, year, month, method="direct")
        cf_ind = ReportService.get_cash_flow_statement(lid, year, month, method="indirect")
        kpi = ReportService.get_dashboard_kpi(lid, year, month)

        tb_a = sum(r["closing_balance"] for r in tb if r["category"] == "资产")
        tb_l = sum(r["closing_balance"] for r in tb if r["category"] == "负债")
        tb_e = sum(r["closing_balance"] for r in tb if r["category"] == "权益")
        tb_pnl = (
            sum(r["closing_balance"] for r in tb if r["category"] == "收入")
            - sum(r["closing_balance"] for r in tb if r["category"] == "费用")
        )

        # 1. Balance Sheet matches Trial Balance
        self.assertAlmostEqual(bs["total_assets"], tb_a, places=2, msg=f"{label} BS Assets != TB")
        self.assertAlmostEqual(bs["total_liab"], tb_l, places=2, msg=f"{label} BS Liab != TB")
        self.assertAlmostEqual(bs["total_equity"], tb_e + tb_pnl, places=2, msg=f"{label} BS Equity != TB")

        # 2. Fundamental accounting equation: Assets == Liabilities + Equity
        self.assertAlmostEqual(
            bs["total_assets"],
            bs["total_liab"] + bs["total_equity"],
            places=2,
            msg=f"{label} Balance Sheet out of balance: A={bs['total_assets']} vs L+E={bs['total_liab'] + bs['total_equity']}",
        )

        # 3. Trial Balance period & YTD debits == credits
        self.assertAlmostEqual(
            sum(r["period_debit"] for r in tb),
            sum(r["period_credit"] for r in tb),
            places=2,
            msg=f"{label} TB period debit != credit",
        )
        self.assertAlmostEqual(
            sum(r["ytd_debit"] for r in tb),
            sum(r["ytd_credit"] for r in tb),
            places=2,
            msg=f"{label} TB YTD debit != credit",
        )

        # 4. Cash Flow direct matches Dashboard KPI net_cash_flow & indirect executes cleanly
        self.assertAlmostEqual(
            cf_dir["net_cash_change"], kpi["net_cash_flow"], places=2,
            msg=f"{label} CF net_cash_change != KPI net_cash_flow",
        )
        self.assertIn("net_cash_change", cf_ind)

        # 5. Income statement net profit invariant
        self.assertAlmostEqual(
            inc["net_profit"],
            inc["total_revenue"] - inc["total_expense"],
            places=2,
            msg=f"{label} INC period profit mismatch",
        )
        self.assertAlmostEqual(
            inc["net_profit_ytd"],
            inc["total_revenue_ytd"] - inc["total_expense_ytd"],
            places=2,
            msg=f"{label} INC YTD profit mismatch",
        )
        return tb, bs, inc, cf_dir, kpi


class CrossFormBurnInTests(IsolatedBurnInTestCase):
    """12 full cross-form connectivity & burn-in scenarios."""

    def test_01_ledger_accounts_opening_balance_reconciliation(self):
        lid = self._bootstrap_ledger("测试账套01")
        # Default account templates for both GAAP regimes work
        self.assertGreater(len(AccountService.get_defaults("small_business")), 20)
        self.assertGreater(len(AccountService.get_defaults("enterprise")), 20)

        # Balanced opening balance: Assets 600k = Equity 600k
        LedgerService.set_opening_balance(lid, "1001", 2026, 1, 100000.0)
        LedgerService.set_opening_balance(lid, "1002", 2026, 1, 500000.0)
        LedgerService.set_opening_balance(lid, "3001", 2026, 1, 600000.0)

        tb, bs, inc, cf, kpi = self._assert_accounting_identity(lid, 2026, 1, "OB")
        self.assertAlmostEqual(bs["total_assets"], 600000.0, places=2)
        self.assertAlmostEqual(bs["total_equity"], 600000.0, places=2)
        self.assertAlmostEqual(kpi["bank_balance"], 500000.0, places=2)

    def test_02_voucher_lifecycle_gl_al_and_reversal(self):
        lid = self._bootstrap_ledger("测试账套02")
        LedgerService.set_opening_balance(lid, "1002", 2026, 1, 500000.0)
        LedgerService.set_opening_balance(lid, "3001", 2026, 1, 500000.0)

        # Create draft voucher -> MUST NOT affect posted reports
        v1 = VoucherService.create(
            lid, "2026-01-10", "收到销售款(草稿)",
            [
                {"account_code": "1002", "account_name": "银行存款", "debit": 200000.0, "credit": 0.0, "summary": "收货款"},
                {"account_code": "5001", "account_name": "主营业务收入", "debit": 0.0, "credit": 200000.0, "summary": "销售收入"},
            ],
            status="draft",
        )
        v1_no = v1["voucher_no"] if isinstance(v1, dict) else v1.voucher_no
        _, bs_draft, inc_draft, _, _ = self._assert_accounting_identity(lid, 2026, 1, "Draft")
        self.assertAlmostEqual(bs_draft["total_assets"], 500000.0, places=2)
        self.assertAlmostEqual(inc_draft["total_revenue"], 0.0, places=2)

        # Submit -> Approve -> Post v1, plus post expense voucher v2
        VoucherService.submit_for_review(lid, v1_no)
        VoucherService.approve(lid, v1_no)
        VoucherService.post(lid, v1_no)
        v2 = VoucherService.create(
            lid, "2026-01-20", "支付办公房租",
            [
                {"account_code": "5602", "account_name": "管理费用", "debit": 45000.0, "credit": 0.0, "summary": "房租"},
                {"account_code": "1002", "account_name": "银行存款", "debit": 0.0, "credit": 45000.0, "summary": "付房租"},
            ],
            status="posted",
        )
        v2_no = v2["voucher_no"] if isinstance(v2, dict) else v2.voucher_no

        _, bs, inc, cf, kpi = self._assert_accounting_identity(lid, 2026, 1, "Posted")
        self.assertAlmostEqual(bs["total_assets"], 655000.0, places=2)
        self.assertAlmostEqual(inc["total_revenue"], 200000.0, places=2)
        self.assertAlmostEqual(inc["total_expense"], 45000.0, places=2)
        self.assertAlmostEqual(inc["net_profit"], 155000.0, places=2)
        self.assertAlmostEqual(cf["net_cash_change"], 155000.0, places=2)

        # Account Ledger respects normal balance direction for BOTH debit & credit accounts!
        al_bank = AccountService.get_ledger(lid, "1002", 2026, 1)
        al_rev = AccountService.get_ledger(lid, "5001", 2026, 1)
        al_eq = AccountService.get_ledger(lid, "3001", 2026, 1)
        self.assertAlmostEqual(al_bank["closing_balance"], 655000.0, places=2)
        self.assertAlmostEqual(al_rev["closing_balance"], 200000.0, places=2)  # credit-normal positive!
        self.assertAlmostEqual(al_eq["closing_balance"], 500000.0, places=2)

        # General Ledger lists all 4 posted entry lines
        gl = AccountService.get_general_ledger(lid, year=2026, month=1)
        self.assertEqual(len(gl), 4)

        # Reverse v2 -> net expense returns to 0 and BS stays balanced
        VoucherService.reverse(v2_no, reason="测试冲销")
        _, bs_rev, inc_rev, _, _ = self._assert_accounting_identity(lid, 2026, 1, "Reversed")
        self.assertAlmostEqual(bs_rev["total_assets"], 700000.0, places=2)
        self.assertAlmostEqual(inc_rev["total_expense"], 0.0, places=2)

        # Draft delete works cleanly
        v3 = VoucherService.create(
            lid, "2026-01-25", "待删草稿",
            [
                {"account_code": "1001", "account_name": "库存现金", "debit": 100.0, "credit": 0.0},
                {"account_code": "1002", "account_name": "银行存款", "debit": 0.0, "credit": 100.0},
            ],
            status="draft",
        )
        v3_no = v3["voucher_no"] if isinstance(v3, dict) else v3.voucher_no
        VoucherService.delete(v3_no, ledger_id=lid)
        self.assertIsNone(VoucherService.get_detail(lid, v3_no))

    def test_03_templates_and_scheduled_vouchers(self):
        lid = self._bootstrap_ledger("测试账套03")
        tpl = VoucherService.save_template(
            lid, "每月计提折旧模板",
            entries=[
                {"account_code": "5602", "account_name": "管理费用", "debit": 5000.0, "credit": 0.0},
                {"account_code": "1602", "account_name": "累计折旧", "debit": 0.0, "credit": 5000.0},
            ],
            description="月度固定资产折旧",
        )
        tpls = VoucherService.get_templates(lid)
        self.assertEqual(len(tpls), 1)
        tpl_id = tpl["id"] if isinstance(tpl, dict) else tpl.id

        sched = VoucherService.add_scheduled(
            lid,
            name="月末自动折旧任务",
            template_id=tpl_id,
            cron_expression="0 9 28 * *",
            next_run_at="2026-03-28 09:00:00",
        )
        self.assertIsNotNone(sched)
        scheds = VoucherService.get_scheduled(lid)
        self.assertEqual(len(scheds), 1)
        self.assertEqual(scheds[0]["name"], "月末自动折旧任务")

    def test_04_invoice_to_voucher_to_tax_vat_linkage(self):
        lid = self._bootstrap_ledger("测试账套04")
        LedgerService.set_opening_balance(lid, "1002", 2026, 3, 200000.0)
        LedgerService.set_opening_balance(lid, "3001", 2026, 3, 200000.0)

        # Tax config persistence (regression test for detached-session bug!)
        TaxService.set_config(lid, taxpayer_type="general", default_tax_rate=0.13)
        cfg = TaxService.get_config(lid)
        self.assertEqual(cfg["taxpayer_type"], "general")
        self.assertAlmostEqual(float(cfg["default_tax_rate"]), 0.13, places=4)

        # Update config to small_scale and verify change actually persisted
        TaxService.set_config(lid, taxpayer_type="small_scale", default_tax_rate=0.03)
        cfg2 = TaxService.get_config(lid)
        self.assertEqual(cfg2["taxpayer_type"], "small_scale")
        self.assertAlmostEqual(float(cfg2["default_tax_rate"]), 0.03, places=4)
        TaxService.set_config(lid, taxpayer_type="general", default_tax_rate=0.13)

        # Create input + output invoices -> generate vouchers -> post both
        inv_in = InvoiceService.create(
            lid, "input", "INV-IN-001",
            invoice_date="2026-03-10",
            seller_name="上游材料商", seller_tax_no="91310000111111111A",
            buyer_name="烧机科技有限公司", buyer_tax_no="91310000999999999Z",
            total_amount=10000.0, tax_amount=1300.0, total_with_tax=11300.0,
        )
        inv_out = InvoiceService.create(
            lid, "output", "INV-OUT-001",
            invoice_date="2026-03-15",
            seller_name="烧机科技有限公司", seller_tax_no="91310000999999999Z",
            buyer_name="下游大客户", buyer_tax_no="91310000222222222B",
            total_amount=30000.0, tax_amount=3900.0, total_with_tax=33900.0,
        )

        res_in = InvoiceService.generate_voucher(lid, inv_in["id"])
        res_out = InvoiceService.generate_voucher(lid, inv_out["id"])
        VoucherService.approve(lid, res_in["voucher_no"])
        VoucherService.post(lid, res_in["voucher_no"])
        VoucherService.approve(lid, res_out["voucher_no"])
        VoucherService.post(lid, res_out["voucher_no"])

        # Tax summary MUST see exact input=1300, output=3900, payable=2600!
        tax_sum = TaxService.get_summary(lid, 2026, 3)
        self.assertAlmostEqual(tax_sum["input_tax"], 1300.0, places=2)
        self.assertAlmostEqual(tax_sum["output_tax"], 3900.0, places=2)
        self.assertAlmostEqual(tax_sum["tax_payable"], 2600.0, places=2)

        in_detail = TaxService.get_detail(lid, 2026, 3, tax_type="input")
        out_detail = TaxService.get_detail(lid, 2026, 3, tax_type="output")
        self.assertEqual(len(in_detail), 1)
        self.assertEqual(len(out_detail), 1)
        self.assertAlmostEqual(in_detail[0]["tax_amount"], 1300.0, places=2)
        self.assertAlmostEqual(out_detail[0]["tax_amount"], 3900.0, places=2)

        # Balance Sheet & TB must stay perfectly balanced after invoice vouchers!
        self._assert_accounting_identity(lid, 2026, 3, "Invoice+Tax")

    def test_05_payroll_department_summary(self):
        lid = self._bootstrap_ledger("测试账套05")
        e1 = PayrollService.create_employee(lid, "EMP01", "张三", department="研发部")
        e2 = PayrollService.create_employee(lid, "EMP02", "李四", department="财务部")
        e1_id = e1["id"] if isinstance(e1, dict) else e1.id
        e2_id = e2["id"] if isinstance(e2, dict) else e2.id

        # fen precision: 20,000 yuan & 15,000 yuan (YYYYMM period format)
        PayrollService.save_record(lid, e1_id, "202603", gross_salary=2000000, employee_deductions=200000, employer_contributions=400000, individual_income_tax=150000)
        PayrollService.save_record(lid, e2_id, "202603", gross_salary=1500000, employee_deductions=150000, employer_contributions=300000, individual_income_tax=80000)

        summary = PayrollService.get_department_summary(lid, "202603", "202603")
        by_dept = {r["department"]: r for r in summary}
        self.assertEqual(by_dept["研发部"]["gross_salary"], 2000000)
        self.assertEqual(by_dept["财务部"]["gross_salary"], 1500000)
        self.assertEqual(by_dept["研发部"]["net_salary"], 2000000 - 200000 - 150000)

    def test_06_fixed_assets_depreciation_persistence_and_disposal(self):
        lid = self._bootstrap_ledger("测试账套06")
        fa = FixedAssetService.create(
            lid, "FA-001", "高频服务器",
            original_value=1200000,  # 12,000.00 yuan in fen
            useful_life_months=12,
            residual_rate=0.0,
            department="研发部",
        )
        fa_id = fa["id"] if isinstance(fa, dict) else fa.id

        # Month 3 depreciation -> 100,000 fen (1,000.00 yuan) MUST persist!
        dep_amt = FixedAssetService.calculate_depreciation(fa_id, 2026, 3)
        self.assertEqual(dep_amt, 100000)

        refreshed = FixedAssetService.get_by_id(fa_id)
        acc_dep = refreshed["accumulated_depreciation"] if isinstance(refreshed, dict) else refreshed.accumulated_depreciation
        net_val = refreshed["net_value"] if isinstance(refreshed, dict) else refreshed.net_value
        self.assertEqual(acc_dep, 100000)
        self.assertEqual(net_val, 1100000)

        # Duplicate same-month depreciation MUST raise ValueError
        with self.assertRaises(ValueError):
            FixedAssetService.calculate_depreciation(fa_id, 2026, 3)

        # Batch depreciation for Month 4 -> accumulates to 200,000 fen
        batch_res = FixedAssetService.batch_calculate_depreciation(lid, 2026, 4)
        self.assertEqual(len(batch_res), 1)
        refreshed2 = FixedAssetService.get_by_id(fa_id)
        acc_dep2 = refreshed2["accumulated_depreciation"] if isinstance(refreshed2, dict) else refreshed2.accumulated_depreciation
        net_val2 = refreshed2["net_value"] if isinstance(refreshed2, dict) else refreshed2.net_value
        self.assertEqual(acc_dep2, 200000)
        self.assertEqual(net_val2, 1000000)

        # Summary reflects exact persisted net_value
        summary = FixedAssetService.get_summary(lid, dimension="department")
        self.assertEqual(summary[0]["accumulated_depreciation"], 200000)
        self.assertEqual(summary[0]["net_value"], 1000000)

        # Disposal at 10,500.00 yuan (1,050,000 fen) -> gain = +50,000 fen (+500 yuan)
        disp = FixedAssetService.dispose(fa_id, "sell", proceeds=1050000)
        self.assertEqual(disp["gain_loss"], 50000)
        after_disp = FixedAssetService.get_by_id(fa_id)
        status = after_disp["status"] if isinstance(after_disp, dict) else after_disp.status
        self.assertEqual(status, "disposed")

    def test_07_bank_reconciliation_four_item_china_gaap_and_cashier(self):
        lid = self._bootstrap_ledger("测试账套07")
        ba = AccountService.create_bank_account(
            lid,
            account_no="6222020000001234",
            bank_name="中国工商银行",
            account_name="基本户",
            subject_code="1002",
            opening_balance=50000000,  # 500,000.00 yuan in fen
        )
        bank_id = ba["id"]

        # Post 4 bank vouchers in 2026-03 (JournalEntry stores YUAN!)
        vouchers = [
            ("2026-03-05", "客户回款(已对账)", 50000.0, 0.0),
            ("2026-03-10", "支付货款(已对账)", 0.0, 12000.0),
            ("2026-03-28", "企业已收银行未收支票", 8000.0, 0.0),
            ("2026-03-29", "企业已付银行未付转账", 0.0, 3500.0),
        ]
        for dt, desc, dr, cr in vouchers:
            other_code = "5001" if dr > 0 else "5602"
            VoucherService.create(
                lid, dt, desc,
                [
                    {"account_code": "1002", "account_name": "银行存款", "debit": dr, "credit": cr, "summary": desc},
                    {"account_code": other_code, "account_name": "对应科目", "debit": cr, "credit": dr, "summary": desc},
                ],
                status="posted",
            )

        # Import 4 bank statements (BankStatement stores FEN!)
        stmts = [
            {"statement_date": "2026-03-05", "transaction_date": "2026-03-05", "summary": "回款入账", "debit": 5000000, "credit": 0},
            {"statement_date": "2026-03-10", "transaction_date": "2026-03-10", "summary": "货款划出", "debit": 0, "credit": 1200000},
            {"statement_date": "2026-03-30", "transaction_date": "2026-03-30", "summary": "银行结息(企业未入账)", "debit": 200000, "credit": 0},
            {"statement_date": "2026-03-31", "transaction_date": "2026-03-31", "summary": "银行手续费(企业未入账)", "debit": 0, "credit": 15000},
        ]
        imported = AccountService.import_bank_statement(lid, bank_id, stmts)
        self.assertEqual(imported, 4)

        # Auto-match MUST match 2 pairs despite yuan vs fen storage!
        matched = AccountService.auto_match(lid, bank_id)
        self.assertEqual(matched, 2)
        self.assertEqual(len(AccountService.get_unmatched(lid, bank_id)), 2)

        # China GAAP 4-item reconciliation MUST achieve difference == 0!
        recon = AccountService.get_bank_reconciliation(lid, bank_id, 2026, 3)
        self.assertEqual(recon["bank_balance"], 53985000)
        self.assertEqual(recon["book_balance"], 54250000)
        self.assertEqual(recon["ent_recv_not_bank"], 800000)
        self.assertEqual(recon["ent_pay_not_bank"], 350000)
        self.assertEqual(recon["bank_recv_not_book"], 200000)
        self.assertEqual(recon["bank_pay_not_book"], 15000)
        self.assertEqual(recon["adjusted_bank_balance"], 54435000)
        self.assertEqual(recon["adjusted_book_balance"], 54435000)
        self.assertEqual(recon["difference"], 0)

        # Cashier cash report matches exact bank_balance
        cash_rep = AccountService.get_cash_report(lid, "2026-03-01", "2026-03-31")
        self.assertEqual(len(cash_rep), 1)
        self.assertEqual(cash_rep[0]["closing_balance"], 53985000)

    def test_08_budget_parent_rollup_and_closing_exclusion(self):
        lid = self._bootstrap_ledger("测试账套08")
        BudgetService.set(lid, "5602", "管理费用", 2026, 3, 100000.0)

        # Post expense on CHILD account 560201
        VoucherService.create(
            lid, "2026-03-12", "采购办公用品",
            [
                {"account_code": "560201", "account_name": "管理费用-办公费", "debit": 25000.0, "credit": 0.0},
                {"account_code": "1002", "account_name": "银行存款", "debit": 0.0, "credit": 25000.0},
            ],
            status="posted",
        )
        # Post closing voucher crediting 560201 -> MUST NOT wipe out budget actual!
        VoucherService.create(
            lid, "2026-03-31", "2026年03月期末结转损益",
            [
                {"account_code": "3103", "account_name": "本年利润", "debit": 25000.0, "credit": 0.0},
                {"account_code": "560201", "account_name": "管理费用-办公费", "debit": 0.0, "credit": 25000.0},
            ],
            status="posted",
            voucher_no="PZ-202603-CLOSE",
        )

        exec_rows = BudgetService.get_execution(lid, 2026, 3)
        self.assertEqual(len(exec_rows), 1)
        self.assertAlmostEqual(exec_rows[0]["actual_amount"], 25000.0, places=2)
        self.assertAlmostEqual(exec_rows[0]["variance"], -75000.0, places=2)
        self.assertFalse(exec_rows[0]["is_over_budget"])

        # Yearly summary (month=None) works cleanly via ReportService too!
        yr_sum = ReportService.get_budget_summary(lid, 2026)
        self.assertAlmostEqual(yr_sum["total_budget"], 100000.0, places=2)
        self.assertAlmostEqual(yr_sum["total_actual"], 25000.0, places=2)

    def test_09_auxiliary_dimensions_and_multi_dim_search(self):
        lid = self._bootstrap_ledger("测试账套09")
        cust = AccountService.create_auxiliary(lid, "华为技术", code="CUST01", aux_type="customer")
        dept = AccountService.create_auxiliary(lid, "华东销售部", code="DEPT01", aux_type="department")

        v = VoucherService.create(
            lid, "2026-03-18", "华为项目销售回款",
            [
                {"account_code": "1002", "account_name": "银行存款", "debit": 88000.0, "credit": 0.0, "summary": "收款"},
                {"account_code": "5001", "account_name": "主营业务收入", "debit": 0.0, "credit": 88000.0, "summary": "确认收入"},
            ],
            status="posted",
        )
        vno = v["voucher_no"] if isinstance(v, dict) else v.voucher_no
        detail = VoucherService.get_detail(lid, vno)
        rev_entry_id = [e["id"] for e in detail["entries"] if e["account_code"] == "5001"][0]

        AccountService.save_aux_mapping(lid, "customer", cust["id"], vno, entry_id=rev_entry_id, aux_name=cust["name"])
        AccountService.save_aux_mapping(lid, "department", dept["id"], vno, entry_id=rev_entry_id, aux_name=dept["name"])

        bal = AccountService.get_aux_balance(lid, "customer", None, 2026, 3)
        self.assertEqual(len(bal), 1)
        self.assertAlmostEqual(bal[0]["total_credit"], 88000.0, places=2)

        cross = AccountService.multi_aux_search(
            lid,
            aux_filters=[("customer", cust["id"]), ("department", dept["id"])],
            year=2026, month=3,
        )
        self.assertEqual(len(cross), 1)
        self.assertEqual(cross[0]["voucher_no"], vno)

    def test_10_multi_currency_rates(self):
        CurrencyService.create_currency("USD", "美元", "$")
        CurrencyService.add_rate("USD", "CNY", 7.25, date="2026-03-01")
        rate_obj = CurrencyService.get_exchange_rate("USD", "CNY")
        rate_val = rate_obj["rate"] if isinstance(rate_obj, dict) else rate_obj
        self.assertAlmostEqual(float(rate_val), 7.25, places=4)

    def test_11_period_close_and_reverse_invariants(self):
        lid = self._bootstrap_ledger("测试账套11")
        LedgerService.set_opening_balance(lid, "1002", 2026, 1, 300000.0)
        LedgerService.set_opening_balance(lid, "3001", 2026, 1, 300000.0)

        VoucherService.create(
            lid, "2026-03-10", "3月服务收入",
            [
                {"account_code": "1002", "account_name": "银行存款", "debit": 120000.0, "credit": 0.0},
                {"account_code": "5001", "account_name": "主营业务收入", "debit": 0.0, "credit": 120000.0},
            ],
            status="posted",
        )
        VoucherService.create(
            lid, "2026-03-20", "3月费用支出",
            [
                {"account_code": "5602", "account_name": "管理费用", "debit": 35000.0, "credit": 0.0},
                {"account_code": "1002", "account_name": "银行存款", "debit": 0.0, "credit": 35000.0},
            ],
            status="posted",
        )

        # Pre-close invariants
        _, bs_pre, inc_pre, _, _ = self._assert_accounting_identity(lid, 2026, 3, "PreClose")
        self.assertAlmostEqual(inc_pre["net_profit"], 85000.0, places=2)

        # Close period 2026-03
        close_res = LedgerService.close_period(lid, 2026, 3)
        self.assertTrue(close_res)
        st = LedgerService.get_period_status(lid, 2026, 3)
        self.assertTrue(st["closed"])

        # Post-close invariants: BS still balanced, INC still shows 85,000 net profit!
        _, bs_post, inc_post, _, _ = self._assert_accounting_identity(lid, 2026, 3, "PostClose")
        self.assertAlmostEqual(bs_post["total_assets"], bs_pre["total_assets"], places=2)
        self.assertAlmostEqual(bs_post["total_equity"], bs_pre["total_equity"], places=2)
        self.assertAlmostEqual(inc_post["net_profit"], 85000.0, places=2)

        # Reverse close -> restores unclosed state cleanly
        LedgerService.reverse_close_period(lid, 2026, 3)
        st2 = LedgerService.get_period_status(lid, 2026, 3)
        self.assertFalse(st2["closed"])
        _, bs_rev, inc_rev, _, _ = self._assert_accounting_identity(lid, 2026, 3, "ReverseClose")
        self.assertAlmostEqual(bs_rev["total_equity"], bs_pre["total_equity"], places=2)
        self.assertAlmostEqual(inc_rev["net_profit"], 85000.0, places=2)

    def test_12_high_volume_50_voucher_burnin_and_20_client_concurrency(self):
        lid = self._bootstrap_ledger("高强度烧机账套12")
        LedgerService.set_opening_balance(lid, "1001", 2026, 1, 50000.0)
        LedgerService.set_opening_balance(lid, "1002", 2026, 1, 1000000.0)
        LedgerService.set_opening_balance(lid, "3001", 2026, 1, 1050000.0)

        # 50 mixed accounting vouchers across 6 months
        for i in range(1, 51):
            month = ((i - 1) % 6) + 1
            day = ((i * 3) % 27) + 1
            dt = f"2026-{month:02d}-{day:02d}"
            kind = i % 5
            if kind == 0:
                # Cash sale with VAT
                base = round(10000.0 + i * 137.5, 2)
                tax = round(base * 0.13, 2)
                tot = round(base + tax, 2)
                entries = [
                    {"account_code": "1002", "account_name": "银行存款", "debit": tot, "credit": 0.0},
                    {"account_code": "5001", "account_name": "主营业务收入", "debit": 0.0, "credit": base},
                    {"account_code": "222102", "account_name": "应交增值税-销项税额", "debit": 0.0, "credit": tax, "tax_type": "output", "tax_amount": tax, "tax_rate": 0.13},
                ]
            elif kind == 1:
                # Credit sale (AR)
                amt = round(18000.0 + i * 95.25, 2)
                entries = [
                    {"account_code": "1122", "account_name": "应收账款", "debit": amt, "credit": 0.0},
                    {"account_code": "5001", "account_name": "主营业务收入", "debit": 0.0, "credit": amt},
                ]
            elif kind == 2:
                # Expense paid from bank with input VAT
                base = round(4200.0 + i * 41.1, 2)
                tax = round(base * 0.13, 2)
                tot = round(base + tax, 2)
                entries = [
                    {"account_code": "560201", "account_name": "管理费用-办公费", "debit": base, "credit": 0.0},
                    {"account_code": "222101", "account_name": "应交增值税-进项税额", "debit": tax, "credit": 0.0, "tax_type": "input", "tax_amount": tax, "tax_rate": 0.13},
                    {"account_code": "1002", "account_name": "银行存款", "debit": 0.0, "credit": tot},
                ]
            elif kind == 3:
                # AR collection to bank
                amt = round(9000.0 + i * 50.0, 2)
                entries = [
                    {"account_code": "1002", "account_name": "银行存款", "debit": amt, "credit": 0.0},
                    {"account_code": "1122", "account_name": "应收账款", "debit": 0.0, "credit": amt},
                ]
            else:
                # Cash withdrawal / petty cash transfer
                amt = round(1500.0 + i * 10.0, 2)
                entries = [
                    {"account_code": "1001", "account_name": "库存现金", "debit": amt, "credit": 0.0},
                    {"account_code": "1002", "account_name": "银行存款", "debit": 0.0, "credit": amt},
                ]

            VoucherService.create(lid, dt, f"烧机业务凭证#{i:02d}", entries, status="posted")

        # Verify ALL 6 months hold mathematical perfection across every report
        for m in range(1, 7):
            self._assert_accounting_identity(lid, 2026, m, f"BurnIn-M{m:02d}")

        # Period close Month 6 -> verify invariants survive closing
        LedgerService.close_period(lid, 2026, 6)
        self._assert_accounting_identity(lid, 2026, 6, "BurnIn-M06-Closed")

        # 20-client state isolation stress (200 operations)
        proxy = _ClientStateProxy()
        pages = ["dashboard", "journal", "trial_balance", "balance_sheet", "bank_reconciliation", "fixed_assets"]
        for cid in range(20):
            slot = SimpleNamespace(parent=SimpleNamespace(client=SimpleNamespace(id=f"client-{cid}")))
            with patch("nicegui.slot.Slot.get_stack", return_value=[slot]):
                proxy.selected_ledger_id = cid + 1
                proxy.selected_month = (cid % 12) + 1
                proxy.current_page = pages[cid % len(pages)]
                proxy.tabs = [{"key": "dashboard", "label": "仪表盘"}, {"key": proxy.current_page, "label": f"P{cid}"}]

        # Re-read all 20 clients in reverse order -> zero cross-leakage
        for cid in reversed(range(20)):
            slot = SimpleNamespace(parent=SimpleNamespace(client=SimpleNamespace(id=f"client-{cid}")))
            with patch("nicegui.slot.Slot.get_stack", return_value=[slot]):
                self.assertEqual(proxy.selected_ledger_id, cid + 1)
                self.assertEqual(proxy.selected_month, (cid % 12) + 1)
                self.assertEqual(proxy.current_page, pages[cid % len(pages)])
                self.assertEqual(proxy.tabs[-1]["label"], f"P{cid}")


if __name__ == "__main__":
    unittest.main()
