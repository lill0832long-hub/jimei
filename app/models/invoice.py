"""发票 + 发票凭证关联模型"""
from sqlalchemy import Column, Integer, Text, Float, ForeignKey, Index, UniqueConstraint
from .base import Base
from .mixins import TimestampMixin, CreatedAtMixin


class Invoice(Base, TimestampMixin):
    """进项/销项增值税发票台账模型（表 `invoices`，存储票号、购销方、不含税金额、税额与认证状态）。"""
    __tablename__ = "invoices"

    id = Column(Integer, primary_key=True, autoincrement=True)
    ledger_id = Column(Integer, ForeignKey("ledgers.id", ondelete="CASCADE"), nullable=False)
    invoice_type = Column(Text, nullable=False, default="input")
    invoice_code = Column(Text)
    invoice_no = Column(Text, nullable=False)

    __table_args__ = (
        Index("idx_invoice_ledger", "ledger_id"),
        Index("idx_invoice_status", "status"),
        Index("idx_invoices_ledger_no", "ledger_id", "invoice_no"),
        Index("idx_invoices_ledger_type", "ledger_id", "invoice_type"),
        UniqueConstraint("ledger_id", "invoice_no", name="uq_invoice_ledger_no"),
    )
    invoice_date = Column(Text)
    seller_name = Column(Text)
    seller_tax_no = Column(Text)
    buyer_name = Column(Text)
    buyer_tax_no = Column(Text)
    total_amount = Column(Float, default=0)
    tax_amount = Column(Float, default=0)
    total_with_tax = Column(Float, default=0)
    status = Column(Text, default="unverified")
    ocr_data = Column(Text)
    file_path = Column(Text)
    remark = Column(Text)
    counterparty_id = Column(Integer, ForeignKey("counterparties.id", ondelete="SET NULL"), nullable=True)


class InvoiceVoucher(Base, CreatedAtMixin):
    """发票与记账凭证多对多关联映射模型（表 `invoice_voucher`）。"""
    __tablename__ = "invoice_voucher"

    id = Column(Integer, primary_key=True, autoincrement=True)
    invoice_id = Column(Integer, ForeignKey("invoices.id", ondelete="CASCADE"), nullable=False)
    voucher_id = Column(Integer, ForeignKey("vouchers.id", ondelete="CASCADE"), nullable=False)
    ledger_id = Column(Integer, ForeignKey("ledgers.id", ondelete="CASCADE"), nullable=False)

    __table_args__ = (
        UniqueConstraint("invoice_id", name="uq_invoice_voucher_invoice"),
        UniqueConstraint("invoice_id", "voucher_id", name="uq_invoice_voucher_pair"),
    )
