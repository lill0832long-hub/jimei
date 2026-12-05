"""UI辅助函数 — Sidebar v3 与壳层交互辅助模块"""
import logging
from nicegui import ui
from app.components.state import state
from app.services import LedgerService, VoucherService, AccountService
from app.utils.error_messages import friendly_error

_logger = logging.getLogger(__name__)


def get_ledgers():
    """获取全部账套列表供顶部切换器与页面组件调用。"""
    return LedgerService.get_all()


_PAGE_PERMISSIONS = {
    "settings": "manage_settings",
    "audit_log": "view_audit_log",
    "setup_wizard": "manage_ledger",
}


def can_access_page(user, page: str, subtab: str = None) -> bool:
    """统一页面访问权限判定（首屏与站内导航共用）。"""
    if not user or not isinstance(user, dict):
        return False
    if page == "about" or (page == "settings" and subtab == "about"):
        return True
    req_perm = _PAGE_PERMISSIONS.get(page)
    if not req_perm:
        return True
    from app.services.auth_service import AuthService
    return AuthService.check_permission(user, req_perm)


def ensure_user_ledger_id():
    """返回当前登录用户被授权的活动账套 ID（非管理员未绑定账套严格默认拒绝，严禁回退首个账套）。"""
    user = state.current_user if isinstance(state.current_user, dict) else None
    if not user:
        state.selected_ledger_id = None
        return None
    if user.get("role") != "admin":
        ulid = user.get("ledger_id")
        if ulid is None:
            state.selected_ledger_id = None
            return None
        state.selected_ledger_id = int(ulid)
        return int(ulid)
    if not state.selected_ledger_id:
        ledgers = LedgerService.get_all()
        if ledgers:
            state.selected_ledger_id = ledgers[0]["id"]
    return state.selected_ledger_id


def render_guarded_page():
    """统一受控页面分发器（首屏 render_page 与站内 navigate/switch_tab/refresh_main 共用同一权限与账套守卫）。"""
    user = state.current_user if isinstance(state.current_user, dict) else None
    page = state.current_page
    hub_tabs = getattr(state, "_hub_tabs", None) or {}
    subtab = hub_tabs.get(page)
    if not can_access_page(user, page, subtab=subtab):
        with ui.card().classes("w-full"):
            with ui.card_section().classes("py-6 px-4"):
                ui.label("⛔ 无权访问该功能页面").classes("text-base font-bold text-negative")
                ui.label("当前账号角色缺少访问权限，请联系系统管理员。").classes("text-sm mt-1").style("color:var(--c-text-muted)")
        return
    if user and user.get("role") != "admin":
        if user.get("ledger_id") is not None:
            state.selected_ledger_id = int(user["ledger_id"])
        else:
            state.selected_ledger_id = None
            if not (page == "about" or (page == "settings" and subtab == "about")):
                with ui.card().classes("w-full"):
                    with ui.card_section().classes("py-6 px-4"):
                        ui.label("⚠️ 当前账号未绑定账套").classes("text-base font-bold text-warning")
                        ui.label("该账号尚未分配所属企业账套，无法访问账务数据，请联系系统管理员完成账套绑定。").classes("text-sm mt-1").style("color:var(--c-text-muted)")
                return
    elif user and user.get("role") == "admin" and not state.selected_ledger_id:
        ledgers = LedgerService.get_all()
        if ledgers:
            state.selected_ledger_id = ledgers[0]["id"]
    from app.config import get_page_render
    render_fn = get_page_render(page)
    if render_fn:
        render_fn()
    else:
        from app.pages.dashboard import render_dashboard
        render_dashboard()

def search_vouchers(keyword, limit=10):
    """按关键词在当前选中账套中快速检索凭证摘要与凭证号。"""
    if not state.selected_ledger_id:
        return []
    return VoucherService.search(state.selected_ledger_id, keyword=keyword, limit=limit)

def search_accounts_by_kw(keyword, limit=10):
    """按科目编码或名称关键词模糊检索会计科目。"""
    return AccountService.search(keyword, limit)

def format_amount(value, show_currency=True):
    """统一金额格式化：¥1,234.56 或 —"""
    if value is None:
        return "—"
    try:
        v = float(value)
        if show_currency:
            if v < 0:
                return f"¥({abs(v):,.2f})"
            return f"¥{v:,.2f}"
        else:
            if v < 0:
                return f"({abs(v):,.2f})"
            return f"{v:,.2f}"
    except (ValueError, TypeError):
        return "—"

def apply_table_style(table):
    """统一表格样式"""
    try:
        table.props("separator=cell")
        table.classes("styled-table")
    except Exception:
        pass
    return table

def get_table_classes():
    """返回统一风格数据表格的公共 CSS 类名。"""
    return "w-full text-sm bordered"

def get_table_header_classes():
    """返回统一风格表头单元格的公共 CSS 类名。"""
    return "table-header-cell"

def show_toast(message, msg_type="info", duration=4000, icon=None, close_button=False):
    """在页面顶部弹出统一配色的轻量级操作提示通知（自动将直接传入的异常对象翻译为友好中文提示，并兼容触发源已销毁后的通知推送）。"""
    if isinstance(message, BaseException):
        message = friendly_error(message, "操作", logger_obj=_logger)
    colors = {
        "success": ("positive", "✓"),
        "error": ("negative", "✗"),
        "warning": ("warning", "⚠"),
        "info": ("info", "ℹ"),
    }
    default_color, default_icon = colors.get(msg_type, ("info", "ℹ"))
    display_icon = icon if icon is not None else default_icon
    kwargs = dict(color=default_color, position="top", timeout=duration)
    if close_button:
        kwargs["close_button"] = close_button if isinstance(close_button, str) else "close"
    text = f"{display_icon} {message}"
    try:
        ui.notify(text, **kwargs)
    except RuntimeError:
        # 触发点击的按钮已在 navigate()/clear() 中被删除时，回退至当前客户端活跃主容器推送通知
        fallback_el = getattr(state, "_tab_contents", None) or getattr(state, "_tab_bar_container", None)
        if fallback_el is not None:
            try:
                with fallback_el:
                    ui.notify(text, **kwargs)
                return
            except Exception:
                pass
        live_client = state.get_active_client()
        if live_client is not None:
            try:
                with live_client:
                    ui.notify(text, **kwargs)
            except Exception:
                pass

def show_field_error(input_elem, message):
    """为指定输入框标记校验错误状态并附带错误悬浮提示。"""
    try:
        input_elem.props("error")
        input_elem.props(f'title="{message}"')
    except Exception:
        pass

def show_page_error(container, title="出错了", message="请稍后重试", retry_fn=None):
    """在主内容容器中渲染带可选重试按钮的页面级错误占位视图（异常对象自动人话化脱敏）。"""
    if isinstance(message, BaseException):
        message = friendly_error(message, title or "页面加载", logger_obj=_logger)
    container.clear()
    with container:
        with ui.column().classes("items-center justify-center py-12 gap-3"):
            ui.label("⚠").classes("text-4xl")
            ui.label(title).classes("text-lg font-semibold").style("color:var(--c-text-primary)")
            ui.label(str(message)).classes("text-sm").style("color:var(--c-text-secondary)")
            if retry_fn:
                ui.button("重试", color="primary", on_click=retry_fn).props("dense")

def show_modal_error(title="错误", message=""):
    """弹出模态错误提示对话框，展示错误标题与脱敏后的友好中文说明。"""
    if isinstance(message, BaseException):
        message = friendly_error(message, title or "操作", logger_obj=_logger)
    with ui.dialog() as dialog, ui.card():
        ui.label(title).classes("text-lg font-semibold mb-2")
        ui.label(str(message)).classes("text-sm").style("color:var(--c-text-secondary)")
        ui.button("确定", color="primary", on_click=dialog.close).classes("mt-3 w-full")
    dialog.open()


# ===== 导航 =====

# 导航到这些页面时需要保留 selected_voucher_no
_PAGES_KEEPING_VOUCHER = {"voucher_detail", "journal"}

def drill_down_to_account(account_code):
    """报表钻取：从报表数值点击 → 跳转到总分类账并筛选该科目"""
    state.drill_down_account_code = account_code
    state.drill_down_voucher_no = None
    navigate("general_ledger")


def drill_down_to_voucher(voucher_no):
    """报表钻取：从报表凭证号点击 → 跳转到记账凭证并定位该凭证"""
    state.drill_down_voucher_no = voucher_no
    state.selected_voucher_no = voucher_no
    state.drill_down_account_code = None
    navigate("journal")


# 合并板块路由别名：所有旧独立页面 key 自动映射至对应合并工作台 + 目标子标签页（100% 向后兼容）
_MERGED_PAGE_ALIASES = {
    "journal_list":        ("journal", "list"),
    "journal_form":        ("journal", "entry"),
    "voucher_template":    ("journal", "templates"),
    "scheduled_vouchers":  ("journal", "templates"),
    "tax":                 ("invoices", "tax"),
    "account_ledger":      ("general_ledger", "detail"),
    "accounts":            ("general_ledger", "balance"),
    "balance_sheet":       ("reports_center", "balance_sheet"),
    "income_statement":    ("reports_center", "income_statement"),
    "cash_flow":           ("reports_center", "cash_flow"),
    "cash_flow_statement": ("reports_center", "cash_flow"),
    "trial_balance":       ("reports_center", "trial_balance"),
    "compare":             ("charts", "compare"),
    "bank_reconciliation": ("cashier", "reconcile"),
    "import":              ("import_export", "import"),
    "export":              ("import_export", "export"),
    "audit_log":           ("settings", "audit"),
    "about":               ("settings", "about"),
    "ar_ap":               ("counterparties", "bills"),
    "aging":               ("counterparties", "aging"),
    "statement":           ("counterparties", "statement"),
    "portal_collab":       ("counterparties", "portal"),
}


def _sync_shell_after_nav(page: str, close_drawer: bool = True, resize_charts: bool = True):
    """导航或切换标签后合并单次轻量 JS 同步侧边栏/底栏/标签滚位、按需收起抽屉并触发图表自适应。"""
    import json as _json
    pg_js = _json.dumps(str(page or ""))
    js_parts = [f"window.sidebarCtrl&&window.sidebarCtrl.setActiveItem({pg_js})"]
    if close_drawer:
        js_parts.append("window.sidebarCtrl&&window.sidebarCtrl.closeDrawer({fromNav:true})")
    if resize_charts:
        js_parts.append("window.nivoResponsive&&window.nivoResponsive.scheduleChartResize(120)")
    js_code = ";".join(js_parts)
    try:
        ui.run_javascript(js_code)
    except RuntimeError:
        live_client = state.get_active_client()
        if live_client is not None:
            try:
                live_client.run_javascript(js_code)
            except Exception:
                pass


def navigate(page):
    """页面导航 — 每客户端独立 Tab 架构（支持合并板块自动定位子标签页）"""
    alias = _MERGED_PAGE_ALIASES.get(page)
    forced_subtab = None
    if alias:
        page, forced_subtab = alias
        if getattr(state, "_hub_tabs", None) is None:
            state._hub_tabs = {}
        state._hub_tabs[page] = forced_subtab

    if (
        forced_subtab is None
        and page == state.current_page
        and state.tabs
        and state.active_tab_idx < len(state.tabs)
    ):
        if state.tabs[state.active_tab_idx]["key"] == page:
            _sync_shell_after_nav(page, close_drawer=True, resize_charts=False)
            return

    # 查找是否已有该页面的 tab
    existing_idx = None
    for i, tab in enumerate(state.tabs):
        if tab["key"] == page:
            existing_idx = i
            break

    if existing_idx is not None:
        state.active_tab_idx = existing_idx
    else:
        label = state.get_tab_label(page)
        state.tabs.append({"key": page, "label": label})
        state.active_tab_idx = len(state.tabs) - 1

    state.current_page = page

    # 仅在导航到与凭证无关的页面时清理选中凭证
    if page not in _PAGES_KEEPING_VOUCHER:
        state.selected_voucher_no = None

    # 先同步 sidebar / bottom-nav active 状态并收起移动抽屉（避免 _rebuild_tabs 清理触发源导致脚本丢弃）
    _sync_shell_after_nav(page, close_drawer=True)

    # 同步即时重建 tab 栏与内容区（不再在按钮 slot 内创建泄漏的 ui.timer）
    _rebuild_tabs()


# ===== 全局搜索 =====


def render_kpi_cards(kpis):
    """渲染KPI卡片 — 统一等宽等高 CSS Grid 数值统计条

    Args:
        kpis: list of (label, value, icon, color, subtitle) tuples
            - color: "green", "red", "blue", "purple", "orange"
    """
    if not kpis:
        return
    grid_cls = {
        1: "w-full",
        2: "panel-grid-2",
        3: "kpi-grid-3",
        4: "kpi-grid-4",
        5: "kpi-grid-5",
    }.get(len(kpis), "kpi-grid-4")
    with ui.element("div").classes(f"{grid_cls} kpi-mini-grid mb-3"):
        for label, value, icon, color, sub in kpis:
            with ui.card().classes("kpi-card-mini").props("data-color=%s" % color):
                with ui.row(wrap=False).classes("items-center gap-3 px-4 py-3 w-full"):
                    ui.icon(icon, size="22px").classes(f"kpi-icon-{color} shrink-0")
                    with ui.column().classes("gap-0.5 min-w-0 flex-1"):
                        ui.label(label).classes("kpi-mini-label")
                        if isinstance(value, str):
                            ui.label(value).classes("kpi-mini-value")
                        else:
                            ui.label(format_amount(value)).classes("kpi-mini-value")
                        if sub:
                            ui.label(sub).classes("kpi-mini-sub")


def _close_prev_search_dialog():
    """关闭并清理上一次残留的搜索弹窗，避免重复搜索堆积孤立 DOM 节点。"""
    prev_dlg = getattr(state, "_search_dialog", None)
    if prev_dlg is not None:
        try:
            prev_dlg.close()
            prev_dlg.delete()
        except Exception:
            pass
        state._search_dialog = None


def do_inline_search(search_input):
    """执行顶部快捷搜索框检索并在弹窗中展示匹配的凭证与科目结果。"""
    kw = search_input.value
    if not kw or not kw.strip():
        return
    kw = kw.strip()

    try:
        vouchers = search_vouchers(kw)
        accounts = search_accounts_by_kw(kw)
    except Exception as e:
        show_toast(friendly_error(e, "快捷搜索", logger_obj=_logger), "error")
        return
    _close_prev_search_dialog()

    with ui.dialog() as dialog, ui.card().style("width: 600px; max-width: 95vw;"):
        state._search_dialog = dialog
        ui.label("搜索结果: %s" % kw).classes("text-lg font-bold mb-3")

        with ui.column().classes("w-full").style("max-height: 500px; overflow-y: auto;"):
            if vouchers:
                ui.label("凭证 (%d)" % len(vouchers)).classes("text-xs font-bold text-grey-5 mb-1")
                for v in vouchers[:10]:
                    vno = str(v.get("voucher_no") or "")
                    vdate = str(v.get("date") or "")
                    vdesc = str(v.get("description") or "")
                    vtotal = float(v.get("total_debit") or 0)

                    def make_click(vno=vno):
                        """构造凭证搜索结果行的点击跳转回调。"""
                        def handler(_e=None):
                            """关闭搜索弹窗并跳转到指定凭证详情页。"""
                            dialog.close()
                            state.selected_voucher_no = vno
                            navigate("voucher_detail")
                        return handler

                    with ui.row().classes("items-center flex-wrap gap-2 p-2 rounded cursor-pointer search-result-card w-full") \
                            .on("click", make_click()):
                        ui.icon("receipt", size="18px").style("color: var(--c-warning)")
                        ui.label(vno).classes("text-sm font-mono").style("color: var(--c-primary); min-width: 92px;")
                        ui.label(vdate).classes("text-xs").style("color: var(--c-text-muted); min-width: 76px;")
                        ui.label(vdesc[:35]).classes("text-sm flex-1 min-w-0").style("color: var(--c-text-secondary)")
                        ui.label("¥{:,.2f}".format(vtotal)).classes("text-sm font-mono").style("color: var(--c-text-primary)")

            if accounts:
                ui.label("科目 (%d)" % len(accounts)).classes("text-xs font-bold mb-1 mt-2").style("color: var(--c-text-muted)")
                for a in accounts[:10]:
                    code = str(a.get("code") or "")
                    name = str(a.get("name") or "")

                    def make_acct_click(c=code):
                        """构造科目搜索结果行的点击跳转回调。"""
                        def handler(_e=None):
                            """关闭搜索弹窗并钻取到指定科目明细账。"""
                            dialog.close()
                            state.drill_down_account_code = c
                            navigate("account_ledger")
                        return handler

                    with ui.row().classes("items-center flex-wrap gap-2 p-2 rounded cursor-pointer search-result-card w-full") \
                            .on("click", make_acct_click()):
                        ui.icon("account_tree", size="18px").style("color: var(--c-success)")
                        ui.label(code).classes("text-sm font-mono").style("color: var(--c-success); min-width: 80px;")
                        ui.label(name).classes("text-sm").style("color: var(--c-text-primary)")

            if not vouchers and not accounts:
                ui.label("未找到匹配「%s」的结果" % kw).classes("text-sm text-grey-5 p-4 text-center")

        with ui.row().classes("w-full justify-end mt-2"):
            ui.button("关闭", on_click=dialog.close).props("flat no-caps")

    dialog.open()


def open_global_search():
    """打开移动端/平板与桌面通用的全局搜索弹窗（支持回车与按钮检索凭证和科目）。"""
    _close_prev_search_dialog()
    with ui.dialog() as dialog, ui.card().style("width: 650px; max-width: 95vw;"):
        state._search_dialog = dialog
        ui.label("全局搜索").classes("text-lg font-bold mb-3")

        search_input = ui.input(placeholder="输入凭证号、摘要、科目名称...") \
            .props("autofocus outlined dense clearable").classes("w-full")
        with search_input.add_slot("prepend"):
            ui.icon("search").style("color: var(--c-text-muted)")

        results_container = ui.column().classes("w-full mt-3").style("max-height: 400px; overflow-y: auto;")

        def do_search(_e=None):
            """根据输入关键词实时检索凭证与科目并刷新结果列表。"""
            results_container.clear()
            kw = search_input.value
            if not kw or not kw.strip():
                return
            kw = kw.strip()

            try:
                vouchers = search_vouchers(kw)
                accounts = search_accounts_by_kw(kw)
            except Exception as e:
                show_toast(friendly_error(e, "全局搜索", logger_obj=_logger), "error")
                return

            with results_container:
                # 检索凭证
                if vouchers:
                    ui.label("凭证 (%d)" % len(vouchers)).classes("text-xs font-bold text-grey-5 mb-1")
                    for v in vouchers[:10]:
                        vno = str(v.get("voucher_no") or "")
                        vdate = str(v.get("date") or "")
                        vdesc = str(v.get("description") or "")
                        vtotal = float(v.get("total_debit") or 0)

                        def make_click(vno=vno):
                            """构造全局搜索凭证行的点击跳转回调。"""
                            def handler(_e=None):
                                """关闭全局搜索弹窗并跳转到凭证中心定位指定凭证。"""
                                dialog.close()
                                state.selected_voucher_no = vno
                                state.drill_down_voucher_no = vno
                                navigate("journal")
                            return handler

                        with ui.row().classes("items-center flex-wrap gap-2 p-2 rounded cursor-pointer search-result-card w-full") \
                                .on("click", make_click()):
                            ui.icon("receipt", size="18px").style("color: var(--c-primary)")
                            ui.label(vno).classes("text-sm font-mono").style("color: var(--c-primary); min-width: 92px;")
                            ui.label(vdate).classes("text-xs").style("color: var(--c-text-muted); min-width: 76px;")
                            ui.label(vdesc[:35]).classes("text-sm flex-1 min-w-0").style("color: var(--c-text-primary)")
                            ui.label("¥{:,.2f}".format(vtotal)).classes("text-sm font-mono").style("color: var(--c-text-primary)")

                # 检索科目
                if accounts:
                    ui.label("科目 (%d)" % len(accounts)).classes("text-xs font-bold mb-1 mt-2").style("color: var(--c-text-muted)")
                    for a in accounts[:10]:
                        code = str(a.get("code") or "")
                        name = str(a.get("name") or "")

                        def make_acct_click(c=code):
                            """构造全局搜索科目行的点击跳转回调。"""
                            def handler(_e=None):
                                """关闭全局搜索弹窗并钻取到账簿查询页筛选指定科目。"""
                                dialog.close()
                                state.drill_down_account_code = c
                                navigate("general_ledger")
                            return handler

                        with ui.row().classes("items-center flex-wrap gap-2 p-2 rounded cursor-pointer search-result-card w-full") \
                                .on("click", make_acct_click()):
                            ui.icon("account_tree", size="18px").style("color: var(--c-success)")
                            ui.label(code).classes("text-sm font-mono").style("color: var(--c-success); min-width: 80px;")
                            ui.label(name).classes("text-sm").style("color: var(--c-text-primary)")

                if not vouchers and not accounts:
                    ui.label("未找到匹配结果").classes("text-sm p-4 text-center").style("color: var(--c-text-muted)")

        search_input.on("keydown.enter", do_search)
        with ui.row().classes("w-full justify-end gap-2 mt-2"):
            ui.button("关闭", on_click=dialog.close).props("flat no-caps")
            ui.button("搜索", icon="search", on_click=do_search).props("color=primary no-caps")

    dialog.open()

def show_loading(text="加载中..."):
    """弹出全局半透明加载遮罩对话框，防止重复提交。"""
    dlg = getattr(state, "_loading_dialog", None)
    if dlg is not None:
        try:
            dlg.close()
        except Exception:
            pass
    dlg = ui.dialog()
    with dlg, ui.card().classes("items-center gap-4 p-8"):
        ui.spinner("dots", size="3x")
        ui.label(text).style("color:var(--c-text-secondary)")
    dlg.open()
    state._loading_dialog = dlg

def hide_loading():
    """关闭当前打开的全局加载遮罩对话框。"""
    dlg = getattr(state, "_loading_dialog", None)
    if dlg is not None:
        try:
            dlg.close()
        except Exception:
            pass
        state._loading_dialog = None


# ===== 内容重渲染 =====

def refresh_main():
    """刷新当前页面内容（统一走 tab_contents，不再操作 main_content）"""
    _rebuild_tab_content()


def _rebuild_tabs():
    """重渲染 tab 栏 + 当前 tab 内容"""
    _rebuild_tab_bar()
    _rebuild_tab_content()


def _rebuild_tab_bar():
    """更新顶部 tab 栏（已有 tab 集合未变时仅原位切换 active 类，零重建、零 WebSocket 销毁开销）。"""
    container = state.tab_bar_container
    if container is None:
        return
    try:
        _ = container.client
    except RuntimeError:
        state.tab_bar_container = None
        state._tab_bar_elements = None
        return
    # 在 clear() 之前先快照 tabs 与 active_idx，避免删除触发事件的按钮后丢失引用
    tabs = list(state.tabs)
    active_idx = state.active_tab_idx
    tab_keys = [t["key"] for t in tabs]

    # 快路径：仅切换已打开的 Tab 时原位切换样式类，不触发容器 clear()/重建与客户端 Tailwind JIT 复扫
    cached = getattr(state, "_tab_bar_elements", None)
    if (
        isinstance(cached, list)
        and len(cached) == len(tabs)
        and all(cached[i][0] == tab_keys[i] for i in range(len(tabs)))
    ):
        try:
            for i, (_k, el, was_active) in enumerate(cached):
                _ = el.client
                is_active = (i == active_idx)
                if is_active != was_active:
                    if is_active:
                        el.classes(add="tab-item--active", remove="tab-item--inactive")
                    else:
                        el.classes(add="tab-item--inactive", remove="tab-item--active")
                    cached[i] = (_k, el, is_active)
            return
        except Exception:
            state._tab_bar_elements = None

    try:
        container.clear()
        new_cached = []
        with container:
            for i, tab in enumerate(tabs):
                is_active = (i == active_idx)
                tab_label = tab["label"]
                tab_classes = "tab-item tab-item--active" if is_active else "tab-item tab-item--inactive"

                tab_el = ui.element("div").classes(f"{tab_classes} row no-wrap items-center cursor-pointer").on(
                    "click", lambda _i=i: switch_tab(_i)
                )
                with tab_el:
                    ui.label(tab_label).classes("tab-label")
                    ui.button(icon="close", color=None).on(
                        "click.stop", lambda _i=i: close_tab(_i)
                    ).props("flat dense round size=xs").classes("tab-close-btn").style("min-width:22px;min-height:22px;")
                new_cached.append((tab["key"], tab_el, is_active))
        state._tab_bar_elements = new_cached
    except Exception:
        state._tab_bar_elements = None
        _logger.exception("顶部标签栏渲染失败")


def _rebuild_tab_content():
    """重渲染当前 tab 的内容区（先快照容器再 clear，杜绝触发源槽位失效致白屏；异常经 friendly_error 脱敏）。"""
    container = state.tab_contents
    if container is None:
        return
    try:
        _ = container.client
    except RuntimeError:
        state.tab_contents = None
        return
    container.clear()
    with container:
        try:
            render_guarded_page()
        except Exception as e:
            msg = friendly_error(e, "页面加载", logger_obj=_logger)
            show_page_error(
                container,
                title="页面加载失败",
                message=msg,
                retry_fn=_rebuild_tab_content,
            )


def switch_tab(idx):
    """切换到指定索引的 tab（先发送壳层同步 JS 再重建内容区，避免点击源槽位被销毁）。"""
    if idx < 0 or idx >= len(state.tabs):
        return
    if idx == state.active_tab_idx:
        return
    target_page = state.tabs[idx]["key"]
    state.active_tab_idx = idx
    state.current_page = target_page
    _sync_shell_after_nav(target_page, close_drawer=False)
    _rebuild_tabs()


def close_tab(idx):
    """关闭指定索引的 tab（先发送壳层同步 JS 再重建标签栏与内容区，避免关闭按钮槽位被销毁）。"""
    tabs = state.tabs
    if idx < 0 or idx >= len(tabs):
        return
    tabs.pop(idx)
    if len(tabs) == 0:
        state.tabs = [{"key": "dashboard", "label": state.get_tab_label("dashboard")}]
        state.active_tab_idx = 0
        state.current_page = "dashboard"
    else:
        if idx == state.active_tab_idx:
            new_idx = max(0, idx - 1)
            state.active_tab_idx = new_idx
            state.current_page = tabs[new_idx]["key"]
        elif idx < state.active_tab_idx:
            state.active_tab_idx -= 1
    target_page = state.current_page
    _sync_shell_after_nav(target_page, close_drawer=False)
    _rebuild_tabs()


# ===== Header & Mobile Shell =====


_ROLE_LABELS = {
    "admin": "平台管理员",
    "tenant_admin": "企业管理员",
    "accountant": "会计",
    "reviewer": "复核员",
    "poster": "记账员",
}

_PERIOD_MIN_YEAR = 2020
_PERIOD_MAX_YEAR = 2030


def _period_year_options():
    """返回可选会计年份列表（固定覆盖 2020–2030，防止下拉框出现越界 None）。"""
    return list(range(_PERIOD_MIN_YEAR, _PERIOD_MAX_YEAR + 1))


def _clamp_period(year, month):
    """将会计期间 (year, month) 钳制在有效可选区间 [2020-01, 2030-12] 内。"""
    y = int(year)
    m = int(month)
    if m < 1:
        m = 12
        y -= 1
    elif m > 12:
        m = 1
        y += 1
    if y < _PERIOD_MIN_YEAR:
        return _PERIOD_MIN_YEAR, 1
    if y > _PERIOD_MAX_YEAR:
        return _PERIOD_MAX_YEAR, 12
    return y, m


def _get_shell_sync():
    """获取当前客户端会话的顶栏与移动端上下文条双向同步注册表。"""
    sync = getattr(state, "_shell_sync", None)
    if not isinstance(sync, dict):
        sync = {
            "ledger_selects": [],
            "year_selects": [],
            "month_selects": [],
        }
        state._shell_sync = sync
    return sync


def _get_shell_global_cache_version():
    """读取仓储层全局缓存写代数（优先使用 get_global_cache_version，异常时返回 None 以防误命中旧缓存）。"""
    try:
        from app.repository import _cache as _repo_cache
        fn = getattr(_repo_cache, "get_global_cache_version", None)
        if callable(fn):
            return fn()
        sig_fn = getattr(_repo_cache, "_current_db_signature", None)
        if callable(sig_fn):
            return sig_fn()
    except Exception:
        pass
    return None


def _resolve_authorized_ledgers(use_session_cache: bool = False):
    """按当前登录用户权限解析可见账套列表（联动全局缓存写代数防旧账套滞留，未绑定非管理员严格返回空列表）。"""
    _u_cur = state.current_user if isinstance(state.current_user, dict) else None
    if not _u_cur:
        state.selected_ledger_id = None
        return []
    global_ver = _get_shell_global_cache_version()
    cache_sig = (
        _u_cur.get("id"),
        _u_cur.get("role"),
        _u_cur.get("ledger_id"),
        global_ver,
    )
    sync = _get_shell_sync()
    if use_session_cache and global_ver is not None:
        cached = sync.get("ledgers_cache")
        if cached is not None and cached[0] == cache_sig:
            return cached[1]
    if _u_cur.get("role") == "admin":
        result = get_ledgers() or []
    elif _u_cur.get("ledger_id") is not None:
        _bound_lid = int(_u_cur["ledger_id"])
        _own_ledger = LedgerService.get_by_id(_bound_lid)
        state.selected_ledger_id = _bound_lid
        result = [_own_ledger] if _own_ledger else []
    else:
        # 未绑定账套的非管理员：默认拒绝，严禁读取或渲染任何其他账套名称
        state.selected_ledger_id = None
        result = []
    sync["ledgers_cache"] = (cache_sig, result)
    return result


def _sync_select_list(selects, target_val):
    """安全同步一组双向绑定的下拉选择器值（自动过滤失效控件，并拒绝写入不在 options 中的值以防置 None）。"""
    alive = []
    for sel in selects:
        try:
            _ = sel.client
            opts = getattr(sel, "options", None)
            if isinstance(opts, (list, tuple, set)) and target_val not in opts:
                alive.append(sel)
                continue
            if isinstance(opts, dict) and target_val not in opts:
                alive.append(sel)
                continue
            if sel.value != target_val:
                sel.set_value(target_val)
            alive.append(sel)
        except Exception:
            continue
    selects[:] = alive


def _apply_ledger_change(new_ledger_id):
    """统一处理账套切换：校验权限、自动定位最新有数据期间并同步桌面顶栏与手机上下文条。"""
    if getattr(state, "_syncing_shell", False):
        return
    _cur = state.current_user if isinstance(state.current_user, dict) else None
    if not _cur or (_cur.get("role") != "admin" and str(new_ledger_id) != str(_cur.get("ledger_id"))):
        return
    if new_ledger_id == state.selected_ledger_id:
        return
    sync = _get_shell_sync()
    state._syncing_shell = True
    try:
        state.selected_ledger_id = new_ledger_id
        state._dashboard_cache = None
        _auto_set_period(new_ledger_id)
        _sync_select_list(sync["ledger_selects"], state.selected_ledger_id)
        _sync_select_list(sync["year_selects"], state.selected_year)
        _sync_select_list(sync["month_selects"], state.selected_month)
    finally:
        state._syncing_shell = False
    refresh_main()


def _apply_period_shift(delta):
    """按月步进切换会计期间（±1月，钳制在 2020-01 至 2030-12），并双向同步桌面顶栏与手机上下文条选择器。"""
    if getattr(state, "_syncing_shell", False):
        return
    y, m = _clamp_period(state.selected_year, state.selected_month + int(delta))
    if y == state.selected_year and m == state.selected_month:
        return
    sync = _get_shell_sync()
    state._syncing_shell = True
    try:
        state.selected_year = y
        state.selected_month = m
        state._dashboard_cache = None
        _sync_select_list(sync["year_selects"], y)
        _sync_select_list(sync["month_selects"], m)
    finally:
        state._syncing_shell = False
    refresh_main()


def _apply_year_change(new_year):
    """统一处理年份下拉变更并双向同步桌面顶栏与手机上下文条。"""
    if getattr(state, "_syncing_shell", False) or new_year is None:
        return
    y = max(_PERIOD_MIN_YEAR, min(_PERIOD_MAX_YEAR, int(new_year)))
    if y == state.selected_year:
        return
    sync = _get_shell_sync()
    state._syncing_shell = True
    try:
        state.selected_year = y
        state._dashboard_cache = None
        _sync_select_list(sync["year_selects"], y)
    finally:
        state._syncing_shell = False
    refresh_main()


def _apply_month_change(new_month):
    """统一处理月份下拉变更并双向同步桌面顶栏与手机上下文条。"""
    if getattr(state, "_syncing_shell", False) or new_month is None:
        return
    m = max(1, min(12, int(new_month)))
    if m == state.selected_month:
        return
    sync = _get_shell_sync()
    state._syncing_shell = True
    try:
        state.selected_month = m
        state._dashboard_cache = None
        _sync_select_list(sync["month_selects"], m)
    finally:
        state._syncing_shell = False
    refresh_main()


def _open_notification_center():
    """打开实时财务与客户待办提醒中心弹窗（桌面顶栏与手机端抽屉共用）。"""
    from app.services import PortalService as _PortalSvc
    _cur_lid = state.selected_ledger_id
    if not _cur_lid:
        show_toast("请先选择账套", "warning")
        return
    prev_dlg = getattr(state, "_notif_dialog", None)
    if prev_dlg is not None:
        try:
            prev_dlg.close()
            prev_dlg.delete()
        except Exception:
            pass
    try:
        data = _PortalSvc.get_accountant_notifications(int(_cur_lid))
    except Exception as e:
        show_toast(friendly_error(e, "加载待办提醒", logger_obj=_logger), "error")
        return
    counts = data.get("counts") or {}
    items = data.get("items") or []

    dlg = ui.dialog()
    state._notif_dialog = dlg

    def _close_dlg():
        """关闭当前待办提醒弹窗。"""
        try:
            dlg.close()
        except Exception:
            pass

    with dlg, ui.card().classes("w-[520px] max-w-full"):
        with ui.card_section().classes("row items-center justify-between pb-2"):
            with ui.row().classes("items-center gap-2"):
                ui.icon("notifications_active", color="primary", size="22px")
                ui.label("实时财务与客户待办中心").classes("text-base font-bold")
            ui.badge(f"{data.get('total_badge', 0)} 项待办", color="primary" if data.get("total_badge") else "positive")
        with ui.card_section().classes("pt-0 gap-2"):
            with ui.row().classes("w-full gap-2 flex-wrap text-xs"):
                ui.badge(f"待审票据 {counts.get('pending_docs_count', 0)}", color="orange").props("outline")
                ui.badge(f"待回工单 {counts.get('open_tickets_count', 0)}", color="blue").props("outline")
                ui.badge(f"待审注册 {counts.get('pending_registrations_count', 0)}", color="teal").props("outline")
                ui.badge(f"对账异议 {counts.get('disputed_statements_count', 0)}", color="negative").props("outline")
                ui.badge(f"逾期应收 {counts.get('overdue_bills_count', 0)}", color="negative").props("outline")
                ui.badge(f"超授信 {counts.get('over_credit_count', 0)}", color="purple").props("outline")
            ui.separator()
            if not items:
                with ui.column().classes("w-full items-center py-6 gap-1"):
                    ui.icon("verified", color="positive", size="32px")
                    ui.label("全部待办已清空").classes("text-sm font-semibold")
                    ui.label("当前账套无待审客户票据、未回工单、对账异议或逾期催收预警。").classes("text-xs text-grey-6")
            else:
                for it in items:
                    sev_col = {"negative": "negative", "warning": "orange", "info": "blue"}.get(it.get("severity"), "primary")

                    def _jump(_e=None, pg=it["page"], st=it["subtab"]):
                        """点击待办条目后定位对应工作台子标签并关闭待办弹窗。"""
                        if getattr(state, "_hub_tabs", None) is None:
                            state._hub_tabs = {}
                        state._hub_tabs[pg] = st
                        dlg.close()
                        navigate(pg)

                    with ui.row().classes("w-full items-center justify-between p-2.5 rounded border cursor-pointer hover:bg-grey-1").style("border-color:#E2E8F0").on("click", _jump):
                        with ui.column().classes("gap-0 flex-1 min-w-0"):
                            ui.label(it["title"]).classes("text-sm font-semibold")
                            ui.label(it["detail"]).classes("text-xs text-grey-6")
                        ui.badge("去处理 →", color=sev_col).props("outline")
        with ui.card_section().classes("row justify-between items-center flex-wrap gap-2 pt-0"):
            with ui.row().classes("gap-1"):
                def _go_aging():
                    """快捷跳转至客户与往来的账龄分析及催收子标签页。"""
                    if getattr(state, "_hub_tabs", None) is None:
                        state._hub_tabs = {}
                    state._hub_tabs["counterparties"] = "aging"
                    dlg.close()
                    navigate("counterparties")

                def _go_portal_tab():
                    """快捷跳转至客户与往来的客户自助协同子标签页。"""
                    if getattr(state, "_hub_tabs", None) is None:
                        state._hub_tabs = {}
                    state._hub_tabs["counterparties"] = "portal"
                    dlg.close()
                    navigate("counterparties")

                ui.button("账龄与催收", on_click=_go_aging).props("flat dense no-caps size=sm color=primary")
                ui.button("客户自助协同", on_click=_go_portal_tab).props("flat dense no-caps size=sm color=primary")
            ui.button("关闭", on_click=_close_dlg).props("flat dense no-caps")
    dlg.open()


def _do_shell_logout():
    """执行统一登出并收起移动端抽屉。"""
    from app.pages.auth import do_logout
    ui.run_javascript("window.sidebarCtrl&&window.sidebarCtrl.closeDrawer()")
    do_logout()


def _auto_set_period(ledger_id):
    """切换账套时自动设置到有数据的年月"""
    conn = None
    try:
        import sqlite3
        from database.connection import DB_PATH
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute(
            "SELECT DISTINCT substr(v.date,1,4) as yr, substr(v.date,6,2) as mn "
            "FROM vouchers v WHERE v.ledger_id=? AND v.status='posted' "
            "ORDER BY yr DESC, mn DESC LIMIT 1",
            (ledger_id,)
        )
        row = c.fetchone()
        if row:
            state.selected_year, state.selected_month = _clamp_period(int(row[0]), int(row[1]))
    except Exception:
        pass
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def render_header():
    """顶部导航栏（适配桌面/平板/手机：汉堡抽屉入口 + 磨砂 Logo + 账套期间胶囊 + 全局搜索/待办/用户菜单）"""
    sync = _get_shell_sync()
    ledgers = _resolve_authorized_ledgers()
    ledger_options = {l["id"]: l["name"] for l in ledgers}
    with ui.header().props("elevated").classes("header-bar"):
        with ui.element("div").classes("header-grid"):
            with ui.row(wrap=False).classes("header-left items-center"):
                # 汉堡菜单按钮（手机端与竖屏平板显示；由 script.js 纯前端 0ms 即时委托开关抽屉，避免高负载 WebSocket 延迟）
                ui.button(
                    icon="menu",
                    color=None,
                ).props('flat dense round aria-label="打开导航菜单" aria-expanded="false"').classes("hamburger-btn").tooltip("展开导航菜单")
                from app.version import BRAND_NAME, VERSION_NAME
                ui.html('<img src="/static/icons/finance-logo.svg?v=nivo" class="header-brand-svg" alt="Nivo">', sanitize=False)
                ui.label(BRAND_NAME).classes("header-title")
                ui.label(VERSION_NAME).classes("header-version")
                with ui.element("div").classes("header-divider"):
                    pass
                if ledger_options:
                    with ui.row(wrap=False).classes("header-pill-group header-ledger-pill items-center"):
                        with ui.element("span").classes("header-live-dot").tooltip("账套在线"):
                            pass
                        header_ledger_sel = ui.select(
                            options=ledger_options,
                            value=state.selected_ledger_id or (ledgers[0]["id"] if ledgers else None),
                            on_change=lambda e: _apply_ledger_change(e.value),
                        ).props("dense borderless").classes("header-select")
                        sync["ledger_selects"].append(header_ledger_sel)

            with ui.row(wrap=False).classes("header-center header-pill-group header-period-pill items-center"):
                ui.button(icon="chevron_left", color=None, on_click=lambda: _apply_period_shift(-1)) \
                    .props('flat dense round size=xs aria-label="上一月"').classes("header-period-step").tooltip("上一月")
                year_select = ui.select(
                    _period_year_options(),
                    value=max(_PERIOD_MIN_YEAR, min(_PERIOD_MAX_YEAR, int(state.selected_year))),
                    on_change=lambda e: _apply_year_change(e.value),
                ).props("dense borderless").classes("header-year-select")
                ui.label("年").classes("header-period-label")
                month_select = ui.select(
                    list(range(1, 13)),
                    value=state.selected_month,
                    on_change=lambda e: _apply_month_change(e.value),
                ).props("dense borderless").classes("header-month-select")
                sync["year_selects"].append(year_select)
                sync["month_selects"].append(month_select)
                ui.label("月").classes("header-period-label")
                ui.button(icon="chevron_right", color=None, on_click=lambda: _apply_period_shift(1)) \
                    .props('flat dense round size=xs aria-label="下一月"').classes("header-period-step").tooltip("下一月")

            with ui.row(wrap=False).classes("header-right items-center"):
                # 宽屏内联搜索框 + Ctrl K 提示
                with ui.row(wrap=False).classes("header-search-box items-center"):
                    search_inline = ui.input(placeholder="搜索凭证、科目...") \
                        .props("dense borderless clearable").classes("header-search-input")
                    search_inline.on("keydown.enter", lambda: do_inline_search(search_inline))
                    ui.label("Ctrl K").classes("header-kbd-hint")
                    ui.button(icon="search", color=None, on_click=lambda: do_inline_search(search_inline)) \
                        .props('flat dense round aria-label="执行搜索"').classes("header-search-icon-btn")
                # 手机端与窄平板一键全局搜索按钮（≥44px 触控热区，完整替代内联搜索框）
                ui.button(icon="search", color=None, on_click=open_global_search) \
                    .props('flat dense round aria-label="全局搜索"').classes("header-mobile-search-btn").tooltip("全局搜索")
                if state.current_user:
                    _notif_cnt = 0
                    try:
                        from app.services import PortalService as _PortalSvc
                        _lid_notif = state.selected_ledger_id or (ledgers[0]["id"] if ledgers else None)
                        if _lid_notif:
                            _notif_cnt = int((_PortalSvc.get_accountant_notifications(int(_lid_notif)) or {}).get("total_badge") or 0)
                    except Exception:
                        _notif_cnt = 0

                    with ui.element("div").classes("header-notif-wrapper"):
                        ui.button(icon="notifications", color=None, on_click=_open_notification_center) \
                            .props('flat dense round aria-label="实时待办提醒"').classes("header-icon-btn").tooltip("实时待办与催收提醒中心")
                        if _notif_cnt > 0:
                            lbl_cnt = "99+" if _notif_cnt > 99 else str(_notif_cnt)
                            ui.badge(lbl_cnt, color="negative").props("floating rounded").classes("text-[10px]")

                    _username = state.current_user.get("username", "") if state.current_user else ""
                    first_letter = _username[0].upper() if _username else "U"
                    _r_code = (state.current_user or {}).get("role")
                    role_text = _ROLE_LABELS.get(_r_code, "操作员")
                    with ui.row(wrap=False).classes("header-user-box items-center"):
                        with ui.element("div").classes("header-avatar").props('aria-label="当前账号菜单"'):
                            ui.label(first_letter)
                        with ui.column().classes("header-user-meta gap-0 leading-tight"):
                            ui.label(_username).classes("header-username")
                            ui.label(role_text).classes("header-role")
                        with ui.menu().classes("header-user-menu"):
                            with ui.column().classes("header-user-menu-head gap-0"):
                                ui.label(_username or "操作员").classes("header-user-menu-name")
                                ui.label(role_text).classes("header-user-menu-role")
                            if can_access_page(state.current_user, "settings"):
                                ui.menu_item("系统设置", on_click=lambda: navigate("settings"))
                            ui.menu_item("待办提醒", on_click=_open_notification_center)
                            ui.separator()
                            ui.menu_item("退出登录", on_click=_do_shell_logout)
                    ui.button(icon="logout", color=None, on_click=_do_shell_logout) \
                        .props('flat dense round aria-label="退出登录"').classes("header-icon-btn header-logout-btn").tooltip("退出登录")


def render_mobile_context_bar():
    """渲染手机端（≤767px）账套与会计期间快捷切换上下文条，复用顶栏已解析账套并双向实时同步。"""
    sync = _get_shell_sync()
    ledgers = _resolve_authorized_ledgers(use_session_cache=True)
    ledger_options = {l["id"]: l["name"] for l in ledgers}
    with ui.element("div").props('id="mobileContextBar" aria-label="账套与会计期间切换"').classes("mobile-context-bar"):
        if ledger_options:
            with ui.row(wrap=False).classes("mobile-context-pill mobile-ledger-pill items-center"):
                with ui.element("span").classes("header-live-dot"):
                    pass
                mobile_ledger_sel = ui.select(
                    options=ledger_options,
                    value=state.selected_ledger_id or (ledgers[0]["id"] if ledgers else None),
                    on_change=lambda e: _apply_ledger_change(e.value),
                ).props("dense borderless").classes("header-select mobile-ledger-select")
                sync["ledger_selects"].append(mobile_ledger_sel)
        with ui.row(wrap=False).classes("mobile-context-pill mobile-period-pill items-center"):
            ui.button(icon="chevron_left", color=None, on_click=lambda: _apply_period_shift(-1)) \
                .props('flat dense round aria-label="上一月"').classes("mobile-period-step")
            mobile_year_sel = ui.select(
                _period_year_options(),
                value=max(_PERIOD_MIN_YEAR, min(_PERIOD_MAX_YEAR, int(state.selected_year))),
                on_change=lambda e: _apply_year_change(e.value),
            ).props("dense borderless").classes("header-year-select mobile-year-select")
            ui.label("年").classes("mobile-period-label")
            mobile_month_sel = ui.select(
                list(range(1, 13)),
                value=state.selected_month,
                on_change=lambda e: _apply_month_change(e.value),
            ).props("dense borderless").classes("header-month-select mobile-month-select")
            sync["year_selects"].append(mobile_year_sel)
            sync["month_selects"].append(mobile_month_sel)
            ui.label("月").classes("mobile-period-label")
            ui.button(icon="chevron_right", color=None, on_click=lambda: _apply_period_shift(1)) \
                .props('flat dense round aria-label="下一月"').classes("mobile-period-step")


# ===== Sidebar v3 — 瑞士私行交互旗舰侧边栏 =====
# 特性：滑动选中胶囊 · 主菜单矢量图标 + 悬浮二级导航 · 平滑折叠 · 手风琴子菜单 · 拖拽调宽 · 菜单拖拽排序

_nav_groups = [
    {
        "key": "work",
        "label": "工作台",
        "icon": "dashboard",
        "svg": "/static/icons/nav-work.svg",
        "items": [
            ("dashboard", "仪表盘", "dashboard"),
            ("ai_assistant", "AI助手", "smart_toy"),
        ],
    },
    {
        "key": "voucher",
        "label": "凭证业务",
        "icon": "edit_note",
        "svg": "/static/icons/nav-voucher.svg",
        "items": [
            ("journal", "凭证中心", "receipt_long"),
            ("invoices", "发票与税务", "receipt"),
            ("payroll", "工资管理", "payments"),
        ],
    },
    {
        "key": "ledger",
        "label": "账簿核算",
        "icon": "menu_book",
        "svg": "/static/icons/nav-ledger.svg",
        "items": [
            ("general_ledger", "账簿查询", "account_balance"),
            ("auxiliary", "辅助核算", "hub"),
        ],
    },
    {
        "key": "reports",
        "label": "报表分析",
        "icon": "assessment",
        "svg": "/static/icons/nav-reports.svg",
        "items": [
            ("reports_center", "报表中心", "assessment"),
            ("charts", "经营分析", "bar_chart"),
            ("budget", "预算管理", "savings"),
        ],
    },
    {
        "key": "finance",
        "label": "财务管理",
        "icon": "account_balance_wallet",
        "svg": "/static/icons/nav-finance.svg",
        "items": [
            ("cashier", "出纳与对账", "point_of_sale"),
            ("counterparties", "客户与往来", "business"),
            ("fixed_assets", "固定资产", "precision_manufacturing"),
            ("multi_currency", "多币种", "currency_exchange"),
            ("close_period", "期末结转", "sync_alt"),
        ],
    },
]

# ── 底部固定工具入口（合并数据中心 + 系统设置）──
_bottom_items = [
    ("import_export", "数据中心", "import_export"),
    ("settings", "系统设置", "settings"),
]

# ── 瑞士精工单线矢量图标库（currentColor 自适应曜石墨 / 瑞士正红焦点态） ──
def _svg(paths: str, size: int = 18, stroke: float = 1.8) -> str:
    """按给定路径与尺寸拼装统一线性风格的内联 SVG 图标字符串。"""
    return (
        f'<svg viewBox="0 0 24 24" width="{size}" height="{size}" fill="none" '
        f'stroke="currentColor" stroke-width="{stroke}" stroke-linecap="round" '
        f'stroke-linejoin="round" aria-hidden="true">{paths}</svg>'
    )


_GROUP_SVGS = {
    "work": _svg(
        '<rect x="3" y="3" width="7.5" height="7.5" rx="1.8"/>'
        '<rect x="13.5" y="3" width="7.5" height="7.5" rx="1.8"/>'
        '<rect x="3" y="13.5" width="7.5" height="7.5" rx="1.8"/>'
        '<rect x="13.5" y="13.5" width="7.5" height="7.5" rx="1.8"/>'
    ),
    "voucher": _svg(
        '<path d="M14 2.5H6.5A2 2 0 0 0 4.5 4.5v15a2 2 0 0 0 2 2h11a2 2 0 0 0 2-2V8z"/>'
        '<polyline points="14 2.5 14 8 19.5 8"/>'
        '<line x1="8.5" y1="13" x2="15.5" y2="13"/>'
        '<line x1="8.5" y1="17" x2="13" y2="17"/>'
    ),
    "ledger": _svg(
        '<path d="M2.5 5.5A2.5 2.5 0 0 1 5 3h5.5A1.5 1.5 0 0 1 12 4.5V20a2 2 0 0 0-2-2H5a2.5 2.5 0 0 1-2.5-2.5z"/>'
        '<path d="M21.5 5.5A2.5 2.5 0 0 0 19 3h-5.5A1.5 1.5 0 0 0 12 4.5V20a2 2 0 0 1 2-2h5a2.5 2.5 0 0 0 2.5-2.5z"/>'
    ),
    "reports": _svg(
        '<line x1="4" y1="20" x2="20" y2="20"/>'
        '<rect x="5.5" y="11" width="3" height="6.5" rx="0.8"/>'
        '<rect x="10.5" y="7" width="3" height="10.5" rx="0.8"/>'
        '<rect x="15.5" y="4" width="3" height="13.5" rx="0.8"/>'
    ),
    "finance": _svg(
        '<rect x="2.5" y="5" width="19" height="14" rx="2.5"/>'
        '<path d="M16 12h5.5"/>'
        '<circle cx="16.5" cy="12" r="1.2" fill="currentColor" stroke="none"/>'
        '<path d="M2.5 9.5h19"/>'
    ),
}

_ITEM_SVGS = {
    "dashboard": _svg('<circle cx="12" cy="13" r="7.5"/><path d="M12 13l3.2-3.2"/><path d="M12 5.5V7"/>', 14, 1.85),
    "ai_assistant": _svg('<path d="M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9z"/><path d="M18.5 16l.8 2 2 .8-2 .8-.8 2-.8-2-2-.8 2-.8z"/>', 14, 1.75),
    "journal": _svg('<path d="M6 3h12a1.5 1.5 0 0 1 1.5 1.5v16l-2.5-1.5-2.5 1.5-2.5-1.5-2.5 1.5L7 19l-2.5 1.5v-16A1.5 1.5 0 0 1 6 3z"/><line x1="8.5" y1="9" x2="15.5" y2="9"/><line x1="8.5" y1="13" x2="13.5" y2="13"/>', 14, 1.75),
    "journal_form": _svg('<path d="M12 20h8"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z"/>', 14, 1.75),
    "voucher_template": _svg('<rect x="4" y="4" width="12" height="14" rx="1.5"/><path d="M8 20h10a1.5 1.5 0 0 0 1.5-1.5V8"/>', 14, 1.75),
    "scheduled_vouchers": _svg('<circle cx="12" cy="12" r="8"/><polyline points="12 7.5 12 12 15 13.8"/>', 14, 1.75),
    "invoices": _svg('<rect x="4" y="3.5" width="16" height="17" rx="2"/><line x1="8" y1="8.5" x2="16" y2="8.5"/><line x1="8" y1="12.5" x2="16" y2="12.5"/><line x1="8" y1="16.5" x2="12" y2="16.5"/>', 14, 1.75),
    "payroll": _svg('<rect x="3" y="6" width="18" height="12" rx="2"/><circle cx="12" cy="12" r="2.6"/>', 14, 1.75),
    "import": _svg('<path d="M12 15V4"/><polyline points="7.5 8.5 12 4 16.5 8.5"/><path d="M4 16v2.5A1.5 1.5 0 0 0 5.5 20h13a1.5 1.5 0 0 0 1.5-1.5V16"/>', 14, 1.75),
    "general_ledger": _svg('<path d="M3 9.5L12 4l9 5.5"/><line x1="5" y1="10" x2="5" y2="18"/><line x1="12" y1="10" x2="12" y2="18"/><line x1="19" y1="10" x2="19" y2="18"/><line x1="3" y1="19.5" x2="21" y2="19.5"/>', 14, 1.75),
    "account_ledger": _svg('<rect x="3.5" y="4" width="17" height="16" rx="2"/><line x1="3.5" y1="9.5" x2="20.5" y2="9.5"/><line x1="9.5" y1="9.5" x2="9.5" y2="20"/>', 14, 1.75),
    "trial_balance": _svg('<line x1="12" y1="4" x2="12" y2="20"/><line x1="6" y1="20" x2="18" y2="20"/><path d="M5 8h14"/><path d="M5 8l-2 5h4z"/><path d="M19 8l-2 5h4z"/>', 14, 1.75),
    "cash_flow": _svg('<polyline points="16 4 20 8 16 12"/><line x1="4" y1="8" x2="20" y2="8"/><polyline points="8 20 4 16 8 12"/><line x1="20" y1="16" x2="4" y2="16"/>', 14, 1.75),
    "reports_center": _svg('<path d="M21 12A9 9 0 1 1 12 3v9z"/><path d="M14.5 3.4A9 9 0 0 1 20.6 9.5H14.5z"/>', 14, 1.75),
    "charts": _svg('<polyline points="4 17 9 11.5 13.5 14.5 20 7"/><polyline points="15 7 20 7 20 12"/>', 14, 1.75),
    "compare": _svg('<rect x="3.5" y="5" width="7" height="14" rx="1.5"/><rect x="13.5" y="5" width="7" height="14" rx="1.5"/>', 14, 1.75),
    "budget": _svg('<circle cx="12" cy="12" r="8"/><circle cx="12" cy="12" r="4"/><circle cx="12" cy="12" r="1" fill="currentColor" stroke="none"/>', 14, 1.75),
    "cashier": _svg('<rect x="3.5" y="4" width="17" height="16" rx="2"/><line x1="7" y1="9" x2="17" y2="9"/><line x1="8" y1="13.5" x2="10" y2="13.5"/><line x1="14" y1="13.5" x2="16" y2="13.5"/><line x1="8" y1="17" x2="16" y2="17"/>', 14, 1.75),
    "counterparties": _svg('<path d="M3 20h18"/><path d="M5 20V6a1.5 1.5 0 0 1 1.5-1.5h7A1.5 1.5 0 0 1 15 6v14"/><path d="M15 10h3.5A1.5 1.5 0 0 1 20 11.5V20"/><line x1="8.5" y1="9" x2="11.5" y2="9"/><line x1="8.5" y1="13" x2="11.5" y2="13"/><line x1="8.5" y1="17" x2="11.5" y2="17"/>', 14, 1.75),
    "bank_reconciliation": _svg('<polyline points="4.5 12.5 9 17 19.5 6.5"/>', 14, 1.9),
    "fixed_assets": _svg('<path d="M12 3l8 4.5v9L12 21l-8-4.5v-9z"/><polyline points="4 7.5 12 12 20 7.5"/><line x1="12" y1="12" x2="12" y2="21"/>', 14, 1.75),
    "auxiliary": _svg('<circle cx="12" cy="12" r="2.5"/><circle cx="5" cy="6" r="2"/><circle cx="19" cy="6" r="2"/><circle cx="5" cy="18" r="2"/><circle cx="19" cy="18" r="2"/><line x1="6.7" y1="7.4" x2="10" y2="10.2"/><line x1="17.3" y1="7.4" x2="14" y2="10.2"/><line x1="6.7" y1="16.6" x2="10" y2="13.8"/><line x1="17.3" y1="16.6" x2="14" y2="13.8"/>', 14, 1.65),
    "tax": _svg('<line x1="18" y1="6" x2="6" y2="18"/><circle cx="7.5" cy="7.5" r="2"/><circle cx="16.5" cy="16.5" r="2"/>', 14, 1.8),
    "multi_currency": _svg('<circle cx="12" cy="12" r="8.5"/><ellipse cx="12" cy="12" rx="3.8" ry="8.5"/><line x1="3.8" y1="12" x2="20.2" y2="12"/>', 14, 1.65),
    "close_period": _svg('<path d="M20 12a8 8 0 0 0-13.7-5.6L4 8.7"/><polyline points="4 4.5 4 8.7 8.2 8.7"/><path d="M4 12a8 8 0 0 0 13.7 5.6L20 15.3"/><polyline points="20 19.5 20 15.3 15.8 15.3"/>', 14, 1.75),
    "audit_log": _svg('<path d="M12 3l7 3v5.5c0 4.6-3 7.8-7 9.5-4-1.7-7-4.9-7-9.5V6z"/><polyline points="9 12 11 14 15.5 9.5"/>', 16, 1.75),
    "export": _svg('<path d="M12 4v11"/><polyline points="7.5 10.5 12 15 16.5 10.5"/><path d="M4 16v2.5A1.5 1.5 0 0 0 5.5 20h13a1.5 1.5 0 0 0 1.5-1.5V16"/>', 16, 1.75),
    "import_export": _svg('<path d="M8 4v11"/><polyline points="4.5 7.5 8 4 11.5 7.5"/><path d="M16 20V9"/><polyline points="12.5 16.5 16 20 19.5 16.5"/>', 16, 1.75),
    "settings": _svg('<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09a1.65 1.65 0 0 0 1.51-1 1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33h.01a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82v.01a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/>', 16, 1.65),
    "about": _svg('<circle cx="12" cy="12" r="8.5"/><line x1="12" y1="11" x2="12" y2="16"/><circle cx="12" cy="8" r="0.9" fill="currentColor" stroke="none"/>', 16, 1.75),
}

_GRIP_SVG = (
    '<svg viewBox="0 0 12 16" width="10" height="14" fill="currentColor" aria-hidden="true">'
    '<circle cx="3.5" cy="3.5" r="1.15"/><circle cx="8.5" cy="3.5" r="1.15"/>'
    '<circle cx="3.5" cy="8" r="1.15"/><circle cx="8.5" cy="8" r="1.15"/>'
    '<circle cx="3.5" cy="12.5" r="1.15"/><circle cx="8.5" cy="12.5" r="1.15"/>'
    '</svg>'
)
_CHEVRON_SVG = _svg('<polyline points="9 6 15 12 9 18"/>', 14, 2.0)
_COLLAPSE_SVG = _svg('<polyline points="11 7 6 12 11 17"/><polyline points="17 7 12 12 17 17"/>', 15, 1.9)
_RESET_SVG = _svg('<path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><polyline points="3 3.5 3 8 7.5 8"/>', 13, 1.9)
_CLOSE_SVG = _svg('<line x1="6" y1="6" x2="18" y2="18"/><line x1="18" y1="6" x2="6" y2="18"/>', 18, 2.0)

_BOTTOM_NAV_SVGS = {
    "dashboard": _svg('<rect x="3" y="3" width="7.5" height="7.5" rx="1.6"/><rect x="13.5" y="3" width="7.5" height="7.5" rx="1.6"/><rect x="3" y="13.5" width="7.5" height="7.5" rx="1.6"/><rect x="13.5" y="13.5" width="7.5" height="7.5" rx="1.6"/>', 19, 1.8),
    "journal": _svg('<path d="M14 2.5H6.5A2 2 0 0 0 4.5 4.5v15a2 2 0 0 0 2 2h11a2 2 0 0 0 2-2V8z"/><polyline points="14 2.5 14 8 19.5 8"/><line x1="8.5" y1="13" x2="15.5" y2="13"/><line x1="8.5" y1="17" x2="13" y2="17"/>', 19, 1.8),
    "reports_center": _svg('<line x1="4" y1="20" x2="20" y2="20"/><rect x="5.5" y="11" width="3" height="6.5" rx="0.8"/><rect x="10.5" y="7" width="3" height="10.5" rx="0.8"/><rect x="15.5" y="4" width="3" height="13.5" rx="0.8"/>', 19, 1.8),
    "ai_assistant": _svg('<path d="M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9z"/><path d="M18.5 16l.8 2 2 .8-2 .8-.8 2-.8-2-2-.8 2-.8z"/>', 19, 1.8),
    "settings": _svg('<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09a1.65 1.65 0 0 0 1.51-1 1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33h.01a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82v.01a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/>', 19, 1.7),
    "general_ledger": _svg('<path d="M2.5 5.5A2.5 2.5 0 0 1 5 3h5.5A1.5 1.5 0 0 1 12 4.5V20a2 2 0 0 0-2-2H5a2.5 2.5 0 0 1-2.5-2.5z"/><path d="M21.5 5.5A2.5 2.5 0 0 0 19 3h-5.5A1.5 1.5 0 0 0 12 4.5V20a2 2 0 0 1 2-2h5a2.5 2.5 0 0 0 2.5-2.5z"/>', 19, 1.8),
}


def _get_item_svg(key: str) -> str:
    """根据二级菜单页面 key 获取对应的侧边栏矢量图标 SVG。"""
    return _ITEM_SVGS.get(key, _svg('<circle cx="12" cy="12" r="3"/>', 14, 1.8))


def _find_owner_group(page_key: str) -> str:
    """查找页面所属的一级分组键，默认返回 work。"""
    for group in _nav_groups:
        for k, _label, _icon in group["items"]:
            if k == page_key:
                return group["key"]
    return "work"


def _build_sidebar_content(sidebar_el):
    """构建稳定、免重建的语义化侧边栏 DOM（桌面手风琴 + 平板/手机抽屉品牌头与账号快捷操作区）"""
    active_group = _find_owner_group(state.current_page)
    from app.version import BRAND_NAME, VERSION_NAME

    # ── 移动端/竖屏平板抽屉顶部品牌栏（桌面端隐藏） ──
    ui.html(
        '<div class="sidebar-drawer-header">'
        '<div class="sidebar-drawer-brand">'
        '<img src="/static/icons/finance-logo.svg?v=nivo" class="sidebar-drawer-logo" alt="Nivo">'
        f'<span class="sidebar-drawer-title">{BRAND_NAME}</span>'
        f'<span class="sidebar-drawer-ver">{VERSION_NAME}</span>'
        '</div>'
        '<button type="button" id="sidebarDrawerCloseBtn" class="sidebar-drawer-close" '
        f'title="关闭导航菜单" aria-label="关闭导航菜单">{_CLOSE_SVG}</button>'
        '</div>',
        sanitize=False,
    ).classes("sidebar-contents")

    # ── 中部可滚动主体（承载 5 个手风琴分组 + 底部工具入口 + 滑动瓷白胶囊） ──
    with ui.element("div").props('id="sidebarScrollBody"').classes("sidebar-scroll-body"):
        # 滑动选中指示器（由 script.js 驱动位置、拉伸与回弹）
        ui.html('<div id="sidebarGlassCapsule" class="sidebar-active-capsule" aria-hidden="true"></div>', sanitize=False).classes("sidebar-contents")

        # 一级手风琴分组容器（支持分组级拖拽排序）
        with ui.element("div").props('id="sidebarGroupsContainer"').classes("sidebar-groups-container"):
            for group in _nav_groups:
                gkey = group["key"]
                glabel = group["label"]
                items = group["items"]
                group_svg = _GROUP_SVGS.get(gkey, _svg('<circle cx="12" cy="12" r="6"/>'))
                is_expanded = bool(state.sidebar_group_expanded.get(gkey, gkey == active_group))
                has_active_child = any(k == state.current_page for k, _, _ in items)

                block_cls = "sidebar-group-block"
                if is_expanded:
                    block_cls += " is-expanded"
                if has_active_child:
                    block_cls += " has-active-child"

                with ui.element("div").props(
                    f'data-group="{gkey}" data-group-label="{glabel}" draggable="true"'
                ).classes(block_cls):
                    # 一级分组头（含拖拽手柄 + 矢量主图标 + 分组标题 + 手风琴旋转箭头）
                    header_cls = "sidebar-group-header" + (" sidebar-group-header--expanded" if is_expanded else "")
                    expanded_str = "true" if is_expanded else "false"
                    ui.html(
                        f'<div class="{header_cls}" role="button" tabindex="0" '
                        f'data-group="{gkey}" data-group-label="{glabel}" '
                        f'aria-expanded="{expanded_str}">'
                        f'<span class="sidebar-drag-grip" title="拖拽排序分组" aria-hidden="true">{_GRIP_SVG}</span>'
                        f'<span class="sidebar-group-icon" aria-hidden="true">{group_svg}</span>'
                        f'<span class="sidebar-group-label">{glabel}</span>'
                        f'<span class="sidebar-group-chevron" aria-hidden="true">{_CHEVRON_SVG}</span>'
                        f'</div>',
                        sanitize=False,
                    ).classes("sidebar-contents")

                    # 手风琴二级菜单面板（CSS Grid 0fr <-> 1fr 丝滑折展，始终渲染子项便于悬浮导航与拖拽排序）
                    with ui.element("div").classes("sidebar-group-body"):
                        with ui.element("div").props(f'data-group-items="{gkey}"').classes("sidebar-group-body-inner"):
                            for key, label, _item_icon in items:
                                is_active = state.current_page == key
                                btn_classes = "sidebar-menu-item" + (" sidebar-menu-active" if is_active else "")
                                _p = (
                                    f'flat no-caps align="left" draggable="true" '
                                    f'data-page="{key}" data-label="{label}" data-group="{gkey}"'
                                )
                                with ui.button(color=None, on_click=lambda k=key: navigate(k)).props(_p).classes(btn_classes):
                                    ui.html(
                                        f'<span class="sidebar-item-grip" title="拖拽排序菜单" aria-hidden="true">{_GRIP_SVG}</span>'
                                        f'<span class="sidebar-item-icon" aria-hidden="true">{_get_item_svg(key)}</span>'
                                        f'<span class="sidebar-menu-label">{label}</span>',
                                        sanitize=False,
                                    ).classes("sidebar-menu-item-inner")

        # 底部工具区（置于滚动主体底部并通过 margin-top:auto 推底，共享同一滑动选中胶囊）
        with ui.element("div").props('id="sidebarUtilitySection"').classes("sidebar-utility-section"):
            ui.html('<div class="sidebar-group-divider sidebar-bottom-divider" aria-hidden="true"></div>', sanitize=False).classes("sidebar-contents")
            with ui.element("div").props('id="sidebarUtilityList"').classes("sidebar-utility-list"):
                for key, label, _item_icon in _bottom_items:
                    is_active = state.current_page == key
                    btn_classes = "sidebar-menu-item sidebar-utility-item" + (" sidebar-menu-active" if is_active else "")
                    _p = (
                        f'flat no-caps align="left" draggable="true" '
                        f'data-page="{key}" data-label="{label}" data-utility="true"'
                    )
                    with ui.button(color=None, on_click=lambda k=key: navigate(k)).props(_p).classes(btn_classes):
                        ui.html(
                            f'<span class="sidebar-item-grip" title="拖拽排序" aria-hidden="true">{_GRIP_SVG}</span>'
                            f'<span class="sidebar-item-icon sidebar-utility-icon" aria-hidden="true">{_get_item_svg(key)}</span>'
                            f'<span class="sidebar-menu-label">{label}</span>',
                            sanitize=False,
                        ).classes("sidebar-menu-item-inner")

            # 手机端抽屉内用户身份与快捷操作区（搜索 / 待办 / 退出完整可达）
            if isinstance(state.current_user, dict):
                _u_name = state.current_user.get("username", "") or "操作员"
                _u_first = _u_name[0].upper() if _u_name else "U"
                _u_role = _ROLE_LABELS.get(state.current_user.get("role"), "操作员")

                def _drawer_open_search():
                    """收起抽屉后打开全局搜索弹窗。"""
                    ui.run_javascript("window.sidebarCtrl&&window.sidebarCtrl.closeDrawer()")
                    open_global_search()

                def _drawer_open_notif():
                    """收起抽屉后打开实时待办中心。"""
                    ui.run_javascript("window.sidebarCtrl&&window.sidebarCtrl.closeDrawer()")
                    _open_notification_center()

                with ui.element("div").classes("sidebar-drawer-account"):
                    with ui.element("div").classes("sidebar-drawer-user-row"):
                        with ui.element("div").classes("sidebar-drawer-avatar"):
                            ui.label(_u_first)
                        with ui.element("div").classes("sidebar-drawer-user-info"):
                            ui.label(_u_name).classes("sidebar-drawer-user-name")
                            ui.label(_u_role).classes("sidebar-drawer-user-role")
                    with ui.element("div").classes("sidebar-drawer-actions"):
                        ui.button("搜索", icon="search", on_click=_drawer_open_search) \
                            .props("outline dense no-caps color=secondary").classes("sidebar-drawer-action-btn")
                        ui.button("待办", icon="notifications", on_click=_drawer_open_notif) \
                            .props("outline dense no-caps color=secondary").classes("sidebar-drawer-action-btn")
                        ui.button("退出", icon="logout", on_click=_do_shell_logout) \
                            .props("outline dense no-caps color=negative").classes("sidebar-drawer-action-btn")

    # ── 固定底部折展栏（始终全宽贴底可见 + 恢复默认排序按钮） ──
    ui.html(
        '<div class="sidebar-footer">'
        '<div class="sidebar-collapse-row">'
        f'<button type="button" id="sidebarCollapseBtn" class="sidebar-collapse-btn" '
        f'title="收起/展开侧边栏" aria-label="收起侧边栏">'
        f'<span class="sidebar-collapse-icon" aria-hidden="true">{_COLLAPSE_SVG}</span>'
        f'<span class="sidebar-collapse-label">收起菜单</span>'
        f'</button>'
        f'<button type="button" id="sidebarResetOrderBtn" class="sidebar-reset-order-btn" '
        f'title="恢复默认菜单排序" aria-label="恢复默认菜单排序">{_RESET_SVG}</button>'
        '</div>'
        '</div>',
        sanitize=False,
    ).classes("sidebar-contents")

    # ── 右侧边缘拖拽调宽手柄（支持 180px–340px 无级拖动，双击恢复 224px） ──
    ui.html(
        '<div id="sidebarResizeHandle" class="sidebar-resize-handle" '
        'role="separator" aria-orientation="vertical" '
        'title="拖拽调整侧边栏宽度（双击恢复默认）">'
        '<span id="sidebarWidthBadge" class="sidebar-width-badge" aria-hidden="true">224px</span>'
        '</div>',
        sanitize=False,
    ).classes("sidebar-contents")


def render_sidebar():
    """左侧导航菜单 — 创建 sidebar 容器并填充内容（幂等；≤900px 复用为固定滑出式抽屉）"""
    _init_sidebar_state()
    if state._sidebar_container is not None:
        try:
            _ = state._sidebar_container.client
            state._sidebar_container.clear()
            with state._sidebar_container:
                _build_sidebar_content(state._sidebar_container)
            return
        except RuntimeError:
            state._sidebar_container = None
    sidebar_classes = "sidebar-nav drawer-sidebar h-full"
    if state.sidebar_collapsed:
        sidebar_classes += " sidebar-collapsed"
    state._sidebar_container = ui.column().props('id="drawerSidebar"').classes(sidebar_classes)
    sidebar_el = state._sidebar_container
    with sidebar_el:
        _build_sidebar_content(sidebar_el)


def render_mobile_shell():
    """渲染移动端抽屉遮罩层与固定底部快捷导航栏（真实 NiceGUI SPA 导航，零整页重载，适配安全区）。"""
    # 全屏半透明遮罩（点击外部自动收起抽屉，点击事件由 script.js 幂等绑定）
    ui.html('<div id="drawerOverlay" class="drawer-overlay" aria-hidden="true"></div>', sanitize=False)

    # 手机端底部 5 项核心快捷导航（按权限动态判定第 5 项：有设置权显示“设置”，否则显示“账簿”）
    last_item = (
        ("settings", "设置")
        if can_access_page(state.current_user, "settings")
        else ("general_ledger", "账簿")
    )
    bottom_entries = [
        ("dashboard", "首页"),
        ("journal", "凭证"),
        ("reports_center", "报表"),
        ("ai_assistant", "AI"),
        last_item,
    ]
    cur_page = state.current_page
    with ui.element("nav").props('id="bottomNav" role="navigation" aria-label="移动端快捷导航"').classes("bottom-nav"):
        for key, label in bottom_entries:
            is_active = (cur_page == key)
            item_cls = "bottom-nav-item active" if is_active else "bottom-nav-item"
            aria_cur = ' aria-current="page"' if is_active else ""
            btn = ui.element("button").props(
                f'type="button" data-page="{key}" aria-label="{label}"{aria_cur}'
            ).classes(item_cls)
            btn.on("click", lambda _e=None, k=key: navigate(k))
            with btn:
                icon_svg = _BOTTOM_NAV_SVGS.get(key, _get_item_svg(key))
                ui.html(
                    f'<span class="bottom-nav-icon" aria-hidden="true">{icon_svg}</span>'
                    f'<span class="bottom-nav-label">{label}</span>',
                    sanitize=False,
                ).classes("bottom-nav-item-inner")


def _init_sidebar_state():
    """初始化手风琴分组状态（默认仅展开当前页面所在分组，确保 1440×900 首屏零溢出）"""
    if state.sidebar_group_expanded is None:
        owner = _find_owner_group(state.current_page)
        state.sidebar_group_expanded = {
            g["key"]: (g["key"] == owner) for g in _nav_groups
        }

