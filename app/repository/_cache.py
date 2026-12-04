"""按账套严格隔离的轻量只读缓存与精确写失效核心引擎（仓储层独立模块，无循环导入）。

设计原则：
1. 严格按 `(ledger_id, ...)` 分区存储，跨账套物理隔离，杜绝串账；
2. 引入单调写代数 `_LEDGER_GEN[lid]` 与 `_GLOBAL_GEN`：
   - 读库前通过 `begin_cache_read(lid)` 采集读令牌；
   - 回填缓存时校验当前代数与读令牌一致才允许写入，彻底杜绝并发旧读在写后回填污染缓存；
   - 暴露只读版本接口 `get_ledger_cache_version(lid)` 与 `get_global_cache_version()`，供页面与壳层缓存联动失效；
3. 三重防脏兜底：
   - 受管写启动前及首条 DML 执行前校验 SQLite 主库与 `-wal` 文件指纹，绝不因单账套受管写掩盖另一账套的外部提交；
   - SQLAlchemy `before_cursor_execute` / `after_cursor_execute` 监听非受管 DML/DDL，自动递增全局写代数；
   - 绑定 `(id(engine), id(_async_session_factory), engine_url)`，在测试替换引擎或 patch `get_db` 时自动隔离/旁路；
4. 所有读出与写入均执行完整防御性深拷贝（含嵌套容器、`SimpleNamespace`、`dataclass` 及带 `__dict__`/`__slots__` 的自定义对象），防止调用方原地修改穿透缓存。
"""
from __future__ import annotations

import contextvars
import copy
import os
import threading
import time
from typing import Any, Optional

from sqlalchemy import event

DEFAULT_TTL_SECONDS = 15.0
_MAX_LEDGERS = 64
_MAX_ENTRIES_PER_LEDGER = 256
_MAX_GLOBAL_ENTRIES = 128

_LOCK = threading.RLock()
# 按账套隔离缓存：ledger_id -> {cache_key: (expires_at, token, value)}
_LEDGER_CACHE: dict[int, dict[tuple, tuple[float, tuple, Any]]] = {}
# 跨账套全局元数据缓存（仅限 accounts / ledgers / users 等无 ledger_id 全局表）
_GLOBAL_CACHE: dict[tuple, tuple[float, tuple, Any]] = {}

# 单调递增写代数：用于防止并发旧读回填，以及供页面层/壳层联动失效
_LEDGER_GEN: dict[int, int] = {}
_GLOBAL_GEN = 0

# 追踪已挂载 DML 监听器的 sync_engine id，避免重复挂载
_HOOKED_ENGINES: set[int] = set()
# 非受管 DML 写操作代数（仅在未标注受管写上下文的原始写 SQL 执行时递增）
_UNMANAGED_DML_GEN = 0
# 外部文件写入代数 + 已知 SQLite 文件指纹基准
_EXTERNAL_FILE_GEN = 0
_KNOWN_FILE_SIGS: dict[str, tuple[int, int, int, int]] = {}
# 当前活跃受管写事务计数（防止并发受管写互相覆盖文件指纹）
_ACTIVE_MANAGED_WRITES = 0

# 标记当前异步协程处于受管写事务内：dict {"scope": int|"ALL", "dml_seen": bool, "pre_dml_checked": bool}
_MANAGED_WRITE_CTX: contextvars.ContextVar[Optional[dict]] = contextvars.ContextVar(
    "_nivo_managed_write_ctx",
    default=None,
)

_DML_PREFIXES = ("INSERT", "UPDATE", "DELETE", "REPLACE", "CREATE", "ALTER", "DROP")
_IMMUTABLE_ATOMS = (type(None), bool, int, float, str, bytes)


def _clone_value(obj: Any) -> Any:
    """对嵌套容器及自定义行/对象执行防御性深拷贝，彻底阻断调用方原地修改穿透缓存。"""
    if isinstance(obj, _IMMUTABLE_ATOMS):
        return obj
    if isinstance(obj, dict):
        return {k: _clone_value(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_clone_value(item) for item in obj]
    if isinstance(obj, tuple):
        if hasattr(obj, "_fields"):
            return type(obj)(*(_clone_value(item) for item in obj))
        return tuple(_clone_value(item) for item in obj)
    if isinstance(obj, set):
        return {_clone_value(item) for item in obj}
    if isinstance(obj, frozenset):
        return frozenset(_clone_value(item) for item in obj)
    # 处理 SimpleNamespace、dataclass 及其他带 __dict__/__slots__ 的自定义可变对象
    try:
        return copy.deepcopy(obj)
    except Exception:
        return obj


def _stat_sqlite_files(db_path: str) -> tuple[int, int, int, int]:
    """读取 SQLite 主库与 -wal 旁路文件的 (size, mtime_ns) 轻量状态指纹。"""
    try:
        st_main = os.stat(db_path)
        main_size, main_mtime = st_main.st_size, st_main.st_mtime_ns
    except OSError:
        main_size, main_mtime = 0, 0
    try:
        st_wal = os.stat(db_path + "-wal")
        wal_size = st_wal.st_size
        # 0 字节空 -wal 文件仅为首次建连时的 WAL 占位（不含任何已提交帧），mtime 归一化为 0 避免误判外部写入
        wal_mtime = st_wal.st_mtime_ns if wal_size > 0 else 0
    except OSError:
        wal_size, wal_mtime = 0, 0
    return (main_size, main_mtime, wal_size, wal_mtime)


def _get_engine_db_path(engine) -> Optional[str]:
    """从 SQLAlchemy 异步引擎解析本地 SQLite 文件路径（内存库或非 SQLite 返回 None）。"""
    try:
        url = getattr(engine, "url", None)
        if url is None:
            return None
        driver = str(getattr(url, "drivername", "") or "")
        if not driver.startswith("sqlite"):
            return None
        db_file = getattr(url, "database", None)
        if not db_file or db_file == ":memory:":
            return None
        return os.path.abspath(str(db_file))
    except Exception:
        return None


def _sync_external_file_change_locked(db_path: Optional[str]) -> bool:
    """在持有 `_LOCK` 时比对本地 SQLite 文件指纹；若发现外部写入则立即失效全量缓存并递增代数。"""
    global _EXTERNAL_FILE_GEN, _GLOBAL_GEN
    if db_path is None:
        return False
    cur_stat = _stat_sqlite_files(db_path)
    known = _KNOWN_FILE_SIGS.get(db_path)
    if known is None:
        _KNOWN_FILE_SIGS[db_path] = cur_stat
        return False
    if known != cur_stat:
        _KNOWN_FILE_SIGS[db_path] = cur_stat
        _EXTERNAL_FILE_GEN += 1
        _GLOBAL_GEN += 1
        _LEDGER_CACHE.clear()
        _GLOBAL_CACHE.clear()
        return True
    return False


def _ensure_engine_dml_hook(sync_engine) -> None:
    """为 SQLAlchemy 同步引擎惰性挂载一次轻量 DML/DDL 写失效与外部提交预检监听器。"""
    eng_id = id(sync_engine)
    if eng_id in _HOOKED_ENGINES:
        return
    with _LOCK:
        if eng_id in _HOOKED_ENGINES:
            return

        def _before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
            """在受管写首条 DML 落盘前复核 SQLite 文件指纹，避免掩盖此前落盘的外部进程提交。"""
            if not statement:
                return
            head = statement.lstrip()[:10].upper()
            if not head.startswith(_DML_PREFIXES):
                return
            managed = _MANAGED_WRITE_CTX.get()
            if managed is not None:
                if not managed.get("pre_dml_checked"):
                    managed["pre_dml_checked"] = True
                    db_path = managed.get("db_path")
                    if db_path:
                        with _LOCK:
                            _sync_external_file_change_locked(db_path)
                managed["dml_seen"] = True

        def _after_cursor_execute(conn, cursor, statement, parameters, context, executemany):
            """拦截非受管 DML/DDL 语句并递增失效代数，防止绕过服务层直写导致脏读。"""
            global _UNMANAGED_DML_GEN, _GLOBAL_GEN
            if not statement:
                return
            head = statement.lstrip()[:10].upper()
            if not head.startswith(_DML_PREFIXES):
                return
            managed = _MANAGED_WRITE_CTX.get()
            if managed is None:
                with _LOCK:
                    _UNMANAGED_DML_GEN += 1
                    _GLOBAL_GEN += 1
                    _LEDGER_CACHE.clear()
                    _GLOBAL_CACHE.clear()

        event.listen(sync_engine, "before_cursor_execute", _before_cursor_execute)
        event.listen(sync_engine, "after_cursor_execute", _after_cursor_execute)
        _HOOKED_ENGINES.add(eng_id)


def _current_db_signature() -> tuple:
    """计算当前数据库引擎、会话工厂、非受管写代数与外部文件变更代数的组合指纹。"""
    from app.models import base as models_base

    eng = models_base.engine
    sf = models_base._async_session_factory
    _ensure_engine_dml_hook(eng.sync_engine)
    url_str = str(getattr(eng, "url", ""))
    db_path = _get_engine_db_path(eng)

    with _LOCK:
        if db_path is not None and _ACTIVE_MANAGED_WRITES == 0:
            _sync_external_file_change_locked(db_path)
        return (id(eng), id(sf), url_str, _UNMANAGED_DML_GEN, _EXTERNAL_FILE_GEN)


def before_managed_write() -> Optional[str]:
    """受管写事务启动前先核查外部文件指纹并递增活跃写计数，避免吞掉其他账套的外部提交。"""
    global _ACTIVE_MANAGED_WRITES
    try:
        from app.models import base as models_base

        eng = models_base.engine
        _ensure_engine_dml_hook(eng.sync_engine)
        db_path = _get_engine_db_path(eng)
    except Exception:
        db_path = None
    with _LOCK:
        if db_path is not None and _ACTIVE_MANAGED_WRITES == 0:
            _sync_external_file_change_locked(db_path)
        _ACTIVE_MANAGED_WRITES += 1
    return db_path


def after_managed_write(
    ledger_id: Optional[int],
    include_global: bool,
    db_path: Optional[str],
    dml_seen: bool,
) -> None:
    """受管写事务结束后精确失效缓存并安全刷新文件指纹。

    在共享单 SQLite 文件场景下，一旦受管写执行了真实 DML，先统一递增 `_GLOBAL_GEN` 并清空
    全量账套与全局缓存再刷新 `_KNOWN_FILE_SIGS[db_path]`，从数学上彻底根除首条 DML 预检至
    指纹刷新窗口内并发外部提交被静默吸收的竞争风险；只读路径仍按 `(ledger_id, ...)` 严格隔离缓存。
    """
    global _ACTIVE_MANAGED_WRITES, _GLOBAL_GEN
    with _LOCK:
        _ACTIVE_MANAGED_WRITES = max(0, _ACTIVE_MANAGED_WRITES - 1)
        if ledger_id is not None:
            lid = int(ledger_id)
            _LEDGER_GEN[lid] = _LEDGER_GEN.get(lid, 0) + 1
        if ledger_id is None or (db_path is not None and dml_seen):
            _GLOBAL_GEN += 1
            _LEDGER_CACHE.clear()
            _GLOBAL_CACHE.clear()
        else:
            _LEDGER_CACHE.pop(int(ledger_id), None)
            if include_global:
                _GLOBAL_GEN += 1
                _GLOBAL_CACHE.clear()

        if db_path is not None and _ACTIVE_MANAGED_WRITES == 0:
            if dml_seen:
                _KNOWN_FILE_SIGS[db_path] = _stat_sqlite_files(db_path)
            else:
                _sync_external_file_change_locked(db_path)


def refresh_known_file_stat() -> None:
    """在单账套受管写提交后刷新本地 SQLite 文件指纹基准，避免误伤其他账套热缓存。"""
    try:
        from app.models import base as models_base

        db_path = _get_engine_db_path(models_base.engine)
        if db_path is None:
            return
        cur_stat = _stat_sqlite_files(db_path)
        with _LOCK:
            _KNOWN_FILE_SIGS[db_path] = cur_stat
    except Exception:
        pass


def can_use_cache(*repo_modules) -> bool:
    """检测目标仓储模块是否处于未打桩正常状态；若测试替身覆盖了 get_db 则自动旁路缓存。"""
    for mod in repo_modules:
        if mod is None:
            continue
        default_fn = getattr(mod, "_default_get_db", None)
        current_fn = getattr(mod, "get_db", None)
        if default_fn is not None and current_fn is not default_fn:
            return False
    return True


def begin_cache_read(ledger_id: Optional[int] = None) -> tuple:
    """在发起数据库读查询前采集 `(db_sig, global_gen, ledger_gen)` 令牌，防并发旧读在写后回填。"""
    sig = _current_db_signature()
    with _LOCK:
        l_gen = _LEDGER_GEN.get(int(ledger_id), 0) if ledger_id is not None else 0
        return (sig, _GLOBAL_GEN, l_gen)


def get_ledger_cache_version(ledger_id: Optional[int]) -> tuple:
    """返回指定账套当前的只读缓存版本指纹，供页面层（如仪表盘快照）联动后端写失效。"""
    return begin_cache_read(ledger_id)


def get_global_cache_version() -> tuple:
    """返回当前全局元数据只读缓存版本指纹，供移动壳层等全局列表缓存联动账套/用户写失效。"""
    sig = _current_db_signature()
    with _LOCK:
        return (sig, _GLOBAL_GEN)


def get_ledger_cached(
    ledger_id: int,
    namespace: str,
    key_args: tuple = (),
    repo_modules: tuple = (),
    clone: bool = True,
) -> tuple[bool, Any]:
    """按 `(ledger_id, namespace, key_args)` 严格隔离读取缓存，返回 `(是否命中, 数据)`。"""
    if ledger_id is None or not can_use_cache(*repo_modules):
        return False, None
    lid = int(ledger_id)
    sig = _current_db_signature()
    full_key = (lid, namespace, key_args)
    now = time.monotonic()
    with _LOCK:
        cur_token = (sig, _GLOBAL_GEN, _LEDGER_GEN.get(lid, 0))
        bucket = _LEDGER_CACHE.get(lid)
        if not bucket:
            return False, None
        entry = bucket.get(full_key)
        if entry is None:
            return False, None
        expires_at, entry_token, value = entry
        if expires_at < now or entry_token != cur_token:
            bucket.pop(full_key, None)
            return False, None
        return True, (_clone_value(value) if clone else value)


def set_ledger_cached(
    ledger_id: int,
    namespace: str,
    key_args: tuple,
    value: Any,
    ttl: float = DEFAULT_TTL_SECONDS,
    repo_modules: tuple = (),
    clone: bool = True,
    read_token: Optional[tuple] = None,
) -> bool:
    """将结果写入指定 `ledger_id` 独立分区；若写代数已偏离 `read_token` 则丢弃过期并发旧读。"""
    if ledger_id is None or not can_use_cache(*repo_modules):
        return False
    lid = int(ledger_id)
    sig = _current_db_signature()
    full_key = (lid, namespace, key_args)
    expires_at = time.monotonic() + max(0.1, float(ttl))
    stored = _clone_value(value) if clone else value
    with _LOCK:
        cur_token = (sig, _GLOBAL_GEN, _LEDGER_GEN.get(lid, 0))
        if read_token is not None and read_token != cur_token:
            return False
        bucket = _LEDGER_CACHE.get(lid)
        if bucket is None:
            if len(_LEDGER_CACHE) >= _MAX_LEDGERS:
                oldest_lid = next(iter(_LEDGER_CACHE))
                _LEDGER_CACHE.pop(oldest_lid, None)
            bucket = {}
            _LEDGER_CACHE[lid] = bucket
        elif len(bucket) >= _MAX_ENTRIES_PER_LEDGER and full_key not in bucket:
            oldest_key = next(iter(bucket))
            bucket.pop(oldest_key, None)
        bucket[full_key] = (expires_at, cur_token, stored)
        return True


def get_global_cached(
    namespace: str,
    key_args: tuple = (),
    repo_modules: tuple = (),
    clone: bool = True,
) -> tuple[bool, Any]:
    """读取跨账套全局只读元数据缓存（如启用科目表、账套清单），返回 `(是否命中, 数据)`。"""
    if not can_use_cache(*repo_modules):
        return False, None
    sig = _current_db_signature()
    full_key = (namespace, key_args)
    now = time.monotonic()
    with _LOCK:
        cur_token = (sig, _GLOBAL_GEN)
        entry = _GLOBAL_CACHE.get(full_key)
        if entry is None:
            return False, None
        expires_at, entry_token, value = entry
        if expires_at < now or entry_token != cur_token:
            _GLOBAL_CACHE.pop(full_key, None)
            return False, None
        return True, (_clone_value(value) if clone else value)


def set_global_cached(
    namespace: str,
    key_args: tuple,
    value: Any,
    ttl: float = DEFAULT_TTL_SECONDS,
    repo_modules: tuple = (),
    clone: bool = True,
    read_token: Optional[tuple] = None,
) -> bool:
    """写入跨账套全局只读元数据缓存；若全局写代数已偏离 `read_token` 则放弃过期回填。"""
    if not can_use_cache(*repo_modules):
        return False
    sig = _current_db_signature()
    full_key = (namespace, key_args)
    expires_at = time.monotonic() + max(0.1, float(ttl))
    stored = _clone_value(value) if clone else value
    with _LOCK:
        cur_token = (sig, _GLOBAL_GEN)
        if read_token is not None:
            expected_global = read_token[:2] if len(read_token) >= 2 else read_token
            if expected_global != cur_token:
                return False
        if len(_GLOBAL_CACHE) >= _MAX_GLOBAL_ENTRIES and full_key not in _GLOBAL_CACHE:
            oldest_key = next(iter(_GLOBAL_CACHE))
            _GLOBAL_CACHE.pop(oldest_key, None)
        _GLOBAL_CACHE[full_key] = (expires_at, cur_token, stored)
        return True


def invalidate_ledger_cache(ledger_id: Optional[int], include_global: bool = False) -> None:
    """精确失效单个账套的全部缓存分区并递增其写代数；当 `ledger_id` 为空时兜底清空全部账套缓存。"""
    global _GLOBAL_GEN
    with _LOCK:
        if ledger_id is None:
            _GLOBAL_GEN += 1
            _LEDGER_CACHE.clear()
        else:
            lid = int(ledger_id)
            _LEDGER_GEN[lid] = _LEDGER_GEN.get(lid, 0) + 1
            _LEDGER_CACHE.pop(lid, None)
        if include_global:
            _GLOBAL_GEN += 1
            _GLOBAL_CACHE.clear()


def invalidate_all_cache() -> None:
    """清空全部账套与全局元数据缓存并递增全局写代数（用于科目表变更、账套增删或底层写库后）。"""
    global _GLOBAL_GEN
    with _LOCK:
        _GLOBAL_GEN += 1
        _LEDGER_CACHE.clear()
        _GLOBAL_CACHE.clear()
