"""SQLAlchemy ORM 公共混入基类（时间戳与软删除字段）。"""
from datetime import datetime
from sqlalchemy import Column, Integer, Text, func


def local_now_str() -> str:
    """返回当前本地时间的 `YYYY-MM-DD HH:MM:SS` 标准时间戳字符串（供 ORM 默认值与更新钩子复用）。"""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class TimestampMixin:
    """通用创建与更新时间戳混入类（提供自动填充的 `created_at` 与自动刷新的 `updated_at` 字段）。"""
    created_at = Column(Text, default=local_now_str, server_default=func.current_timestamp())
    updated_at = Column(
        Text,
        default=local_now_str,
        onupdate=local_now_str,
        server_default=func.current_timestamp(),
    )


class CreatedAtMixin:
    """仅含创建时间字段的混入类（适用于审计日志、子表与流水型交易记录模型，自动写入本地时间戳）。"""
    created_at = Column(Text, default=local_now_str, server_default=func.current_timestamp())


class SoftDeleteMixin:
    """软删除标记混入类（通过 `is_active` 标识记录启用或停用状态）。"""
    is_active = Column(Integer, default=1)
