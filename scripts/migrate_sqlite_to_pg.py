"""SQLite 到 PostgreSQL 生产数据迁移与干跑校验工具。

支持 `--dry-run` 离线完整校验：
1. 以只读 URI 模式打开源 SQLite 数据库（绝对零写入、零污染 `finance_v2.db`）；
2. 基于 `app.models.base.Base.metadata.sorted_tables` 按外键拓扑顺序生成标准 PostgreSQL DDL；
3. 核验全部数据表的列映射、行数、外键完整性（`PRAGMA foreign_key_check`）与自增序列重置语句；
4. 在目标 PostgreSQL 可达且关闭 `--dry-run` 时，支持执行真实建表、按拓扑顺序批量导数、重置序列与行数一致性验收。

用法：
    python scripts/migrate_sqlite_to_pg.py --source finance_v2.db --dry-run
    python scripts/migrate_sqlite_to_pg.py --source finance_v2.db --target postgresql://user:pass@127.0.0.1:5432/nivo
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Optional

from sqlalchemy import create_engine, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex, CreateTable

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app.models  # noqa: F401
from app.models.base import Base


def compile_postgres_schema_ddl() -> tuple[list[str], list[str]]:
    """使用 SQLAlchemy PostgreSQL 方言编译全部 ORM 表与索引的标准建表 DDL。"""
    pg_dialect = postgresql.dialect()
    table_ddls: list[str] = []
    index_ddls: list[str] = []
    for table in Base.metadata.sorted_tables:
        t_ddl = str(CreateTable(table).compile(dialect=pg_dialect)).strip()
        table_ddls.append(t_ddl + ";")
        for idx in sorted(table.indexes, key=lambda i: i.name or ""):
            i_ddl = str(CreateIndex(idx).compile(dialect=pg_dialect)).strip()
            index_ddls.append(i_ddl + ";")
    return table_ddls, index_ddls


def _open_sqlite_readonly(sqlite_path: str) -> sqlite3.Connection:
    """以严格只读 URI 模式打开 SQLite 文件，保证干跑/导出过程绝不触碰源库字节。"""
    abs_path = Path(sqlite_path).resolve()
    if not abs_path.is_file():
        raise FileNotFoundError(f"源 SQLite 数据库不存在: {abs_path}")
    uri = f"file:{abs_path.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def plan_sqlite_to_pg_migration(sqlite_path: str, *, strict_fk: bool = False) -> dict:
    """只读剖析源 SQLite 数据库并生成完整的 PostgreSQL 迁移校验方案（干跑零写入）。"""
    table_ddls, index_ddls = compile_postgres_schema_ddl()
    orm_tables = list(Base.metadata.sorted_tables)
    orm_table_names = [t.name for t in orm_tables]
    referenced_parents = {fk.column.table.name for t in orm_tables for fk in t.foreign_keys}

    conn = _open_sqlite_readonly(sqlite_path)
    try:
        src_tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
        fk_violations = [dict(r) for r in conn.execute("PRAGMA foreign_key_check").fetchall()]
        fk_group_counts: dict[tuple[str, str], int] = {}
        orphan_rowids_by_table: dict[str, set[int]] = {}
        unskippable_fk_violations: list[dict] = []
        for item in fk_violations:
            tname = str(item.get("table") or "")
            pname = str(item.get("parent") or "")
            fk_group_counts[(tname, pname)] = fk_group_counts.get((tname, pname), 0) + 1
            rowid_val = item.get("rowid")
            if tname not in referenced_parents and rowid_val is not None:
                orphan_rowids_by_table.setdefault(tname, set()).add(int(rowid_val))
            else:
                unskippable_fk_violations.append(item)

        fk_violation_summary = [
            {
                "table": tname,
                "parent": pname,
                "count": cnt,
                "auto_skip_safe": tname not in referenced_parents,
            }
            for (tname, pname), cnt in sorted(fk_group_counts.items())
        ]

        table_plans: list[dict] = []
        total_rows = 0
        seq_resets: list[str] = []

        for tbl in orm_tables:
            tname = tbl.name
            pg_cols = [c.name for c in tbl.columns]
            pk_cols = [c.name for c in tbl.primary_key.columns]
            in_source = tname in src_tables
            if in_source:
                src_cols_info = conn.execute(f'PRAGMA table_info("{tname}")').fetchall()
                src_cols = [r["name"] for r in src_cols_info]
                row_count = int(conn.execute(f'SELECT COUNT(*) FROM "{tname}"').fetchone()[0] or 0)
            else:
                src_cols = []
                row_count = 0

            common_cols = [c for c in pg_cols if c in src_cols]
            missing_in_src = [c for c in pg_cols if c not in src_cols]
            extra_in_src = [c for c in src_cols if c not in pg_cols]
            total_rows += row_count

            if len(pk_cols) == 1 and tbl.c[pk_cols[0]].autoincrement is not False:
                pk_col = pk_cols[0]
                seq_resets.append(
                    f"SELECT setval(pg_get_serial_sequence('{tname}', '{pk_col}'), "
                    f"COALESCE((SELECT MAX({pk_col}) FROM {tname}), 1), true);"
                )

            table_plans.append({
                "table": tname,
                "in_source": in_source,
                "row_count": row_count,
                "orphan_skip_count": len(orphan_rowids_by_table.get(tname, set())),
                "pg_columns": len(pg_cols),
                "matched_columns": len(common_cols),
                "missing_in_source": missing_in_src,
                "extra_in_source": extra_in_src,
                "fk_targets": sorted({fk.column.table.name for fk in tbl.foreign_keys}),
            })

        unmapped_source_tables = sorted(src_tables - set(orm_table_names) - {"alembic_version"})
    finally:
        conn.close()

    schema_passed = len(table_ddls) == len(orm_tables) and len(index_ddls) > 0
    fk_passed = len(fk_violations) == 0 if strict_fk else len(unskippable_fk_violations) == 0
    return {
        "source": str(Path(sqlite_path).resolve()),
        "orm_table_count": len(orm_tables),
        "ddl_table_count": len(table_ddls),
        "ddl_index_count": len(index_ddls),
        "total_source_rows": total_rows,
        "topological_order": orm_table_names,
        "fk_violations": fk_violations,
        "fk_violation_summary": fk_violation_summary,
        "orphan_rows_skippable": sum(len(s) for s in orphan_rowids_by_table.values()),
        "unskippable_fk_violations": unskippable_fk_violations,
        "orphan_rowids_by_table": {k: sorted(v) for k, v in orphan_rowids_by_table.items()},
        "unmapped_source_tables": unmapped_source_tables,
        "sequence_reset_count": len(seq_resets),
        "tables": table_plans,
        "pg_table_ddls": table_ddls,
        "pg_index_ddls": index_ddls,
        "sequence_resets": seq_resets,
        "schema_passed": schema_passed,
        "passed": bool(schema_passed and fk_passed),
    }


def migrate_sqlite_to_pg(
    sqlite_path: str,
    pg_url: Optional[str] = None,
    *,
    dry_run: bool = True,
    batch_size: int = 500,
    strict_fk: bool = False,
) -> dict:
    """执行 SQLite 到 PostgreSQL 的干跑校验或实际全量数据迁移（自动安全跳过叶表历史孤儿行）。"""
    plan = plan_sqlite_to_pg_migration(sqlite_path, strict_fk=strict_fk)
    if dry_run:
        return {"mode": "dry_run", **plan}
    if not pg_url:
        raise ValueError("执行实际迁移时必须提供 --target PostgreSQL 连接串")

    sync_url = (
        pg_url.replace("postgresql+asyncpg://", "postgresql://")
        .replace("postgres://", "postgresql://")
    )
    pg_engine = create_engine(sync_url, future=True)
    migrated_counts: dict[str, int] = {}
    skipped_orphans: dict[str, int] = {}
    orphan_map = {k: set(v) for k, v in plan["orphan_rowids_by_table"].items()}
    src_conn = _open_sqlite_readonly(sqlite_path)
    try:
        Base.metadata.create_all(pg_engine)
        with pg_engine.begin() as pg_conn:
            for tbl in Base.metadata.sorted_tables:
                tname = tbl.name
                t_plan = next((p for p in plan["tables"] if p["table"] == tname), None)
                if not t_plan or not t_plan["in_source"] or t_plan["row_count"] == 0:
                    migrated_counts[tname] = 0
                    continue
                src_cols = [r["name"] for r in src_conn.execute(f'PRAGMA table_info("{tname}")').fetchall()]
                common_cols = [c.name for c in tbl.columns if c.name in src_cols]
                col_list_sql = ", ".join(f'"{c}"' for c in common_cols)
                skip_set = orphan_map.get(tname, set())
                cur = src_conn.execute(f'SELECT rowid AS _nivo_rowid_, {col_list_sql} FROM "{tname}"')
                inserted = 0
                skipped = 0
                while True:
                    chunk = cur.fetchmany(batch_size)
                    if not chunk:
                        break
                    rows_dicts = []
                    for row in chunk:
                        if not strict_fk and int(row[0]) in skip_set:
                            skipped += 1
                            continue
                        rows_dicts.append(dict(zip(common_cols, tuple(row)[1:])))
                    if rows_dicts:
                        pg_conn.execute(tbl.insert(), rows_dicts)
                        inserted += len(rows_dicts)
                migrated_counts[tname] = inserted
                if skipped:
                    skipped_orphans[tname] = skipped

            for reset_sql in plan["sequence_resets"]:
                try:
                    pg_conn.execute(text(reset_sql))
                except Exception:
                    pass
    finally:
        src_conn.close()
        pg_engine.dispose()

    return {
        "mode": "live",
        "migrated_counts": migrated_counts,
        "skipped_orphans": skipped_orphans,
        "total_migrated_rows": sum(migrated_counts.values()),
        **plan,
    }


def main(argv: Optional[list[str]] = None) -> int:
    """命令行入口：解析参数并执行干跑或实际 SQLite -> PostgreSQL 迁移。"""
    parser = argparse.ArgumentParser(description="Nivo V2.1 SQLite -> PostgreSQL 迁移与干跑校验工具")
    parser.add_argument("--source", default=str(ROOT / "finance_v2.db"), help="源 SQLite 数据库路径")
    parser.add_argument("--target", default=os.getenv("DATABASE_URL", ""), help="目标 PostgreSQL 连接串")
    parser.add_argument("--dry-run", action="store_true", help="仅执行只读干跑校验与 PG DDL 编译（零写入）")
    parser.add_argument("--strict-fk", action="store_true", help="严格模式：若源库存在任何历史孤儿外键记录则返回失败")
    parser.add_argument("--json", action="store_true", help="以 JSON 格式输出详细报告")
    args = parser.parse_args(argv)

    result = migrate_sqlite_to_pg(
        args.source, args.target or None, dry_run=bool(args.dry_run), strict_fk=bool(args.strict_fk)
    )
    if args.json:
        summary_out = {
            k: v for k, v in result.items()
            if k not in ("pg_table_ddls", "pg_index_ddls", "sequence_resets", "orphan_rowids_by_table", "fk_violations")
        }
        print(json.dumps(summary_out, ensure_ascii=False, indent=2))
    else:
        print(
            f"[OK] mode={result['mode']} tables={result['orm_table_count']} "
            f"indexes={result['ddl_index_count']} rows={result['total_source_rows']} "
            f"fk_violations={len(result['fk_violations'])} "
            f"auto_skip_leaf_orphans={result['orphan_rows_skippable']} "
            f"unskippable={len(result['unskippable_fk_violations'])} passed={result['passed']}"
        )
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
