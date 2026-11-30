"""幂等数据库结构平滑升级（确保生产库无损创建新表并补齐可空扩展列）"""
import logging
from typing import Optional
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from app.models.base import Base, engine as default_engine
from app.services._utils import run_async

logger = logging.getLogger(__name__)

_COLUMN_MIGRATIONS = {
    "invoices": [
        ("counterparty_id", "INTEGER"),
    ],
    "users": [
        ("counterparty_id", "INTEGER"),
        ("display_name", "TEXT"),
        ("phone", "TEXT"),
        ("token_version", "INTEGER DEFAULT 1"),
    ],
    "documents": [
        ("counterparty_id", "INTEGER"),
        ("doc_category", "TEXT DEFAULT 'other'"),
        ("review_status", "TEXT DEFAULT 'pending'"),
        ("uploaded_by", "INTEGER"),
        ("linked_voucher_no", "TEXT"),
        ("client_note", "TEXT"),
        ("review_note", "TEXT"),
        ("reviewed_by", "INTEGER"),
        ("reviewed_at", "TEXT"),
    ],
}


async def _ensure_schema_async(db_path: Optional[str] = None) -> dict:
    # 导入全部模型确保 Base.metadata 完整注册
    import app.models  # noqa: F401

    added_columns: list[str] = []
    temp_engine = None
    target_engine = default_engine
    if db_path:
        clean_path = str(db_path).replace("\\", "/")
        temp_engine = create_async_engine(
            f"sqlite+aiosqlite:///{clean_path}",
            echo=False,
            connect_args={"check_same_thread": False},
        )
        target_engine = temp_engine

    try:
        async with target_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            dialect_name = conn.dialect.name
            if dialect_name == "sqlite":
                for table_name, columns in _COLUMN_MIGRATIONS.items():
                    res = await conn.execute(text(f"PRAGMA table_info({table_name})"))
                    existing_cols = {row[1] for row in res.fetchall()}
                    if not existing_cols:
                        continue
                    for col_name, col_ddl in columns:
                        if col_name not in existing_cols:
                            logger.info("Adding column %s.%s (%s)", table_name, col_name, col_ddl)
                            await conn.execute(
                                text(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_ddl}")
                            )
                            added_columns.append(f"{table_name}.{col_name}")
    finally:
        if temp_engine is not None:
            await temp_engine.dispose()

    return {"added_columns": added_columns}


def ensure_customer_backend_schema(db_path: Optional[str] = None) -> dict:
    """同步入口：在 app.py 启动时调用，幂等创建往来/应收应付新表与预留列。"""
    return run_async(_ensure_schema_async(db_path=db_path))
