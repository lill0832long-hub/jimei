"""Invoice workflow unit tests that do not touch the project database."""
from contextlib import asynccontextmanager
from datetime import date
import tempfile
import unittest
from unittest.mock import patch

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models import Base, Invoice, InvoiceVoucher, Ledger, Voucher
from app.repository import invoice_repository as invoice_repository_module
from app.repository.invoice_repository import InvoiceRepository
from app.services.invoice_service import InvoiceService


def _invoice(invoice_type="input", **overrides):
    payload = {
        "invoice_type": invoice_type,
        "invoice_no": "12345678",
        "invoice_date": date.today().isoformat(),
        "seller_name": "示例供应商",
        "seller_tax_no": "91310000123456789X",
        "buyer_name": "示例客户",
        "buyer_tax_no": "91310000987654321X",
        "total_amount": 1000,
        "tax_amount": 130,
        "total_with_tax": 1130,
        "status": "unverified",
    }
    payload.update(overrides)
    return payload


class InvoiceServiceTests(unittest.TestCase):
    def test_valid_invoice_passes_local_analysis(self):
        analysis = InvoiceService.analyze_payload(_invoice())

        self.assertTrue(analysis["passed"])
        self.assertEqual(analysis["risk_level"], "none")
        self.assertEqual(analysis["risk_score"], 0)

    def test_duplicate_invoice_is_high_risk(self):
        analysis = InvoiceService.analyze_payload(_invoice(), duplicate_count=1)

        self.assertFalse(analysis["passed"])
        self.assertEqual(analysis["risk_level"], "high")
        self.assertTrue(any(issue["code"] == "duplicate_invoice" for issue in analysis["issues"]))

    def test_amount_mismatch_is_high_risk(self):
        analysis = InvoiceService.analyze_payload(_invoice(total_with_tax=1200))

        self.assertFalse(analysis["passed"])
        self.assertTrue(any(issue["code"] == "amount_mismatch" for issue in analysis["issues"]))

    def test_input_invoice_entries_are_balanced(self):
        entries = InvoiceService.build_voucher_entries(_invoice("input"))

        self.assertEqual([entry["account_code"] for entry in entries], ["6602", "222101", "2202"])
        self.assertEqual(round(sum(entry["debit"] for entry in entries), 2), 1130.00)
        self.assertEqual(round(sum(entry["credit"] for entry in entries), 2), 1130.00)

    def test_output_invoice_entries_are_balanced(self):
        entries = InvoiceService.build_voucher_entries(_invoice("output"))

        self.assertEqual([entry["account_code"] for entry in entries], ["1122", "6001", "222102"])
        self.assertEqual(round(sum(entry["debit"] for entry in entries), 2), 1130.00)
        self.assertEqual(round(sum(entry["credit"] for entry in entries), 2), 1130.00)

    def test_zero_tax_omits_tax_entry(self):
        entries = InvoiceService.build_voucher_entries(
            _invoice(tax_amount=0, total_with_tax=1000)
        )

        self.assertEqual(len(entries), 2)
        self.assertTrue(all(entry["account_code"] != "222101" for entry in entries))
        self.assertEqual(round(sum(entry["debit"] for entry in entries), 2), 1000.00)
        self.assertEqual(round(sum(entry["credit"] for entry in entries), 2), 1000.00)

    def test_non_deductible_input_tax_is_capitalized(self):
        entries = InvoiceService.build_voucher_entries(
            _invoice("input"),
            deductible_tax=False,
        )

        self.assertEqual([entry["account_code"] for entry in entries], ["6602", "2202"])
        self.assertEqual(entries[0]["debit"], 1130.00)
        self.assertEqual(entries[1]["credit"], 1130.00)


class InvoiceRepositoryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        database_path = self.temp_dir.name.replace("\\", "/") + "/invoice-tests.db"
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

        self.get_db_patch = patch.object(invoice_repository_module, "get_db", test_get_db)
        self.get_db_patch.start()
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.repository = InvoiceRepository()

    async def asyncTearDown(self):
        self.get_db_patch.stop()
        await self.engine.dispose()
        self.temp_dir.cleanup()

    async def _create_ledger(self, name):
        async with self.session_factory() as session:
            ledger = Ledger(name=name)
            session.add(ledger)
            await session.commit()
            await session.refresh(ledger)
            return ledger.id

    async def _create_invoice(self, ledger_id, invoice_no):
        return await self.repository.create(
            ledger_id,
            **_invoice(invoice_no=invoice_no),
        )

    async def _create_voucher(self, ledger_id, voucher_no):
        async with self.session_factory() as session:
            voucher = Voucher(
                ledger_id=ledger_id,
                voucher_no=voucher_no,
                date=date.today().isoformat(),
                description="test",
                total_debit=1,
                total_credit=1,
                status="draft",
            )
            session.add(voucher)
            await session.commit()
            await session.refresh(voucher)
            return voucher

    async def test_cross_ledger_link_is_rejected(self):
        ledger_one = await self._create_ledger("ledger-one")
        ledger_two = await self._create_ledger("ledger-two")
        invoice = await self._create_invoice(ledger_one, "INV00001")
        await self._create_voucher(ledger_two, "PZ02000001")

        linked = await self.repository.link_voucher(ledger_two, invoice.id, "PZ02000001")

        self.assertFalse(linked)

    async def test_invoice_can_only_link_one_voucher(self):
        ledger_id = await self._create_ledger("ledger")
        invoice = await self._create_invoice(ledger_id, "INV00002")
        await self._create_voucher(ledger_id, "PZ01000001")
        await self._create_voucher(ledger_id, "PZ01000002")

        self.assertTrue(await self.repository.link_voucher(ledger_id, invoice.id, "PZ01000001"))
        with self.assertRaisesRegex(ValueError, "已关联其他凭证"):
            await self.repository.link_voucher(ledger_id, invoice.id, "PZ01000002")

    async def test_duplicate_invoice_number_is_rejected(self):
        ledger_id = await self._create_ledger("ledger")
        await self._create_invoice(ledger_id, "INV00003")

        with self.assertRaisesRegex(ValueError, "相同号码"):
            await self._create_invoice(ledger_id, "INV00003")

    async def test_atomic_voucher_creation_links_and_updates_invoice(self):
        ledger_id = await self._create_ledger("ledger")
        invoice = await self._create_invoice(ledger_id, "INV00004")
        entries = InvoiceService.build_voucher_entries(_invoice(invoice_no="INV00004"))

        voucher = await self.repository.create_voucher_and_link(
            ledger_id,
            invoice.id,
            date.today().isoformat(),
            "test invoice voucher",
            entries,
        )

        async with self.session_factory() as session:
            refreshed_invoice = await session.get(Invoice, invoice.id)
            voucher_count = await session.scalar(select(func.count(Voucher.id)))
            link_count = await session.scalar(select(func.count(InvoiceVoucher.id)))
        self.assertEqual(voucher.status, "draft")
        self.assertEqual(refreshed_invoice.status, "verified")
        self.assertEqual(voucher_count, 1)
        self.assertEqual(link_count, 1)

        with self.assertRaisesRegex(ValueError, "已关联凭证"):
            await self.repository.create_voucher_and_link(
                ledger_id,
                invoice.id,
                date.today().isoformat(),
                "duplicate",
                entries,
            )
        async with self.session_factory() as session:
            self.assertEqual(await session.scalar(select(func.count(Voucher.id))), 1)
            self.assertEqual(await session.scalar(select(func.count(InvoiceVoucher.id))), 1)


if __name__ == "__main__":
    unittest.main()
