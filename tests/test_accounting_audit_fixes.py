"""Regression tests for bottom-up accounting logic and per-client UI state isolation."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app.components.state import _ClientStateProxy
from app.services.ledger_service import LedgerService
from app.services.report_service import ReportService


class ClientStateIsolationTests(unittest.TestCase):
    """Ensure multi-tab clients never hijack each other's UI containers or current_page."""

    def test_distinct_clients_have_isolated_state(self):
        proxy = _ClientStateProxy()
        slot_a = SimpleNamespace(parent=SimpleNamespace(client=SimpleNamespace(id="tab-A")))
        slot_b = SimpleNamespace(parent=SimpleNamespace(client=SimpleNamespace(id="tab-B")))

        with patch("nicegui.slot.Slot.get_stack", return_value=[slot_a]):
            proxy.current_page = "journal"
            proxy._tab_bar_container = "container-A"
            proxy.tabs = [{"key": "dashboard", "label": "仪表盘"}, {"key": "journal", "label": "记账凭证"}]

        with patch("nicegui.slot.Slot.get_stack", return_value=[slot_b]):
            # Opening Tab B starts fresh without overwriting Tab A's containers
            self.assertEqual(proxy.current_page, "dashboard")
            self.assertIsNone(proxy._tab_bar_container)
            proxy.current_page = "trial_balance"
            proxy._tab_bar_container = "container-B"

        with patch("nicegui.slot.Slot.get_stack", return_value=[slot_a]):
            self.assertEqual(proxy.current_page, "journal")
            self.assertEqual(proxy._tab_bar_container, "container-A")
            self.assertEqual(len(proxy.tabs), 2)

    def test_deleted_top_slot_falls_back_to_parent_slot(self):
        proxy = _ClientStateProxy()

        class _DeletedParent:
            @property
            def client(self):
                raise RuntimeError("parent deleted")

        alive_slot = SimpleNamespace(parent=SimpleNamespace(client=SimpleNamespace(id="tab-alive")))
        dead_slot = SimpleNamespace(parent=_DeletedParent())

        with patch("nicegui.slot.Slot.get_stack", return_value=[alive_slot]):
            proxy.current_page = "reports_center"

        with patch("nicegui.slot.Slot.get_stack", return_value=[alive_slot, dead_slot]):
            self.assertEqual(proxy.current_page, "reports_center")


class AccountingConsistencyAuditTests(unittest.TestCase):
    """Verify Balance Sheet, Trial Balance, Income Statement, Cash Flow, and KPIs reconcile."""

    def test_ledger1_balance_sheet_matches_trial_balance_every_month(self):
        for month in range(1, 6):
            tb = ReportService.get_account_balances(1, 2026, month)
            tb_a = sum(r["closing_balance"] for r in tb if r["category"] == "资产")
            tb_l = sum(r["closing_balance"] for r in tb if r["category"] == "负债")
            tb_e = sum(r["closing_balance"] for r in tb if r["category"] == "权益")
            tb_pnl = (
                sum(r["closing_balance"] for r in tb if r["category"] == "收入")
                - sum(r["closing_balance"] for r in tb if r["category"] == "费用")
            )

            bs = ReportService.get_balance_sheet(1, 2026, month)
            self.assertAlmostEqual(bs["total_assets"], tb_a, places=2, msg=f"Assets mismatch in 2026-{month:02d}")
            self.assertAlmostEqual(bs["total_liab"], tb_l, places=2, msg=f"Liab mismatch in 2026-{month:02d}")
            self.assertAlmostEqual(bs["total_equity"], tb_e + tb_pnl, places=2, msg=f"Equity mismatch in 2026-{month:02d}")

    def test_ledger1_cash_flow_matches_kpi_and_indirect_runs(self):
        for month in range(1, 6):
            cf_dir = ReportService.get_cash_flow_statement(1, 2026, month, method="direct")
            cf_ind = ReportService.get_cash_flow_statement(1, 2026, month, method="indirect")
            kpi = ReportService.get_dashboard_kpi(1, 2026, month)
            self.assertAlmostEqual(
                cf_dir["net_cash_change"],
                kpi["net_cash_flow"],
                places=2,
                msg=f"CF vs KPI mismatch in 2026-{month:02d}",
            )
            self.assertIn("net_cash_change", cf_ind)

    def test_ledger1_may_income_statement_and_period_status(self):
        inc = ReportService.get_income_statement(1, 2026, 5)
        self.assertAlmostEqual(inc["total_revenue_ytd"], 1180000.0, places=2)
        self.assertAlmostEqual(inc["total_expense_ytd"], 288333.0, places=2)
        self.assertAlmostEqual(inc["net_profit_ytd"], 896667.0, places=2)

        status = LedgerService.get_period_status(1, 2026, 5)
        self.assertTrue(status["closed"])
        self.assertEqual(status["voucher_no"], "PZ-202605-CLOSE")

    def test_ledger2_balance_sheet_matches_trial_balance(self):
        tb = ReportService.get_account_balances(2, 2024, 2)
        tb_a = sum(r["closing_balance"] for r in tb if r["category"] == "资产")
        tb_l = sum(r["closing_balance"] for r in tb if r["category"] == "负债")
        tb_e = sum(r["closing_balance"] for r in tb if r["category"] == "权益")
        tb_pnl = (
            sum(r["closing_balance"] for r in tb if r["category"] == "收入")
            - sum(r["closing_balance"] for r in tb if r["category"] == "费用")
        )
        bs = ReportService.get_balance_sheet(2, 2024, 2)
        self.assertAlmostEqual(bs["total_assets"], tb_a, places=2)
        self.assertAlmostEqual(bs["total_liab"], tb_l, places=2)
        self.assertAlmostEqual(bs["total_equity"], tb_e + tb_pnl, places=2)


if __name__ == "__main__":
    unittest.main()
