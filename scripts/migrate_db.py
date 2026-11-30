"""Nivo V5.1 跨引擎数据库迁移与 PostgreSQL DDL 导出工具

用法：
  1) 升级当前配置的数据库（SQLite 或 DATABASE_URL 指向的 PostgreSQL）：
     python scripts/migrate_db.py upgrade
  2) 导出标准 PostgreSQL 建表 DDL（用于切换至 PostgreSQL 或对接 Alembic）：
     python scripts/migrate_db.py dump-pg-ddl
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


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


def run_upgrade(db_path: str = None) -> dict:
    from app.models.schema_upgrade import ensure_customer_backend_schema
    return ensure_customer_backend_schema(db_path=db_path)


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "upgrade"
    if cmd == "dump-pg-ddl":
        print(dump_postgres_ddl())
    elif cmd == "upgrade":
        res = run_upgrade()
        print("Migration complete:", res)
    else:
        print(f"Unknown command: {cmd}. Use 'upgrade' or 'dump-pg-ddl'.")
        sys.exit(2)
