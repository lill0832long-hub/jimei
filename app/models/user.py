"""用户模型"""
from sqlalchemy import Column, Integer, Text, String, ForeignKey
from sqlalchemy.orm import relationship
from .base import Base
from .mixins import TimestampMixin, SoftDeleteMixin


class User(Base, TimestampMixin, SoftDeleteMixin):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(Text, unique=True, nullable=False)
    password_hash = Column(Text, nullable=False)
    role = Column(Text, default="user")
    ledger_id = Column(Integer, ForeignKey("ledgers.id", ondelete="SET NULL"))
    # 二期外部客户自助门户预留字段
    counterparty_id = Column(Integer, nullable=True)
    display_name = Column(Text, nullable=True)
    phone = Column(Text, nullable=True)
    # 生产安全加固：令牌版本（改密/重置/停用时递增，即时作废历史 JWT）
    token_version = Column(Integer, default=1)

    # Relationships
    ledger = relationship("Ledger", back_populates="users")
