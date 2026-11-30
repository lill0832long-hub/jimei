"""Invoice repository."""
from sqlalchemy import case, func, select, text
from app.models.invoice import Invoice, InvoiceVoucher
from app.models.voucher import JournalEntry, Voucher
from app.models.base import get_db
from .base import BaseRepository


class InvoiceRepository(BaseRepository):
    model = Invoice

    async def get_for_ledger(self, ledger_id: int, invoice_id: int):
        """Return an invoice only when it belongs to the requested ledger."""
        async with get_db() as session:
            stmt = select(Invoice).where(
                Invoice.id == invoice_id,
                Invoice.ledger_id == ledger_id,
            )
            result = await session.execute(stmt)
            return result.scalar_one_or_none()

    async def find_duplicates(
        self,
        ledger_id: int,
        invoice_no: str,
        invoice_code: str = None,
        exclude_id: int = None,
    ):
        """Find duplicate invoice identities inside the same ledger."""
        async with get_db() as session:
            stmt = select(Invoice).where(
                Invoice.ledger_id == ledger_id,
                Invoice.invoice_no == invoice_no,
            )
            if exclude_id is not None:
                stmt = stmt.where(Invoice.id != exclude_id)
            result = await session.execute(stmt)
            return result.scalars().all()

    async def update_fields(self, ledger_id: int, invoice_id: int, **fields):
        """Update an invoice while preserving ledger isolation."""
        allowed_fields = {
            "invoice_type",
            "invoice_code",
            "invoice_no",
            "invoice_date",
            "seller_name",
            "seller_tax_no",
            "buyer_name",
            "buyer_tax_no",
            "total_amount",
            "tax_amount",
            "total_with_tax",
            "status",
            "ocr_data",
            "file_path",
            "remark",
            "counterparty_id",
        }
        async with get_db() as session:
            stmt = select(Invoice).where(
                Invoice.id == invoice_id,
                Invoice.ledger_id == ledger_id,
            )
            result = await session.execute(stmt)
            invoice = result.scalar_one_or_none()
            if invoice is None:
                return None
            for field, value in fields.items():
                if field in allowed_fields:
                    setattr(invoice, field, value)
            await session.flush()
            await session.refresh(invoice)
            return invoice

    async def get_by_ledger(self, ledger_id: int, status: str = None, invoice_type: str = None, limit: int = 100):
        async with get_db() as session:
            stmt = select(Invoice).where(Invoice.ledger_id == ledger_id)
            if status:
                stmt = stmt.where(Invoice.status == status)
            if invoice_type:
                stmt = stmt.where(Invoice.invoice_type == invoice_type)
            stmt = stmt.order_by(Invoice.invoice_date.desc()).limit(limit)
            result = await session.execute(stmt)
            return result.scalars().all()

    async def create(self, ledger_id: int, **kwargs):
        """Create an invoice with a ledger-scoped duplicate guard."""
        async with get_db() as session:
            await session.execute(text("BEGIN IMMEDIATE"))
            duplicate = await session.execute(
                select(Invoice.id).where(
                    Invoice.ledger_id == ledger_id,
                    Invoice.invoice_no == kwargs.get("invoice_no"),
                )
            )
            if duplicate.scalar_one_or_none() is not None:
                raise ValueError("同一账套已存在相同号码的发票")
            invoice = Invoice(ledger_id=ledger_id, **kwargs)
            session.add(invoice)
            await session.flush()
            await session.refresh(invoice)
            return invoice

    async def link_voucher(self, ledger_id: int, invoice_id: int, voucher_no: str):
        """Link a same-ledger invoice and voucher, allowing only one voucher per invoice."""
        async with get_db() as session:
            await session.execute(text("BEGIN IMMEDIATE"))
            invoice_result = await session.execute(
                select(Invoice).where(
                    Invoice.id == invoice_id,
                    Invoice.ledger_id == ledger_id,
                )
            )
            invoice = invoice_result.scalar_one_or_none()
            if invoice is None:
                return False

            voucher_result = await session.execute(
                select(Voucher).where(
                    Voucher.ledger_id == ledger_id,
                    Voucher.voucher_no == voucher_no,
                )
            )
            voucher = voucher_result.scalar_one_or_none()
            if voucher is None:
                return False

            existing_result = await session.execute(
                select(InvoiceVoucher).where(InvoiceVoucher.invoice_id == invoice_id)
            )
            existing = existing_result.scalar_one_or_none()
            if existing:
                if existing.voucher_id == voucher.id and existing.ledger_id == ledger_id:
                    return True
                raise ValueError("该发票已关联其他凭证")

            session.add(InvoiceVoucher(
                invoice_id=invoice_id,
                voucher_id=voucher.id,
                ledger_id=ledger_id,
            ))
            await session.flush()
            return True

    async def create_voucher_and_link(
        self,
        ledger_id: int,
        invoice_id: int,
        voucher_date: str,
        description: str,
        entries: list,
    ):
        """Atomically create a draft voucher, link it, and mark the invoice verified."""
        async with get_db() as session:
            await session.execute(text("BEGIN IMMEDIATE"))
            invoice_result = await session.execute(
                select(Invoice).where(
                    Invoice.id == invoice_id,
                    Invoice.ledger_id == ledger_id,
                )
            )
            invoice = invoice_result.scalar_one_or_none()
            if invoice is None:
                raise FileNotFoundError(f"发票 {invoice_id} 不存在")

            existing_result = await session.execute(
                select(InvoiceVoucher).where(InvoiceVoucher.invoice_id == invoice_id)
            )
            if existing_result.scalar_one_or_none() is not None:
                raise ValueError("该发票已关联凭证")

            total_debit = round(sum(float(item.get("debit") or 0) for item in entries), 2)
            total_credit = round(sum(float(item.get("credit") or 0) for item in entries), 2)
            if abs(total_debit - total_credit) > 0.01:
                raise ValueError(f"借贷不平衡: 借方合计 {total_debit:.2f}, 贷方合计 {total_credit:.2f}")

            count_result = await session.execute(
                select(func.count(Voucher.id)).where(Voucher.ledger_id == ledger_id)
            )
            sequence = int(count_result.scalar() or 0) + 1
            while True:
                voucher_no = f"PZ{ledger_id:02d}{sequence:06d}"
                number_result = await session.execute(
                    select(Voucher.id).where(Voucher.voucher_no == voucher_no)
                )
                if number_result.scalar_one_or_none() is None:
                    break
                sequence += 1

            voucher = Voucher(
                ledger_id=ledger_id,
                voucher_no=voucher_no,
                date=voucher_date,
                description=description,
                total_debit=total_debit,
                total_credit=total_credit,
                status="draft",
            )
            session.add(voucher)
            await session.flush()

            for entry_data in entries:
                session.add(JournalEntry(
                    ledger_id=ledger_id,
                    voucher_id=voucher.id,
                    account_code=entry_data["account_code"],
                    account_name=entry_data["account_name"],
                    debit=float(entry_data.get("debit") or 0),
                    credit=float(entry_data.get("credit") or 0),
                    summary=entry_data.get("summary", ""),
                    tax_type=entry_data.get("tax_type"),
                    tax_amount=entry_data.get("tax_amount"),
                    tax_rate=entry_data.get("tax_rate"),
                ))

            session.add(InvoiceVoucher(
                invoice_id=invoice_id,
                voucher_id=voucher.id,
                ledger_id=ledger_id,
            ))
            invoice.status = "verified"
            await session.flush()
            await session.refresh(voucher)
            return voucher

    async def get_vouchers(self, ledger_id: int, invoice_id: int):
        """Get same-ledger voucher links for an invoice."""
        async with get_db() as session:
            stmt = (
                select(Voucher, InvoiceVoucher)
                .join(InvoiceVoucher, InvoiceVoucher.voucher_id == Voucher.id)
                .join(Invoice, Invoice.id == InvoiceVoucher.invoice_id)
                .where(
                    Invoice.id == invoice_id,
                    Invoice.ledger_id == ledger_id,
                    InvoiceVoucher.ledger_id == ledger_id,
                    Voucher.ledger_id == ledger_id,
                )
            )
            result = await session.execute(stmt)
            rows = result.all()
            return [{
                "invoice_id": link.invoice_id,
                "voucher_id": voucher.id,
                "voucher_no": voucher.voucher_no,
                "date": voucher.date,
                "description": voucher.description,
                "total_debit": voucher.total_debit,
                "total_credit": voucher.total_credit,
                "status": voucher.status,
            } for voucher, link in rows]

    async def get_summary(self, ledger_id: int, year: int = None, month: int = None):
        """Get the dashboard-oriented invoice summary in one aggregate query."""
        async with get_db() as session:
            stmt = select(
                func.count(Invoice.id).label("total_count"),
                func.coalesce(
                    func.sum(case((Invoice.invoice_type == "input", 1), else_=0)),
                    0,
                ).label("input_count"),
                func.coalesce(
                    func.sum(
                        case(
                            (Invoice.invoice_type == "input", Invoice.total_with_tax),
                            else_=0,
                        )
                    ),
                    0,
                ).label("input_total"),
                func.coalesce(
                    func.sum(case((Invoice.invoice_type == "output", 1), else_=0)),
                    0,
                ).label("output_count"),
                func.coalesce(
                    func.sum(
                        case(
                            (Invoice.invoice_type == "output", Invoice.total_with_tax),
                            else_=0,
                        )
                    ),
                    0,
                ).label("output_total"),
                func.coalesce(
                    func.sum(case((Invoice.status == "unverified", 1), else_=0)),
                    0,
                ).label("unverified_count"),
            ).where(Invoice.ledger_id == ledger_id)
            if year is not None:
                stmt = stmt.where(func.strftime("%Y", Invoice.invoice_date) == str(year))
            if month is not None:
                stmt = stmt.where(func.strftime("%m", Invoice.invoice_date) == f"{month:02d}")
            result = await session.execute(stmt)
            row = result.one()
            return {
                "total_count": int(row.total_count or 0),
                "input_count": int(row.input_count or 0),
                "input_total": float(row.input_total or 0),
                "output_count": int(row.output_count or 0),
                "output_total": float(row.output_total or 0),
                "unverified_count": int(row.unverified_count or 0),
            }
