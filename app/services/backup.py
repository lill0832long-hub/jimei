"""自动备份与管理员一键热备下载服务"""
import gzip
import io
import logging
import os
import sqlite3
import tempfile
import threading
from datetime import datetime
from app.repository.ledger_repository import LedgerRepository
from app.services._utils import run_async
from database.ledger import backup_ledger_to_json  # NOTE: migrate to repository pattern

_ledger_repo = LedgerRepository()

logger = logging.getLogger(__name__)

_AUTO_BACKUP_INTERVAL_HOURS = 24
_AUTO_BACKUP_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "backups")
_BACKUP_LOCK = threading.Lock()
_backup_status = {"last_backup": None, "last_status": "未启动", "total_backups": 0, "errors": []}
_stop_event = threading.Event()


def _auto_backup_worker():
    """后台定时备份工作线程：按周期遍历全部账套并导出 JSON 快照。"""
    import time
    logger = logging.getLogger("auto_backup")
    logger.setLevel(logging.INFO)
    handler = logging.FileHandler(os.path.join(os.path.dirname(os.path.dirname(__file__)), "backup.log"))
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)

    while not _stop_event.is_set():
        try:
            with _BACKUP_LOCK:
                ledgers = run_async(_ledger_repo.get_all())
                for ledger in ledgers:
                    ledger_id = ledger["id"] if isinstance(ledger, dict) else getattr(ledger, "id", None)
                    if ledger_id is None:
                        continue
                    try:
                        fpath = backup_ledger_to_json(ledger_id, _AUTO_BACKUP_DIR)
                        logger.info(f"✅ 账套 {ledger_id} 备份成功: {fpath}")
                    except Exception as e:
                        err_msg = f"账套 {ledger_id} 备份失败: {e}"
                        logger.error(err_msg)
                        _backup_status["errors"].append({"time": datetime.now().isoformat(), "error": err_msg})
                        if len(_backup_status["errors"]) > 20:
                            _backup_status["errors"] = _backup_status["errors"][-20:]
                _backup_status["last_backup"] = datetime.now().isoformat()
                _backup_status["last_status"] = "成功"
                _backup_status["total_backups"] += len(ledgers)
        except Exception as e:
            _backup_status["last_status"] = f"失败: {e}"
            logger.error(f"备份异常: {e}")
        _stop_event.wait(timeout=_AUTO_BACKUP_INTERVAL_HOURS * 3600)


def start_auto_backup():
    """启动后台定时自动备份守护线程并返回线程句柄。"""
    _stop_event.clear()
    t = threading.Thread(target=_auto_backup_worker, daemon=True, name="auto-backup")
    t.start()
    return t


def stop_auto_backup():
    """通知后台自动备份线程安全停止。"""
    _stop_event.set()


def _resolve_active_sqlite_path() -> str:
    """动态解析当前活跃数据库后端路径（若运行于 PostgreSQL 模式则抛出提示异常）。"""
    env_url = (os.getenv("DATABASE_URL") or "").strip()
    if env_url.lower().startswith("postgres"):
        raise ValueError(
            "当前实例运行在 PostgreSQL 模式，请使用运维脚本 deploy/backup_to_remote.sh 执行 pg_dump 热备"
        )
    try:
        from app.models import base as _models_base
        eng_url = getattr(_models_base.engine, "url", None)
        driver = str(getattr(eng_url, "drivername", "") or "").lower()
        if driver.startswith("postgres"):
            raise ValueError(
                "当前实例运行在 PostgreSQL 模式，请使用运维脚本 deploy/backup_to_remote.sh 执行 pg_dump 热备"
            )
        eng_db = getattr(eng_url, "database", None)
        if eng_db and str(eng_db) != ":memory:":
            return os.path.abspath(str(eng_db))
    except ValueError:
        raise
    except Exception:
        pass

    from database.connection import resolve_database_settings
    db_path, resolved_url, _ = resolve_database_settings()
    if str(resolved_url or "").lower().startswith("postgres"):
        raise ValueError(
            "当前实例运行在 PostgreSQL 模式，请使用运维脚本 deploy/backup_to_remote.sh 执行 pg_dump 热备"
        )
    return os.path.abspath(str(db_path))


def create_hot_backup_gz_bytes(actor: dict) -> tuple[str, bytes]:
    """仅限平台超级管理员：基于 SQLite 在线热备 API 生成 `%TEMP%` 一致性快照并压缩返回 `(filename, gz_bytes)`，用后即焚。"""
    from app.services.auth_service import AuthService, ROLE_ADMIN

    if not actor or not isinstance(actor, dict):
        raise PermissionError("请先登录管理员账号")
    if str(actor.get("role") or "").strip() != ROLE_ADMIN or not AuthService.check_permission(actor, "backup_restore"):
        raise PermissionError("仅平台超级管理员可执行全库在线热备下载")

    db_path = _resolve_active_sqlite_path()
    if not os.path.isfile(db_path):
        raise FileNotFoundError("当前 SQLite 数据库文件不存在，无法执行热备")

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    inner_name = f"nivo_backup_{ts}.db"
    gz_filename = f"{inner_name}.gz"

    fd, tmp_path = tempfile.mkstemp(prefix="nivo_hot_backup_", suffix=".db", dir=tempfile.gettempdir())
    os.close(fd)
    src_conn = None
    dst_conn = None
    try:
        src_conn = sqlite3.connect(db_path, timeout=30.0)
        dst_conn = sqlite3.connect(tmp_path)
        src_conn.backup(dst_conn)
        dst_conn.commit()
        dst_conn.close()
        dst_conn = None
        src_conn.close()
        src_conn = None

        buf = io.BytesIO()
        with open(tmp_path, "rb") as f_in, gzip.GzipFile(
            filename=inner_name, mode="wb", fileobj=buf, compresslevel=6
        ) as gz_out:
            while True:
                chunk = f_in.read(65536)
                if not chunk:
                    break
                gz_out.write(chunk)
        gz_bytes = buf.getvalue()
    finally:
        for conn in (dst_conn, src_conn):
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
        for suffix in ("", "-wal", "-shm"):
            p = tmp_path + suffix
            if os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass

    audit_lid = actor.get("ledger_id")
    if not audit_lid:
        try:
            ledgers = run_async(_ledger_repo.get_all()) or []
            if ledgers:
                first = ledgers[0]
                audit_lid = first["id"] if isinstance(first, dict) else getattr(first, "id", None)
        except Exception:
            audit_lid = None
    if audit_lid:
        try:
            AuthService.log_audit(
                int(audit_lid),
                action="download_hot_backup",
                module="backup",
                detail=f"管理员 {actor.get('username', 'admin')} 下载全库热备快照 {gz_filename}（{len(gz_bytes)} 字节）",
                user_id=actor.get("id"),
                operator_name=actor.get("username"),
                target_table="database",
            )
        except Exception:
            pass

    return gz_filename, gz_bytes
