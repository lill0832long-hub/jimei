"""服务层缓存桥接模块 — 复用 app.repository._cache 并提供受管异步写串行保护与精确失效封装。"""
import asyncio
import weakref
from typing import Optional

from app.repository._cache import (
    DEFAULT_TTL_SECONDS,
    _MANAGED_WRITE_CTX,
    after_managed_write,
    before_managed_write,
    begin_cache_read,
    can_use_cache,
    get_global_cache_version,
    get_global_cached,
    get_ledger_cache_version,
    get_ledger_cached,
    invalidate_all_cache,
    invalidate_ledger_cache,
    refresh_known_file_stat,
    set_global_cached,
    set_ledger_cached,
)
from app.services._utils import run_async

_LOOP_WRITE_LOCKS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = (
    weakref.WeakKeyDictionary()
)


def _get_loop_write_lock() -> asyncio.Lock:
    """获取绑定当前运行事件循环的受管写串行异步锁，保护文件指纹采集与提交不交错。"""
    loop = asyncio.get_running_loop()
    lock = _LOOP_WRITE_LOCKS.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _LOOP_WRITE_LOCKS[loop] = lock
    return lock


def run_async_write(coro, ledger_id: Optional[int] = None, invalidate_global: bool = False):
    """在串行受管写上下文内执行异步写协程：写前核查外部提交、写后精确失效目标账套并刷新指纹。"""

    async def _wrapped():
        """持有当前事件循环写锁执行数据库写操作，确保外部提交不被掩盖且写后立即失效缓存。"""
        lock = _get_loop_write_lock()
        async with lock:
            db_path = before_managed_write()
            ctx = {
                "scope": int(ledger_id) if ledger_id is not None else "ALL",
                "db_path": db_path,
                "dml_seen": False,
                "pre_dml_checked": False,
            }
            token = _MANAGED_WRITE_CTX.set(ctx)
            try:
                return await coro
            finally:
                _MANAGED_WRITE_CTX.reset(token)
                after_managed_write(
                    ledger_id=ledger_id,
                    include_global=invalidate_global,
                    db_path=db_path,
                    dml_seen=bool(ctx.get("dml_seen")),
                )

    return run_async(_wrapped())


__all__ = [
    "DEFAULT_TTL_SECONDS",
    "begin_cache_read",
    "can_use_cache",
    "get_global_cache_version",
    "get_global_cached",
    "get_ledger_cache_version",
    "get_ledger_cached",
    "invalidate_all_cache",
    "invalidate_ledger_cache",
    "run_async_write",
    "set_global_cached",
    "set_ledger_cached",
]
