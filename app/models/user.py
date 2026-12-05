"""用户模型"""
from sqlalchemy import Column, Integer, Text, ForeignKey
from sqlalchemy.orm import relationship
from .base import Base
from .mixins import TimestampMixin, SoftDeleteMixin


class User(Base, TimestampMixin, SoftDeleteMixin):
    """系统用户与外部客户门户账号模型（表 `users`，含角色权限、所属账套、往来绑定与令牌版本号）。"""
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
    # 账套模式：'single'（单一账套）或 'multi'（多账套管理）
    account_mode = Column(Text, default="single")

    # Relationships
    ledger = relationship("Ledger", back_populates="users")
