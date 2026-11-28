"""第二批财务模块的纯逻辑和数据库集成测试。"""
from contextlib import asynccontextmanager
from datetime import date
import tempfile
import unittest
from unittest.mock import patch

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models import Base, BankAccount, BankStatement, FaCategory, FixedAsset, Ledger
from app.repository import account_repository as account_repository_module
from app.repository import fixed_asset_repository as fixed_asset_repository_module
from app.repository.account_repository import BankAccountRepository
from app.repository.fixed_asset_repository import FixedAssetRepository
from app.pages.payroll import _to_cents
from app.services.payroll_service import PayrollService


class PayrollServiceTests(unittest.TestCase):
    def test_valid_period(self):
        self.assertEqual(PayrollService._validate_period("202611"), "202611")

    def test_invalid_period(self):
        with self.assertRaisesRegex(ValueError, "YYYYMM"):
            PayrollService._validate_period("202613")

    def test_money_rounds_half_up_to_cents(self):
        self.assertEqual(_to_cents("1.005"), 101)


class FinanceSummaryRepositoryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        database_path = self.temp_dir.name.replace("\\", "/") + "/summary-tests.db"
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{database_path}")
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
            patch.object(account_repository_module, "get_db", test_get_db),
            patch.object(fixed_asset_repository_module, "get_db", test_get_db),
        ]
        for current_patch in self.patches:
            current_patch.start()
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

    async def asyncTearDown(self):
        for current_patch in reversed(self.patches):
            current_patch.stop()
        await self.engine.dispose()
        self.temp_dir.cleanup()

    async def _ledger(self):
        async with self.session_factory() as session:
            ledger = Ledger(name="integration-ledger")
            session.add(ledger)
            await session.commit()
            await session.refresh(ledger)
            return ledger.id

    async def test_cash_report_aggregates_period_movements(self):
        ledger_id = await self._ledger()
        async with self.session_factory() as session:
            account = BankAccount(
                ledger_id=ledger_id,
                account_no="001",
                bank_name="测试银行",
                opening_balance=100000,
                current_balance=130000,
            )
            session.add(account)
            await session.flush()
            session.add_all([
                BankStatement(bank_account_id=account.id, transaction_date="2026-09-10", debit=50000, credit=0),
                BankStatement(bank_account_id=account.id, transaction_date="2026-09-20", debit=0, credit=20000),
            ])
            await session.commit()

        rows = await BankAccountRepository().get_cash_report(
            ledger_id,
            start_date="2026-09-01",
            end_date="2026-09-30",
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["income"], 50000)
        self.assertEqual(rows[0]["expense"], 20000)
        self.assertEqual(rows[0]["closing_balance"], 130000)
        self.assertEqual(rows[0]["income_count"], 1)
        self.assertEqual(rows[0]["expense_count"], 1)

    async def test_fixed_asset_summary_supports_both_dimensions(self):
        ledger_id = await self._ledger()
        async with self.session_factory() as session:
            category = FaCategory(ledger_id=ledger_id, name="电子设备")
            session.add(category)
            await session.flush()
            session.add_all([
                FixedAsset(
                    ledger_id=ledger_id,
                    asset_code="FA001",
                    asset_name="电脑",
                    category_id=category.id,
                    department="技术部",
                    original_value=1000000,
                    accumulated_depreciation=200000,
                    net_value=780000,
                    useful_life_months=36,
                ),
                FixedAsset(
                    ledger_id=ledger_id,
                    asset_code="FA002",
                    asset_name="显示器",
                    category_id=category.id,
                    department="技术部",
                    original_value=300000,
                    accumulated_depreciation=50000,
                    net_value=250000,
                    useful_life_months=36,
                ),
                FixedAsset(
                    ledger_id=ledger_id,
                    asset_code="FA003",
                    asset_name="已处置设备",
                    category_id=category.id,
                    department="技术部",
                    original_value=500000,
                    accumulated_depreciation=100000,
                    net_value=0,
                    useful_life_months=36,
                    status="disposed",
                ),
            ])
            await session.commit()

        repository = FixedAssetRepository()
        by_department = await repository.get_summary(ledger_id, "department")
        by_category = await repository.get_summary(ledger_id, "category")
        self.assertEqual(by_department[0]["dimension"], "技术部")
        self.assertEqual(by_department[0]["asset_count"], 2)
        self.assertEqual(by_department[0]["original_value"], 1300000)
        self.assertEqual(by_department[0]["impairment"], 20000)
        self.assertEqual(by_category[0]["dimension"], "电子设备")


if __name__ == "__main__":
    unittest.main()
