"""预算管理 P2-4"""
from nicegui import ui
from app.components.ui_components import SectionHeader, EmptyState
from app.components.state import state
from app.components.ui_helpers import show_toast, refresh_main, resolve_active_ledger_id
from app.services import AuthService, BudgetService, AccountService
from app.utils.error_messages import friendly_error


def render_budget():
    """预算管理主页面（按 RBAC 权限控制预算编制写操作）"""
    lid = resolve_active_ledger_id()
    if not lid:
        return
    can_manage_budget = AuthService.check_permission(state.current_user, "manage_budget", ledger_id=lid)

    year, month = state.selected_year, state.selected_month
    summary = BudgetService.get_summary(lid, year, month) or {}

    # ── 顶部：预算汇总卡片 ──
    with ui.element("div").classes("kpi-grid-4"):
        with ui.card():
            with ui.card_section().classes("py-3 px-4"):
                with ui.column().classes("items-center gap-1"):
                    ui.label("预算总额").classes("text-xs").style("color:var(--c-text-muted)")
                    ui.label(f"¥{summary.get('total_budget', 0):,.2f}").classes("text-xl font-bold").style("color:var(--c-primary)")

        with ui.card():
            with ui.card_section().classes("py-3 px-4"):
                with ui.column().classes("items-center gap-1"):
                    ui.label("实际支出").classes("text-xs").style("color:var(--c-text-muted)")
                    ui.label(f"¥{summary.get('total_actual', 0):,.2f}").classes("text-xl font-bold").style("color:var(--c-text-primary)")

        with ui.card():
            with ui.card_section().classes("py-3 px-4"):
                with ui.column().classes("items-center gap-1"):
                    ui.label("差异").classes("text-xs").style("color:var(--c-text-muted)")
                    var = summary.get('total_variance', 0)
                    ui.label(f"¥{var:,.2f}").classes("text-xl font-bold").style(
                        f"color:{'var(--c-danger)' if var > 0 else 'var(--c-success)'}"
                    )

        with ui.card():
            with ui.card_section().classes("py-3 px-4"):
                with ui.column().classes("items-center gap-1"):
                    ui.label("超预算科目").classes("text-xs").style("color:var(--c-text-muted)")
                    ui.label(f"{summary.get('over_budget_count', 0)} / {summary.get('item_count', 0)}").classes("text-xl font-bold").style(
                        f"color:{'var(--c-danger)' if summary.get('over_budget_count', 0) > 0 else 'var(--c-success)'}"
                    )

    # ── 下部：预算编制 + 执行追踪 ──
    with ui.element("div").classes("panel-grid-2 mt-2"):
        with ui.card():
            with ui.card_section().classes("py-2 px-3 border-b").style("border-color:var(--c-border-light)"):
                SectionHeader(
                    "预算编制",
                    icon="edit_note",
                    action=(lambda: _show_add_budget_dialog(lid, year, month)) if can_manage_budget else None,
                )

            budgets = BudgetService.get_all(lid, year, month)
            if budgets:
                cols = [
                    {"name":"account","label":"科目","field":"account_name","align":"left","headerClasses":"table-header-cell text-uppercase"},
                    {"name":"budget_amount","label":"预算金额","field":"budget_amount","align":"right","headerClasses":"table-header-cell text-uppercase","style":"width:140px"},
                    {"name":"description","label":"备注","field":"description","align":"left","headerClasses":"table-header-cell text-uppercase"},
                ]
                rows = [{**b, "account": f"{b['account_code']} {b['account_name']}", "budget_amount": f"¥{b['budget_amount']:,.2f}"} for b in budgets]
                ui.table(columns=cols, rows=rows, row_key="id",
                         pagination={"rowsPerPage": 10}).classes("w-full text-sm")
            else:
                EmptyState(
                    icon="edit_note",
                    message="暂无预算数据",
                    hint="点击「添加预算科目」按钮创建" if can_manage_budget else "当前期间暂未编制预算",
                    action=(lambda: _show_add_budget_dialog(lid, year, month)) if can_manage_budget else None,
                    action_label="添加预算科目",
                )

        with ui.card():
            with ui.card_section().classes("py-2 px-3 border-b").style("border-color:var(--c-border-light)"):
                SectionHeader("执行追踪", icon="monitoring")

            execution = BudgetService.get_execution(lid, year, month)
            if execution:
                cols = [
                    {"name":"account","label":"科目","field":"account_name","align":"left","headerClasses":"table-header-cell text-uppercase"},
                    {"name":"budget","label":"预算","field":"budget_amount","align":"right","headerClasses":"table-header-cell text-uppercase","style":"width:100px"},
                    {"name":"actual","label":"实际","field":"actual_amount","align":"right","headerClasses":"table-header-cell text-uppercase","style":"width:100px"},
                    {"name":"variance","label":"差异","field":"variance","align":"right","headerClasses":"table-header-cell text-uppercase","style":"width:100px"},
                    {"name":"status","label":"状态","field":"is_over_budget","align":"center","headerClasses":"table-header-cell text-uppercase","style":"width:70px"},
                ]
                rows = []
                for e in execution:
                    rows.append({
                        "id": e["id"],
                        "account": f"{e['account_code']} {e['account_name']}",
                        "budget": f"¥{e['budget_amount']:,.2f}",
                        "actual": f"¥{e['actual_amount']:,.2f}",
                        "variance": f"{'⚠️ ' if e['is_over_budget'] else ''}¥{e['variance']:,.2f}",
                        "status": "🔴 超支" if e["is_over_budget"] else "✅ 正常",
                    })
                ui.table(columns=cols, rows=rows, row_key="id",
                         pagination={"rowsPerPage": 10}).classes("w-full text-sm")
            else:
                EmptyState(icon="monitoring", message="暂无执行数据")


def _show_add_budget_dialog(ledger_id: int, year: int, month: int):
    """添加预算科目对话框"""
    d = ui.dialog()
    accounts = AccountService.get_all()
    account_options = {f"{a['code']} {a['name']}": a for a in accounts}

    with d, ui.card().classes("w-[480px] max-w-[95vw] max-h-[90vh] overflow-y-auto"):
        with ui.card_section():
            ui.label("➕ 添加预算科目").classes("text-lg font-bold")
        with ui.card_section().classes("gap-3"):
            acct_select = ui.select(
                options=list(account_options.keys()),
                label="选择科目"
            ).props("outlined dense").classes("w-full")
            amount_input = ui.number(
                label="预算金额", value=0, format="%.2f"
            ).props("outlined dense").classes("w-full")
            desc_input = ui.input(
                label="备注", placeholder="选填"
            ).props("outlined dense").classes("w-full")
        with ui.card_section():
            with ui.row().classes("justify-end gap-2"):
                ui.button("取消", on_click=d.close).props("flat no-caps")
                ui.button("保存", icon="save", color="primary", on_click=lambda: _do_save_budget(
                    d, ledger_id, year, month,
                    account_options.get(acct_select.value) if acct_select.value else None,
                    float(amount_input.value if amount_input.value is not None else 0),
                    desc_input.value or ""
                )).props("no-caps")
    d.open()


def _do_save_budget(d, ledger_id, year, month, account, amount, desc):
    """校验预算金额与科目后保存预算设置记录。"""
    if not account:
        show_toast("请选择科目", "warning")
        return
    if amount <= 0:
        show_toast("请输入预算金额", "warning")
        return
    try:
        BudgetService.set(ledger_id, account["code"], account["name"], year, month, amount, desc)
        show_toast(f"✅ {account['name']} 预算已设置", "success")
        d.close()
        refresh_main()
    except Exception as e:
        show_toast(friendly_error(e, "保存预算"), "error")
