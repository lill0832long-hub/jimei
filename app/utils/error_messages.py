"""全站技术报错人话化与安全脱敏工具。

统一将后端数据库、网络、校验与未知异常翻译为面向财务人员与客户的清晰中文提示，
同时通过标准日志记录完整服务端堆栈，确保前端 0 原始 SQL、0 英文 Traceback、
0 Python 对象内存地址泄露。
"""
import logging
import re
import sqlite3
from typing import Optional

logger = logging.getLogger(__name__)

# 命中以下任意技术关键词或堆栈特征时，绝不允许将原始异常文案直接展示给前端用户
_TECH_LEAK_RE = re.compile(
    r"(?:"
    r"traceback|most recent call|file\s+\"|line\s+\d+|"
    r"sqlite|sqlalchemy|psycopg|aiosqlite|operationalerror|integrityerror|"
    r"programmingerror|interfaceerror|databaseerror|background on this error|"
    r"unique constraint|foreign key constraint|not null constraint|check constraint|"
    r"database is locked|disk i/o error|no such table|no such column|syntax error|"
    r"nonetype|attributeerror|typeerror|keyerror|indexerror|nameerror|"
    r"modulenotfounderror|importerror|runtimeerror|zerodivisionerror|"
    r"object is not|has no attribute|unexpected keyword|cannot unpack|missing \d+ required|"
    r"0x[0-9a-f]{6,}|<[A-Za-z_][A-Za-z0-9_]*\([^)]*\)\s*>|"
    r"\bselect\s+.+\s+from\b|\binsert\s+into\b|\bupdate\s+\w+\s+set\b|\bdelete\s+from\b"
    r")",
    re.IGNORECASE,
)

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def is_safe_user_message(text: str) -> bool:
    """判断给定字符串是否为干净、无技术细节泄露的中文业务提示文案。"""
    msg = str(text or "").strip()
    if not msg or len(msg) > 220:
        return False
    if len(_CJK_RE.findall(msg)) < 2:
        return False
    if "\n" in msg or "\r" in msg:
        return False
    if _TECH_LEAK_RE.search(msg):
        return False
    return True


def _extract_raw_text(exc: BaseException) -> str:
    """提取异常携带的原始文本内容（兼容 FastAPI HTTPException 的 detail 字段）。"""
    detail = getattr(exc, "detail", None)
    if isinstance(detail, str) and detail.strip():
        return detail.strip()
    return str(exc or "").strip()


def _is_db_exception(exc: BaseException) -> tuple[bool, str]:
    """识别 SQLite / SQLAlchemy / PostgreSQL 驱动异常并返回类别（integrity / busy / other）。"""
    if isinstance(exc, sqlite3.IntegrityError):
        return True, "integrity"
    if isinstance(exc, (sqlite3.OperationalError, sqlite3.DatabaseError, sqlite3.Error)):
        raw_l = _extract_raw_text(exc).lower()
        if any(k in raw_l for k in ("unique", "foreign key", "constraint", "duplicate")):
            return True, "integrity"
        return True, "busy"

    mro_names = {cls.__name__.lower() for cls in type(exc).__mro__}
    mro_mods = {(getattr(cls, "__module__", "") or "").lower() for cls in type(exc).__mro__}
    is_sa_or_pg = any(
        mod.startswith(("sqlalchemy", "psycopg", "asyncpg", "sqlite3", "aiosqlite"))
        for mod in mro_mods
    )
    if is_sa_or_pg or "integrityerror" in mro_names or "operationalerror" in mro_names:
        raw_l = _extract_raw_text(exc).lower()
        if "integrityerror" in mro_names or any(
            k in raw_l for k in ("unique", "foreign key", "constraint", "duplicate key", "not null")
        ):
            return True, "integrity"
        if "operationalerror" in mro_names or any(
            k in raw_l for k in ("locked", "busy", "deadlock", "timeout", "connection")
        ):
            return True, "busy"
        return True, "other"
    return False, ""


def _is_network_exception(exc: BaseException) -> bool:
    """识别超时、断连或 HTTP 通信类网络异常。"""
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    mro_names = {cls.__name__.lower() for cls in type(exc).__mro__}
    if mro_names & {
        "timeouterror",
        "connecttimeout",
        "readtimeout",
        "connectionerror",
        "urlerror",
        "httperror",
        "remotedisconnected",
        "socketerror",
    }:
        return True
    raw_l = _extract_raw_text(exc).lower()
    return any(k in raw_l for k in ("timed out", "connection refused", "connection reset", "name or service not known"))


def friendly_error(exc: Exception, action: str = "操作", *, logger_obj: Optional[logging.Logger] = None) -> str:
    """将任意异常翻译为安全、易懂的中文业务提示并自动记录服务端诊断日志。

    Args:
        exc: 捕获到的异常实例。
        action: 当前业务动作简称（如 `"保存凭证"`、`"加载报表"`、`"上传发票"`）。
        logger_obj: 可选自定义 logger，默认使用本模块 logger。

    Returns:
        不含 SQL、英文堆栈、内部字段名或对象地址的中文友好提示文案。
    """
    log = logger_obj or logger
    act = str(action or "操作").strip() or "操作"
    raw = _extract_raw_text(exc)

    # 1) 权限拒绝 / 已结账期间锁定 / 角色越权
    if isinstance(exc, PermissionError):
        log.warning("业务权限/状态拦截 [%s]: %s", act, raw)
        if is_safe_user_message(raw):
            return raw
        return "当前账号无此操作权限，或目标会计期间已结账锁定"

    # 2) 记录不存在
    if isinstance(exc, (FileNotFoundError, LookupError)):
        log.warning("业务记录未找到 [%s]: %s", act, raw)
        if is_safe_user_message(raw):
            return raw
        return f"未找到对应的业务记录，{act}无法继续，请刷新页面后重试"

    # 3) 数据库锁冲突 / 唯一约束 / 外键约束
    is_db, db_kind = _is_db_exception(exc)
    if is_db:
        log.exception("数据库操作异常 [%s]", act, exc_info=exc)
        if db_kind == "integrity":
            return "存在重复数据或关联约束，无法完成操作"
        if db_kind == "busy":
            return "数据正在保存中，请稍后重试"
        return f"{act}未能完成，请稍后重试；如持续出现请联系管理员"

    # 4) 网络超时 / 连接中断
    if _is_network_exception(exc):
        log.warning("网络通信异常 [%s]: %s", act, raw)
        return "网络连接较慢，请稍后重试"

    # 5) FastAPI HTTPException 兼容处理
    status_code = getattr(exc, "status_code", None)
    if isinstance(status_code, int):
        log.warning("接口状态异常 [%s] HTTP %s: %s", act, status_code, raw)
        if is_safe_user_message(raw):
            return raw
        status_map = {
            400: "提交的数据格式有误，请核对后重试",
            401: "登录状态已失效，请重新登录",
            403: "当前账号无权限执行该操作",
            404: "请求的数据或资源不存在",
            413: "上传文件体积超出限制，请压缩后重试",
            429: "操作过于频繁，请稍后再试",
        }
        return status_map.get(status_code, f"{act}未能完成，请稍后重试；如持续出现请联系管理员")

    # 6) 业务参数校验异常（保留干净中文校验文案，屏蔽英文/技术栈）
    if isinstance(exc, ValueError):
        log.warning("业务输入校验未通过 [%s]: %s", act, raw)
        if is_safe_user_message(raw):
            return raw
        return "输入内容格式有误，请检查金额、日期或必填字段后重试"

    # 7) 其余所有未知程序异常：全量落盘堆栈，前端仅返回安全兜底文案
    log.exception("未预期服务端异常 [%s]", act, exc_info=exc)
    return f"{act}未能完成，请稍后重试；如持续出现请联系管理员"
