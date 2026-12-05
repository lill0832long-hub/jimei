"""发票台账仓储 — 管理进销项发票主档、明细行及凭证关联状态。"""
from sqlalchemy import case, func, select
from app.models.invoice import Invoice, InvoiceVoucher
from app.models.voucher import JournalEntry, Voucher
from app.models.voucher_workflow import VoucherWorkflow
from app.models.base import get_db as _default_get_db, get_db, get_read_db, get_write_db
from app.repository._dialect import begin_immediate_if_sqlite
from app.repository.voucher_repository import _is_period_closed_in_session
from .base import BaseRepository


def _read_db():
    """优先使用无提交只读会话；若单元测试重写了模块级 get_db 则自动兼容回退。"""
    return get_read_db() if get_db is _default_get_db else get_db()


def _write_db():
    """优先使用微串行化写会话；若单元测试重写了模块级 get_db 则自动兼容回退。"""
    return get_write_db() if get_db is _default_get_db else get_db()


class InvoiceRepository(BaseRepository):
    """进销项发票台账与明细项数据访问仓储。"""
    model = Invoice

    async def get_for_ledger(self, ledger_id: int, invoice_id: int):
        """在账套隔离条件下按 ID 查询单张发票记录。"""
        async with _read_db() as session:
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
        """按账套与发票号码（invoice_no）检索重复发票记录，可选排除指定 ID。"""
        async with _read_db() as session:
            stmt = select(Invoice).where(
                Invoice.ledger_id == ledger_id,
                Invoice.invoice_no == invoice_no,
            )
            if exclude_id is not None:
                stmt = stmt.where(Invoice.id != exclude_id)
            result = await session.execute(stmt)
            return result.scalars().all()

    async def update_fields(self, ledger_id: int, invoice_id: int, **fields):
        """按发票 ID 局部更新核验状态、税额或备注字段。"""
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
        """按账套、发票类型、核验状态与日期筛选查询发票列表。"""
        async with _read_db() as session:
            stmt = select(Invoice).where(Invoice.ledger_id == ledger_id)
            if status:
                stmt = stmt.where(Invoice.status == status)
            if invoice_type:
                stmt = stmt.where(Invoice.invoice_type == invoice_type)
            stmt = stmt.order_by(Invoice.invoice_date.desc()).limit(limit)
            result = await session.execute(stmt)
            return result.scalars().all()

    async def get_dicts_by_ledger(self, ledger_id: int, status: str = None, invoice_type: str = None, limit: int = 100) -> list[dict]:
        """以只读 Core 投影查询账套发票字典列表，跳过 ORM 转换。"""
        tbl = Invoice.__table__
        async with _read_db() as session:
            stmt = select(tbl).where(tbl.c.ledger_id == ledger_id)
            if status:
                stmt = stmt.where(tbl.c.status == status)
            if invoice_type:
                stmt = stmt.where(tbl.c.invoice_type == invoice_type)
            stmt = stmt.order_by(tbl.c.invoice_date.desc()).limit(limit)
            res = await session.execute(stmt)
            return [dict(r) for r in res.mappings().all()]

    async def create(self, ledger_id: int, **kwargs):
        """持久化新建进项或销项发票记录。"""
        async with get_db() as session:
            await begin_immediate_if_sqlite(session)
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
        """写入发票与记账凭证号的关联记录（一票一凭证约束）。"""
        async with get_db() as session:
            await begin_immediate_if_sqlite(session)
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
        voucher_status: str = "draft",
        user_id: int = None,
    ):
        """在单事务内校验期间未结账并根据已登记发票自动生成记账凭证及关联。"""
        async with _write_db() as session:
            await begin_immediate_if_sqlite(session)
            closed, period_str = await _is_period_closed_in_session(session, ledger_id, voucher_date)
            if closed:
                raise PermissionError(f"会计期间 {period_str} 已结账，禁止由发票生成凭证，请先执行反结账")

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

            status_val = "posted" if voucher_status == "posted" else "draft"
            voucher = Voucher(
                ledger_id=ledger_id,
                voucher_no=voucher_no,
                date=voucher_date,
                description=description,
                total_debit=total_debit,
                total_credit=total_credit,
                status=status_val,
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
            if status_val == "posted":
                session.add(VoucherWorkflow(
                    voucher_id=voucher.id,
                    ledger_id=ledger_id,
                    action="post",
                    from_status="draft",
                    to_status="posted",
                    user_id=user_id,
                    comment="数电票批量自动生成并过账",
                ))
            invoice.status = "verified"
            await session.flush()
            await session.refresh(voucher)
            return voucher

    async def create_invoice_and_voucher_atomic(
        self,
        ledger_id: int,
        invoice_payload: dict,
        voucher_date: str,
        description: str,
        entries: list,
        voucher_status: str = "draft",
        user_id: int = None,
    ) -> dict:
        """在单一写事务内原子完成已结账检查、防重入库发票、生成平衡凭证与建立关联。"""
        async with _write_db() as session:
            await begin_immediate_if_sqlite(session)
            closed, period_str = await _is_period_closed_in_session(session, ledger_id, voucher_date)
            if closed:
                raise PermissionError(f"会计期间 {period_str} 已结账，禁止由发票生成凭证，请先执行反结账")

            duplicate = await session.execute(
                select(Invoice.id).where(
                    Invoice.ledger_id == ledger_id,
                    Invoice.invoice_no == invoice_payload.get("invoice_no"),
                )
            )
            if duplicate.scalar_one_or_none() is not None:
                raise ValueError("同一账套已存在相同号码的发票")

            total_debit = round(sum(float(item.get("debit") or 0) for item in entries), 2)
            total_credit = round(sum(float(item.get("credit") or 0) for item in entries), 2)
            if abs(total_debit - total_credit) > 0.01:
                raise ValueError(f"借贷不平衡: 借方合计 {total_debit:.2f}, 贷方合计 {total_credit:.2f}")

            invoice = Invoice(ledger_id=ledger_id, status="verified", **invoice_payload)
            session.add(invoice)
            await session.flush()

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

            status_val = "posted" if voucher_status == "posted" else "draft"
            voucher = Voucher(
                ledger_id=ledger_id,
                voucher_no=voucher_no,
                date=voucher_date,
                description=description,
                total_debit=total_debit,
                total_credit=total_credit,
                status=status_val,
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
                invoice_id=invoice.id,
                voucher_id=voucher.id,
                ledger_id=ledger_id,
            ))
            if status_val == "posted":
                session.add(VoucherWorkflow(
                    voucher_id=voucher.id,
                    ledger_id=ledger_id,
                    action="post",
                    from_status="draft",
                    to_status="posted",
                    user_id=user_id,
                    comment="数电票批量自动生成并过账",
                ))
            await session.flush()
            return {
                "invoice_id": invoice.id,
                "voucher_id": voucher.id,
                "voucher_no": voucher.voucher_no,
                "voucher_status": status_val,
            }

    async def get_vouchers(self, ledger_id: int, invoice_id: int):
        """查询指定发票已关联的全部记账凭证摘要列表。"""
        async with _read_db() as session:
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
        """汇总指定账套及期间的进销项发票张数、不含税金额与税额（只读会话 + 范围日期筛选）。"""
        async with _read_db() as session:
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
            if year is not None and month is not None:
                stmt = stmt.where(
                    Invoice.invoice_date >= f"{int(year):04d}-{int(month):02d}-01",
                    Invoice.invoice_date <= f"{int(year):04d}-{int(month):02d}-31",
                )
            elif year is not None:
                stmt = stmt.where(
                    Invoice.invoice_date >= f"{int(year):04d}-01-01",
                    Invoice.invoice_date <= f"{int(year):04d}-12-31",
                )
            elif month is not None:
                stmt = stmt.where(func.substr(Invoice.invoice_date, 6, 2) == f"{int(month):02d}")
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
