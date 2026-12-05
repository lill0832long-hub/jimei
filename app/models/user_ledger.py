"""用户与多账套权限关联模型"""
from sqlalchemy import Column, Integer, Text, ForeignKey, Index, UniqueConstraint
from .base import Base
from .mixins import CreatedAtMixin


class UserLedger(Base, CreatedAtMixin):
    """用户与多账套授权绑定模型（表 `user_ledgers`，维护账号在各账套的独立角色与默认账套标记）。"""
    __tablename__ = "user_ledgers"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    ledger_id = Column(Integer, ForeignKey("ledgers.id", ondelete="CASCADE"), nullable=False)
    role_in_ledger = Column(Text, nullable=True)
    is_default = Column(Integer, default=0)

    __table_args__ = (
        UniqueConstraint("user_id", "ledger_id", name="uq_user_ledger_pair"),
        Index("idx_user_ledgers_user", "user_id"),
        Index("idx_user_ledgers_ledger", "ledger_id"),
    )
