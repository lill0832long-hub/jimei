"""Nivo V2.1 版本化数据库迁移与 PostgreSQL 兼容管理工具（兼容标准 alembic_version 表）

用法：
  python scripts/migrate_db.py upgrade      # 按版本号顺序执行全部未应用迁移并更新 alembic_version
  python scripts/migrate_db.py downgrade    # 回滚当前最新版本迁移
  python scripts/migrate_db.py current      # 查看当前数据库迁移版本号
  python scripts/migrate_db.py history      # 列出所有迁移版本脚本
  python scripts/migrate_db.py dump-pg-ddl  # 导出全库标准 PostgreSQL 建表 DDL
"""
import importlib.util
import os
import sys
from typing import Optional

from sqlalchemy import create_engine, text

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

VERSIONS_DIR = os.path.join(ROOT, "migrations", "versions")


def _sync_url(db_path: Optional[str] = None, database_url: Optional[str] = None) -> str:
    """将异步数据库 URL 或本地文件路径标准化为 SQLAlchemy 同步连接串。"""
    if db_path:
        return "sqlite:///" + str(db_path).replace("\\", "/")
    if database_url:
        raw = database_url
    else:
        from app.models.base import DATABASE_URL
        raw = os.getenv("DATABASE_URL") or DATABASE_URL
    return (
        raw.replace("sqlite+aiosqlite:///", "sqlite:///")
        .replace("postgresql+asyncpg://", "postgresql://")
    )


def load_migration_modules() -> list:
    """按文件名顺序扫描并动态加载 migrations/versions 下的迁移脚本模块。"""
    if not os.path.isdir(VERSIONS_DIR):
        return []
    files = sorted(f for f in os.listdir(VERSIONS_DIR) if f.endswith(".py") and not f.startswith("__"))
    mods = []
    for fname in files:
        fpath = os.path.join(VERSIONS_DIR, fname)
        spec = importlib.util.spec_from_file_location(f"nivo_mig_{fname[:-3]}", fpath)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mods.append(mod)
    return mods


def _ensure_version_table(conn) -> None:
    """确保 alembic_version 版本记录表存在（幂等建表）。"""
    conn.execute(
        text("CREATE TABLE IF NOT EXISTS alembic_version (version_num VARCHAR(64) NOT NULL PRIMARY KEY)")
    )


def get_current_revision(db_path: Optional[str] = None, database_url: Optional[str] = None) -> Optional[str]:
    """查询当前数据库已应用的最新迁移版本号。"""
    eng = create_engine(_sync_url(db_path, database_url), future=True)
    try:
        with eng.begin() as conn:
            _ensure_version_table(conn)
            row = conn.execute(text("SELECT version_num FROM alembic_version LIMIT 1")).fetchone()
            return row[0] if row else None
    finally:
        eng.dispose()


def run_upgrade(db_path: Optional[str] = None, database_url: Optional[str] = None) -> dict:
    """按版本顺序执行所有未应用的数据库迁移脚本并更新 alembic_version。"""
    mods = load_migration_modules()
    eng = create_engine(_sync_url(db_path, database_url), future=True)
    applied = []
    added_columns = []
    try:
        with eng.begin() as conn:
            _ensure_version_table(conn)
            cur_row = conn.execute(text("SELECT version_num FROM alembic_version LIMIT 1")).fetchone()
            cur_rev = cur_row[0] if cur_row else None

            skip = cur_rev is not None
            for mod in mods:
                if skip:
                    if mod.revision == cur_rev:
                        skip = False
                    continue
                res = mod.upgrade(conn)
                applied.append(mod.revision)
                added_columns.extend(res.get("added_columns") or [])
                conn.execute(text("DELETE FROM alembic_version"))
                conn.execute(text("INSERT INTO alembic_version (version_num) VALUES (:v)"), {"v": mod.revision})
                cur_rev = mod.revision
            # 若已是最新版，确保幂等补齐列
            if not applied and mods:
                res = mods[-1].upgrade(conn)
                added_columns.extend(res.get("added_columns") or [])
            return {"current": cur_rev, "applied": applied, "added_columns": added_columns}
    finally:
        eng.dispose()


def run_downgrade(db_path: Optional[str] = None, database_url: Optional[str] = None) -> dict:
    """回滚当前最新版本的数据库迁移脚本并恢复上一版本号。"""
    mods = load_migration_modules()
    eng = create_engine(_sync_url(db_path, database_url), future=True)
    try:
        with eng.begin() as conn:
            _ensure_version_table(conn)
            cur_row = conn.execute(text("SELECT version_num FROM alembic_version LIMIT 1")).fetchone()
            cur_rev = cur_row[0] if cur_row else None
            if not cur_rev:
                return {"current": None, "downgraded": None, "dropped_tables": []}

            target = next((m for m in mods if m.revision == cur_rev), None)
            if target is None:
                raise RuntimeError(f"未找到版本脚本: {cur_rev}")
            res = target.downgrade(conn)
            conn.execute(text("DELETE FROM alembic_version"))
            if target.down_revision:
                conn.execute(
                    text("INSERT INTO alembic_version (version_num) VALUES (:v)"),
                    {"v": target.down_revision},
                )
            return {
                "current": target.down_revision,
                "downgraded": target.revision,
                "dropped_tables": res.get("dropped_tables") or [],
            }
    finally:
        eng.dispose()


def dump_postgres_ddl() -> str:
    """编译全部 SQLAlchemy 模型为标准 PostgreSQL DDL（验证 100% PG 兼容性）。"""
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.schema import CreateIndex, CreateTable
    import app.models  # noqa: F401
    from app.models.base import Base

    dialect = postgresql.dialect()
    statements = []
    for table in Base.metadata.sorted_tables:
        statements.append(str(CreateTable(table).compile(dialect=dialect)).strip() + ";")
        for idx in table.indexes:
            statements.append(str(CreateIndex(idx).compile(dialect=dialect)).strip() + ";")
    return "\n\n".join(statements)


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "upgrade"
    if cmd == "dump-pg-ddl":
        print(dump_postgres_ddl())
    elif cmd == "upgrade":
        print("Upgrade result:", run_upgrade())
    elif cmd == "downgrade":
        print("Downgrade result:", run_downgrade())
    elif cmd == "current":
        print("Current revision:", get_current_revision())
    elif cmd == "history":
        for m in load_migration_modules():
            print(f"{m.down_revision or '<base>'} -> {m.revision}")
    else:
        print(f"Unknown command: {cmd}. Use upgrade|downgrade|current|history|dump-pg-ddl.")
        sys.exit(2)
