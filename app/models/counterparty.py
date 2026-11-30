"""往来单位主档 + 应收应付单 + 收付款核销模型（一期核心 + 二期客户门户字段预留）"""
from sqlalchemy import Column, Integer, Text, ForeignKey, Index, UniqueConstraint
from sqlalchemy.orm import relationship
from .base import Base
from .mixins import TimestampMixin, CreatedAtMixin, SoftDeleteMixin


class Counterparty(Base, TimestampMixin, SoftDeleteMixin):
    """往来单位主档（客户 / 供应商 / 双向往来，自动同步 auxiliary_categories）"""
    __tablename__ = "counterparties"

    id = Column(Integer, primary_key=True, autoincrement=True)
    ledger_id = Column(Integer, ForeignKey("ledgers.id", ondelete="CASCADE"), nullable=False)
    code = Column(Text, nullable=False)
    name = Column(Text, nullable=False)
    short_name = Column(Text, default="")
    # customer | supplier | both
    role_type = Column(Text, nullable=False, default="customer")

    # 开票与结算信息
    tax_no = Column(Text, default="")
    invoice_title = Column(Text, default="")
    bank_name = Column(Text, default="")
    bank_account = Column(Text, default="")

    # 联系信息
    contact_name = Column(Text, default="")
    contact_phone = Column(Text, default="")
    contact_email = Column(Text, default="")
    address = Column(Text, default="")

    # 信用与账期（金额统一使用整数分）
    credit_limit_fen = Column(Integer, default=0, nullable=False)
    payment_term_days = Column(Integer, default=30, nullable=False)

    # 与现有辅助核算双向绑定
    aux_customer_id = Column(Integer, nullable=True)
    aux_supplier_id = Column(Integer, nullable=True)

    status = Column(Text, nullable=False, default="active")
    remark = Column(Text, default="")

    __table_args__ = (
        UniqueConstraint("ledger_id", "code", name="uq_counterparty_ledger_code"),
        Index("idx_counterparty_ledger", "ledger_id"),
        Index("idx_counterparty_role", "ledger_id", "role_type"),
    )


class ArApBill(Base, TimestampMixin):
    """应收 / 应付单据（轻量业财闭环，含二期客户门户确认预留字段）"""
    __tablename__ = "ar_ap_bills"

    id = Column(Integer, primary_key=True, autoincrement=True)
    ledger_id = Column(Integer, ForeignKey("ledgers.id", ondelete="CASCADE"), nullable=False)
    bill_no = Column(Text, nullable=False)
    # receivable | payable
    bill_type = Column(Text, nullable=False, default="receivable")
    counterparty_id = Column(Integer, ForeignKey("counterparties.id", ondelete="RESTRICT"), nullable=False)
    contract_no = Column(Text, default="")
    invoice_id = Column(Integer, ForeignKey("invoices.id", ondelete="SET NULL"), nullable=True)

    bill_date = Column(Text, nullable=False)
    due_date = Column(Text, nullable=False)

    # 金额统一以整数分存储
    total_amount_fen = Column(Integer, nullable=False, default=0)
    settled_amount_fen = Column(Integer, nullable=False, default=0)
    remaining_amount_fen = Column(Integer, nullable=False, default=0)

    # draft | open | partial | settled | void
    status = Column(Text, nullable=False, default="draft")
    voucher_no = Column(Text, nullable=True)
    subject_code = Column(Text, default="")
    ar_ap_subject_code = Column(Text, default="")
    summary = Column(Text, default="")
    created_by = Column(Integer, nullable=True)

    # 二期外部客户自助门户预留字段（在线对账确认）
    portal_visible = Column(Integer, nullable=False, default=1)
    portal_confirmed_at = Column(Text, nullable=True)
    portal_confirmed_by = Column(Integer, nullable=True)

    __table_args__ = (
        UniqueConstraint("ledger_id", "bill_no", name="uq_arap_bill_ledger_no"),
        Index("idx_arap_bill_ledger_type", "ledger_id", "bill_type"),
        Index("idx_arap_bill_cp", "ledger_id", "counterparty_id"),
        Index("idx_arap_bill_status_due", "ledger_id", "status", "due_date"),
    )

    counterparty = relationship("Counterparty")
    settlements = relationship("ArApSettlement", back_populates="bill", cascade="all, delete-orphan")


class ArApSettlement(Base, CreatedAtMixin):
    """收付款核销记录（支持部分/分期核销 + 幂等键防重 + 关联收付款凭证）"""
    __tablename__ = "ar_ap_settlements"

    id = Column(Integer, primary_key=True, autoincrement=True)
    ledger_id = Column(Integer, ForeignKey("ledgers.id", ondelete="CASCADE"), nullable=False)
    settlement_no = Column(Text, nullable=False)
    bill_id = Column(Integer, ForeignKey("ar_ap_bills.id", ondelete="CASCADE"), nullable=False)
    counterparty_id = Column(Integer, ForeignKey("counterparties.id", ondelete="RESTRICT"), nullable=False)

    settlement_date = Column(Text, nullable=False)
    amount_fen = Column(Integer, nullable=False, default=0)
    # bank | cash | other
    payment_method = Column(Text, nullable=False, default="bank")
    bank_account_id = Column(Integer, nullable=True)
    voucher_no = Column(Text, nullable=True)
    idempotency_key = Column(Text, nullable=True)
    remark = Column(Text, default="")
    created_by = Column(Integer, nullable=True)

    __table_args__ = (
        UniqueConstraint("ledger_id", "settlement_no", name="uq_arap_settlement_ledger_no"),
        UniqueConstraint("ledger_id", "idempotency_key", name="uq_arap_settlement_idempotency"),
        Index("idx_arap_settlement_bill", "bill_id"),
        Index("idx_arap_settlement_cp", "ledger_id", "counterparty_id"),
    )

    bill = relationship("ArApBill", back_populates="settlements")
