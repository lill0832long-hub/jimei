"""Nivo V5.1 客户系统后端（Phase 1 + Phase 2 + 安全加固）版本化迁移脚本

Revision ID: 0001_customer_backend_p1_p2
Revises: None
Create Date: 2026-11-30
"""
from sqlalchemy import inspect, text

revision = "0001_customer_backend_p1_p2"
down_revision = None
branch_labels = None
depends_on = None

_NEW_TABLES = (
    "counterparties",
    "ar_ap_bills",
    "ar_ap_settlements",
    "portal_tickets",
    "portal_messages",
    "portal_statement_confirmations",
    "api_idempotency_records",
    "revoked_tokens",
)

_EXT_COLUMNS = {
    "invoices": [
        ("counterparty_id", "INTEGER"),
    ],
    "users": [
        ("counterparty_id", "INTEGER"),
        ("display_name", "TEXT"),
        ("phone", "TEXT"),
        ("token_version", "INTEGER DEFAULT 1"),
    ],
    "documents": [
        ("counterparty_id", "INTEGER"),
        ("doc_category", "TEXT DEFAULT 'other'"),
        ("review_status", "TEXT DEFAULT 'pending'"),
        ("uploaded_by", "INTEGER"),
        ("linked_voucher_no", "TEXT"),
        ("client_note", "TEXT"),
        ("review_note", "TEXT"),
        ("reviewed_by", "INTEGER"),
        ("reviewed_at", "TEXT"),
    ],
}


def upgrade(bind=None) -> dict:
    """幂等升级至 0001_customer_backend_p1_p2（兼容 SQLite 与 PostgreSQL，也支持 Alembic op 调用）。"""
    import app.models  # noqa: F401
    from app.models.base import Base

    if bind is None:
        from alembic import op
        bind = op.get_bind()

    Base.metadata.create_all(bind=bind, checkfirst=True)

    insp = inspect(bind)
    existing_tables = set(insp.get_table_names())
    added_columns: list[str] = []

    for tbl, cols in _EXT_COLUMNS.items():
        if tbl not in existing_tables:
            continue
        existing_cols = {c["name"] for c in insp.get_columns(tbl)}
        for col_name, col_ddl in cols:
            if col_name not in existing_cols:
                bind.execute(text(f"ALTER TABLE {tbl} ADD COLUMN {col_name} {col_ddl}"))
                added_columns.append(f"{tbl}.{col_name}")

    return {"revision": revision, "added_columns": added_columns}


def downgrade(bind=None) -> dict:
    """回滚新增的 8 张客户后端表（保留既有财务主表与数据不损毁）。"""
    if bind is None:
        from alembic import op
        bind = op.get_bind()

    insp = inspect(bind)
    existing_tables = set(insp.get_table_names())
    dropped: list[str] = []
    # 按外键依赖逆序安全删除
    drop_order = [
        "revoked_tokens",
        "api_idempotency_records",
        "portal_statement_confirmations",
        "portal_messages",
        "portal_tickets",
        "ar_ap_settlements",
        "ar_ap_bills",
        "counterparties",
    ]
    for tbl in drop_order:
        if tbl in existing_tables:
            bind.execute(text(f"DROP TABLE IF EXISTS {tbl}"))
            dropped.append(tbl)
    return {"revision": revision, "dropped_tables": dropped}
