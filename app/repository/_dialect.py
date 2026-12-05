"""数据库方言感知适配层（统一兼容 SQLite 与 PostgreSQL 生产方言）。

封装两套数据库在正则匹配（SQLite `GLOB` vs PostgreSQL `~`）与写事务锁定
（SQLite `BEGIN IMMEDIATE` vs PostgreSQL 行级 MVCC 事务）之间的差异，
保证仓储层核心账务查询与写操作在双引擎下均零语法错误、语义完全一致。
"""
from sqlalchemy import and_, func, or_, text

from app.models.base import engine as _default_engine

_JZ_CLOSE_GLOB = "JZ[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]"
_JZ_CLOSE_PG_REGEX = "^JZ[0-9]{12}$"


def detect_dialect_name(session=None) -> str:
    """识别当前会话或全局引擎对应的数据库方言名称（如 `sqlite` / `postgresql`）。"""
    if session is not None:
        bind = getattr(session, "bind", None)
        if bind is None and hasattr(session, "get_bind"):
            try:
                bind = session.get_bind()
            except Exception:
                bind = None
        dialect = getattr(bind, "dialect", None)
        name = getattr(dialect, "name", None)
        if name:
            return str(name).lower()
    driver = str(getattr(getattr(_default_engine, "url", None), "drivername", "") or "").lower()
    if driver.startswith("postgresql") or driver.startswith("postgres"):
        return "postgresql"
    return "sqlite"


def is_postgres(dialect: str = None, session=None) -> bool:
    """判断指定方言或当前会话是否为 PostgreSQL 引擎。"""
    name = (dialect or detect_dialect_name(session)).lower()
    return name.startswith("postgres")


def is_closing_vno_sql(alias: str = "v", dialect: str = None, session=None) -> str:
    """返回识别系统期末损益结转凭证号（%-CLOSE 或 14 位数字 JZYYYYMMDDNNNN）的跨方言 SQL 条件片段。"""
    if is_postgres(dialect=dialect, session=session):
        return (
            f"({alias}.voucher_no IS NOT NULL AND ("
            f"{alias}.voucher_no LIKE '%-CLOSE' "
            f"OR {alias}.voucher_no ~ '{_JZ_CLOSE_PG_REGEX}'"
            f"))"
        )
    return (
        f"({alias}.voucher_no IS NOT NULL AND ("
        f"{alias}.voucher_no LIKE '%-CLOSE' "
        f"OR (LENGTH({alias}.voucher_no) = 14 AND {alias}.voucher_no GLOB '{_JZ_CLOSE_GLOB}')"
        f"))"
    )


def not_closing_sql(alias: str = "v", dialect: str = None, session=None) -> str:
    """返回排除期末损益结转凭证的跨方言 SQL 条件片段（兼容 SQLite 与 PostgreSQL）。"""
    if is_postgres(dialect=dialect, session=session):
        return (
            f"({alias}.description IS NULL OR {alias}.description NOT LIKE '%结转%') "
            f"AND ({alias}.voucher_no IS NULL OR ("
            f"{alias}.voucher_no NOT LIKE '%-CLOSE' "
            f"AND NOT ({alias}.voucher_no ~ '{_JZ_CLOSE_PG_REGEX}')"
            f"))"
        )
    return (
        f"({alias}.description IS NULL OR {alias}.description NOT LIKE '%结转%') "
        f"AND ({alias}.voucher_no IS NULL OR ("
        f"{alias}.voucher_no NOT LIKE '%-CLOSE' "
        f"AND NOT (LENGTH({alias}.voucher_no) = 14 AND {alias}.voucher_no GLOB '{_JZ_CLOSE_GLOB}')"
        f"))"
    )


def build_not_closing_voucher_expr(voucher_model, dialect: str = None, session=None):
    """构造排除期末损益结转凭证的 SQLAlchemy ORM 谓词表达式（SQLite 用 GLOB，PostgreSQL 用 ~）。"""
    if is_postgres(dialect=dialect, session=session):
        return and_(
            or_(voucher_model.description.is_(None), ~voucher_model.description.like("%结转%")),
            or_(voucher_model.voucher_no.is_(None), ~voucher_model.voucher_no.like("%-CLOSE")),
            or_(
                voucher_model.voucher_no.is_(None),
                ~voucher_model.voucher_no.op("~")(_JZ_CLOSE_PG_REGEX),
            ),
        )
    return and_(
        or_(voucher_model.description.is_(None), ~voucher_model.description.like("%结转%")),
        or_(voucher_model.voucher_no.is_(None), ~voucher_model.voucher_no.like("%-CLOSE")),
        or_(
            voucher_model.voucher_no.is_(None),
            func.length(voucher_model.voucher_no) != 14,
            ~voucher_model.voucher_no.op("GLOB")(_JZ_CLOSE_GLOB),
        ),
    )


async def begin_immediate_if_sqlite(session) -> None:
    """在 SQLite 会话内执行 `BEGIN IMMEDIATE` 升级写锁；在 PostgreSQL 下保持原生 MVCC 事务为空操作。"""
    if not is_postgres(session=session):
        await session.execute(text("BEGIN IMMEDIATE"))
