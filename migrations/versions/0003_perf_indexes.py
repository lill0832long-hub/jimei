"""全链路性能优化复合索引迁移（消除 12 处全表扫描与临时排序 B-Tree）

Revision ID: 0003_perf_indexes
Revises: 0002_user_registration_and_sms
Create Date: 2026-12-02
"""
from sqlalchemy import inspect, text

revision = "0003_perf_indexes"
down_revision = "0002_user_registration_and_sms"
branch_labels = None
depends_on = None

_PERF_INDEX_SPECS = [
    ("documents", "idx_documents_ledger_status", ("ledger_id", "review_status"), "CREATE INDEX IF NOT EXISTS idx_documents_ledger_status ON documents(ledger_id, review_status)"),
    ("documents", "idx_documents_ledger_cp", ("ledger_id", "counterparty_id"), "CREATE INDEX IF NOT EXISTS idx_documents_ledger_cp ON documents(ledger_id, counterparty_id)"),
    ("bank_statements", "idx_bank_stmt_acct_match", ("bank_account_id", "is_matched", "statement_date"), "CREATE INDEX IF NOT EXISTS idx_bank_stmt_acct_match ON bank_statements(bank_account_id, is_matched, statement_date)"),
    ("invoices", "idx_invoices_ledger_no", ("ledger_id", "invoice_no"), "CREATE INDEX IF NOT EXISTS idx_invoices_ledger_no ON invoices(ledger_id, invoice_no)"),
    ("invoices", "idx_invoices_ledger_type", ("ledger_id", "invoice_type"), "CREATE INDEX IF NOT EXISTS idx_invoices_ledger_type ON invoices(ledger_id, invoice_type)"),
    ("auxiliary_categories", "idx_aux_ledger_type_name", ("ledger_id", "aux_type", "name"), "CREATE INDEX IF NOT EXISTS idx_aux_ledger_type_name ON auxiliary_categories(ledger_id, aux_type, name)"),
    ("closing_entries", "idx_closing_ledger_period", ("ledger_id", "period"), "CREATE INDEX IF NOT EXISTS idx_closing_ledger_period ON closing_entries(ledger_id, period)"),
    ("bank_accounts", "idx_bank_acct_ledger_active", ("ledger_id", "is_active"), "CREATE INDEX IF NOT EXISTS idx_bank_acct_ledger_active ON bank_accounts(ledger_id, is_active)"),
    ("portal_messages", "idx_portal_msg_ticket_id", ("ticket_id", "id"), "CREATE INDEX IF NOT EXISTS idx_portal_msg_ticket_id ON portal_messages(ticket_id, id)"),
    ("opening_balances", "idx_ob_ledger_year_code_month", ("ledger_id", "year", "account_code", "month"), "CREATE INDEX IF NOT EXISTS idx_ob_ledger_year_code_month ON opening_balances(ledger_id, year, account_code, month)"),
    ("fixed_assets", "idx_fixed_assets_ledger_code", ("ledger_id", "asset_code"), "CREATE INDEX IF NOT EXISTS idx_fixed_assets_ledger_code ON fixed_assets(ledger_id, asset_code)"),
    ("fixed_assets", "idx_fixed_assets_ledger_status", ("ledger_id", "status"), "CREATE INDEX IF NOT EXISTS idx_fixed_assets_ledger_status ON fixed_assets(ledger_id, status)"),
]


def upgrade(bind=None) -> dict:
    import app.models  # noqa: F401
    from app.models.base import Base

    if bind is None:
        from alembic import op
        bind = op.get_bind()

    Base.metadata.create_all(bind=bind, checkfirst=True)
    insp = inspect(bind)
    existing_tables = set(insp.get_table_names())
    created_indexes: list[str] = []
    cols_cache: dict[str, set[str]] = {}

    for tbl_name, idx_name, req_cols, ddl in _PERF_INDEX_SPECS:
        if tbl_name not in existing_tables:
            continue
        if tbl_name not in cols_cache:
            cols_cache[tbl_name] = {c["name"] for c in insp.get_columns(tbl_name)}
        if not set(req_cols).issubset(cols_cache[tbl_name]):
            continue
        existing_idx = {ix["name"] for ix in insp.get_indexes(tbl_name)}
        if idx_name not in existing_idx:
            bind.execute(text(ddl))
            created_indexes.append(idx_name)

    return {"revision": revision, "added_columns": [], "created_indexes": created_indexes}


def downgrade(bind=None) -> dict:
    if bind is None:
        from alembic import op
        bind = op.get_bind()

    insp = inspect(bind)
    existing_tables = set(insp.get_table_names())
    dropped_indexes: list[str] = []

    for tbl_name, idx_name, _req_cols, _ddl in _PERF_INDEX_SPECS:
        if tbl_name not in existing_tables:
            continue
        existing_idx = {ix["name"] for ix in insp.get_indexes(tbl_name)}
        if idx_name in existing_idx:
            bind.execute(text(f"DROP INDEX IF EXISTS {idx_name}"))
            dropped_indexes.append(idx_name)

    return {"revision": revision, "dropped_tables": [], "dropped_indexes": dropped_indexes}
