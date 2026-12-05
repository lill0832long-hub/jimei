"""SQLAlchemy 基础配置 — 异步引擎 + 会话管理"""

import asyncio
import os
from contextlib import asynccontextmanager
from sqlalchemy import event
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase

from database.connection import resolve_database_settings as _resolve_db_settings

DB_PATH, DATABASE_URL, _SQLITE_TIMEOUT = _resolve_db_settings()

_is_sqlite = DATABASE_URL.startswith("sqlite")
_connect_args = {"check_same_thread": False} if _is_sqlite else {}
_POOL_SIZE = int(os.getenv("NIVO_DB_POOL_SIZE", "20"))
_MAX_OVERFLOW = int(os.getenv("NIVO_DB_MAX_OVERFLOW", "30"))
_WAL_INITIALIZED_ENGINES: set[int] = set()
_WRITE_LOCKS: dict[int, asyncio.Lock] = {}

engine = create_async_engine(
    DATABASE_URL,
    echo=False,
    connect_args=_connect_args,
    pool_size=_POOL_SIZE,
    max_overflow=_MAX_OVERFLOW,
)


@event.listens_for(engine.sync_engine, "connect")
def _configure_sqlite_pragmas(dbapi_connection, connection_record):
    """在 SQLite 连接建立时配置外键约束、一次性 WAL 模式、忙等待超时与内存页缓存。"""
    if not _is_sqlite:
        return
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    eng_key = id(engine.sync_engine)
    if eng_key not in _WAL_INITIALIZED_ENGINES:
        cursor.execute("PRAGMA journal_mode=WAL")
        _WAL_INITIALIZED_ENGINES.add(eng_key)
    cursor.execute(f"PRAGMA busy_timeout={int(round(_SQLITE_TIMEOUT * 1000))}")
    cursor.execute("PRAGMA synchronous=NORMAL")
    cursor.execute("PRAGMA cache_size=-64000")
    cursor.execute("PRAGMA temp_store=MEMORY")
    cursor.close()


_async_session_factory = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


class Base(DeclarativeBase):
    """全系统 SQLAlchemy 声明式 ORM 实体基类。"""

    def __repr__(self):
        """返回包含主键及关键字段的可读模型调试字符串。"""
        cols = list(self.__table__.columns.keys())
        # Show up to 3 key fields (id + first 2 non-id columns)
        key_cols = ["id"] + [c for c in cols if c != "id"][:(3 if len(cols) > 3 else 2)]
        attrs = ", ".join(f"{c}={getattr(self, c, None)!r}" for c in key_cols if c in cols)
        return f"<{self.__class__.__name__}({attrs})>"


@asynccontextmanager
async def get_read_db():
    """只读异步会话上下文管理器 — 跳过无意义 COMMIT，降低高并发读路径 DBAPI 事务与锁往返开销。"""
    async with _async_session_factory() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise


@asynccontextmanager
async def get_db():
    """异步数据库会话上下文管理器 — 自动 commit/rollback/close"""
    async with _async_session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


def _get_sqlite_write_lock() -> asyncio.Lock:
    """获取当前事件循环绑定的 SQLite 写事务串行锁，防止并发发号与锁升级死锁。"""
    loop = asyncio.get_running_loop()
    lid = id(loop)
    lock = _WRITE_LOCKS.get(lid)
    if lock is None:
        lock = asyncio.Lock()
        _WRITE_LOCKS[lid] = lock
    return lock


@asynccontextmanager
async def get_write_db():
    """写序列事务上下文管理器：SQLite 下按事件循环微串行化发号/写事务，杜绝并发发号冲突与 DEFERRED 锁升级死锁；只读请求完全不加锁。"""
    if str(getattr(engine.url, "drivername", "")).startswith("sqlite"):
        async with _get_sqlite_write_lock():
            async with get_db() as session:
                yield session
    else:
        async with get_db() as session:
            yield session


async def init_db():
    """创建所有表（如果不存在）"""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def close_db():
    """关闭数据库引擎"""
    await engine.dispose()
