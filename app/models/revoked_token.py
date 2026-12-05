"""JWT 撤销黑名单模型（支持登出即时失效、强制下线与定期清理）"""
from sqlalchemy import Column, Index, Integer, Text

from .base import Base
from .mixins import CreatedAtMixin


class RevokedToken(Base, CreatedAtMixin):
    """JWT 撤销黑名单持久化模型（表 `revoked_tokens`，保障登出、改密与停用账号后令牌即时失效）。"""
    __tablename__ = "revoked_tokens"

    id = Column(Integer, primary_key=True, autoincrement=True)
    jti = Column(Text, nullable=False)
    user_id = Column(Integer, nullable=True)
    expires_at = Column(Integer, nullable=False)  # Unix timestamp
    reason = Column(Text, default="logout")

    __table_args__ = (
        Index("idx_revoked_jti", "jti", unique=True),
        Index("idx_revoked_exp", "expires_at"),
    )
