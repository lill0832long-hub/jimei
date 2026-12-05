"""文档模型"""
from sqlalchemy import Column, Integer, Text, ForeignKey, Index
from .base import Base
from .mixins import CreatedAtMixin


class Document(Base, CreatedAtMixin):
    """财税原始附件与客户门户上传单据模型（表 `documents`，含审核状态、对象存储路径与关联凭证号）。"""
    __tablename__ = "documents"

    id = Column(Integer, primary_key=True, autoincrement=True)
    ledger_id = Column(Integer, ForeignKey("ledgers.id", ondelete="CASCADE"), nullable=False)
    file_name = Column(Text, nullable=False)
    file_type = Column(Text)
    file_size = Column(Integer)
    file_path = Column(Text)
    processing_status = Column(Text, default="pending")
    ocr_text = Column(Text)
    extracted_data = Column(Text)
    # 二期外部客户传票与进度追踪预留字段
    counterparty_id = Column(Integer, nullable=True)
    doc_category = Column(Text, default="other")
    review_status = Column(Text, default="pending")
    uploaded_by = Column(Integer, nullable=True)
    linked_voucher_no = Column(Text, nullable=True)
    client_note = Column(Text, nullable=True)
    review_note = Column(Text, nullable=True)
    reviewed_by = Column(Integer, nullable=True)
    reviewed_at = Column(Text, nullable=True)

    __table_args__ = (
        Index("idx_document_ledger", "ledger_id"),
        Index("idx_documents_ledger_status", "ledger_id", "review_status"),
        Index("idx_documents_ledger_cp", "ledger_id", "counterparty_id"),
    )
