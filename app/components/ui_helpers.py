"""UI辅助函数 — Sidebar v2 重做版"""
from nicegui import ui
from app.components.state import state
from app.services import LedgerService, VoucherService, AccountService


def get_ledgers():
    return LedgerService.get_all()

def search_vouchers(keyword, limit=10):
    return VoucherService.search(state.selected_ledger_id, keyword=keyword, limit=limit)

def search_accounts_by_kw(keyword, limit=10):
    return AccountService.search(keyword, limit)
# show_voucher_detail imported locally in open_global_search to avoid circular import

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
    return "w-full text-sm bordered"

def get_table_header_classes():
    return "table-header-cell"

def show_toast(message, msg_type="info", duration=4000, icon=None, close_button=False):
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
    ui.notify(f"{display_icon} {message}", **kwargs)

def show_field_error(input_elem, message):
    try:
        input_elem.props("error")
        input_elem.props(f'title="{message}"')
    except Exception:
        pass

def show_page_error(container, title="出错了", message="请稍后重试", retry_fn=None):
    container.clear()
    with container:
        with ui.column().classes("items-center justify-center py-12 gap-3"):
            ui.label("⚠").classes("text-4xl")
            ui.label(title).classes("text-lg font-semibold").style("color:var(--c-text-primary)")
            ui.label(message).classes("text-sm").style("color:var(--c-text-secondary)")
            if retry_fn:
                ui.button("重试", color="primary", on_click=retry_fn).props("dense")

def show_modal_error(title="错误", message=""):
    with ui.dialog() as dialog, ui.card():
        ui.label(title).classes("text-lg font-semibold mb-2")
        ui.label(message).classes("text-sm").style("color:var(--c-text-secondary)")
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


def navigate(page):
    """页面导航 — 每客户端独立 Tab 架构（同步即时响应，零 timer 泄漏）"""
    if page == state.current_page and state.tabs and state.active_tab_idx < len(state.tabs):
        if state.tabs[state.active_tab_idx]["key"] == page:
            ui.run_javascript(f"window.sidebarCtrl&&window.sidebarCtrl.setActiveItem('{page}')")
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

    # 同步即时重建 tab 栏与内容区（不再在按钮 slot 内创建泄漏的 ui.timer）
    _rebuild_tabs()

    # 同步 sidebar active 类（纯视觉，不触发导航）
    ui.run_javascript(f"window.sidebarCtrl&&window.sidebarCtrl.setActiveItem('{page}')")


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


def do_inline_search(search_input):
    """Inline search — show results in dialog"""
    kw = search_input.value
    if not kw or not kw.strip():
        return
    kw = kw.strip()
    
    vouchers = search_vouchers(kw)
    accounts = search_accounts_by_kw(kw)
    
    with ui.dialog() as dialog, ui.card().style("width: 600px; max-width: 90vw;"):
        ui.label("搜索结果: %s" % kw).classes("text-lg font-bold mb-3")
        
        with ui.column().style("max-height: 500px; overflow-y: auto;"):
            if vouchers:
                ui.label("凭证 (%d)" % len(vouchers)).classes("text-xs font-bold text-grey-5 mb-1")
                for v in vouchers[:10]:
                    vno = v.get("voucher_no", "")
                    vdate = v.get("date", "")
                    vdesc = v.get("description", "")
                    vtotal = v.get("total_debit", 0)
                    
                    def make_click(vno=vno):
                        def handler():
                            dialog.close()
                            state.selected_voucher_no = vno
                            navigate("voucher_detail")
                        return handler
                    
                    with ui.row().classes("items-center gap-2 p-2 rounded cursor-pointer search-result-card w-full") \
                            .on_click(make_click()):
                        ui.icon("receipt", size="18px").style("color: var(--c-warning)")
                        ui.label(vno).classes("text-sm font-mono").style("color: var(--c-primary); min-width: 100px;")
                        ui.label(vdate).classes("text-xs").style("color: var(--c-text-muted); min-width: 80px;")
                        ui.label(vdesc[:35]).classes("text-sm flex-1").style("color: var(--c-text-secondary)")
                        ui.label("CNY {:,.2f}".format(vtotal)).classes("text-sm font-mono").style("color: var(--c-text-primary)")
            
            if accounts:
                ui.label("科目 (%d)" % len(accounts)).classes("text-xs font-bold mb-1 mt-2").style("color: var(--c-text-muted)")
                for a in accounts[:10]:
                    code = a.get("code", "")
                    name = a.get("name", "")
                    
                    def make_acct_click(c=code):
                        def handler():
                            dialog.close()
                            state.drill_down_account_code = c
                            navigate("account_ledger")
                        return handler
                    
                    with ui.row().classes("items-center gap-2 p-2 rounded cursor-pointer search-result-card w-full") \
                            .on_click(make_acct_click()):
                        ui.icon("account_tree", size="18px").style("color: var(--c-success)")
                        ui.label(code).classes("text-sm font-mono").style("color: var(--c-success); min-width: 80px;")
                        ui.label(name).classes("text-sm").style("color: var(--c-text-primary)")
            
            if not vouchers and not accounts:
                ui.label("未找到匹配「%s」的结果" % kw).classes("text-sm text-grey-5 p-4 text-center")
        
        ui.button("关闭", on_click=dialog.close).props("flat").classes("mt-2")
    
    dialog.open()


def open_global_search():
    """全局搜索弹窗"""
    with ui.dialog() as dialog, ui.card().style("width: 650px; max-width: 90vw;"):
        ui.label("全局搜索").classes("text-lg font-bold mb-3")
        
        search_input = ui.input(placeholder="输入凭证号、摘要、科目名称...", icon="search") \
            .props("autofocus outlined dense").classes("w-full")
        
        results_container = ui.column().classes("mt-3").style("max-height: 400px; overflow-y: auto;")
        
        def do_search(e=None):
            results_container.clear()
            kw = search_input.value
            if not kw or not kw.strip():
                return
            kw = kw.strip()
            
            with results_container:
                # Search vouchers
                vouchers = search_vouchers(kw)
                if vouchers:
                    ui.label("凭证 (%d)" % len(vouchers)).classes("text-xs font-bold text-grey-5 mb-1")
                    for v in vouchers[:10]:
                        vno = v.get("voucher_no", "")
                        vdate = v.get("date", "")
                        vdesc = v.get("description", "")
                        vtotal = v.get("total_debit", 0)
                        
                        def make_click(vno=vno):
                            def handler():
                                dialog.close()
                                state.selected_voucher_no = vno
                                navigate("journal")
                            return handler
                        
                        with ui.row().classes("items-center gap-2 p-2 rounded cursor-pointer search-result-card w-full") \
                                .on_click(make_click()):
                            ui.icon("receipt", size="18px").style("color: var(--c-primary)")
                            ui.label(vno).classes("text-sm font-mono").style("color: var(--c-primary); min-width: 100px;")
                            ui.label(vdate).classes("text-xs").style("color: var(--c-text-muted); min-width: 80px;")
                            ui.label(vdesc[:35]).classes("text-sm flex-1").style("color: var(--c-text-primary)")
                            ui.label("¥{:,.2f}".format(vtotal)).classes("text-sm font-mono").style("color: var(--c-text-primary)")
                
                # Search accounts
                accounts = search_accounts_by_kw(kw)
                if accounts:
                    ui.label("科目 (%d)" % len(accounts)).classes("text-xs font-bold mb-1 mt-2").style("color: var(--c-text-muted)")
                    for a in accounts[:10]:
                        code = a.get("code", "")
                        name = a.get("name", "")
                        
                        def make_acct_click(c=code):
                            def handler():
                                dialog.close()
                                state.drill_down_account_code = c
                                navigate("general_ledger")
                            return handler
                        
                        with ui.row().classes("items-center gap-2 p-2 rounded cursor-pointer search-result-card w-full") \
                                .on_click(make_acct_click()):
                            ui.icon("account_tree", size="18px").style("color: var(--c-success)")
                            ui.label(code).classes("text-sm font-mono").style("color: var(--c-success); min-width: 80px;")
                            ui.label(name).classes("text-sm").style("color: var(--c-text-primary)")
                
                if not vouchers and not accounts:
                    ui.label("未找到匹配结果").classes("text-sm p-4 text-center").style("color: var(--c-text-muted)")
        
        search_input.on("keydown.enter", do_search)
        ui.button("搜索", icon="search", on_click=do_search).props("color=primary no-caps").classes("mt-2")
    
    dialog.open()

def show_loading(text="加载中..."):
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
    """重渲染 tab 栏（仅 tab 标签部分，单行横向滚动不遮挡内容）"""
    container = state.tab_bar_container
    if container is None:
        return
    try:
        _ = container.client
    except RuntimeError:
        state.tab_bar_container = None
        return
    # 在 clear() 之前先快照 tabs 与 active_idx，避免删除触发事件的按钮后丢失引用
    tabs = list(state.tabs)
    active_idx = state.active_tab_idx
    try:
        container.clear()
        with container:
            for i, tab in enumerate(tabs):
                is_active = (i == active_idx)
                tab_label = tab["label"]
                tab_classes = "tab-item tab-item--active" if is_active else "tab-item tab-item--inactive"

                with ui.element("div").classes(f"{tab_classes} row no-wrap items-center cursor-pointer").on(
                    "click", lambda _i=i: switch_tab(_i)
                ):
                    ui.label(tab_label).classes("tab-label")
                    ui.button(icon="close", color=None).on(
                        "click.stop", lambda _i=i: close_tab(_i)
                    ).props("flat dense round size=xs").classes("tab-close-btn").style("min-width:22px;min-height:22px;")
        ui.run_javascript(
            "var a=document.querySelector('.tab-bar-row .tab-item--active');"
            "if(a&&a.scrollIntoView)a.scrollIntoView({inline:'nearest',block:'nearest'});"
        )
    except Exception as _err:
        print(f"[_rebuild_tab_bar] error: {_err}")


def _rebuild_tab_content():
    """重渲染当前 tab 的内容区（统一渲染入口，不再 fallback 到 main_content）"""
    if state.tab_contents is None:
        return
    try:
        _ = state.tab_contents.client
    except RuntimeError:
        state.tab_contents = None
        return
    from app.config import get_page_render
    state.tab_contents.clear()
    with state.tab_contents:
        try:
            render_fn = get_page_render(state.current_page)
            if render_fn:
                render_fn()
            else:
                from app.pages.dashboard import render_dashboard
                render_dashboard()
        except Exception as e:
            import traceback
            state.tab_contents.clear()
            with state.tab_contents:
                show_page_error(
                    state.tab_contents,
                    title="页面加载失败",
                    message=f"{type(e).__name__}: {e}",
                    retry_fn=_rebuild_tab_content,
                )


def switch_tab(idx):
    """切换到指定索引的 tab"""
    if idx < 0 or idx >= len(state.tabs):
        return
    if idx == state.active_tab_idx:
        return
    state.active_tab_idx = idx
    state.current_page = state.tabs[idx]["key"]
    _rebuild_tabs()
    ui.run_javascript(f"window.sidebarCtrl&&window.sidebarCtrl.setActiveItem('{state.current_page}')")


def close_tab(idx):
    """关闭指定索引的 tab"""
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
    _rebuild_tabs()
    ui.run_javascript(f"window.sidebarCtrl&&window.sidebarCtrl.setActiveItem('{state.current_page}')")


# ===== Header =====


def _auto_set_period(ledger_id):
    """切换账套时自动设置到有数据的年月"""
    try:
        import sqlite3, os
        db_path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), 'finance_v2.db')
        if not os.path.exists(db_path):
            db_path = 'finance_v2.db'
        conn = sqlite3.connect(db_path)
        c = conn.cursor()
        c.execute(
            "SELECT DISTINCT substr(v.date,1,4) as yr, substr(v.date,6,2) as mn "
            "FROM vouchers v WHERE v.ledger_id=? AND v.status='posted' "
            "ORDER BY yr DESC, mn DESC LIMIT 1",
            (ledger_id,)
        )
        row = c.fetchone()
        conn.close()
        if row:
            state.selected_year = int(row[0])
            state.selected_month = int(row[1])
    except Exception:
        pass

def render_header():
    """顶部导航栏（Phase 2：曜石金融终端风 + 磨砂玻璃 Logo + 胶囊控件 + Ctrl+K 搜索）"""
    with ui.header().props("elevated").classes("header-bar"):
        with ui.element("div").classes("header-grid"):
            with ui.row(wrap=False).classes("header-left items-center"):
                # 汉堡菜单按钮（手机端显示）
                ui.button(icon="menu", color=None, on_click=lambda: ui.run_javascript("window.sidebarCtrl&&window.sidebarCtrl.toggleDrawer()")) \
                    .props("flat dense").classes("hamburger-btn")
                ui.html('<img src="/static/icons/finance-logo.svg?v=nivo" class="header-brand-svg" alt="Nivo">', sanitize=False)
                ui.label("Nivo").classes("header-title")
                ui.label("V5.1").classes("header-version")
                with ui.element("div").classes("header-divider"):
                    pass
                ledgers = get_ledgers()
                ledger_options = {l["id"]: l['name'] for l in ledgers}
                _period_refs = {}
                if ledger_options:
                    def _on_ledger_change(e):
                        state.selected_ledger_id = e.value
                        state._dashboard_cache = None
                        _auto_set_period(e.value)
                        if "year" in _period_refs:
                            _period_refs["year"].set_value(state.selected_year)
                        if "month" in _period_refs:
                            _period_refs["month"].set_value(state.selected_month)
                        refresh_main()

                    with ui.row(wrap=False).classes("header-pill-group items-center"):
                        with ui.element("span").classes("header-live-dot").tooltip("账套在线"):
                            pass
                        ui.select(
                            options=ledger_options,
                            value=state.selected_ledger_id or (ledgers[0]["id"] if ledgers else None),
                            on_change=_on_ledger_change,
                        ).props("dense borderless").classes("header-select")

            with ui.row(wrap=False).classes("header-center header-pill-group header-period-pill items-center"):
                def _header_shift_month(delta):
                    m = state.selected_month + delta
                    y = state.selected_year
                    if m < 1:
                        m = 12
                        y -= 1
                    elif m > 12:
                        m = 1
                        y += 1
                    state.selected_year = y
                    state.selected_month = m
                    state._dashboard_cache = None
                    year_select.set_value(y)
                    month_select.set_value(m)
                    refresh_main()

                def _on_year_change(e):
                    if e.value == state.selected_year:
                        return
                    state.selected_year = e.value
                    state._dashboard_cache = None
                    refresh_main()

                def _on_month_change(e):
                    if e.value == state.selected_month:
                        return
                    state.selected_month = e.value
                    state._dashboard_cache = None
                    refresh_main()

                ui.button(icon="chevron_left", color=None, on_click=lambda: _header_shift_month(-1)) \
                    .props("flat dense round size=xs").classes("header-period-step").tooltip("上一月")
                year_select = ui.select(
                    list(range(2020,2031)), value=state.selected_year,
                    on_change=_on_year_change,
                ).props("dense borderless").classes("header-year-select")
                ui.label("年").classes("header-period-label")
                month_select = ui.select(
                    list(range(1,13)), value=state.selected_month,
                    on_change=_on_month_change,
                ).props("dense borderless").classes("header-month-select")
                _period_refs["year"] = year_select
                _period_refs["month"] = month_select
                ui.label("月").classes("header-period-label")
                ui.button(icon="chevron_right", color=None, on_click=lambda: _header_shift_month(1)) \
                    .props("flat dense round size=xs").classes("header-period-step").tooltip("下一月")

            with ui.row(wrap=False).classes("header-right items-center"):
                # Inline search box + Ctrl K hint + Enter trigger
                with ui.row(wrap=False).classes("header-search-box items-center"):
                    search_inline = ui.input(placeholder="搜索凭证、科目...") \
                        .props("dense borderless clearable").classes("header-search-input")
                    search_inline.on("keydown.enter", lambda: do_inline_search(search_inline))
                    ui.label("Ctrl K").classes("header-kbd-hint")
                    ui.button(icon="search", color=None, on_click=lambda: do_inline_search(search_inline)) \
                        .props("flat dense round").classes("header-search-icon-btn")
                if state.current_user:
                    with ui.element("div").classes("header-notif-wrapper"):
                        ui.icon("notifications").classes("header-notif-icon")
                        with ui.element("div").classes("header-notif-dot"):
                            pass
                    with ui.row(wrap=False).classes("items-center").style("gap: 8px;"):
                        _username = state.current_user.get('username', '') if state.current_user else ''
                        first_letter = _username[0].upper() if _username else "U"
                        with ui.element("div").classes("header-avatar"):
                            ui.label(first_letter)
                        with ui.column().classes("gap-0 leading-tight"):
                            ui.label(_username).classes("header-username")
                            role_text = "管理员" if (state.current_user or {}).get('role') == 'admin' else "操作员"
                            ui.label(role_text).classes("header-role")
                    ui.button(icon="biotech", color=None, on_click=lambda: ui.run_javascript("window.swarmHud&&window.swarmHud.toggle()")) \
                        .props("flat dense round").classes("header-icon-btn").props('id=swarmHudToggleBtn').tooltip("Swarm 布局体检 (Ctrl+Shift+D)")
                    ui.button(icon="edit_note", color=None, on_click=lambda: ui.run_javascript("window._annot&&window._annot.toggle()")) \
                        .props("flat dense round").classes("header-icon-btn").tooltip("标注页面")

                    def _logout():
                        from app.pages.auth import do_logout
                        do_logout()
                    ui.button(icon="logout", color=None, on_click=_logout).props("flat dense round").classes("header-icon-btn").tooltip("退出登录")


# ===== Sidebar v2 =====

# ── 分组定义（4个主分组 + 底部固定入口）──
# 按工作流组织：工作台 → 账务处理 → 报表中心 → 财务管理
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
        "label": "凭证管理",
        "icon": "edit_note",
        "svg": "/static/icons/nav-voucher.svg",
        "items": [
            ("journal", "记账凭证", "receipt_long"),
            ("journal_form", "凭证录入", "edit_note"),
            ("voucher_template", "凭证模板", "description"),
            ("scheduled_vouchers", "定时凭证", "schedule_send"),
            ("invoices", "发票管理", "receipt_long"),
            ("payroll", "工资管理", "payments"),
            ("import", "批量导入", "cloud_upload"),
        ],
    },
    {
        "key": "ledger",
        "label": "账簿查询",
        "icon": "menu_book",
        "svg": "/static/icons/nav-ledger.svg",
        "items": [
            ("general_ledger", "总账", "account_balance"),
            ("account_ledger", "明细账", "table_chart"),
            ("trial_balance", "科目余额", "summarize"),
            ("cash_flow", "现金流量", "swap_horiz"),
        ],
    },
    {
        "key": "reports",
        "label": "报表分析",
        "icon": "assessment",
        "svg": "/static/icons/nav-reports.svg",
        "items": [
            ("reports_center", "报表中心", "assessment"),
            ("charts", "图表分析", "bar_chart"),
            ("compare", "期间对比", "compare_arrows"),
            ("budget", "预算管理", "savings"),
        ],
    },
    {
        "key": "finance",
        "label": "财务管理",
        "icon": "account_balance_wallet",
        "svg": "/static/icons/nav-finance.svg",
        "items": [
            ("cashier", "出纳管理", "point_of_sale"),
            ("bank_reconciliation", "银行对账", "receipt"),
            ("fixed_assets", "固定资产", "precision_manufacturing"),
            ("auxiliary", "辅助核算", "hub"),
            ("tax", "税务管理", "receipt"),
            ("multi_currency", "多币种", "currency_exchange"),
            ("close_period", "期末结转", "sync_alt"),
        ],
    },
]

# ── 底部固定入口（不参与分组折叠）──
_bottom_items = [
    ("audit_log", "审计日志", "fact_check"),
    ("export", "数据导出", "cloud_download"),
    ("settings", "系统设置", "settings"),
    ("about", "关于", "info"),
]

_ITEM_SVG_ICONS = {
    "ai_assistant": "/static/icons/nav-ai.svg",
}


def _split_menu_tokens(text: str) -> list:
    """将菜单文案拆分为两端对齐排版单元：连续英文字母/数字作为整体（如 'AI'），每个汉字单独成元。"""
    import re
    return re.findall(r"[A-Za-z0-9]+|.", text)


def _render_justified_menu_label(text: str, role_cls: str):
    """渲染固定宽度的两端对齐菜单文字，确保所有 1 级/2 级菜单左右严格齐边、视觉长度完全一致。"""
    with ui.element("div").classes(f"sidebar-text-justified {role_cls}"):
        for tok in _split_menu_tokens(text):
            ui.label(tok).classes("sidebar-char-unit")


def _build_sidebar_content(sidebar_el):
    """向 sidebar 容器中填充纯文字两端对齐菜单（1级微软雅黑大1号加粗，2级思源宋体加粗，左右长度完全一致）"""
    # ── 分组导航 ──
    for group_idx, group in enumerate(_nav_groups):
        gkey = group["key"]
        glabel = group["label"]
        items = group["items"]
        is_expanded = state.sidebar_group_expanded.get(gkey, True)

        if group_idx > 0:
            with ui.element("div").classes("sidebar-group-divider"):
                pass

        # 1 级菜单（分组标题：比 2 级大 1 号并加粗，两端对齐与 2 级左右齐边）
        header_classes = "sidebar-group-header" + (" sidebar-group-header--expanded" if is_expanded else "")
        with ui.button(color=None, on_click=lambda _k=gkey: _toggle_sidebar_group(_k)).props(
            'flat no-caps align="left"'
        ).classes(header_classes):
            if not state.sidebar_collapsed:
                _render_justified_menu_label(glabel, "sidebar-group-label")

        # 2 级菜单（思源宋体加粗，与 1 级共享同一左右对齐轨道）
        if is_expanded and not state.sidebar_collapsed:
            for key, label, _item_icon in items:
                is_active = state.current_page == key
                btn_classes = "sidebar-menu-item" + (" sidebar-menu-active" if is_active else "")
                _p = f'flat no-caps align="left" data-page="{key}" data-label="{label}"'
                with ui.button(color=None, on_click=lambda k=key: navigate(k)).props(_p).classes(btn_classes):
                    _render_justified_menu_label(label, "sidebar-menu-label")

    # ── 底部固定区域 ──
    with ui.element("div").classes("sidebar-spacer"):
        pass
    with ui.element("div").classes("sidebar-group-divider sidebar-bottom-divider"):
        pass

    for key, label, _item_icon in _bottom_items:
        is_active = state.current_page == key
        btn_classes = "sidebar-menu-item" + (" sidebar-menu-active" if is_active else "")
        _p = f'flat no-caps align="left" data-page="{key}" data-label="{label}"'
        with ui.button(color=None, on_click=lambda k=key: navigate(k)).props(_p).classes(btn_classes):
            if state.sidebar_collapsed:
                ui.label(label[0]).classes("sidebar-menu-label sidebar-menu-label--collapsed")
            else:
                _render_justified_menu_label(label, "sidebar-menu-label")

    # ── 折叠按钮（纯文字无图标） ──
    with ui.element("div").classes("sidebar-collapse-row"):
        collapse_text = "收起菜单" if not state.sidebar_collapsed else "展开"
        ui.button(collapse_text, color=None, on_click=_toggle_sidebar_collapse).props("flat dense no-caps").classes("sidebar-collapse-btn")


def render_sidebar():
    """左侧导航菜单 — 创建 sidebar 容器并填充内容（幂等：重复调用时刷新而非重建）"""
    _init_sidebar_state()
    # 若容器仍存活则复用，避免每次页面加载都创建新 DOM 导致菜单翻倍
    if state._sidebar_container is not None:
        try:
            _ = state._sidebar_container.client
            state._sidebar_container.clear()
            with state._sidebar_container:
                _build_sidebar_content(state._sidebar_container)
            return
        except RuntimeError:
            state._sidebar_container = None
    sidebar_classes = "sidebar-nav h-full"
    if state.sidebar_collapsed:
        sidebar_classes += " sidebar-collapsed"
    state._sidebar_container = ui.column().classes(sidebar_classes)
    sidebar_el = state._sidebar_container
    with sidebar_el:
        _build_sidebar_content(sidebar_el)


def _init_sidebar_state():
    """初始化分组折叠状态（与 _nav_groups 分组键完全一致）"""
    if state.sidebar_group_expanded is None:
        state.sidebar_group_expanded = {
            "work": True,
            "voucher": True,
            "ledger": True,
            "reports": True,
            "finance": True,
        }


def _toggle_sidebar_group(gkey):
    """切换分组折叠状态并重新渲染 sidebar"""
    if state.sidebar_group_expanded is None:
        state.sidebar_group_expanded = {}
    current = state.sidebar_group_expanded.get(gkey, True)
    state.sidebar_group_expanded[gkey] = not current
    _refresh_sidebar()


def _toggle_sidebar_collapse():
    """切换 sidebar 整体折叠状态并重新渲染 sidebar"""
    state.sidebar_collapsed = not state.sidebar_collapsed
    _refresh_sidebar()


def _refresh_sidebar():
    """重新渲染 sidebar（不重建主内容）"""
    if state._sidebar_container is None:
        return
    try:
        _ = state._sidebar_container.client
    except RuntimeError:
        state._sidebar_container = None
        return
    # 更新 CSS 类
    if state.sidebar_collapsed:
        state._sidebar_container.classes("sidebar-collapsed")
    else:
        state._sidebar_container.classes(remove="sidebar-collapsed")
    # 清空旧内容，重建
    state._sidebar_container.clear()
    with state._sidebar_container:
        _build_sidebar_content(state._sidebar_container)
    ui.run_javascript("setTimeout(function(){window.sidebarCtrl&&window.sidebarCtrl.syncCapsule(false);}, 30);")
