"""自动备份服务"""
import os, threading, logging, json as _json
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
