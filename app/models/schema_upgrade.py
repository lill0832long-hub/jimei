"""幂等数据库结构平滑升级（确保生产库无损创建新表并补齐可空扩展列）"""
import logging
from typing import Optional
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from app.models.base import Base, engine as default_engine
from app.services._utils import run_async

logger = logging.getLogger(__name__)

_COLUMN_MIGRATIONS = {
    "invoices": [
        ("counterparty_id", "INTEGER"),
    ],
    "users": [
        ("counterparty_id", "INTEGER"),
        ("display_name", "TEXT"),
        ("phone", "TEXT"),
        ("token_version", "INTEGER DEFAULT 1"),
        ("account_mode", "TEXT DEFAULT 'single'"),
    ],
    "vouchers": [
        ("created_by", "INTEGER"),
    ],
    "voucher_templates": [
        ("category", "TEXT DEFAULT 'general'"),
        ("is_system", "INTEGER DEFAULT 0"),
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


_INDEX_MIGRATIONS = [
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
    # Round 2 消除残余过滤扫描与临时 B-Tree 排序/分组索引
    ("users", "idx_users_ledger_role_id", ("ledger_id", "role", "id"), "CREATE INDEX IF NOT EXISTS idx_users_ledger_role_id ON users(ledger_id, role, id DESC)"),
    ("fa_changes", "idx_fa_changes_asset_type", ("asset_id", "change_type"), "CREATE INDEX IF NOT EXISTS idx_fa_changes_asset_type ON fa_changes(asset_id, change_type)"),
    ("ar_ap_bills", "idx_arap_bill_ledger_date_id", ("ledger_id", "bill_date", "id"), "CREATE INDEX IF NOT EXISTS idx_arap_bill_ledger_date_id ON ar_ap_bills(ledger_id, bill_date DESC, id DESC)"),
    ("ar_ap_bills", "idx_arap_bill_ledger_cp_date_id", ("ledger_id", "counterparty_id", "bill_date", "id"), "CREATE INDEX IF NOT EXISTS idx_arap_bill_ledger_cp_date_id ON ar_ap_bills(ledger_id, counterparty_id, bill_date DESC, id DESC)"),
    ("ar_ap_bills", "idx_arap_bill_ledger_type_date_id", ("ledger_id", "bill_type", "bill_date", "id"), "CREATE INDEX IF NOT EXISTS idx_arap_bill_ledger_type_date_id ON ar_ap_bills(ledger_id, bill_type, bill_date DESC, id DESC)"),
    ("ar_ap_bills", "idx_arap_bill_over_credit", ("ledger_id", "counterparty_id", "bill_type", "status", "remaining_amount_fen"), "CREATE INDEX IF NOT EXISTS idx_arap_bill_over_credit ON ar_ap_bills(ledger_id, counterparty_id, bill_type, status, remaining_amount_fen)"),
    ("ar_ap_settlements", "idx_arap_settlement_bill_date_id", ("bill_id", "settlement_date", "id"), "CREATE INDEX IF NOT EXISTS idx_arap_settlement_bill_date_id ON ar_ap_settlements(bill_id, settlement_date, id)"),
    ("portal_tickets", "idx_portal_ticket_ledger_id", ("ledger_id", "id"), "CREATE INDEX IF NOT EXISTS idx_portal_ticket_ledger_id ON portal_tickets(ledger_id, id DESC)"),
    ("portal_tickets", "idx_portal_ticket_ledger_cp_id", ("ledger_id", "counterparty_id", "id"), "CREATE INDEX IF NOT EXISTS idx_portal_ticket_ledger_cp_id ON portal_tickets(ledger_id, counterparty_id, id DESC)"),
    ("portal_registration_requests", "idx_portal_reg_ledger_id", ("ledger_id", "id"), "CREATE INDEX IF NOT EXISTS idx_portal_reg_ledger_id ON portal_registration_requests(ledger_id, id DESC)"),
    ("counterparties", "idx_cp_ledger_active_code_id", ("ledger_id", "is_active", "code", "id"), "CREATE INDEX IF NOT EXISTS idx_cp_ledger_active_code_id ON counterparties(ledger_id, is_active, code, id)"),
    ("user_ledgers", "idx_user_ledgers_user", ("user_id",), "CREATE INDEX IF NOT EXISTS idx_user_ledgers_user ON user_ledgers(user_id)"),
    ("user_ledgers", "idx_user_ledgers_ledger", ("ledger_id",), "CREATE INDEX IF NOT EXISTS idx_user_ledgers_ledger ON user_ledgers(ledger_id)"),
    ("tenant_entitlements", "idx_tenant_entitlements_owner", ("owner_user_id",), "CREATE INDEX IF NOT EXISTS idx_tenant_entitlements_owner ON tenant_entitlements(owner_user_id)"),
    ("license_keys", "idx_license_keys_hash", ("code_hash",), "CREATE INDEX IF NOT EXISTS idx_license_keys_hash ON license_keys(code_hash)"),
    ("license_keys", "idx_license_keys_status", ("status",), "CREATE INDEX IF NOT EXISTS idx_license_keys_status ON license_keys(status)"),
]


async def _ensure_schema_async(db_path: Optional[str] = None) -> dict:
    """异步幂等校验并补齐缺失的数据表、扩展列与复合性能索引，返回新增列与索引清单。"""
    # 导入全部模型确保 Base.metadata 完整注册
    import app.models  # noqa: F401

    added_columns: list[str] = []
    added_indexes: list[str] = []
    temp_engine = None
    target_engine = default_engine
    if db_path:
        clean_path = str(db_path).replace("\\", "/")
        temp_engine = create_async_engine(
            f"sqlite+aiosqlite:///{clean_path}",
            echo=False,
            connect_args={"check_same_thread": False},
        )
        target_engine = temp_engine

    try:
        async with target_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            dialect_name = conn.dialect.name
            if dialect_name == "sqlite":
                for table_name, columns in _COLUMN_MIGRATIONS.items():
                    res = await conn.execute(text(f"PRAGMA table_info({table_name})"))
                    existing_cols = {row[1] for row in res.fetchall()}
                    if not existing_cols:
                        continue
                    for col_name, col_ddl in columns:
                        if col_name not in existing_cols:
                            logger.info("Adding column %s.%s (%s)", table_name, col_name, col_ddl)
                            await conn.execute(
                                text(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_ddl}")
                            )
                            added_columns.append(f"{table_name}.{col_name}")

                tbl_rows = await conn.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))
                existing_tables = {row[0] for row in tbl_rows.fetchall()}
                idx_rows = await conn.execute(text("SELECT name FROM sqlite_master WHERE type='index'"))
                existing_indexes = {row[0] for row in idx_rows.fetchall()}
                cols_cache: dict[str, set[str]] = {}
                for tbl_name, idx_name, req_cols, ddl in _INDEX_MIGRATIONS:
                    if tbl_name not in existing_tables or idx_name in existing_indexes:
                        continue
                    if tbl_name not in cols_cache:
                        c_res = await conn.execute(text(f"PRAGMA table_info({tbl_name})"))
                        cols_cache[tbl_name] = {row[1] for row in c_res.fetchall()}
                    if not set(req_cols).issubset(cols_cache[tbl_name]):
                        continue
                    logger.info("Creating perf index %s on %s", idx_name, tbl_name)
                    await conn.execute(text(ddl))
                    added_indexes.append(idx_name)

            # 幂等回填存量 users.ledger_id 至多账套关联表 user_ledgers（兼容老库缺列、SQLite 与 PostgreSQL）
            can_backfill = True
            if dialect_name == "sqlite":
                u_cols = cols_cache.get("users")
                if u_cols is None and "users" in existing_tables:
                    u_res = await conn.execute(text("PRAGMA table_info(users)"))
                    u_cols = {row[1] for row in u_res.fetchall()}
                can_backfill = (
                    {"users", "ledgers", "user_ledgers"}.issubset(existing_tables)
                    and bool(u_cols)
                    and {"id", "ledger_id", "role"}.issubset(u_cols)
                )
            if can_backfill:
                await conn.execute(
                    text(
                        "INSERT INTO user_ledgers (user_id, ledger_id, role_in_ledger, is_default) "
                        "SELECT u.id, u.ledger_id, u.role, 1 "
                        "FROM users u "
                        "INNER JOIN ledgers l ON l.id = u.ledger_id "
                        "WHERE u.ledger_id IS NOT NULL "
                        "  AND NOT EXISTS ("
                        "      SELECT 1 FROM user_ledgers ul "
                        "      WHERE ul.user_id = u.id AND ul.ledger_id = u.ledger_id"
                        "  )"
                    )
                )
    finally:
        if temp_engine is not None:
            await temp_engine.dispose()

    return {"added_columns": added_columns, "added_indexes": added_indexes}


def ensure_customer_backend_schema(db_path: Optional[str] = None) -> dict:
    """同步入口：在 app.py 启动时调用，幂等创建往来/应收应付新表与预留列。"""
    return run_async(_ensure_schema_async(db_path=db_path))
