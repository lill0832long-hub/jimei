"""出纳管理"""
from nicegui import ui
from app.components.ui_components import SectionHeader
from app.components.state import state
from app.components.ui_helpers import show_toast
from app.services import AccountService
from app.utils.error_messages import friendly_error


def _cash_report_rows(ledger_id, start_date, end_date):
    """查询并格式化指定日期区间内的资金账户收支报表行。"""
    return [{
        **row,
        "opening_balance": f"¥{int(row['opening_balance'] or 0) / 100:,.2f}",
        "income": f"¥{int(row['income'] or 0) / 100:,.2f}",
        "expense": f"¥{int(row['expense'] or 0) / 100:,.2f}",
        "closing_balance": f"¥{int(row['closing_balance'] or 0) / 100:,.2f}",
    } for row in AccountService.get_cash_report(
        ledger_id,
        start_date=start_date,
        end_date=end_date,
    )]


def _refresh_cash_report(ledger_id, start_date, end_date, table):
    """按起止日期校验并刷新出纳日记账与资金报表数据。"""
    s = (start_date or "").strip()
    e = (end_date or "").strip()
    if s and e and s > e:
        show_toast("开始日期不能晚于结束日期", "warning")
        return
    try:
        table.rows = _cash_report_rows(ledger_id, s, e)
        table.update()
        show_toast("资金报表已更新", "success")
    except Exception as exc:
        show_toast(friendly_error(exc, "查询资金报表"), "error")


def render_cash_report_panel(lid):
    """独立渲染资金报表卡片（供「出纳与对账」Tab 2 复用）"""
    start_date = f"{state.selected_year}-{state.selected_month:02d}-01"
    if state.selected_month == 12:
        end_date = f"{state.selected_year}-12-31"
    else:
        from datetime import date, timedelta
        next_month = date(state.selected_year, state.selected_month + 1, 1)
        end_date = (next_month - timedelta(days=1)).isoformat()

    with ui.card().classes("w-full report-card"):
        with ui.card_section().classes("py-2.5 px-4 border-b border-grey-2"):
            SectionHeader("资金报表", icon="account_balance")
        with ui.card_section().classes("py-2 px-4"):
            with ui.row().classes("items-center gap-2 flex-wrap"):
                report_start = ui.input("开始日期", value=start_date).props("outlined dense type=date").classes("w-40")
                report_end = ui.input("结束日期", value=end_date).props("outlined dense type=date").classes("w-40")
                ui.button("查询", icon="search", color="primary", on_click=lambda: _refresh_cash_report(
                    lid,
                    report_start.value,
                    report_end.value,
                    cash_table,
                )).props("dense")
        cash_columns = [
            {"name": "account_no", "label": "编码", "field": "account_no", "align": "left"},
            {"name": "bank_name", "label": "账户", "field": "bank_name", "align": "left"},
            {"name": "opening_balance", "label": "期初余额", "field": "opening_balance", "align": "right"},
            {"name": "income", "label": "收入总额", "field": "income", "align": "right"},
            {"name": "expense", "label": "支出总额", "field": "expense", "align": "right"},
            {"name": "closing_balance", "label": "期末余额", "field": "closing_balance", "align": "right"},
            {"name": "income_count", "label": "收入笔数", "field": "income_count", "align": "right"},
            {"name": "expense_count", "label": "支出笔数", "field": "expense_count", "align": "right"},
        ]
        cash_table = ui.table(
            columns=cash_columns,
            rows=_cash_report_rows(lid, start_date, end_date),
            row_key="account_id",
            pagination={"rowsPerPage": 20},
        ).classes("w-full text-sm")


def render_cashier():
    """出纳与银行对账统一工作台（兼容旧路由）"""
    from app.pages.hubs import render_cashier_hub
    render_cashier_hub()

