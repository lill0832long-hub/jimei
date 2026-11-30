"""合并板块统一工作台编排器 — 将高度关联的零散页面整合为多 Tab 一体化工作台

合并清单（保留全部原有路由向后兼容）：
1. 凭证中心 (journal):      凭证列表 | 凭证录入 | 模板与定时
2. 发票与税务 (invoices):    发票台账 | 增值税管理
3. 账簿查询 (general_ledger): 总分类账 | 科目明细账 | 科目余额
4. 经营分析 (charts):        图表分析 | 期间对比
5. 出纳与对账 (cashier):     银行对账 | 资金报表
6. 数据中心 (import_export): 批量导入 | 数据导出
（报表中心在 reports_center.py 中 4 合 1，系统设置在 settings.py 中 5 合 1）
"""
from nicegui import ui

from app.components.state import state
from app.services import LedgerService


def _ensure_ledger():
    if not state.selected_ledger_id:
        ledgers = LedgerService.get_all()
        if ledgers:
            state.selected_ledger_id = ledgers[0]["id"]
    return state.selected_ledger_id


def _get_hub_tab(hub_key: str, default_tab: str, valid_tabs: set) -> str:
    hub_tabs = getattr(state, "_hub_tabs", None)
    if hub_tabs is None:
        state._hub_tabs = {}
        hub_tabs = state._hub_tabs
    val = hub_tabs.get(hub_key, default_tab)
    return val if val in valid_tabs else default_tab


def _set_hub_tab(hub_key: str, tab_key: str):
    if getattr(state, "_hub_tabs", None) is None:
        state._hub_tabs = {}
    state._hub_tabs[hub_key] = tab_key


def _render_hub_shell(hub_key: str, title: str, icon: str, tabs_spec: list):
    """通用多 Tab 合并工作台外壳（瑞士私行统一视觉）

    Args:
        tabs_spec: list of (tab_key, tab_label, tab_icon, render_fn)
    """
    lid = _ensure_ledger()
    if not lid:
        with ui.card().classes("w-full max-w-md mx-auto mt-16"):
            with ui.column().classes("items-center gap-4 p-8"):
                ui.icon("account_balance", size="48px").classes("text-grey-5")
                ui.label("请先创建账套").classes("text-h6 text-grey-7")
        return

    default_key = tabs_spec[0][0]
    valid_keys = {t[0] for t in tabs_spec}
    active_key = _get_hub_tab(hub_key, default_key, valid_keys)

    with ui.row().classes("items-center gap-2.5 w-full reports-toolbar mb-1"):
        ui.icon(icon, size="24px").classes("text-primary")
        ui.label(title).classes("text-h6 text-weight-bold")

    with ui.tabs(
        value=active_key,
        on_change=lambda e: _set_hub_tab(hub_key, e.value),
    ).classes("w-full reports-tabs") as tabs:
        for tkey, tlabel, ticon, _ in tabs_spec:
            ui.tab(tkey, label=tlabel, icon=ticon).props("no-caps")

    with ui.tab_panels(tabs, value=active_key).classes("w-full reports-tab-panels"):
        for tkey, _, _, render_fn in tabs_spec:
            with ui.tab_panel(tkey).classes("reports-tab-panel"):
                render_fn()


def render_voucher_hub():
    """凭证中心 = 凭证列表 + 凭证录入 + 模板与定时任务"""
    from app.pages.journal_list import render_journal
    from app.pages.journal_form import render_journal_form
    from app.pages.scheduled_vouchers import render_scheduled_vouchers

    _render_hub_shell(
        "journal",
        "凭证中心",
        "edit_note",
        [
            ("list", "凭证列表", "receipt_long", render_journal),
            ("entry", "凭证录入", "post_add", render_journal_form),
            ("templates", "模板与定时", "schedule_send", render_scheduled_vouchers),
        ],
    )


def render_invoice_tax_hub():
    """发票与税务 = 发票台账核验 + 增值税管理"""
    from app.pages.invoices import render_invoices
    from app.pages.tax import render_tax

    _render_hub_shell(
        "invoices",
        "发票与税务",
        "receipt",
        [
            ("invoices", "发票台账", "receipt_long", render_invoices),
            ("tax", "增值税管理", "percent", render_tax),
        ],
    )


def render_ledger_hub():
    """账簿查询 = 总分类账 + 科目明细账 + 科目余额表"""
    from app.pages.general_ledger import render_general_ledger
    from app.pages.account_ledger import render_account_ledger
    from app.pages.reports import render_accounts

    _render_hub_shell(
        "general_ledger",
        "账簿查询",
        "menu_book",
        [
            ("general", "总分类账", "account_balance", render_general_ledger),
            ("detail", "科目明细账", "table_chart", render_account_ledger),
            ("balance", "科目余额表", "summarize", render_accounts),
        ],
    )


def render_analysis_hub():
    """经营分析 = 图表分析 + 多期间对比"""
    from app.pages.charts import render_charts
    from app.pages.compare import render_compare

    _render_hub_shell(
        "charts",
        "经营分析",
        "bar_chart",
        [
            ("charts", "图表分析", "show_chart", render_charts),
            ("compare", "期间对比", "compare_arrows", render_compare),
        ],
    )


def render_cashier_hub():
    """出纳与对账 = 银行对账（流水/勾对/调节表/未达）+ 资金报表"""
    lid = _ensure_ledger()
    from app.pages.bank_reconciliation import render_bank_reconciliation
    from app.pages.cashier import render_cash_report_panel

    _render_hub_shell(
        "cashier",
        "出纳与对账",
        "point_of_sale",
        [
            ("reconcile", "银行对账", "sync_alt", render_bank_reconciliation),
            ("report", "资金报表", "account_balance_wallet", lambda: render_cash_report_panel(lid)),
        ],
    )


def render_data_hub():
    """数据中心 = 批量导入 + 数据导出"""
    from app.pages.import_export import render_import, render_export

    _render_hub_shell(
        "import_export",
        "数据中心",
        "import_export",
        [
            ("import", "批量导入", "cloud_upload", render_import),
            ("export", "数据导出", "cloud_download", render_export),
        ],
    )
