"""SQLAlchemy ORM 公共混入基类（时间戳与软删除字段）。"""
from sqlalchemy import Column, Integer, Text


class TimestampMixin:
    """通用创建与更新时间戳混入类（提供 `created_at` 与 `updated_at` 字段）。"""
    created_at = Column(Text)
    updated_at = Column(Text)


class CreatedAtMixin:
    """仅含创建时间字段的混入类（适用于子表与流水型交易记录模型）。"""
    created_at = Column(Text)


class SoftDeleteMixin:
    """软删除标记混入类（通过 `is_active` 标识记录启用或停用状态）。"""
    is_active = Column(Integer, default=1)
