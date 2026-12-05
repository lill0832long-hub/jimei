"""Alembic 迁移环境入口（同时兼容官方 alembic CLI 与零依赖 scripts/migrate_db.py）"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app.models  # noqa: F401
from app.models.base import Base, DATABASE_URL

target_metadata = Base.metadata


def get_sync_database_url() -> str:
    """将异步驱动数据库连接串转换为 Alembic 同步迁移可用的标准 SQLAlchemy URL。"""
    url = os.getenv("DATABASE_URL") or DATABASE_URL
    return (
        url.replace("sqlite+aiosqlite:///", "sqlite:///")
        .replace("postgresql+asyncpg://", "postgresql://")
    )


try:
    from alembic import context as _alembic_context
    from sqlalchemy import engine_from_config, pool

    if getattr(_alembic_context, "config", None) is not None:
        config = _alembic_context.config
        config.set_main_option("sqlalchemy.url", get_sync_database_url())

        def run_migrations_offline():
            """以离线 SQL 脚本模式执行 Alembic 数据库结构迁移。"""
            _alembic_context.configure(
                url=get_sync_database_url(),
                target_metadata=target_metadata,
                literal_binds=True,
                dialect_opts={"paramstyle": "named"},
            )
            with _alembic_context.begin_transaction():
                _alembic_context.run_migrations()

        def run_migrations_online():
            """建立同步数据库连接并在线执行 Alembic 数据库结构迁移。"""
            connectable = engine_from_config(
                config.get_section(config.config_ini_section, {}),
                prefix="sqlalchemy.",
                poolclass=pool.NullPool,
            )
            with connectable.connect() as connection:
                _alembic_context.configure(connection=connection, target_metadata=target_metadata)
                with _alembic_context.begin_transaction():
                    _alembic_context.run_migrations()

        if _alembic_context.is_offline_mode():
            run_migrations_offline()
        else:
            run_migrations_online()
except ImportError:
    # 未安装 alembic 包时，由 scripts/migrate_db.py 直接驱动 migrations/versions/*
    pass
