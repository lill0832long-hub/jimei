"""通用 API 幂等防重记录模型（兼容 SQLite 与 PostgreSQL）"""
from sqlalchemy import Column, Index, Integer, Text

from .base import Base
from .mixins import CreatedAtMixin


class ApiIdempotencyRecord(Base, CreatedAtMixin):
    """记录写操作的 Idempotency-Key、请求指纹与已返回响应，防止网络重试导致重复生单/开票。"""
    __tablename__ = "api_idempotency_records"

    id = Column(Integer, primary_key=True, autoincrement=True)
    ledger_id = Column(Integer, nullable=True)
    scope = Column(Text, nullable=False)            # e.g. "POST:/api/v1/arap/bills"
    idempotency_key = Column(Text, nullable=False)
    request_hash = Column(Text, nullable=False)
    status_code = Column(Integer, default=200)
    response_json = Column(Text, nullable=False)

    __table_args__ = (
        Index("idx_idempotency_scope_key", "scope", "idempotency_key", unique=True),
        Index("idx_idempotency_ledger", "ledger_id"),
    )
