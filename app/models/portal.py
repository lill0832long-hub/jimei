"""二期外部客户自助门户数据模型：工单、对话消息、在线对账签认记录"""
from sqlalchemy import Column, ForeignKey, Index, Integer, Text

from .base import Base
from .mixins import CreatedAtMixin, TimestampMixin


class PortalTicket(Base, TimestampMixin):
    """客户咨询与异常协同工单"""
    __tablename__ = "portal_tickets"

    id = Column(Integer, primary_key=True, autoincrement=True)
    ledger_id = Column(Integer, ForeignKey("ledgers.id", ondelete="CASCADE"), nullable=False)
    counterparty_id = Column(Integer, ForeignKey("counterparties.id", ondelete="SET NULL"), nullable=True)
    ticket_no = Column(Text, nullable=False)
    title = Column(Text, nullable=False)
    category = Column(Text, default="general")  # billing / tax / document / reconciliation / general
    priority = Column(Text, default="normal")   # normal / urgent
    status = Column(Text, default="open")       # open / in_progress / resolved / closed
    related_bill_id = Column(Integer, nullable=True)
    related_document_id = Column(Integer, nullable=True)
    created_by = Column(Integer, nullable=True)
    created_by_name = Column(Text, default="")
    assigned_to = Column(Integer, nullable=True)
    closed_at = Column(Text, nullable=True)

    __table_args__ = (
        Index("idx_portal_ticket_ledger_status", "ledger_id", "status"),
        Index("idx_portal_ticket_cp", "ledger_id", "counterparty_id"),
        Index("idx_portal_ticket_no", "ledger_id", "ticket_no", unique=True),
    )


class PortalMessage(Base, CreatedAtMixin):
    """工单消息对话流（客户 <-> 专属会计）"""
    __tablename__ = "portal_messages"

    id = Column(Integer, primary_key=True, autoincrement=True)
    ledger_id = Column(Integer, ForeignKey("ledgers.id", ondelete="CASCADE"), nullable=False)
    ticket_id = Column(Integer, ForeignKey("portal_tickets.id", ondelete="CASCADE"), nullable=False)
    sender_id = Column(Integer, nullable=True)
    sender_name = Column(Text, default="")
    sender_role = Column(Text, default="client_portal")  # client_portal / accountant / admin
    body = Column(Text, nullable=False)
    attachment_path = Column(Text, nullable=True)
    is_read = Column(Integer, default=0)

    __table_args__ = (
        Index("idx_portal_msg_ticket", "ticket_id"),
        Index("idx_portal_msg_ticket_id", "ticket_id", "id"),
        Index("idx_portal_msg_ledger", "ledger_id"),
    )


class StatementConfirmation(Base, CreatedAtMixin):
    """客户在线对账单签认 / 异议留痕"""
    __tablename__ = "portal_statement_confirmations"

    id = Column(Integer, primary_key=True, autoincrement=True)
    ledger_id = Column(Integer, ForeignKey("ledgers.id", ondelete="CASCADE"), nullable=False)
    counterparty_id = Column(Integer, ForeignKey("counterparties.id", ondelete="CASCADE"), nullable=False)
    bill_type = Column(Text, default="receivable")  # receivable / payable
    start_date = Column(Text, nullable=False)
    end_date = Column(Text, nullable=False)
    closing_balance_fen = Column(Integer, default=0)
    status = Column(Text, default="confirmed")      # confirmed / disputed
    client_comment = Column(Text, default="")
    linked_ticket_id = Column(Integer, nullable=True)
    confirmed_by = Column(Integer, nullable=True)
    confirmed_by_name = Column(Text, default="")
    confirmed_at = Column(Text, nullable=False)

    __table_args__ = (
        Index("idx_stmt_conf_ledger_cp", "ledger_id", "counterparty_id"),
    )
