"""商业化套餐权益与激活卡密 ORM 模型（租户配额 + 哈希卡密台账）。"""
from sqlalchemy import Column, ForeignKey, Integer, String, Text, func

from .base import Base


class TenantEntitlement(Base):
    """企业租户套餐权益与月度配额台账（按企业主/租户主账号 `owner_user_id` 唯一索引隔离）。"""

    __tablename__ = "tenant_entitlements"

    id = Column(Integer, primary_key=True, autoincrement=True)
    owner_user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
        index=True,
    )
    plan_code = Column(String(32), default="trial", nullable=False)  # trial / free / pro / business / agency
    status = Column(String(32), default="active", nullable=False)  # active / expired_readonly / suspended
    expires_at = Column(String(32), nullable=True)  # YYYY-MM-DD HH:MM:SS；NULL 表示永久有效（如 free）
    max_ledgers = Column(Integer, default=5, nullable=False)  # -1 表示不限
    max_members = Column(Integer, default=10, nullable=False)  # -1 表示不限
    max_ocr_per_month = Column(Integer, default=200, nullable=False)  # -1 表示不限
    allow_portal = Column(Integer, default=1, nullable=False)
    allow_ai_write = Column(Integer, default=1, nullable=False)
    allow_mcp = Column(Integer, default=1, nullable=False)
    allow_group_cockpit = Column(Integer, default=1, nullable=False)
    ocr_used_month = Column(String(7), nullable=True)  # YYYY-MM
    ocr_used_count = Column(Integer, default=0, nullable=False)
    note = Column(Text, nullable=True)
    updated_at = Column(String(32), server_default=func.current_timestamp())
    created_at = Column(String(32), server_default=func.current_timestamp())


class LicenseKey(Base):
    """商业套餐激活卡密台账（库内严禁存明文，仅持久化规范化 SHA-256 哈希与脱敏前缀）。"""

    __tablename__ = "license_keys"

    id = Column(Integer, primary_key=True, autoincrement=True)
    code_hash = Column(String(128), unique=True, nullable=False, index=True)
    code_prefix = Column(String(32), nullable=False)
    plan_code = Column(String(32), nullable=False)  # trial / free / pro / business / agency
    duration_days = Column(Integer, default=365, nullable=False)
    custom_max_ledgers = Column(Integer, nullable=True)
    custom_max_members = Column(Integer, nullable=True)
    status = Column(String(32), default="unused", nullable=False)  # unused / redeemed / revoked
    created_by = Column(Integer, nullable=True)
    redeemed_by = Column(Integer, nullable=True)
    redeemed_at = Column(String(32), nullable=True)
    expires_at = Column(String(32), nullable=True)  # 卡密自身最晚可兑换截止时间
    batch_note = Column(Text, nullable=True)
    created_at = Column(String(32), server_default=func.current_timestamp())
