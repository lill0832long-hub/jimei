"""图表分析数据口径测试。"""
from contextlib import asynccontextmanager
import tempfile
import unittest
from unittest.mock import patch

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models import Account, Base, JournalEntry, Ledger, Voucher
from app.repository import cash_flow_repository as cash_flow_repository_module
from app.repository import report_repository as report_repository_module
from app.repository.report_repository import ReportRepository
from app.utils.period import generate_periods


class PeriodValidationTests(unittest.TestCase):
    def test_generate_periods_crosses_year(self):
        self.assertEqual(generate_periods(2026, 2, 3), [(2025, 12), (2026, 1), (2026, 2)])

    def test_invalid_month_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "1 到 12"):
            generate_periods(2026, 13, 1)

    def test_non_positive_count_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "大于 0"):
            generate_periods(2026, 1, 0)


class ChartRepositoryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        path = self.temp_dir.name.replace("\\", "/") + "/charts.db"
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
        self.session_factory = async_sessionmaker(self.engine, expire_on_commit=False)

        @asynccontextmanager
        async def test_get_db():
            async with self.session_factory() as session:
                try:
                    yield session
                    await session.commit()
                except Exception:
                    await session.rollback()
                    raise

        self.patches = [
            patch.object(report_repository_module, "get_db", test_get_db),
            patch.object(cash_flow_repository_module, "get_db", test_get_db),
        ]
        for current in self.patches:
            current.start()
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

        async with self.session_factory() as session:
            ledger = Ledger(name="charts-ledger")
            session.add(ledger)
            await session.flush()
            self.ledger_id = ledger.id
            session.add_all([
                Account(code="6001", name="主营业务收入", category="收入", sub_category="营业收入"),
                Account(code="6602", name="管理费用", category="费用", sub_category="期间费用"),
                Account(code="1002", name="银行存款", category="资产", sub_category="流动资产"),
            ])
            await session.flush()
            jan = Voucher(
                ledger_id=ledger.id,
                voucher_no="CHART-JAN",
                date="2026-01-15",
                description="一月业务",
                status="posted",
                total_debit=130,
                total_credit=130,
            )
            feb = Voucher(
                ledger_id=ledger.id,
                voucher_no="CHART-FEB",
                date="2026-02-15",
                description="二月业务",
                status="posted",
                total_debit=220,
                total_credit=220,
            )
            close = Voucher(
                ledger_id=ledger.id,
                voucher_no="CHART-CLOSE",
                date="2026-02-28",
                description="期末结转",
                status="posted",
                total_debit=400,
                total_credit=400,
            )
            session.add_all([jan, feb, close])
            await session.flush()
            session.add_all([
                JournalEntry(ledger_id=ledger.id, voucher_id=jan.id, account_code="6001", account_name="主营业务收入", credit=100, debit=0),
                JournalEntry(ledger_id=ledger.id, voucher_id=jan.id, account_code="6602", account_name="管理费用", debit=30, credit=0),
                JournalEntry(ledger_id=ledger.id, voucher_id=jan.id, account_code="1002", account_name="银行存款", debit=100, credit=30, cash_flow_type="operating_inflow"),
                JournalEntry(ledger_id=ledger.id, voucher_id=feb.id, account_code="6001", account_name="主营业务收入", credit=180, debit=0),
                JournalEntry(ledger_id=ledger.id, voucher_id=feb.id, account_code="6602", account_name="管理费用", debit=40, credit=0),
                JournalEntry(ledger_id=ledger.id, voucher_id=feb.id, account_code="1002", account_name="银行存款", debit=180, credit=40, cash_flow_type="operating_inflow"),
                # 期末结转会整额冲销损益，绝不能计入当月经营趋势与构成。
                JournalEntry(ledger_id=ledger.id, voucher_id=close.id, account_code="6001", account_name="主营业务收入", debit=360, credit=0),
                JournalEntry(ledger_id=ledger.id, voucher_id=close.id, account_code="6602", account_name="管理费用", debit=0, credit=40),
            ])
            await session.commit()

    async def asyncTearDown(self):
        for current in reversed(self.patches):
            current.stop()
        await self.engine.dispose()
        self.temp_dir.cleanup()

    async def test_chart_series_uses_exact_months_not_ytd(self):
        series = await ReportRepository().get_chart_series(
            self.ledger_id,
            [(2026, 1), (2026, 2)],
        )
        self.assertEqual(series["labels"], ["2026-01", "2026-02"])
        self.assertEqual(series["revenue"], [100.0, 180.0])
        self.assertEqual(series["expense"], [30.0, 40.0])
        self.assertEqual(series["profit"], [70.0, 140.0])
        self.assertEqual(len(series["cash_flow"]), 2)

    async def test_income_structure_has_no_total_rows_or_absolute_reversals(self):
        structure = await ReportRepository().get_income_structure(self.ledger_id, 2026, 2)
        self.assertEqual(structure["revenue"], [{"code": "6001", "name": "主营业务收入", "value": 180.0}])
        self.assertEqual(structure["expense"], [{"code": "6602", "name": "管理费用", "value": 40.0}])

    async def test_closing_voucher_never_pollutes_chart_data(self):
        """结转凭证冲销 360 收入 / 40 费用；若被计入，2 月会出现负收入。"""
        series = await ReportRepository().get_chart_series(
            self.ledger_id,
            [(2026, 1), (2026, 2)],
        )
        self.assertEqual(series["revenue"], [100.0, 180.0])
        self.assertEqual(series["expense"], [30.0, 40.0])
        self.assertEqual(series["profit"], [70.0, 140.0])

        structure = await ReportRepository().get_income_structure(self.ledger_id, 2026, 2)
        self.assertEqual(sum(row["value"] for row in structure["revenue"]), 180.0)
        self.assertEqual(sum(row["value"] for row in structure["expense"]), 40.0)


class TrendTagTests(unittest.TestCase):
    def test_no_previous_period_has_no_arrow(self):
        from app.pages.charts import trend_tag
        self.assertEqual(trend_tag(100, 0, has_prev=False), "")

    def test_negative_new_value_points_down(self):
        from app.pages.charts import trend_tag
        self.assertIn("trend-tag--down", trend_tag(-50, 0))
        self.assertIn("↑", trend_tag(50, 0))

    def test_regular_change_is_percentage(self):
        from app.pages.charts import trend_tag
        self.assertIn("50.0%", trend_tag(150, 100))
        self.assertIn("trend-tag--down", trend_tag(50, 100))


class ChartLayoutTests(unittest.TestCase):
    def test_chart_card_css_prevents_zero_width_canvas(self):
        from pathlib import Path
        source = Path(__file__).resolve().parents[1] / "app" / "pages" / "charts.py"
        css = source.read_text(encoding="utf-8")
        self.assertIn("flex-direction: column", css)
        self.assertIn(".chart-card__body > *", css)
        self.assertIn("width: 100%", css)

    def test_dashboard_uses_echart_and_shared_series(self):
        """仪表盘曾把 dict 当列表遍历并误用 Highcharts 组件，导致图表加载失败。"""
        from pathlib import Path
        source = Path(__file__).resolve().parents[1] / "app" / "pages" / "dashboard.py"
        code = source.read_text(encoding="utf-8")
        self.assertNotIn("ui.chart(", code)
        self.assertIn("ui.echart(", code)
        self.assertIn("get_chart_series(lid, periods)", code)
        self.assertIn("flex-direction: column", code)


if __name__ == "__main__":
    unittest.main()
