"""报表中心 — 统一财务三大报表 + 试算平衡（Excel 风格多标签页）"""
from nicegui import ui
from app.components.state import state
from app.components.ui_helpers import refresh_main, ensure_user_ledger_id


_REPORT_TABS = [
    ("balance_sheet",    "资产负债表", "account_balance",  "反映资产 / 负债 / 权益"),
    ("income_statement", "利润表",     "trending_up",      "反映本期与本年经营成果"),
    ("cash_flow",        "现金流量表", "swap_horiz",       "直接法 / 间接法与现金流分类"),
    ("trial_balance",    "试算平衡表", "grid_on",          "检验期初 / 本期 / 期末借贷平衡"),
]


def render_reports_center():
    """报表中心 — 资产负债表 / 利润表 / 现金流量表 / 试算平衡表 一站式工作台"""
    lid = ensure_user_ledger_id()
    if not lid:
        _user = state.current_user if isinstance(state.current_user, dict) else None
        with ui.card().classes("w-full max-w-md mx-auto mt-16"):
            with ui.column().classes("items-center gap-4 p-8"):
                if _user and _user.get("role") != "admin":
                    ui.icon("lock", size="48px").classes("text-warning")
                    ui.label("当前账号未绑定账套").classes("text-h6 text-grey-7")
                else:
                    ui.icon("account_balance", size="48px").classes("text-grey-5")
                    ui.label("请先创建账套").classes("text-h6 text-grey-7")
        return

    hub_tabs = getattr(state, "_hub_tabs", None)
    if hub_tabs is None:
        state._hub_tabs = {}
        hub_tabs = state._hub_tabs
    valid_keys = {k for k, _, _, _ in _REPORT_TABS}
    active_tab = hub_tabs.get("reports_center", "balance_sheet")
    if active_tab not in valid_keys:
        active_tab = "balance_sheet"

    # 顶部工具栏
    with ui.row().classes("items-center gap-3 w-full reports-toolbar"):
        ui.icon("assessment", size="28px").classes("text-primary")
        ui.label("财务报表中心").classes("text-h6 text-weight-bold")
        ui.space()
        with ui.row().classes("items-center gap-2"):
            def _on_period_change():
                state.selected_year = int(year_sel.value)
                state.selected_month = int(month_sel.value)
                state._dashboard_cache = None
                refresh_main()

            year_sel = ui.select(
                {str(y): str(y) + "年" for y in range(2020, 2031)},
                value=str(state.selected_year), label="年度",
                on_change=lambda e: _on_period_change()
            ).props("outlined dense").style("min-width: 132px;")
            month_sel = ui.select(
                {str(m): str(m) + "月" for m in range(1, 13)},
                value=str(state.selected_month), label="月份",
                on_change=lambda e: _on_period_change()
            ).props("outlined dense").style("min-width: 100px;")
            ui.button("刷新", icon="refresh", color="primary",
                      on_click=lambda: refresh_main()).props("dense no-caps")

    # 4 合 1 财报标签页
    with ui.tabs(
        value=active_tab,
        on_change=lambda e: state._hub_tabs.__setitem__("reports_center", e.value),
    ).classes("w-full reports-tabs") as tabs:
        for key, label, icon, _ in _REPORT_TABS:
            ui.tab(key, label=label, icon=icon).props("no-caps")

    with ui.tab_panels(tabs, value=active_tab).classes("w-full reports-tab-panels"):
        for key, _, _, _ in _REPORT_TABS:
            with ui.tab_panel(key).classes("reports-tab-panel"):
                _render_report_content(key)


def _render_report_content(report):
    """渲染指定财务报表"""
    if report == "balance_sheet":
        from app.pages.reports_balance_sheet import render_balance_sheet
        render_balance_sheet()
    elif report == "income_statement":
        from app.pages.reports_income_statement import render_income_statement
        render_income_statement()
    elif report == "cash_flow":
        from app.pages.cash_flow_statement import render_cash_flow_statement
        render_cash_flow_statement()
    elif report == "trial_balance":
        from app.pages.trial_balance import render_trial_balance
        render_trial_balance()
    else:
        ui.label("报表开发中...").style("color:var(--c-text-muted)")


def _refresh_report():
    """刷新当前报表"""
    refresh_main()
