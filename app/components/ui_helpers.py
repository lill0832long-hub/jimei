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


# ── 全站 37 页面 + 合并别名权限映射（单值表示必须具备，元组表示满足任一权限即放行） ──
_PAGE_PERMISSIONS = {
    # 工作台与 AI
    "dashboard": "view_reports",
    "group_cockpit": "view_reports",
    "ai_assistant": "ai_chat",
    # 凭证业务
    "journal": "view_reports",
    "journal_list": "view_reports",
    "voucher_detail": "view_reports",
    "journal_form": "create_voucher",
    "voucher_template": "manage_voucher_template",
    "scheduled_vouchers": "manage_voucher_template",
    "invoices": ("manage_invoice", "manage_tax", "manage_own_ledgers"),
    "tax": ("manage_tax", "manage_own_ledgers"),
    "payroll": ("manage_payroll", "manage_own_ledgers"),
    # 账簿核算
    "general_ledger": "view_reports",
    "account_ledger": "view_reports",
    "accounts": "view_reports",
    "auxiliary": "view_reports",
    # 报表与经营分析
    "reports_center": "view_reports",
    "balance_sheet": "view_reports",
    "income_statement": "view_reports",
    "cash_flow": "view_reports",
    "cash_flow_statement": "view_reports",
    "trial_balance": "view_reports",
    "charts": "view_reports",
    "compare": "view_reports",
    "budget": "view_reports",
    # 财务管理
    "cashier": ("manage_bank_account", "manage_cash_flow", "manage_own_ledgers"),
    "bank_reconciliation": ("manage_bank_account", "manage_own_ledgers"),
    "counterparties": ("manage_counterparty", "manage_arap", "manage_own_ledgers"),
    "ar_ap": ("manage_counterparty", "manage_arap", "manage_own_ledgers"),
    "aging": ("manage_counterparty", "manage_arap", "manage_own_ledgers"),
    "statement": ("manage_counterparty", "manage_arap", "manage_own_ledgers"),
    "portal_collab": "review_portal",
    "fixed_assets": ("manage_fixed_asset", "manage_own_ledgers"),
    "multi_currency": ("manage_multi_currency", "manage_own_ledgers"),
    "close_period": "close_period",
    # 数据中心与系统设置
    "import_export": ("import_data", "export_data"),
    "import": "import_data",
    "export": "export_data",
    "settings": "manage_settings",
    "audit_log": "view_audit_log",
    "setup_wizard": "manage_ledger",
    "about": "view_reports",
}

# ── 合并工作台子页签细粒度权限映射 ──
_SUBTAB_PERMISSIONS = {
    # 凭证中心
    ("journal", "list"): "view_reports",
    ("journal", "entry"): "create_voucher",
    ("journal", "templates"): "manage_voucher_template",
    # 发票与税务
    ("invoices", "invoices"): ("manage_invoice", "manage_own_ledgers"),
    ("invoices", "tax"): ("manage_tax", "manage_own_ledgers"),
    # 账簿查询
    ("general_ledger", "general"): "view_reports",
    ("general_ledger", "detail"): "view_reports",
    ("general_ledger", "balance"): "view_reports",
    # 经营分析
    ("charts", "charts"): "view_reports",
    ("charts", "compare"): "view_reports",
    # 出纳与对账
    ("cashier", "reconcile"): ("manage_bank_account", "manage_own_ledgers"),
    ("cashier", "report"): ("manage_cash_flow", "manage_own_ledgers"),
    # 客户与往来
    ("counterparties", "master"): ("manage_counterparty", "manage_arap", "manage_own_ledgers"),
    ("counterparties", "bills"): ("manage_counterparty", "manage_arap", "manage_own_ledgers"),
    ("counterparties", "aging"): ("manage_counterparty", "manage_arap", "manage_own_ledgers"),
    ("counterparties", "statement"): ("manage_counterparty", "manage_arap", "manage_own_ledgers"),
    ("counterparties", "portal"): "review_portal",
    # 报表中心
    ("reports_center", "balance_sheet"): "view_reports",
    ("reports_center", "income_statement"): "view_reports",
    ("reports_center", "cash_flow"): "view_reports",
    ("reports_center", "trial_balance"): "view_reports",
    # 数据中心
    ("import_export", "import"): "import_data",
    ("import_export", "export"): "export_data",
    # 系统设置
    ("settings", "ledger"): "manage_own_ledgers",
    ("settings", "account"): "manage_accounts",
    ("settings", "system"): "manage_users",
    ("settings", "ai_rules"): "manage_ai_rules",
    ("settings", "billing"): "manage_settings",
    ("settings", "audit"): "view_audit_log",
    ("settings", "about"): "view_reports",
}

# ── 合并工作台子页签优先序（用于为不同角色自动落位首个有权子页签，如老板进数据中心直落「数据导出」） ──
_HUB_SUBTAB_ORDER = {
    "journal": ("list", "entry", "templates"),
    "invoices": ("invoices", "tax"),
    "general_ledger": ("general", "detail", "balance"),
    "charts": ("charts", "compare"),
    "cashier": ("reconcile", "report"),
    "import_export": ("import", "export"),
    "reports_center": ("balance_sheet", "income_statement", "cash_flow", "trial_balance"),
    "settings": ("ledger", "account", "system", "ai_rules", "billing", "audit", "about"),
    "counterparties": ("master", "bills", "aging", "statement", "portal"),
}


def _has_perm_rule(user, rule, ledger_id=None) -> bool:
    """按单权限字符串或任意满足元组规则校验用户在目标账套下是否具备访问权限。"""
    if not rule:
        return True
    from app.services.auth_service import AuthService
    if isinstance(rule, (tuple, list, set)):
        return any(AuthService.check_permission(user, perm, ledger_id=ledger_id) for perm in rule)
    return AuthService.check_permission(user, rule, ledger_id=ledger_id)


def can_access_page(user, page: str, subtab: str = None, ledger_id=None) -> bool:
    """统一页面与合并子页签访问权限判定（覆盖全站 36 页，按当前活动账套生效角色精准鉴权）。"""
    if not user or not isinstance(user, dict):
        return False
    if str(user.get("role") or "").strip() == "client_portal":
        return False
    clean_page = str(page or "").strip()
    clean_sub = str(subtab).strip() if subtab not in (None, "") else None
    if not clean_page:
        return False
    if clean_page == "about" or (clean_page == "settings" and clean_sub == "about"):
        return True

    eff_lid = ledger_id if ledger_id is not None else getattr(state, "selected_ledger_id", None)
    alias = _MERGED_PAGE_ALIASES.get(clean_page)
    if alias:
        canonical_page, alias_sub = alias
        effective_sub = clean_sub or alias_sub
        alias_rule = _PAGE_PERMISSIONS.get(clean_page)
        if alias_rule and not _has_perm_rule(user, alias_rule, ledger_id=eff_lid):
            return False
        sub_rule = _SUBTAB_PERMISSIONS.get((canonical_page, effective_sub))
        if sub_rule is not None:
            return _has_perm_rule(user, sub_rule, ledger_id=eff_lid)
        return _has_perm_rule(user, _PAGE_PERMISSIONS.get(canonical_page), ledger_id=eff_lid)

    if clean_sub is not None:
        sub_rule = _SUBTAB_PERMISSIONS.get((clean_page, clean_sub))
        if sub_rule is not None:
            if not _has_perm_rule(user, sub_rule, ledger_id=eff_lid):
                return False
            if clean_page == "settings":
                return True

    req_perm = _PAGE_PERMISSIONS.get(clean_page)
    if req_perm is None:
        return _has_perm_rule(user, "view_reports", ledger_id=eff_lid)
    return _has_perm_rule(user, req_perm, ledger_id=eff_lid)


def get_default_subtab_for_user(user, page: str, ledger_id=None):
    """为指定合并工作台计算当前用户有权访问的默认首子页签（无权子页自动跳过）。"""
    candidates = _HUB_SUBTAB_ORDER.get(page)
    if not candidates:
        return _HUB_DEFAULT_SUBTABS.get(page)
    if not user or not isinstance(user, dict):
        return candidates[0]
    eff_lid = ledger_id if ledger_id is not None else getattr(state, "selected_ledger_id", None)
    for st in candidates:
        if can_access_page(user, page, subtab=st, ledger_id=eff_lid):
            return st
    return candidates[0]


def resolve_active_ledger_id():
    """按当前登录用户多账套授权边界安全解析活动账套 ID（非管理员严格限定于已授权账套集合）。"""
    user = state.current_user if isinstance(state.current_user, dict) else None
    if not user:
        state.selected_ledger_id = None
        return None
    if user.get("role") != "admin":
        from app.services.auth_service import AuthService
        auth_ids = AuthService.get_authorized_ledger_ids(user)
        if not auth_ids:
            state.selected_ledger_id = None
            return None
        cur_lid = state.selected_ledger_id
        if cur_lid not in (None, "") and int(cur_lid) in auth_ids:
            chosen = int(cur_lid)
        else:
            primary_lid = user.get("ledger_id")
            chosen = (
                int(primary_lid)
                if (primary_lid not in (None, "") and int(primary_lid) in auth_ids)
                else int(auth_ids[0])
            )
        state.selected_ledger_id = chosen
        return chosen
    if not state.selected_ledger_id:
        ledgers = LedgerService.get_all()
        if ledgers:
            state.selected_ledger_id = ledgers[0]["id"]
    return state.selected_ledger_id


def ensure_user_ledger_id():
    """返回当前登录用户被授权的活动账套 ID（委托角色安全解析函数 resolve_active_ledger_id）。"""
    return resolve_active_ledger_id()


def render_guarded_page():
    """统一受控页面分发器（首屏 render_page 与站内 navigate/switch_tab/refresh_main 共用同一权限与多账套守卫）。"""
    user = state.current_user if isinstance(state.current_user, dict) else None
    page = state.current_page
    hub_tabs = getattr(state, "_hub_tabs", None) or {}
    subtab = hub_tabs.get(page)
    lid = resolve_active_ledger_id()

    if not can_access_page(user, page, subtab=subtab, ledger_id=lid):
        with ui.card().classes("w-full"):
            with ui.card_section().classes("py-6 px-4"):
                with ui.row().classes("items-center gap-2"):
                    ui.icon("block", size="22px").classes("text-negative")
                    ui.label("无权访问该功能页面").classes("text-base font-bold text-negative")
                ui.label("当前账号在所选账套下的角色缺少访问权限，如需开通请联系企业负责人或系统管理员。").classes("text-sm mt-1").style("color:var(--c-text-muted)")
                if page != "dashboard" and can_access_page(user, "dashboard", ledger_id=lid):
                    ui.button("返回仪表盘", icon="dashboard", color="primary", on_click=lambda: navigate("dashboard")).props("dense outline no-caps").classes("mt-3")
        return

    if user and user.get("role") != "admin" and lid is None:
        if not (page == "about" or (page == "settings" and subtab == "about")):
            with ui.card().classes("w-full"):
                with ui.card_section().classes("py-6 px-4"):
                    with ui.row().classes("items-center gap-2"):
                        ui.icon("warning_amber", size="22px").classes("text-warning")
                        ui.label("当前账号未绑定账套").classes("text-base font-bold text-warning")
                    ui.label("该账号尚未分配所属企业账套，无法访问账务数据，请联系企业负责人或系统管理员完成账套授权。").classes("text-sm mt-1").style("color:var(--c-text-muted)")
            return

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
        from nicegui import core as _ng_core
        if getattr(_ng_core, "loop", None) is None:
            return
    except Exception:
        return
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


# ===== 导航 =====

# 导航到这些页面时需要保留 selected_voucher_no
_PAGES_KEEPING_VOUCHER = {"voucher_detail", "journal"}

# 合并工作台默认首子标签页（点击侧边栏/底栏主入口时用于复位默认首视图）
_HUB_DEFAULT_SUBTABS = {
    "journal": "list",
    "invoices": "invoices",
    "general_ledger": "general",
    "charts": "charts",
    "cashier": "reconcile",
    "import_export": "import",
    "reports_center": "balance_sheet",
    "settings": "ledger",
    "counterparties": "master",
}

# 非侧边栏直属子页到归属主菜单的映射（用于保持侧边栏分组展开与高亮同步）
_SUBPAGE_SIDEBAR_MAP = {
    "voucher_detail": "journal",
    "setup_wizard": "settings",
}


def drill_down_to_voucher(voucher_no):
    """报表钻取：从报表或明细账点击凭证号 → 强制切换至凭证中心「凭证列表」并定位该凭证详情。"""
    state.selected_voucher_no = voucher_no
    state.drill_down_voucher_no = None
    state.drill_down_account_code = None
    navigate("journal", subtab="list", _keep_voucher=True)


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


def _run_js_safe(js_code: str) -> None:
    """安全向当前活跃客户端下发前端脚本，兼容无事件循环测试环境与触发源槽位刚被清理的场景。"""
    try:
        from nicegui import core as _ng_core
        if getattr(_ng_core, "loop", None) is None:
            return
    except Exception:
        return
    try:
        ui.run_javascript(js_code)
    except RuntimeError:
        live_client = state.get_active_client()
        if live_client is not None:
            try:
                live_client.run_javascript(js_code)
            except Exception:
                pass


def _url_subtab_for(page: str, subtab=None) -> str:
    """计算需要写入浏览器 URL 查询串的子标签键值（默认首子标签省略以保持 URL 简洁）。"""
    effective = subtab if subtab is not None else ((getattr(state, "_hub_tabs", None) or {}).get(page) or "")
    if not effective or effective == _HUB_DEFAULT_SUBTABS.get(page):
        return ""
    return str(effective)


def sync_url_subtab(page: str, subtab: str = "", replace: bool = True) -> None:
    """将合并工作台内部子标签切换同步至浏览器地址栏，确保 F5 刷新停留在当前子页签。"""
    import json as _json
    pg_js = _json.dumps(str(page or "dashboard"))
    sub_js = _json.dumps(_url_subtab_for(page, subtab))
    rep_js = "true" if replace else "false"
    _run_js_safe(f"window.nivoRouter&&window.nivoRouter.syncUrl({pg_js},{sub_js},{rep_js})")


def _sync_nav_element_classes(page: str) -> None:
    """同步服务端侧边栏与移动端底栏按钮激活类，防止 NiceGUI/Vue 重绘将高亮回弹至初始页。"""
    canonical = _canonical_sidebar_page(page)
    sync = getattr(state, "_shell_sync", None)
    if not isinstance(sync, dict):
        return
    sb_btns = sync.get("sidebar_buttons")
    if isinstance(sb_btns, dict):
        dead_keys = []
        for k, btn in sb_btns.items():
            try:
                _ = btn.client
                if k == canonical:
                    btn.classes(add="sidebar-menu-active")
                else:
                    btn.classes(remove="sidebar-menu-active")
            except Exception:
                dead_keys.append(k)
        for k in dead_keys:
            sb_btns.pop(k, None)
    bn_btns = sync.get("bottom_nav_buttons")
    if isinstance(bn_btns, dict):
        dead_bn = []
        for k, btn in bn_btns.items():
            try:
                _ = btn.client
                if k == canonical:
                    btn.classes(add="active")
                else:
                    btn.classes(remove="active")
            except Exception:
                dead_bn.append(k)
        for k in dead_bn:
            bn_btns.pop(k, None)


def _sync_shell_after_nav(
    page: str,
    close_drawer: bool = True,
    resize_charts: bool = True,
    subtab=None,
    push_history: bool = True,
    replace_history: bool = False,
    reset_scroll: bool = True,
):
    """导航或切换标签后合并单次轻量 JS：同步侧栏/底栏高亮、归零滚动条、同步浏览器历史、按需收抽屉与重绘图表。"""
    import json as _json
    _sync_nav_element_classes(page)
    pg_js = _json.dumps(str(page or ""))
    js_parts = [f"window.sidebarCtrl&&window.sidebarCtrl.setActiveItem({pg_js})"]
    if reset_scroll:
        js_parts.append("window.nivoResponsive&&window.nivoResponsive.resetScroll()")
    if close_drawer:
        js_parts.append("window.sidebarCtrl&&window.sidebarCtrl.closeDrawer({fromNav:true})")
    if push_history or replace_history:
        sub_js = _json.dumps(_url_subtab_for(page, subtab))
        rep_js = "true" if replace_history else "false"
        js_parts.append(f"window.nivoRouter&&window.nivoRouter.syncUrl({pg_js},{sub_js},{rep_js})")
    if resize_charts:
        js_parts.append("window.nivoResponsive&&window.nivoResponsive.scheduleChartResize(120)")
    _run_js_safe(";".join(js_parts))


def _close_shell_dialogs():
    """统一关闭并销毁壳层搜索弹窗、待办提醒弹窗与改密弹窗，防止切页/切账套/登出后残留遮罩或旧数据。"""
    _close_prev_search_dialog()
    for attr_name in ("_notif_dialog", "_pwd_dialog"):
        prev_dlg = getattr(state, attr_name, None)
        if prev_dlg is not None:
            try:
                prev_dlg.close()
                prev_dlg.delete()
            except Exception:
                pass
            setattr(state, attr_name, None)


def _schedule_safe_nav(fn):
    """在弹窗关闭后通过短延时定时器安全触发导航，避免销毁当前事件槽位；无事件循环时直接同步执行。"""
    try:
        ui.timer(0.02, fn, once=True)
    except Exception:
        fn()


def _prepare_route_exit(
    target_page: str,
    *,
    target_subtab=None,
    keep_voucher: bool = False,
    keep_drill: bool = False,
):
    """执行统一路由退出清场：关壳层弹窗、递增导航代数并按目标页精准清理过期跨页瞬态。"""
    _close_shell_dialogs()
    state.bump_nav_generation()
    eff_keep_voucher = bool(keep_voucher) or (
        target_page == "voucher_detail" and bool(state.selected_voucher_no)
    )
    eff_keep_drill = bool(keep_drill) or (
        target_page == "general_ledger"
        and bool(state.drill_down_account_code or getattr(state, "_drill_account_code", None))
    )
    eff_keep_template = (
        target_page == "journal"
        and target_subtab == "entry"
        and bool(getattr(state, "_pending_template_id", None))
    )
    eff_keep_ai_draft = (
        target_page == "journal"
        and target_subtab == "entry"
        and bool(getattr(state, "_pending_ai_voucher_draft", None))
    )
    state.clear_page_transient(
        target_page=target_page,
        keep_voucher=eff_keep_voucher,
        keep_drill=eff_keep_drill,
        keep_template=eff_keep_template,
        keep_ai_draft=eff_keep_ai_draft,
    )


def navigate(page, subtab=None, push_history: bool = True, *, _keep_voucher: bool = False, _keep_drill: bool = False):
    """页面导航 — 每客户端独立 Tab 架构（支持显式 subtab、合并别名、URL 历史同步与离页脏态清理）。"""
    alias = _MERGED_PAGE_ALIASES.get(page)
    forced_subtab = subtab
    if alias:
        page, alias_subtab = alias
        if not forced_subtab:
            forced_subtab = alias_subtab

    if getattr(state, "_hub_tabs", None) is None:
        state._hub_tabs = {}

    default_sub = (
        get_default_subtab_for_user(state.current_user, page, ledger_id=state.selected_ledger_id)
        if page in _HUB_DEFAULT_SUBTABS
        else None
    )
    has_incoming_drill = bool(_keep_drill) or bool(
        page == "general_ledger"
        and (state.drill_down_account_code or getattr(state, "_drill_account_code", None))
    )
    has_incoming_voucher = bool(_keep_voucher) or (
        page == "voucher_detail" and bool(state.selected_voucher_no)
    )

    if forced_subtab is not None:
        state._hub_tabs[page] = forced_subtab
        effective_subtab = forced_subtab
    elif default_sub is not None:
        cur_sub = state._hub_tabs.get(page, default_sub)
        if (
            page == state.current_page
            and state.tabs
            and state.active_tab_idx < len(state.tabs)
            and state.tabs[state.active_tab_idx]["key"] == page
        ):
            # 同页再次点击主菜单：若停在非首子页、带有旧凭证详情或旧账簿钻取，则复位至默认首视图
            need_reset = (
                cur_sub != default_sub
                or (page == "journal" and bool(state.selected_voucher_no) and not has_incoming_voucher)
                or (
                    page == "general_ledger"
                    and (bool(getattr(state, "_al_selected_code", None)) or bool(getattr(state, "_gl_selected_code", "")))
                    and not has_incoming_drill
                )
            )
            if not need_reset:
                _close_shell_dialogs()
                _sync_shell_after_nav(
                    page,
                    close_drawer=True,
                    resize_charts=False,
                    subtab="",
                    push_history=False,
                    reset_scroll=True,
                )
                return
        # 正常从主菜单进入合并工作台时复位默认首子标签，防止跨入口死粘上次钻取或录入子页
        state._hub_tabs[page] = default_sub
        effective_subtab = default_sub
    else:
        effective_subtab = ""
        if (
            page == state.current_page
            and state.tabs
            and state.active_tab_idx < len(state.tabs)
            and state.tabs[state.active_tab_idx]["key"] == page
            and not (page == "voucher_detail" and has_incoming_voucher)
        ):
            _close_shell_dialogs()
            _sync_shell_after_nav(
                page,
                close_drawer=True,
                resize_charts=False,
                subtab="",
                push_history=False,
                reset_scroll=True,
            )
            return

    _prepare_route_exit(
        page,
        target_subtab=effective_subtab,
        keep_voucher=has_incoming_voucher,
        keep_drill=has_incoming_drill,
    )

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

    # 先同步 sidebar / bottom-nav active 状态、归零滚动条、更新浏览器 URL 并收起移动抽屉
    _sync_shell_after_nav(
        page,
        close_drawer=True,
        resize_charts=True,
        subtab=effective_subtab,
        push_history=push_history,
        reset_scroll=True,
    )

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


# ── 全局快捷搜索直达功能索引（严格受 can_access_page 角色与子页权限过滤） ──
_QUICK_SEARCH_TARGETS = (
    ("dashboard", None, "仪表盘 · 经营总览", "工作台", "仪表盘 首页 经营 驾驶舱 dashboard", "dashboard"),
    ("group_cockpit", None, "多公司集团总览驾驶舱", "工作台", "集团 多公司 总览 驾驶舱 汇总 对比 group cockpit", "corporate_fare"),
    ("ai_assistant", None, "AI 财务副驾驶", "工作台", "ai 助手 体检 参谋 识票 问答", "smart_toy"),
    ("journal", "list", "凭证列表（查阅与套打）", "凭证业务", "凭证 列表 查询 套打 审核 journal", "receipt_long"),
    ("journal", "entry", "凭证录入（新建凭证）", "凭证业务", "录凭证 录入 新增 制单 记账 journal entry", "post_add"),
    ("journal", "templates", "凭证模板与定时凭证", "凭证业务", "模板 定时 自动 凭证 template", "schedule_send"),
    ("invoices", "invoices", "发票台账", "发票与税务", "发票 数电票 红章 核验 invoice", "receipt"),
    ("invoices", "tax", "增值税管理", "发票与税务", "税务 增值税 报税 tax", "percent"),
    ("payroll", None, "工资管理", "凭证业务", "工资 薪酬 社保 个税 payroll", "payments"),
    ("general_ledger", "general", "总分类账", "账簿核算", "总账 总分类账 账簿 ledger", "account_balance"),
    ("general_ledger", "detail", "科目明细账", "账簿核算", "明细账 科目 流水 detail", "table_chart"),
    ("general_ledger", "balance", "科目余额表", "账簿核算", "科目余额 余额表 balance", "summarize"),
    ("auxiliary", None, "辅助核算", "账簿核算", "辅助 核算 项目 部门 auxiliary", "hub"),
    ("reports_center", "balance_sheet", "资产负债表", "报表分析", "资产负债 报表 balance sheet", "assessment"),
    ("reports_center", "income_statement", "利润表", "报表分析", "利润 损益 收入 费用 报表 income", "assessment"),
    ("reports_center", "cash_flow", "现金流量表", "报表分析", "现金流 现金流量 报表 cash flow", "assessment"),
    ("reports_center", "trial_balance", "试算平衡表", "报表分析", "试算 平衡 报表 trial", "assessment"),
    ("charts", "charts", "经营分析图表", "报表分析", "图表 经营 分析 趋势 charts", "bar_chart"),
    ("charts", "compare", "多期间对比", "报表分析", "期间 对比 同比 环比 compare", "compare_arrows"),
    ("budget", None, "预算管理", "报表分析", "预算 计划 控制 budget", "savings"),
    ("cashier", "reconcile", "银行对账", "财务管理", "银行 流水 对账 出纳 调节 reconcile", "sync_alt"),
    ("cashier", "report", "资金报表", "财务管理", "资金 现金 日记账 报表 cashier", "account_balance_wallet"),
    ("counterparties", "master", "客户与往来主档", "财务管理", "客户 供应商 往来 主档 counterparty", "business"),
    ("counterparties", "bills", "应收应付单据", "财务管理", "应收 应付 核销 收款 付款 ar ap", "request_quote"),
    ("counterparties", "aging", "账龄分析与催收", "财务管理", "账龄 逾期 催收 授信 aging", "hourglass_top"),
    ("counterparties", "statement", "往来对账单", "财务管理", "对账单 签认 statement", "fact_check"),
    ("counterparties", "portal", "客户自助协同审批", "财务管理", "门户 客户 协同 审单 注册 审批 portal", "support_agent"),
    ("fixed_assets", None, "固定资产管理", "财务管理", "固定资产 折旧 资产 fixed asset", "precision_manufacturing"),
    ("multi_currency", None, "多币种与汇率", "财务管理", "多币种 外币 汇率 currency", "currency_exchange"),
    ("close_period", None, "期末结转与结账", "财务管理", "结账 反结账 期末 结转 损益 close", "sync_alt"),
    ("import_export", "import", "批量导入", "数据中心", "导入 批量 excel csv import", "upload_file"),
    ("import_export", "export", "数据导出", "数据中心", "导出 下载 excel pdf export", "download"),
    ("settings", "ledger", "账套与企业管理", "系统设置", "账套 企业 期初 自审 设置 ledger", "account_balance"),
    ("settings", "account", "会计科目管理", "系统设置", "科目 设置 编码 account", "account_tree"),
    ("settings", "system", "成员与权限管理", "系统设置", "成员 用户 权限 角色 账号 密码 users", "group"),
    ("settings", "ai_rules", "AI 规则与知识库", "系统设置", "ai 规则 知识库 配置 rules", "tune"),
    ("settings", "billing", "套餐与卡密激活", "系统设置", "套餐 卡密 续费 升级 激活 权益 配额 billing license", "workspace_premium"),
    ("settings", "audit", "审计日志", "系统设置", "审计 日志 操作 记录 追溯 audit", "history"),
    ("settings", "about", "关于系统", "帮助与关于", "关于 版本 许可 about", "info"),
)


def get_permitted_search_targets(user, keyword: str = "", ledger_id=None) -> list[dict]:
    """返回当前用户在活动账套下有权访问的快捷功能直达入口（按关键词筛选，严格隐藏无权入口）。"""
    if not user or not isinstance(user, dict):
        return []
    eff_lid = ledger_id if ledger_id is not None else getattr(state, "selected_ledger_id", None)
    kw_low = str(keyword or "").strip().lower()
    show_gc_nav = _can_show_group_cockpit_nav(user, ledger_id=eff_lid)
    matched = []
    for pg, st, label, group_lbl, kws, ic in _QUICK_SEARCH_TARGETS:
        if not can_access_page(user, pg, subtab=st, ledger_id=eff_lid):
            continue
        if pg == "group_cockpit" and not kw_low and not show_gc_nav:
            continue
        if kw_low:
            haystack = f"{label} {group_lbl} {kws} {pg} {st or ''}".lower()
            if kw_low not in haystack:
                continue
        matched.append({
            "page": pg,
            "subtab": st,
            "label": label,
            "category": group_lbl,
            "icon": ic,
        })
    return matched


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
    """执行顶部快捷搜索框检索并在弹窗中展示按角色过滤的功能直达、凭证与科目结果。"""
    kw = search_input.value
    if not kw or not kw.strip():
        return
    kw = kw.strip()
    user = state.current_user if isinstance(state.current_user, dict) else None
    lid = resolve_active_ledger_id()
    can_vouchers = can_access_page(user, "journal", subtab="list", ledger_id=lid) if user else True
    can_accounts = can_access_page(user, "general_ledger", subtab="detail", ledger_id=lid) if user else True
    quick_targets = get_permitted_search_targets(user, kw, ledger_id=lid)[:8] if user else []

    try:
        vouchers = search_vouchers(kw) if can_vouchers else []
        accounts = search_accounts_by_kw(kw) if can_accounts else []
    except Exception as e:
        show_toast(friendly_error(e, "快捷搜索", logger_obj=_logger), "error")
        return
    _close_prev_search_dialog()

    with ui.dialog() as dialog, ui.card().style("width: 600px; max-width: 95vw;"):
        state._search_dialog = dialog
        ui.label("搜索结果: %s" % kw).classes("text-lg font-bold mb-3")

        with ui.column().classes("w-full").style("max-height: 500px; overflow-y: auto;"):
            if quick_targets:
                ui.label("功能直达 (%d)" % len(quick_targets)).classes("text-xs font-bold mb-1").style("color: var(--c-text-muted)")
                for tgt in quick_targets:
                    t_pg = tgt["page"]
                    t_st = tgt["subtab"]

                    def make_quick_click(pg=t_pg, st=t_st):
                        """构造功能直达搜索行的点击跳转回调。"""
                        def handler(_e=None):
                            """关闭搜索弹窗、清空搜索框并跳转至对应有权功能页面。"""
                            try:
                                search_input.set_value("")
                            except Exception:
                                pass
                            _close_prev_search_dialog()
                            _schedule_safe_nav(lambda _p=pg, _s=st: navigate(_p, subtab=_s))
                        return handler

                    with ui.row().classes("items-center flex-wrap gap-2 p-2 rounded cursor-pointer search-result-card w-full") \
                            .on("click", make_quick_click()):
                        ui.icon(tgt["icon"], size="18px").style("color: var(--c-primary)")
                        ui.label(tgt["label"]).classes("text-sm font-medium flex-1 min-w-0").style("color: var(--c-text-primary)")
                        ui.badge(tgt["category"], color="secondary").props("outline")

            if vouchers:
                ui.label("凭证 (%d)" % len(vouchers)).classes("text-xs font-bold text-grey-5 mb-1 mt-2")
                for v in vouchers[:10]:
                    vno = str(v.get("voucher_no") or "")
                    vdate = str(v.get("date") or "")
                    vdesc = str(v.get("description") or "")
                    vtotal = float(v.get("total_debit") or 0)

                    def make_click(vno=vno):
                        """构造凭证搜索结果行的点击跳转回调。"""
                        def handler(_e=None):
                            """关闭搜索弹窗、清空搜索框并跳转至凭证中心列表定位该凭证详情。"""
                            try:
                                search_input.set_value("")
                            except Exception:
                                pass
                            _close_prev_search_dialog()
                            state.selected_voucher_no = vno
                            _schedule_safe_nav(lambda _v=vno: (setattr(state, "selected_voucher_no", _v), navigate("journal", subtab="list", _keep_voucher=True)))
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
                            """关闭搜索弹窗、清空搜索框并钻取到指定科目明细账。"""
                            try:
                                search_input.set_value("")
                            except Exception:
                                pass
                            _close_prev_search_dialog()
                            state.drill_down_account_code = c
                            _schedule_safe_nav(lambda _c=c: (setattr(state, "drill_down_account_code", _c), navigate("general_ledger", subtab="detail", _keep_drill=True)))
                        return handler

                    with ui.row().classes("items-center flex-wrap gap-2 p-2 rounded cursor-pointer search-result-card w-full") \
                            .on("click", make_acct_click()):
                        ui.icon("account_tree", size="18px").style("color: var(--c-success)")
                        ui.label(code).classes("text-sm font-mono").style("color: var(--c-success); min-width: 80px;")
                        ui.label(name).classes("text-sm").style("color: var(--c-text-primary)")

            if not quick_targets and not vouchers and not accounts:
                ui.label("未找到匹配「%s」的结果" % kw).classes("text-sm text-grey-5 p-4 text-center")

        with ui.row().classes("w-full justify-end mt-2"):
            ui.button("关闭", on_click=dialog.close).props("flat no-caps")

    dialog.open()


def open_global_search():
    """打开移动端/平板与桌面通用的全局搜索弹窗（按当前角色动态过滤功能直达、凭证与科目检索）。"""
    _close_prev_search_dialog()
    user = state.current_user if isinstance(state.current_user, dict) else None
    lid = resolve_active_ledger_id()
    with ui.dialog() as dialog, ui.card().style("width: 650px; max-width: 95vw;"):
        state._search_dialog = dialog
        ui.label("全局搜索").classes("text-lg font-bold mb-3")

        search_input = ui.input(placeholder="输入功能名称、凭证号、摘要、科目...") \
            .props("autofocus outlined dense clearable").classes("w-full")
        with search_input.add_slot("prepend"):
            ui.icon("search").style("color: var(--c-text-muted)")

        results_container = ui.column().classes("w-full mt-3").style("max-height: 400px; overflow-y: auto;")

        def _render_default_shortcuts():
            """在搜索词为空时展示当前角色有权访问的常用快捷功能入口。"""
            results_container.clear()
            shortcuts = get_permitted_search_targets(user, "", ledger_id=lid)[:8] if user else []
            if not shortcuts:
                return
            with results_container:
                ui.label("快捷功能直达").classes("text-xs font-bold mb-1").style("color: var(--c-text-muted)")
                with ui.row().classes("w-full flex-wrap gap-2"):
                    for tgt in shortcuts:
                        t_pg = tgt["page"]
                        t_st = tgt["subtab"]

                        def _go_quick(_e=None, pg=t_pg, st=t_st):
                            """关闭全局搜索弹窗并跳转至所选快捷功能入口。"""
                            _close_prev_search_dialog()
                            _schedule_safe_nav(lambda _p=pg, _s=st: navigate(_p, subtab=_s))

                        ui.button(tgt["label"], icon=tgt["icon"], on_click=_go_quick) \
                            .props("outline dense no-caps size=sm color=secondary")

        def do_search(_e=None):
            """根据输入关键词实时检索按角色过滤的功能直达、凭证与科目并刷新结果列表。"""
            results_container.clear()
            kw = search_input.value
            if not kw or not kw.strip():
                _render_default_shortcuts()
                return
            kw = kw.strip()
            cur_lid = resolve_active_ledger_id()
            can_vouchers = can_access_page(user, "journal", subtab="list", ledger_id=cur_lid) if user else True
            can_accounts = can_access_page(user, "general_ledger", subtab="detail", ledger_id=cur_lid) if user else True
            quick_targets = get_permitted_search_targets(user, kw, ledger_id=cur_lid)[:8] if user else []

            try:
                vouchers = search_vouchers(kw) if can_vouchers else []
                accounts = search_accounts_by_kw(kw) if can_accounts else []
            except Exception as e:
                show_toast(friendly_error(e, "全局搜索", logger_obj=_logger), "error")
                return

            with results_container:
                if quick_targets:
                    ui.label("功能直达 (%d)" % len(quick_targets)).classes("text-xs font-bold mb-1").style("color: var(--c-text-muted)")
                    for tgt in quick_targets:
                        t_pg = tgt["page"]
                        t_st = tgt["subtab"]

                        def make_quick_click(pg=t_pg, st=t_st):
                            """构造全局搜索功能直达行的点击跳转回调。"""
                            def handler(_e=None):
                                """关闭全局搜索弹窗并跳转至目标功能页面。"""
                                _close_prev_search_dialog()
                                _schedule_safe_nav(lambda _p=pg, _s=st: navigate(_p, subtab=_s))
                            return handler

                        with ui.row().classes("items-center flex-wrap gap-2 p-2 rounded cursor-pointer search-result-card w-full") \
                                .on("click", make_quick_click()):
                            ui.icon(tgt["icon"], size="18px").style("color: var(--c-primary)")
                            ui.label(tgt["label"]).classes("text-sm font-medium flex-1 min-w-0").style("color: var(--c-text-primary)")
                            ui.badge(tgt["category"], color="secondary").props("outline")

                # 检索凭证
                if vouchers:
                    ui.label("凭证 (%d)" % len(vouchers)).classes("text-xs font-bold text-grey-5 mb-1 mt-2")
                    for v in vouchers[:10]:
                        vno = str(v.get("voucher_no") or "")
                        vdate = str(v.get("date") or "")
                        vdesc = str(v.get("description") or "")
                        vtotal = float(v.get("total_debit") or 0)

                        def make_click(vno=vno):
                            """构造全局搜索凭证行的点击跳转回调。"""
                            def handler(_e=None):
                                """关闭全局搜索弹窗并跳转到凭证中心列表定位指定凭证详情。"""
                                _close_prev_search_dialog()
                                state.selected_voucher_no = vno
                                _schedule_safe_nav(lambda _v=vno: (setattr(state, "selected_voucher_no", _v), navigate("journal", subtab="list", _keep_voucher=True)))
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
                                """关闭全局搜索弹窗并钻取到账簿查询「科目明细账」筛选指定科目。"""
                                _close_prev_search_dialog()
                                state.drill_down_account_code = c
                                _schedule_safe_nav(lambda _c=c: (setattr(state, "drill_down_account_code", _c), navigate("general_ledger", subtab="detail", _keep_drill=True)))
                            return handler

                        with ui.row().classes("items-center flex-wrap gap-2 p-2 rounded cursor-pointer search-result-card w-full") \
                                .on("click", make_acct_click()):
                            ui.icon("account_tree", size="18px").style("color: var(--c-success)")
                            ui.label(code).classes("text-sm font-mono").style("color: var(--c-success); min-width: 80px;")
                            ui.label(name).classes("text-sm").style("color: var(--c-text-primary)")

                if not quick_targets and not vouchers and not accounts:
                    ui.label("未找到匹配结果").classes("text-sm p-4 text-center").style("color: var(--c-text-muted)")

        _render_default_shortcuts()
        search_input.on("keydown.enter", do_search)
        with ui.row().classes("w-full justify-end gap-2 mt-2"):
            ui.button("关闭", on_click=dialog.close).props("flat no-caps")
            ui.button("搜索", icon="search", on_click=do_search).props("color=primary no-caps")

    dialog.open()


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
    """重渲染当前 tab 的内容区（先对齐壳层选择器再快照容器清空，杜绝触发源槽位失效致白屏；异常经 friendly_error 脱敏）。"""
    sync_shell_selectors()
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
    """切换到指定索引的 tab（退出清理弹窗与跨页脏态、同步 URL 与滚位，再重建内容区）。"""
    if idx < 0 or idx >= len(state.tabs):
        return
    if idx == state.active_tab_idx:
        return
    target_page = state.tabs[idx]["key"]
    target_subtab = (getattr(state, "_hub_tabs", None) or {}).get(target_page)
    _prepare_route_exit(
        target_page,
        target_subtab=target_subtab,
        keep_voucher=(target_page in _PAGES_KEEPING_VOUCHER and bool(state.selected_voucher_no)),
    )
    state.active_tab_idx = idx
    state.current_page = target_page
    _sync_shell_after_nav(
        target_page,
        close_drawer=False,
        resize_charts=True,
        subtab=target_subtab,
        push_history=True,
        reset_scroll=True,
    )
    _rebuild_tabs()


def close_tab(idx):
    """关闭指定索引的 tab（关闭非激活 tab 仅重绘标签栏绝不清空当前页表单；关闭激活 tab 则安全切换邻近页）。"""
    tabs = state.tabs
    if idx < 0 or idx >= len(tabs):
        return
    closing_active = (idx == state.active_tab_idx)
    closed_key = tabs[idx]["key"]
    tabs.pop(idx)

    # 清理已关闭工作台的陈旧子标签记忆，防止下次重新打开粘滞旧子页
    hub_tabs = getattr(state, "_hub_tabs", None)
    if isinstance(hub_tabs, dict):
        hub_tabs.pop(closed_key, None)

    if not closing_active:
        if idx < state.active_tab_idx:
            state.active_tab_idx -= 1
        _rebuild_tab_bar()
        return

    if len(tabs) == 0:
        state.tabs = [{"key": "dashboard", "label": state.get_tab_label("dashboard")}]
        state.active_tab_idx = 0
        state.current_page = "dashboard"
    else:
        new_idx = max(0, idx - 1)
        state.active_tab_idx = new_idx
        state.current_page = tabs[new_idx]["key"]

    target_page = state.current_page
    target_subtab = (getattr(state, "_hub_tabs", None) or {}).get(target_page)
    _prepare_route_exit(target_page, target_subtab=target_subtab)
    _sync_shell_after_nav(
        target_page,
        close_drawer=False,
        resize_charts=True,
        subtab=target_subtab,
        push_history=True,
        reset_scroll=True,
    )
    _rebuild_tabs()


# ===== Header & Mobile Shell =====


_ROLE_LABELS = {
    "admin": "超级管理员",
    "boss": "老板",
    "tenant_admin": "全能企业主",
    "finance_manager": "财务主管",
    "accountant_cashier": "会计·出纳",
    "accountant": "会计·出纳",
    "reviewer": "审核员",
    "poster": "过账员",
    "viewer": "只读顾问",
    "client_portal": "客户门户",
}

_ROLE_BADGE_VARIANTS = {
    "admin": "admin",
    "boss": "boss",
    "tenant_admin": "owner",
    "finance_manager": "manager",
    "accountant_cashier": "accountant",
    "accountant": "accountant",
    "reviewer": "viewer",
    "poster": "viewer",
    "viewer": "viewer",
}

_ALL_ROLE_BADGE_CLASSES = tuple(f"header-role-badge--{v}" for v in sorted(set(_ROLE_BADGE_VARIANTS.values())))
_ALL_PLAN_TONE_CLASSES = (
    "header-plan-pill--info",
    "header-plan-pill--success",
    "header-plan-pill--warning",
    "header-plan-pill--danger",
)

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
            "notif_badges": [],
            "role_badges": [],
            "mode_badges": [],
            "ledger_count_badges": [],
            "plan_badges": [],
            "expired_banners": [],
        }
        state._shell_sync = sync
    else:
        for k in ("notif_badges", "role_badges", "mode_badges", "ledger_count_badges", "plan_badges", "expired_banners"):
            sync.setdefault(k, [])
    return sync


def _get_plan_badge_state(user, ledger_id=None, summary=None) -> dict:
    """计算当前用户在活动账套下顶栏套餐状态微标与到期只读提示条的展示状态。"""
    default_hidden = {
        "visible": False,
        "label": "",
        "tone": "info",
        "is_readonly": False,
        "banner_message": "",
        "can_billing": False,
    }
    if not user or not isinstance(user, dict):
        return default_hidden
    if str(user.get("role") or "").strip() in ("admin", "client_portal"):
        return default_hidden
    eff_lid = ledger_id if ledger_id is not None else getattr(state, "selected_ledger_id", None)
    data = summary
    if data is None:
        try:
            from app.services.entitlement_service import EntitlementService
            data = EntitlementService.get_entitlement_summary(user, ledger_id=eff_lid)
        except Exception:
            return default_hidden
    if not isinstance(data, dict):
        return default_hidden
    if data.get("is_admin_exempt") or data.get("is_legacy_fallback"):
        return default_hidden
    tone = str(data.get("badge_tone") or "info").strip().lower()
    if tone not in ("info", "success", "warning", "danger"):
        tone = "info"
    is_ro = bool(data.get("is_readonly"))
    label = str(data.get("badge_label") or data.get("plan_name") or "").strip()
    if not label:
        return default_hidden
    banner_msg = str(data.get("banner_message") or "").strip()
    if is_ro and not banner_msg:
        banner_msg = "当前企业套餐已到期，已平滑转为只读可导出保护模式（历史账务数据安全保留），请输入激活卡密续费恢复写入。"
    return {
        "visible": True,
        "label": label,
        "tone": "danger" if is_ro else tone,
        "is_readonly": is_ro,
        "banner_message": banner_msg,
        "can_billing": can_access_page(user, "settings", subtab="billing", ledger_id=eff_lid),
    }


def _open_billing_from_shell() -> None:
    """响应顶栏/手机条套餐微标或到期提示条点击，按权限跳转至套餐与卡密激活页签。"""
    user = state.current_user if isinstance(state.current_user, dict) else None
    lid = resolve_active_ledger_id() if user else state.selected_ledger_id
    if can_access_page(user, "settings", subtab="billing", ledger_id=lid):
        navigate("settings", subtab="billing", push_history=True)
    else:
        show_toast("请联系企业负责人前往「系统设置 → 套餐与卡密」激活卡密或续费升级", "info")


def refresh_plan_badge(summary=None) -> dict:
    """实时刷新顶栏、手机上下文条的套餐微标及全站到期只读保护条（兑换卡密或切账套后调用）。"""
    sync = _get_shell_sync()
    user = state.current_user if isinstance(state.current_user, dict) else None
    info = _get_plan_badge_state(user, ledger_id=state.selected_ledger_id, summary=summary)
    tone_cls = f"header-plan-pill--{info['tone']}"
    remove_cls = " ".join(c for c in _ALL_PLAN_TONE_CLASSES if c != tone_cls)

    alive_pills = []
    for item in sync.get("plan_badges", []):
        try:
            pill_el, icon_el, lbl_el = item
            _ = pill_el.client
            pill_el.set_visibility(bool(info["visible"]))
            if info["visible"]:
                lbl_el.set_text(info["label"])
                icon_el.props(f"name={'lock_clock' if info['is_readonly'] else 'workspace_premium'}")
                pill_el.classes(add=tone_cls, remove=remove_cls)
            alive_pills.append(item)
        except Exception:
            continue
    sync["plan_badges"][:] = alive_pills

    alive_banners = []
    for item in sync.get("expired_banners", []):
        try:
            wrap_el, msg_el, btn_el = item
            _ = wrap_el.client
            show_banner = bool(info["visible"] and info["is_readonly"])
            wrap_el.set_visibility(show_banner)
            if show_banner:
                msg_el.set_text(info["banner_message"])
                if btn_el is not None:
                    btn_el.set_visibility(bool(info["can_billing"]))
            alive_banners.append(item)
        except Exception:
            continue
    sync["expired_banners"][:] = alive_banners
    return info


def _get_user_role_display(user, ledger_id=None, ledgers_count=None) -> tuple[str, str, str, str]:
    """解析用户在当前活动账套下的生效角色编码、标准中文角色名、单/多账套标签与徽章样式变体。"""
    if not user or not isinstance(user, dict):
        return "", "操作员", "单账套", "header-role-badge--viewer"
    from app.services.auth_service import ACCOUNT_MODE_LABELS, AuthService
    eff_lid = ledger_id if ledger_id is not None else getattr(state, "selected_ledger_id", None)
    eff_role = AuthService.get_effective_role(user, ledger_id=eff_lid) or str(user.get("role") or "viewer")
    role_label = AuthService.get_role_label(eff_role) or _ROLE_LABELS.get(eff_role, "操作员")
    raw_mode = str(user.get("account_mode") or "single").strip().lower()
    auth_ids = user.get("authorized_ledger_ids") or []
    is_multi = (
        eff_role == "admin"
        or raw_mode == "multi"
        or (ledgers_count is not None and int(ledgers_count) > 1)
        or len(auth_ids) > 1
    )
    mode_label = ACCOUNT_MODE_LABELS.get("multi" if is_multi else "single", "多账套" if is_multi else "单账套")
    variant = _ROLE_BADGE_VARIANTS.get(eff_role, "viewer")
    return eff_role, role_label, mode_label, f"header-role-badge--{variant}"


def refresh_role_badges(ledgers_count=None) -> None:
    """实时同步顶栏、用户菜单与移动抽屉内的中文角色徽章及单/多账套标签（切账套后立即生效）。"""
    sync = _get_shell_sync()
    user = state.current_user if isinstance(state.current_user, dict) else None
    if not user:
        return
    if ledgers_count is None:
        cached = sync.get("ledgers_cache")
        if cached and isinstance(cached[1], list):
            ledgers_count = len(cached[1])
    _eff_role, role_label, mode_label, variant_cls = _get_user_role_display(
        user, ledger_id=state.selected_ledger_id, ledgers_count=ledgers_count
    )
    alive_roles = []
    for el in sync.get("role_badges", []):
        try:
            _ = el.client
            el.set_text(role_label)
            remove_cls = " ".join(c for c in _ALL_ROLE_BADGE_CLASSES if c != variant_cls)
            el.classes(add=variant_cls, remove=remove_cls)
            alive_roles.append(el)
        except Exception:
            continue
    sync["role_badges"][:] = alive_roles

    alive_modes = []
    for el in sync.get("mode_badges", []):
        try:
            _ = el.client
            el.set_text(mode_label)
            if mode_label == "多账套":
                el.classes(add="header-mode-tag--multi", remove="header-mode-tag--single")
            else:
                el.classes(add="header-mode-tag--single", remove="header-mode-tag--multi")
            alive_modes.append(el)
        except Exception:
            continue
    sync["mode_badges"][:] = alive_modes

    if ledgers_count is not None:
        cnt_val = int(ledgers_count)
        alive_cnts = []
        for el in sync.get("ledger_count_badges", []):
            try:
                _ = el.client
                el.set_text(f"{cnt_val}套")
                el.set_visibility(cnt_val > 1)
                alive_cnts.append(el)
            except Exception:
                continue
        sync["ledger_count_badges"][:] = alive_cnts

    menu_items = sync.get("user_menu_items")
    if isinstance(menu_items, dict):
        lid_cur = state.selected_ledger_id
        vis_map = {
            "settings": can_access_page(user, "settings", ledger_id=lid_cur),
            "billing": can_access_page(user, "settings", subtab="billing", ledger_id=lid_cur),
            "audit_log": can_access_page(user, "audit_log", ledger_id=lid_cur),
            "notif": _user_has_any_notif_access(user, ledger_id=lid_cur),
            "change_password": _can_change_own_password(user),
        }
        dead_m = []
        for mkey, mel in menu_items.items():
            try:
                _ = mel.client
                mel.set_visibility(bool(vis_map.get(mkey, True)))
            except Exception:
                dead_m.append(mkey)
        for mkey in dead_m:
            menu_items.pop(mkey, None)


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
    """按当前登录用户多账套授权边界解析可见账套列表（所有非管理员统一走 AuthService.get_authorized_ledgers）。"""
    _u_cur = state.current_user if isinstance(state.current_user, dict) else None
    if not _u_cur:
        state.selected_ledger_id = None
        return []
    global_ver = _get_shell_global_cache_version()
    auth_sig = tuple(_u_cur.get("authorized_ledger_ids") or ())
    cache_sig = (
        _u_cur.get("id"),
        _u_cur.get("role"),
        _u_cur.get("ledger_id"),
        auth_sig,
        global_ver,
    )
    sync = _get_shell_sync()
    if use_session_cache and global_ver is not None:
        cached = sync.get("ledgers_cache")
        if cached is not None and cached[0] == cache_sig:
            return cached[1]
    from app.services.auth_service import AuthService
    result = AuthService.get_authorized_ledgers(_u_cur) or []
    valid_ids = [int(l["id"]) for l in result if l.get("id") is not None]
    if not valid_ids:
        state.selected_ledger_id = None
    elif state.selected_ledger_id in (None, "") or int(state.selected_ledger_id) not in valid_ids:
        default_l = next((l for l in result if l.get("is_default")), None)
        state.selected_ledger_id = int(default_l["id"]) if default_l else valid_ids[0]
    else:
        state.selected_ledger_id = int(state.selected_ledger_id)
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


def sync_shell_selectors():
    """幂等对齐桌面顶栏与手机上下文条中的账套、年份与月份下拉控件，消除子页改期间后的显示撕裂。"""
    if getattr(state, "_syncing_shell", False):
        return
    sync = getattr(state, "_shell_sync", None)
    if not isinstance(sync, dict):
        return
    state._syncing_shell = True
    try:
        if state.selected_ledger_id is not None:
            _sync_select_list(sync.get("ledger_selects", []), state.selected_ledger_id)
        y, m = _clamp_period(state.selected_year, state.selected_month)
        _sync_select_list(sync.get("year_selects", []), y)
        _sync_select_list(sync.get("month_selects", []), m)
    finally:
        state._syncing_shell = False


# ── 待办计数项与对应权限页签映射（用于按角色精准裁剪待办角标与弹窗卡片） ──
_NOTIF_COUNT_SPECS = (
    ("pending_docs_count", "待审票据", "orange", "counterparties", "portal"),
    ("open_tickets_count", "待回工单", "blue", "counterparties", "portal"),
    ("pending_registrations_count", "待审注册", "teal", "counterparties", "portal"),
    ("disputed_statements_count", "对账异议", "negative", "counterparties", "portal"),
    ("overdue_bills_count", "逾期应收", "negative", "counterparties", "aging"),
    ("over_credit_count", "超授信", "purple", "counterparties", "aging"),
)


def filter_notifications_for_user(user, notif_data: dict, ledger_id=None) -> dict:
    """按当前用户在活动账套下的页面与子页签权限过滤待办条目与汇总角标，隐藏无权直达入口。"""
    raw = notif_data if isinstance(notif_data, dict) else {}
    raw_counts = raw.get("counts") or {}
    raw_items = raw.get("items") or []
    eff_lid = ledger_id if ledger_id is not None else getattr(state, "selected_ledger_id", None)
    if not user or not isinstance(user, dict):
        return {"counts": {}, "items": [], "total_badge": 0, "visible_specs": []}

    filtered_counts = {}
    visible_specs = []
    total_badge = 0
    for ckey, clabel, ccolor, cpage, csub in _NOTIF_COUNT_SPECS:
        if can_access_page(user, cpage, subtab=csub, ledger_id=eff_lid):
            val = max(0, int(raw_counts.get(ckey) or 0))
            filtered_counts[ckey] = val
            visible_specs.append((ckey, clabel, ccolor, cpage, csub))
            total_badge += val

    filtered_items = [
        it for it in raw_items
        if isinstance(it, dict)
        and can_access_page(user, it.get("page"), subtab=it.get("subtab"), ledger_id=eff_lid)
    ]
    return {
        "counts": filtered_counts,
        "items": filtered_items,
        "total_badge": total_badge,
        "visible_specs": visible_specs,
    }


def _user_has_any_notif_access(user, ledger_id=None) -> bool:
    """判断当前用户是否至少具备一项待办中心目标页面的访问权限。"""
    if not user or not isinstance(user, dict):
        return False
    eff_lid = ledger_id if ledger_id is not None else getattr(state, "selected_ledger_id", None)
    return any(
        can_access_page(user, pg, subtab=st, ledger_id=eff_lid)
        for _k, _l, _c, pg, st in _NOTIF_COUNT_SPECS
    )


def refresh_notif_badge(count=None) -> int:
    """实时重算并更新桌面顶栏待办红点角标（按当前角色与活动账套权限过滤无权条目）。"""
    sync = _get_shell_sync()
    badges = sync.get("notif_badges", [])
    cnt = count
    if cnt is None:
        cnt = 0
        try:
            lid = state.selected_ledger_id
            user = state.current_user if isinstance(state.current_user, dict) else None
            if lid and user and _user_has_any_notif_access(user, ledger_id=lid):
                from app.services import PortalService as _PortalSvc
                raw = _PortalSvc.get_accountant_notifications(int(lid)) or {}
                filtered = filter_notifications_for_user(user, raw, ledger_id=lid)
                cnt = int(filtered.get("total_badge") or 0)
        except Exception:
            cnt = 0
    cnt = max(0, int(cnt or 0))
    label = "99+" if cnt > 99 else str(cnt)
    alive = []
    for badge in badges:
        try:
            _ = badge.client
            badge.set_text(label)
            badge.set_visibility(cnt > 0)
            alive.append(badge)
        except Exception:
            continue
    badges[:] = alive
    return cnt


def refresh_ledger_selector(select_ledger_id=None):
    """重新加载授权账套列表并同步刷新顶栏与手机上下文条的账套下拉选项、角色/套餐徽章、集团入口及待办角标。"""
    sync = _get_shell_sync()
    user = state.current_user if isinstance(state.current_user, dict) else None
    prev_show_gc = _can_show_group_cockpit_nav(user, ledger_id=state.selected_ledger_id) if user else False
    sync.pop("ledgers_cache", None)
    if user and user.get("id"):
        try:
            from app.services.auth_service import AuthService
            fresh = AuthService.get_by_id(int(user["id"]))
            if fresh:
                user["account_mode"] = fresh.get("account_mode", user.get("account_mode", "single"))
                user["authorized_ledger_ids"] = list(fresh.get("authorized_ledger_ids") or [])
                if fresh.get("ledger_id") is not None:
                    user["ledger_id"] = fresh["ledger_id"]
        except Exception:
            pass
    ledgers = _resolve_authorized_ledgers(use_session_cache=False)
    ledger_options = {l["id"]: l["name"] for l in ledgers}
    if select_ledger_id is not None and int(select_ledger_id) in ledger_options:
        state.selected_ledger_id = int(select_ledger_id)
    elif state.selected_ledger_id not in ledger_options and ledgers:
        state.selected_ledger_id = ledgers[0]["id"]
    state._syncing_shell = True
    try:
        alive = []
        for sel in sync.get("ledger_selects", []):
            try:
                _ = sel.client
                if hasattr(sel, "set_options"):
                    sel.set_options(ledger_options, value=state.selected_ledger_id)
                else:
                    sel.options = ledger_options
                    sel.set_value(state.selected_ledger_id)
                    sel.update()
                alive.append(sel)
            except Exception:
                continue
        sync["ledger_selects"][:] = alive
        y, m = _clamp_period(state.selected_year, state.selected_month)
        _sync_select_list(sync.get("year_selects", []), y)
        _sync_select_list(sync.get("month_selects", []), m)
    finally:
        state._syncing_shell = False
    refresh_role_badges(ledgers_count=len(ledgers))
    refresh_plan_badge()
    refresh_notif_badge()
    new_show_gc = _can_show_group_cockpit_nav(user, ledger_id=state.selected_ledger_id) if user else False
    if new_show_gc != prev_show_gc:
        if state._sidebar_container is not None:
            render_sidebar()
        _refresh_mobile_bottom_nav()
        _run_js_safe("window.sidebarCtrl&&window.sidebarCtrl.init(true)")


def _prune_unauthorized_tabs(user, ledger_id) -> bool:
    """切账套导致有效角色变化时，清理已打开标签中无权访问的页面并返回标签集合是否变更。"""
    tabs = list(state.tabs or [])
    if not tabs:
        return False
    hub_tabs = getattr(state, "_hub_tabs", None) or {}
    kept = []
    for t in tabs:
        key = t.get("key")
        st = hub_tabs.get(key)
        if can_access_page(user, key, subtab=st, ledger_id=ledger_id):
            kept.append(t)
        elif key in _HUB_DEFAULT_SUBTABS and can_access_page(user, key, subtab=None, ledger_id=ledger_id):
            # 主工作台仍可访问但原子页签无权（如老板从录入页切入）：自动重置为默认有权子页
            if isinstance(hub_tabs, dict):
                hub_tabs[key] = get_default_subtab_for_user(user, key, ledger_id=ledger_id)
            kept.append(t)
    if not kept:
        kept = [{"key": "dashboard", "label": state.get_tab_label("dashboard")}]
    changed = [t["key"] for t in kept] != [t["key"] for t in tabs]
    if changed:
        cur_key = state.current_page
        state.tabs = kept
        new_idx = next((i for i, t in enumerate(kept) if t["key"] == cur_key), 0)
        state.active_tab_idx = new_idx
    return changed


def _apply_ledger_change(new_ledger_id):
    """统一处理多账套切换：强校验授权边界、清理跨账套脏态、同步角色徽章/侧栏/底栏与当前页权限守卫。"""
    if getattr(state, "_syncing_shell", False) or new_ledger_id in (None, ""):
        return
    _cur = state.current_user if isinstance(state.current_user, dict) else None
    from app.services.auth_service import AuthService
    if not _cur or not AuthService.can_access_ledger(_cur, new_ledger_id):
        return
    target_lid = int(new_ledger_id)
    prev_lid = state.selected_ledger_id
    if prev_lid is not None and int(prev_lid) == target_lid:
        return
    prev_role = AuthService.get_effective_role(_cur, ledger_id=prev_lid)
    _close_shell_dialogs()
    sync = _get_shell_sync()
    state._syncing_shell = True
    try:
        state.clear_ledger_scoped()
        state.selected_ledger_id = target_lid
        _auto_set_period(target_lid)
        _sync_select_list(sync["ledger_selects"], state.selected_ledger_id)
        _sync_select_list(sync["year_selects"], state.selected_year)
        _sync_select_list(sync["month_selects"], state.selected_month)
    finally:
        state._syncing_shell = False

    new_role = AuthService.get_effective_role(_cur, ledger_id=target_lid)
    refresh_role_badges()
    refresh_plan_badge()
    refresh_notif_badge()

    tabs_pruned = False
    if new_role != prev_role:
        if state._sidebar_container is not None:
            render_sidebar()
        _refresh_mobile_bottom_nav()
        tabs_pruned = _prune_unauthorized_tabs(_cur, target_lid)
        _run_js_safe("window.sidebarCtrl&&window.sidebarCtrl.init(true)")

    cur_sub = (getattr(state, "_hub_tabs", None) or {}).get(state.current_page)
    if not can_access_page(_cur, state.current_page, subtab=cur_sub, ledger_id=target_lid):
        show_toast("已切换账套，当前角色无权访问原页面，已返回仪表盘", "info")
        navigate("dashboard", push_history=True)
    elif state.current_page == "voucher_detail":
        navigate("journal", subtab="list", push_history=True)
    else:
        if tabs_pruned:
            _rebuild_tab_bar()
        _sync_nav_element_classes(state.current_page)
        refresh_main()


def switch_to_ledger_and_navigate(
    ledger_id: int,
    target_page: str = "dashboard",
    subtab: str = None,
    *,
    keep_period: bool = True,
) -> bool:
    """安全切换至指定授权账套并跳转目标页面（供集团总览一键下钻子公司；严检授权、清脏态并同步顶栏与 URL）。"""
    _cur = state.current_user if isinstance(state.current_user, dict) else None
    from app.services.auth_service import AuthService
    if not _cur or ledger_id in (None, "") or not AuthService.can_access_ledger(_cur, ledger_id):
        show_toast("无权切换至未授权的企业账套", "warning")
        return False

    target_lid = int(ledger_id)
    prev_lid = state.selected_ledger_id
    prev_role = AuthService.get_effective_role(_cur, ledger_id=prev_lid)
    switching = prev_lid is None or int(prev_lid) != target_lid

    if switching:
        _close_shell_dialogs()
        sync = _get_shell_sync()
        state._syncing_shell = True
        try:
            state.clear_ledger_scoped()
            state.selected_ledger_id = target_lid
            if not keep_period:
                _auto_set_period(target_lid)
            _sync_select_list(sync["ledger_selects"], state.selected_ledger_id)
            _sync_select_list(sync["year_selects"], state.selected_year)
            _sync_select_list(sync["month_selects"], state.selected_month)
        finally:
            state._syncing_shell = False

        new_role = AuthService.get_effective_role(_cur, ledger_id=target_lid)
        refresh_role_badges()
        refresh_plan_badge()
        refresh_notif_badge()
        if new_role != prev_role:
            if state._sidebar_container is not None:
                render_sidebar()
            _refresh_mobile_bottom_nav()
            _prune_unauthorized_tabs(_cur, target_lid)
            _run_js_safe("window.sidebarCtrl&&window.sidebarCtrl.init(true)")

    req_page = str(target_page or "dashboard").strip() or "dashboard"
    req_sub = str(subtab).strip() if subtab not in (None, "") else None
    if not can_access_page(_cur, req_page, subtab=req_sub, ledger_id=target_lid):
        show_toast("当前角色在目标公司账套下无权访问该页面，已跳转仪表盘", "info")
        req_page = "dashboard"
        req_sub = None

    navigate(req_page, subtab=req_sub, push_history=True)
    return True


def _apply_period_shift(delta):
    """按月步进切换会计期间（±1月，钳制在 2020-01 至 2030-12），清理旧月选中凭证并双向同步选择器。"""
    if getattr(state, "_syncing_shell", False):
        return
    y, m = _clamp_period(state.selected_year, state.selected_month + int(delta))
    if y == state.selected_year and m == state.selected_month:
        return
    _close_prev_search_dialog()
    sync = _get_shell_sync()
    state._syncing_shell = True
    try:
        state.selected_year = y
        state.selected_month = m
        state.selected_voucher_no = None
        state._dashboard_cache = None
        state._dashboard_cache_key = None
        state.bump_nav_generation()
        _sync_select_list(sync["year_selects"], y)
        _sync_select_list(sync["month_selects"], m)
    finally:
        state._syncing_shell = False
    refresh_main()


def _apply_year_change(new_year):
    """统一处理年份下拉变更，清理旧期选中凭证并双向同步桌面顶栏与手机上下文条。"""
    if getattr(state, "_syncing_shell", False) or new_year is None:
        return
    y = max(_PERIOD_MIN_YEAR, min(_PERIOD_MAX_YEAR, int(new_year)))
    if y == state.selected_year:
        return
    _close_prev_search_dialog()
    sync = _get_shell_sync()
    state._syncing_shell = True
    try:
        state.selected_year = y
        state.selected_voucher_no = None
        state._dashboard_cache = None
        state._dashboard_cache_key = None
        state.bump_nav_generation()
        _sync_select_list(sync["year_selects"], y)
    finally:
        state._syncing_shell = False
    refresh_main()


def _apply_month_change(new_month):
    """统一处理月份下拉变更，清理旧期选中凭证并双向同步桌面顶栏与手机上下文条。"""
    if getattr(state, "_syncing_shell", False) or new_month is None:
        return
    m = max(1, min(12, int(new_month)))
    if m == state.selected_month:
        return
    _close_prev_search_dialog()
    sync = _get_shell_sync()
    state._syncing_shell = True
    try:
        state.selected_month = m
        state.selected_voucher_no = None
        state._dashboard_cache = None
        state._dashboard_cache_key = None
        state.bump_nav_generation()
        _sync_select_list(sync["month_selects"], m)
    finally:
        state._syncing_shell = False
    refresh_main()


def _open_notification_center():
    """打开实时财务与客户待办提醒中心弹窗（按当前角色与活动账套权限过滤无权条目与快捷入口）。"""
    from app.services import PortalService as _PortalSvc
    _cur_lid = resolve_active_ledger_id()
    user = state.current_user if isinstance(state.current_user, dict) else None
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
        raw_data = _PortalSvc.get_accountant_notifications(int(_cur_lid)) or {}
    except Exception as e:
        show_toast(friendly_error(e, "加载待办提醒", logger_obj=_logger), "error")
        return
    filtered = filter_notifications_for_user(user, raw_data, ledger_id=_cur_lid)
    total_badge = filtered["total_badge"]
    refresh_notif_badge(total_badge)
    counts = filtered["counts"]
    items = filtered["items"]
    visible_specs = filtered["visible_specs"]
    can_aging = can_access_page(user, "counterparties", subtab="aging", ledger_id=_cur_lid)
    can_portal = can_access_page(user, "counterparties", subtab="portal", ledger_id=_cur_lid)

    dlg = ui.dialog()
    state._notif_dialog = dlg

    def _close_dlg():
        """关闭并销毁当前待办提醒弹窗并清空状态引用。"""
        try:
            dlg.close()
            dlg.delete()
        except Exception:
            pass
        if getattr(state, "_notif_dialog", None) is dlg:
            state._notif_dialog = None

    with dlg, ui.card().classes("w-[520px] max-w-full"):
        with ui.card_section().classes("row items-center justify-between pb-2"):
            with ui.row().classes("items-center gap-2"):
                ui.icon("notifications_active", color="primary", size="22px")
                ui.label("实时财务与客户待办中心").classes("text-base font-bold")
            ui.badge(f"{total_badge} 项待办", color="primary" if total_badge else "positive")
        with ui.card_section().classes("pt-0 gap-2"):
            if visible_specs:
                with ui.row().classes("w-full gap-2 flex-wrap text-xs"):
                    for ckey, clabel, ccolor, _pg, _st in visible_specs:
                        ui.badge(f"{clabel} {counts.get(ckey, 0)}", color=ccolor).props("outline")
                ui.separator()
            if not items:
                with ui.column().classes("w-full items-center py-6 gap-1"):
                    ui.icon("verified", color="positive", size="32px")
                    ui.label("全部待办已清空").classes("text-sm font-semibold")
                    empty_desc = (
                        "当前角色聚焦只读报表与账簿分析，无须处理待办审批事项。"
                        if not visible_specs
                        else "当前账套在您权限范围内无待处理提醒或预警。"
                    )
                    ui.label(empty_desc).classes("text-xs text-grey-6")
            else:
                for it in items:
                    sev_col = {"negative": "negative", "warning": "orange", "info": "blue"}.get(it.get("severity"), "primary")

                    def _jump(_e=None, pg=it["page"], st=it["subtab"]):
                        """点击待办条目后先关窗再延迟安全切换至对应工作台子标签。"""
                        _close_dlg()
                        _schedule_safe_nav(lambda _p=pg, _s=st: navigate(_p, subtab=_s))

                    with ui.row().classes("w-full items-center justify-between p-2.5 rounded border cursor-pointer hover:bg-grey-1").style("border-color:#E2E8F0").on("click", _jump):
                        with ui.column().classes("gap-0 flex-1 min-w-0"):
                            ui.label(it["title"]).classes("text-sm font-semibold")
                            ui.label(it["detail"]).classes("text-xs text-grey-6")
                        ui.badge("去处理 →", color=sev_col).props("outline")
        with ui.card_section().classes("row justify-between items-center flex-wrap gap-2 pt-0"):
            with ui.row().classes("gap-1"):
                if can_aging:
                    def _go_aging():
                        """快捷跳转至客户与往来的账龄分析及催收子标签页。"""
                        _close_dlg()
                        _schedule_safe_nav(lambda: navigate("counterparties", subtab="aging"))

                    ui.button("账龄与催收", on_click=_go_aging).props("flat dense no-caps size=sm color=primary")
                if can_portal:
                    def _go_portal_tab():
                        """快捷跳转至客户与往来的客户自助协同子标签页。"""
                        _close_dlg()
                        _schedule_safe_nav(lambda: navigate("counterparties", subtab="portal"))

                    ui.button("客户自助协同", on_click=_go_portal_tab).props("flat dense no-caps size=sm color=primary")
            ui.button("关闭", on_click=_close_dlg).props("flat dense no-caps")
    dlg.open()


def _can_change_own_password(user) -> bool:
    """判断当前登录身份是否为可自助修改本人密码的内部工作台账号（覆盖全部非 client_portal 已登录角色）。"""
    if not isinstance(user, dict) or not user.get("id"):
        return False
    role = str(user.get("role") or "").strip().lower()
    return bool(role) and role != "client_portal"


def _check_own_password_inputs(old_password: str, new_password: str, confirm_password: str) -> tuple[str, str]:
    """校验自助修改密码三项输入，返回 `(错误字段键, 友好中文提示)`；全部通过时返回 `("", "")`。"""
    old_pwd = str(old_password or "")
    new_pwd = str(new_password or "")
    confirm_pwd = str(confirm_password or "")
    if not old_pwd:
        return "old", "请输入当前密码"
    if not new_pwd:
        return "new", "请输入新密码（至少 8 位且包含字母和数字）"
    if len(new_pwd) < 8 or not (any(ch.isalpha() for ch in new_pwd) and any(ch.isdigit() for ch in new_pwd)):
        return "new", "新密码至少需要 8 位，且必须同时包含字母和数字"
    if not confirm_pwd:
        return "confirm", "请再次输入新密码进行确认"
    if new_pwd != confirm_pwd:
        return "confirm", "两次输入的新密码不一致，请重新核对"
    if new_pwd == old_pwd:
        return "new", "新密码不能与当前密码相同"
    return "", ""


def _build_cookie_exchange_js(exchange_token: str, *, await_result: bool = False) -> str:
    """构造纯 ES5 浏览器脚本，通过一次性令牌调用 `/api/v1/auth/exchange-cookie` 刷新当前端 HttpOnly 会话 Cookie。"""
    import json as _json

    tok_js = _json.dumps(str(exchange_token or ""))
    if await_result:
        return (
            "(function(){"
            f"var tok={tok_js};"
            "return fetch('/api/v1/auth/exchange-cookie',{"
            "method:'POST',credentials:'same-origin',"
            "headers:{'Content-Type':'application/json'},"
            "body:JSON.stringify({token:tok})"
            "}).then(function(r){return !!(r&&r.ok);},function(){return false;});"
            "})()"
        )
    return (
        "(function(){try{"
        f"var tok={tok_js};"
        "fetch('/api/v1/auth/exchange-cookie',{"
        "method:'POST',credentials:'same-origin',"
        "headers:{'Content-Type':'application/json'},"
        "body:JSON.stringify({token:tok})"
        "}).catch(function(){});"
        "}catch(e){}})();"
    )


def _sync_user_after_password_change(res: dict, cur_actor: dict) -> tuple[dict, int, str]:
    """在改密成功后同步当前会话 `state.current_user['token_version']` 并签发一次性 HttpOnly Cookie 换取令牌。"""
    from app.security import create_cookie_exchange_token

    new_user = res.get("user") if isinstance(res, dict) and isinstance(res.get("user"), dict) else None
    fallback_tv = int(cur_actor.get("token_version") or 1) + 1
    new_tv = int(
        (res or {}).get("token_version")
        or (new_user or {}).get("token_version")
        or fallback_tv
    )
    cookie_user = dict(new_user) if new_user is not None else dict(cur_actor)
    cookie_user["token_version"] = new_tv

    cur_state_user = state.current_user if isinstance(state.current_user, dict) else None
    if cur_state_user is not None and int(cur_state_user.get("id") or 0) == int(cookie_user.get("id") or 0):
        if new_user is not None:
            for k, v in new_user.items():
                if k != "password_hash":
                    cur_state_user[k] = v
        cur_state_user["token_version"] = new_tv

    exchange_tok = create_cookie_exchange_token(cookie_user, ttl_seconds=30)
    return cookie_user, new_tv, exchange_tok


def submit_change_own_password(
    old_password: str,
    new_password: str,
    confirm_password: str,
    *,
    actor=None,
    trigger_js: bool = True,
) -> dict:
    """执行已登录内部用户自助改密业务流：本地校验 -> 服务端改密并递增 `token_version` -> 同步会话与 Cookie。"""
    from app.services import AuthService

    cur_actor = actor if isinstance(actor, dict) else (state.current_user if isinstance(state.current_user, dict) else None)
    if not _can_change_own_password(cur_actor):
        raise PermissionError("请先使用内部工作台账号登录后再修改密码")

    err_field, err_msg = _check_own_password_inputs(old_password, new_password, confirm_password)
    if err_field:
        raise ValueError(err_msg)

    res = AuthService.change_own_password(cur_actor, str(old_password or ""), str(new_password or ""))
    cookie_user, new_tv, exchange_tok = _sync_user_after_password_change(res, cur_actor)
    if trigger_js:
        _run_js_safe(_build_cookie_exchange_js(exchange_tok, await_result=False))
    return {
        "user": cookie_user,
        "token_version": new_tv,
        "exchange_token": exchange_tok,
        "message": str((res or {}).get("message") or "密码修改成功"),
    }


def open_change_password_dialog():
    """打开全角色通用「修改我的密码」三段式移动安全弹窗（防连点、>=16px 输入、0 Emoji、即时续期本设备 Cookie）。"""
    import asyncio as _asyncio
    from nicegui import core as _ng_core
    from app.security import create_cookie_exchange_token
    from app.services import AuthService

    user = state.current_user if isinstance(state.current_user, dict) else None
    if not _can_change_own_password(user):
        show_toast("请先使用内部工作台账号登录后再修改密码", "warning")
        return

    prev_dlg = getattr(state, "_pwd_dialog", None)
    if prev_dlg is not None:
        try:
            prev_dlg.close()
            prev_dlg.delete()
        except Exception:
            pass
        state._pwd_dialog = None

    uname = str(user.get("username") or "当前账号")
    submitting = {"active": False}

    dlg = ui.dialog()
    state._pwd_dialog = dlg

    def _close_pwd_dlg():
        """安全关闭并销毁修改密码弹窗并清理敏感输入引用。"""
        if submitting["active"]:
            return
        try:
            old_input.value = ""
            new_input.value = ""
            confirm_input.value = ""
        except Exception:
            pass
        try:
            dlg.close()
            dlg.delete()
        except Exception:
            pass
        if getattr(state, "_pwd_dialog", None) is dlg:
            state._pwd_dialog = None

    def _on_dlg_hide(_e=None):
        """弹窗通过遮罩或 Esc 隐藏后同步清理状态引用。"""
        if getattr(state, "_pwd_dialog", None) is dlg:
            state._pwd_dialog = None

    dlg.on("hide", _on_dlg_hide)

    with dlg, ui.card().props('id="shellChangePwdDialog"').classes("shell-pwd-dialog-card"):
        # 第一段：固定顶部标题栏
        with ui.row(wrap=False).classes("shell-pwd-dialog-header items-center justify-between w-full"):
            with ui.row(wrap=False).classes("items-center gap-2 min-w-0"):
                with ui.element("div").classes("shell-pwd-dialog-badge"):
                    ui.icon("vpn_key", size="18px")
                with ui.column().classes("gap-0 min-w-0"):
                    ui.label("修改我的密码").classes("shell-pwd-dialog-title")
                    ui.label(f"当前账号：{uname}").classes("shell-pwd-dialog-sub")
            ui.button(icon="close", color=None, on_click=_close_pwd_dlg) \
                .props('flat dense round aria-label="关闭修改密码弹窗"').classes("shell-pwd-dialog-close")

        # 第二段：可滚动表单主体区（移动端输入字体 ≥16px 防 iOS 缩放）
        with ui.column().classes("shell-pwd-dialog-body w-full"):
            with ui.row(wrap=False).classes("shell-pwd-security-tip items-start gap-2 w-full"):
                ui.icon("verified_user", size="18px").classes("shell-pwd-tip-icon shrink-0")
                ui.label("修改成功后本设备将自动保持在线，同时立即使其他历史设备的登录状态失效。").classes("shell-pwd-tip-text")

            old_input = ui.input(
                label="当前密码",
                password=True,
                password_toggle_button=True,
                placeholder="请输入当前登录密码",
            ).props('outlined dense hide-bottom-space autocomplete="current-password" id="shellPwdOldInput"').classes("w-full shell-pwd-input")
            with old_input.add_slot("prepend"):
                ui.icon("lock_outline", size="18px").classes("text-grey-6")

            new_input = ui.input(
                label="新密码（≥8位含字母和数字）",
                password=True,
                password_toggle_button=True,
                placeholder="至少 8 位，需同时包含字母和数字",
            ).props('outlined dense hide-bottom-space autocomplete="new-password" id="shellPwdNewInput"').classes("w-full shell-pwd-input")
            with new_input.add_slot("prepend"):
                ui.icon("vpn_key", size="18px").classes("text-grey-6")

            confirm_input = ui.input(
                label="确认新密码",
                password=True,
                password_toggle_button=True,
                placeholder="请再次输入新密码",
            ).props('outlined dense hide-bottom-space autocomplete="new-password" id="shellPwdConfirmInput"').classes("w-full shell-pwd-input")
            with confirm_input.add_slot("prepend"):
                ui.icon("check_circle_outline", size="18px").classes("text-grey-6")

            err_box = ui.row(wrap=False).classes("shell-pwd-error-box items-center gap-2 w-full")
            with err_box:
                ui.icon("error_outline", size="16px").classes("shrink-0")
                err_lbl = ui.label("").classes("shell-pwd-error-text")
            err_box.set_visibility(False)

        # 第三段：固定底部操作栏（支持安全区 env(safe-area-inset-bottom) 与 ≥44px 触控热区）
        with ui.row(wrap=False).classes("shell-pwd-dialog-footer items-center justify-end gap-2 w-full"):
            cancel_btn = ui.button("取消", color=None, on_click=_close_pwd_dlg) \
                .props("flat no-caps").classes("shell-pwd-cancel-btn")
            submit_btn = ui.button("确认修改", icon="vpn_key", color="primary") \
                .props('unelevated no-caps id="shellPwdSubmitBtn"').classes("shell-pwd-submit-btn")

    input_map = {"old": old_input, "new": new_input, "confirm": confirm_input}

    def _clear_pwd_errors():
        """清除修改密码弹窗中所有字段的错误高亮与内联提示。"""
        for inp in input_map.values():
            inp.props(remove="error")
        err_lbl.set_text("")
        err_box.set_visibility(False)

    def _show_pwd_error(field_key: str, msg: str):
        """在弹窗内联错误区及顶部提示条展示友好校验信息并聚焦对应输入框。"""
        err_lbl.set_text(msg)
        err_box.set_visibility(True)
        target_inp = input_map.get(field_key)
        if target_inp is not None:
            target_inp.props("error")
            try:
                target_inp.run_method("focus")
            except Exception:
                pass
        show_toast(msg, "warning")

    async def _on_submit_pwd(_e=None):
        """防连点异步提交个人改密请求，成功后刷新当前端 HttpOnly Cookie 并关闭弹窗。"""
        if submitting["active"] or getattr(dlg, "is_deleted", False):
            return
        _clear_pwd_errors()

        cur_actor = state.current_user if isinstance(state.current_user, dict) else user
        if not _can_change_own_password(cur_actor):
            _show_pwd_error("", "登录状态已失效，请重新登录")
            return

        old_val = str(old_input.value or "")
        new_val = str(new_input.value or "")
        confirm_val = str(confirm_input.value or "")

        err_field, err_msg = _check_own_password_inputs(old_val, new_val, confirm_val)
        if err_field:
            _show_pwd_error(err_field, err_msg)
            return

        submitting["active"] = True
        submit_btn.props("loading")
        submit_btn.disable()
        cancel_btn.disable()
        try:
            res = await _asyncio.to_thread(AuthService.change_own_password, cur_actor, old_val, new_val)
            cookie_user, _new_tv, exchange_tok = _sync_user_after_password_change(res, cur_actor)

            cookie_ok = False
            if getattr(_ng_core, "loop", None) is not None and not getattr(dlg, "is_deleted", False):
                try:
                    js_res = await ui.run_javascript(
                        _build_cookie_exchange_js(exchange_tok, await_result=True),
                        timeout=6.0,
                    )
                    cookie_ok = bool(js_res)
                except Exception:
                    cookie_ok = False
                if not cookie_ok:
                    try:
                        retry_tok = create_cookie_exchange_token(cookie_user, ttl_seconds=30)
                        _run_js_safe(_build_cookie_exchange_js(retry_tok, await_result=False))
                    except Exception:
                        pass

            submitting["active"] = False
            _close_pwd_dlg()
            ok_tip = (
                "密码修改成功，当前设备已自动续期在线，其他历史设备登录已即刻失效"
                if cookie_ok
                else "密码修改成功，当前设备会话正在同步，其他历史设备登录已即刻失效"
            )
            show_toast(ok_tip, "success", duration=4500)
        except Exception as exc:
            friendly_msg = friendly_error(exc, "修改密码", logger_obj=_logger)
            target_key = "old" if "当前密码" in friendly_msg else ("new" if "新密码" in friendly_msg or "密码" in friendly_msg else "")
            if not getattr(dlg, "is_deleted", False):
                _show_pwd_error(target_key, friendly_msg)
            else:
                show_toast(friendly_msg, "error")
        finally:
            submitting["active"] = False
            if not getattr(dlg, "is_deleted", False):
                try:
                    submit_btn.props(remove="loading")
                    submit_btn.enable()
                    cancel_btn.enable()
                except Exception:
                    pass

    submit_btn.on_click(_on_submit_pwd)
    old_input.on("keydown.enter", lambda: new_input.run_method("focus"))
    new_input.on("keydown.enter", lambda: confirm_input.run_method("focus"))
    confirm_input.on("keydown.enter", _on_submit_pwd)
    dlg.open()


def _do_shell_logout():
    """执行统一登出：关壳层弹窗、清理 AI 用户对话缓存、全量重置客户端状态、收抽屉并清除服务端会话。"""
    from app.pages.auth import do_logout
    uid = state.current_user.get("id") if isinstance(state.current_user, dict) else None
    _close_shell_dialogs()
    try:
        from app.pages import ai_assistant as _ai_mod
        _clear_ai = getattr(_ai_mod, "clear_user_chat_cache", None)
        if callable(_clear_ai):
            _clear_ai(uid)
    except Exception:
        pass
    _run_js_safe("window.sidebarCtrl&&window.sidebarCtrl.closeDrawer()")
    state.reset_current()
    do_logout()


def _auto_set_period(ledger_id):
    """切换账套时自动定位该账套最新有已过账凭证的年月；若为空账套则回落当前自然年月。"""
    conn = None
    try:
        from datetime import datetime as _dt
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
        else:
            now = _dt.now()
            state.selected_year, state.selected_month = _clamp_period(now.year, now.month)
    except Exception:
        pass
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def render_header():
    """顶部导航栏（适配桌面/平板/手机：汉堡抽屉 + 授权多账套切换器 + 中文角色徽章与单/多账套标签 + 过滤待办与搜索）"""
    sync = _get_shell_sync()
    ledgers = _resolve_authorized_ledgers()
    ledger_options = {l["id"]: l["name"] for l in ledgers}
    user = state.current_user if isinstance(state.current_user, dict) else None
    lid = state.selected_ledger_id or (ledgers[0]["id"] if ledgers else None)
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
                        with ui.element("span").classes("header-live-dot").tooltip("已授权账套在线"):
                            pass
                        header_ledger_sel = ui.select(
                            options=ledger_options,
                            value=lid,
                            on_change=lambda e: _apply_ledger_change(e.value),
                        ).props("dense borderless").classes("header-select")
                        sync["ledger_selects"].append(header_ledger_sel)
                        lcnt_badge = ui.label(f"{len(ledgers)}套").classes("header-ledger-count")
                        lcnt_badge.set_visibility(len(ledgers) > 1)
                        sync["ledger_count_badges"].append(lcnt_badge)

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
                    search_inline = ui.input(placeholder="搜索功能、凭证、科目...") \
                        .props("dense borderless clearable").classes("header-search-input")
                    search_inline.on("keydown.enter", lambda: do_inline_search(search_inline))
                    ui.label("Ctrl K").classes("header-kbd-hint")
                    ui.button(icon="search", color=None, on_click=lambda: do_inline_search(search_inline)) \
                        .props('flat dense round aria-label="执行搜索"').classes("header-search-icon-btn")
                # 手机端与窄平板一键全局搜索按钮（≥44px 触控热区，完整替代内联搜索框）
                ui.button(icon="search", color=None, on_click=open_global_search) \
                    .props('flat dense round aria-label="全局搜索"').classes("header-mobile-search-btn").tooltip("全局搜索")
                if user:
                    plan_info = _get_plan_badge_state(user, ledger_id=lid)
                    plan_tone_cls = f"header-plan-pill--{plan_info['tone']}"
                    with ui.element("button").props(
                        'type="button" id="headerPlanPill" aria-label="企业套餐状态与续费"'
                    ).classes(f"header-plan-pill {plan_tone_cls}").on("click", lambda _e=None: _open_billing_from_shell()) as h_plan_pill:
                        h_plan_icon = ui.icon(
                            "lock_clock" if plan_info["is_readonly"] else "workspace_premium",
                            size="14px",
                        ).classes("header-plan-pill-icon")
                        h_plan_lbl = ui.label(plan_info["label"]).classes("header-plan-pill-label")
                    h_plan_pill.set_visibility(bool(plan_info["visible"]))
                    sync["plan_badges"].append((h_plan_pill, h_plan_icon, h_plan_lbl))

                    _notif_cnt = 0
                    try:
                        if lid and _user_has_any_notif_access(user, ledger_id=lid):
                            from app.services import PortalService as _PortalSvc
                            raw_n = _PortalSvc.get_accountant_notifications(int(lid)) or {}
                            _notif_cnt = int(filter_notifications_for_user(user, raw_n, ledger_id=lid).get("total_badge") or 0)
                    except Exception:
                        _notif_cnt = 0

                    with ui.element("div").classes("header-notif-wrapper"):
                        ui.button(icon="notifications", color=None, on_click=_open_notification_center) \
                            .props('flat dense round aria-label="实时待办提醒"').classes("header-icon-btn").tooltip("实时待办与催收提醒中心")
                        lbl_cnt = "99+" if _notif_cnt > 99 else str(_notif_cnt)
                        notif_badge = ui.badge(lbl_cnt, color="negative").props("floating rounded").classes("text-[10px]")
                        notif_badge.set_visibility(_notif_cnt > 0)
                        sync["notif_badges"].append(notif_badge)

                    _username = user.get("username", "") or "操作员"
                    first_letter = _username[0].upper() if _username else "U"
                    _eff_r, role_text, mode_text, role_cls = _get_user_role_display(
                        user, ledger_id=lid, ledgers_count=len(ledgers)
                    )
                    mode_cls = "header-mode-tag--multi" if mode_text == "多账套" else "header-mode-tag--single"
                    with ui.row(wrap=False).classes("header-user-box items-center"):
                        with ui.element("div").classes("header-avatar").props('aria-label="当前账号菜单"'):
                            ui.label(first_letter)
                        with ui.column().classes("header-user-meta gap-0 leading-tight"):
                            ui.label(_username).classes("header-username")
                            with ui.row(wrap=False).classes("header-role-row items-center gap-1"):
                                h_role_el = ui.label(role_text).classes(f"header-role-badge {role_cls}")
                                h_mode_el = ui.label(mode_text).classes(f"header-mode-tag {mode_cls}")
                                sync["role_badges"].append(h_role_el)
                                sync["mode_badges"].append(h_mode_el)
                        with ui.menu().classes("header-user-menu"):
                            with ui.column().classes("header-user-menu-head gap-1"):
                                ui.label(_username).classes("header-user-menu-name")
                                with ui.row(wrap=False).classes("header-role-row items-center gap-1"):
                                    m_role_el = ui.label(role_text).classes(f"header-role-badge {role_cls}")
                                    m_mode_el = ui.label(mode_text).classes(f"header-mode-tag {mode_cls}")
                                    sync["role_badges"].append(m_role_el)
                                    sync["mode_badges"].append(m_mode_el)
                            menu_set_item = ui.menu_item("系统设置", on_click=lambda: navigate("settings"))
                            menu_set_item.set_visibility(can_access_page(user, "settings", ledger_id=lid))
                            menu_bill_item = ui.menu_item("套餐与卡密", on_click=lambda: navigate("settings", subtab="billing"))
                            menu_bill_item.set_visibility(can_access_page(user, "settings", subtab="billing", ledger_id=lid))
                            menu_aud_item = ui.menu_item("审计日志", on_click=lambda: navigate("settings", subtab="audit"))
                            menu_aud_item.set_visibility(can_access_page(user, "audit_log", ledger_id=lid))
                            menu_notif_item = ui.menu_item("待办提醒", on_click=_open_notification_center)
                            menu_notif_item.set_visibility(_user_has_any_notif_access(user, ledger_id=lid))
                            with ui.menu_item(on_click=open_change_password_dialog).props('id="headerMenuChangePwd"').classes("header-user-menu-item") as menu_pwd_item:
                                with ui.row(wrap=False).classes("items-center gap-2 no-wrap"):
                                    ui.icon("vpn_key", size="17px").classes("header-user-menu-icon")
                                    ui.label("修改我的密码")
                            menu_pwd_item.set_visibility(_can_change_own_password(user))
                            sync["user_menu_items"] = {
                                "settings": menu_set_item,
                                "billing": menu_bill_item,
                                "audit_log": menu_aud_item,
                                "notif": menu_notif_item,
                                "change_password": menu_pwd_item,
                            }
                            ui.separator()
                            ui.menu_item("退出登录", on_click=_do_shell_logout)
                    ui.button(icon="logout", color=None, on_click=_do_shell_logout) \
                        .props('flat dense round aria-label="退出登录"').classes("header-icon-btn header-logout-btn").tooltip("退出登录")


def render_mobile_context_bar():
    """渲染手机端（≤767px）授权账套/期间/套餐快捷条，以及全端自适应到期只读保护提示条。"""
    sync = _get_shell_sync()
    ledgers = _resolve_authorized_ledgers(use_session_cache=True)
    ledger_options = {l["id"]: l["name"] for l in ledgers}
    user = state.current_user if isinstance(state.current_user, dict) else None
    lid = state.selected_ledger_id or (ledgers[0]["id"] if ledgers else None)
    plan_info = _get_plan_badge_state(user, ledger_id=lid)
    plan_tone_cls = f"header-plan-pill--{plan_info['tone']}"

    with ui.element("div").props('id="mobileContextBar" aria-label="账套与会计期间切换"').classes("mobile-context-bar"):
        if ledger_options:
            with ui.row(wrap=False).classes("mobile-context-pill mobile-ledger-pill items-center"):
                with ui.element("span").classes("header-live-dot"):
                    pass
                mobile_ledger_sel = ui.select(
                    options=ledger_options,
                    value=lid,
                    on_change=lambda e: _apply_ledger_change(e.value),
                ).props("dense borderless").classes("header-select mobile-ledger-select")
                sync["ledger_selects"].append(mobile_ledger_sel)
                m_cnt_badge = ui.label(f"{len(ledgers)}套").classes("header-ledger-count")
                m_cnt_badge.set_visibility(len(ledgers) > 1)
                sync["ledger_count_badges"].append(m_cnt_badge)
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
        if user:
            with ui.element("button").props(
                'type="button" id="mobilePlanPill" aria-label="查看套餐与卡密激活"'
            ).classes(f"header-plan-pill mobile-plan-pill {plan_tone_cls}").on("click", lambda _e=None: _open_billing_from_shell()) as m_plan_pill:
                m_plan_icon = ui.icon(
                    "lock_clock" if plan_info["is_readonly"] else "workspace_premium",
                    size="14px",
                ).classes("header-plan-pill-icon")
                m_plan_lbl = ui.label(plan_info["label"]).classes("header-plan-pill-label")
            m_plan_pill.set_visibility(bool(plan_info["visible"]))
            sync["plan_badges"].append((m_plan_pill, m_plan_icon, m_plan_lbl))

    # 全端通用（桌面/平板/手机）：套餐到期平滑转只读保护提示条（默认隐藏，仅 expired_readonly 显示，激活后即刻消失）
    if user:
        with ui.element("div").props('id="planExpiredBanner" role="status"').classes("plan-expired-banner") as exp_banner:
            with ui.row(wrap=False).classes("items-center gap-2 flex-1 min-w-0"):
                ui.icon("lock_clock", size="18px").classes("plan-expired-icon shrink-0")
                exp_msg = ui.label(plan_info["banner_message"]).classes("plan-expired-text")
            exp_btn = ui.button(
                "输入卡密续费",
                icon="vpn_key",
                color="negative",
                on_click=lambda: _open_billing_from_shell(),
            ).props("unelevated dense no-caps size=sm").classes("plan-expired-btn shrink-0")
            exp_btn.set_visibility(bool(plan_info["can_billing"]))
        exp_banner.set_visibility(bool(plan_info["visible"] and plan_info["is_readonly"]))
        sync["expired_banners"].append((exp_banner, exp_msg, exp_btn))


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
    "group_cockpit": _svg('<path d="M3 20h18"/><path d="M4.5 20V5a1.5 1.5 0 0 1 1.5-1.5h6A1.5 1.5 0 0 1 13.5 5v15"/><path d="M13.5 9.5H18A1.5 1.5 0 0 1 19.5 11v9"/><line x1="7.5" y1="8" x2="10.5" y2="8"/><line x1="7.5" y1="12" x2="10.5" y2="12"/><line x1="7.5" y1="16" x2="10.5" y2="16"/><line x1="16" y1="13.5" x2="17" y2="13.5"/><line x1="16" y1="16.5" x2="17" y2="16.5"/>', 14, 1.75),
    "ai_assistant": _svg('<path d="M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9z"/><path d="M18.5 16l.8 2 2 .8-2 .8-.8 2-.8-2-2-.8 2-.8z"/>', 14, 1.75),
    "journal": _svg('<path d="M6 3h12a1.5 1.5 0 0 1 1.5 1.5v16l-2.5-1.5-2.5 1.5-2.5-1.5-2.5 1.5L7 19l-2.5 1.5v-16A1.5 1.5 0 0 1 6 3z"/><line x1="8.5" y1="9" x2="15.5" y2="9"/><line x1="8.5" y1="13" x2="13.5" y2="13"/>', 14, 1.75),
    "invoices": _svg('<rect x="4" y="3.5" width="16" height="17" rx="2"/><line x1="8" y1="8.5" x2="16" y2="8.5"/><line x1="8" y1="12.5" x2="16" y2="12.5"/><line x1="8" y1="16.5" x2="12" y2="16.5"/>', 14, 1.75),
    "payroll": _svg('<rect x="3" y="6" width="18" height="12" rx="2"/><circle cx="12" cy="12" r="2.6"/>', 14, 1.75),
    "general_ledger": _svg('<path d="M3 9.5L12 4l9 5.5"/><line x1="5" y1="10" x2="5" y2="18"/><line x1="12" y1="10" x2="12" y2="18"/><line x1="19" y1="10" x2="19" y2="18"/><line x1="3" y1="19.5" x2="21" y2="19.5"/>', 14, 1.75),
    "reports_center": _svg('<path d="M21 12A9 9 0 1 1 12 3v9z"/><path d="M14.5 3.4A9 9 0 0 1 20.6 9.5H14.5z"/>', 14, 1.75),
    "charts": _svg('<polyline points="4 17 9 11.5 13.5 14.5 20 7"/><polyline points="15 7 20 7 20 12"/>', 14, 1.75),
    "budget": _svg('<circle cx="12" cy="12" r="8"/><circle cx="12" cy="12" r="4"/><circle cx="12" cy="12" r="1" fill="currentColor" stroke="none"/>', 14, 1.75),
    "cashier": _svg('<rect x="3.5" y="4" width="17" height="16" rx="2"/><line x1="7" y1="9" x2="17" y2="9"/><line x1="8" y1="13.5" x2="10" y2="13.5"/><line x1="14" y1="13.5" x2="16" y2="13.5"/><line x1="8" y1="17" x2="16" y2="17"/>', 14, 1.75),
    "counterparties": _svg('<path d="M3 20h18"/><path d="M5 20V6a1.5 1.5 0 0 1 1.5-1.5h7A1.5 1.5 0 0 1 15 6v14"/><path d="M15 10h3.5A1.5 1.5 0 0 1 20 11.5V20"/><line x1="8.5" y1="9" x2="11.5" y2="9"/><line x1="8.5" y1="13" x2="11.5" y2="13"/><line x1="8.5" y1="17" x2="11.5" y2="17"/>', 14, 1.75),
    "fixed_assets": _svg('<path d="M12 3l8 4.5v9L12 21l-8-4.5v-9z"/><polyline points="4 7.5 12 12 20 7.5"/><line x1="12" y1="12" x2="12" y2="21"/>', 14, 1.75),
    "auxiliary": _svg('<circle cx="12" cy="12" r="2.5"/><circle cx="5" cy="6" r="2"/><circle cx="19" cy="6" r="2"/><circle cx="5" cy="18" r="2"/><circle cx="19" cy="18" r="2"/><line x1="6.7" y1="7.4" x2="10" y2="10.2"/><line x1="17.3" y1="7.4" x2="14" y2="10.2"/><line x1="6.7" y1="16.6" x2="10" y2="13.8"/><line x1="17.3" y1="16.6" x2="14" y2="13.8"/>', 14, 1.65),
    "multi_currency": _svg('<circle cx="12" cy="12" r="8.5"/><ellipse cx="12" cy="12" rx="3.8" ry="8.5"/><line x1="3.8" y1="12" x2="20.2" y2="12"/>', 14, 1.65),
    "close_period": _svg('<path d="M20 12a8 8 0 0 0-13.7-5.6L4 8.7"/><polyline points="4 4.5 4 8.7 8.2 8.7"/><path d="M4 12a8 8 0 0 0 13.7 5.6L20 15.3"/><polyline points="20 19.5 20 15.3 15.8 15.3"/>', 14, 1.75),
    "import_export": _svg('<path d="M8 4v11"/><polyline points="4.5 7.5 8 4 11.5 7.5"/><path d="M16 20V9"/><polyline points="12.5 16.5 16 20 19.5 16.5"/>', 16, 1.75),
    "settings": _svg('<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09a1.65 1.65 0 0 0 1.51-1 1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33h.01a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82v.01a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/>', 16, 1.65),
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
    "group_cockpit": _svg('<path d="M3 20h18"/><path d="M4.5 20V5a1.5 1.5 0 0 1 1.5-1.5h6A1.5 1.5 0 0 1 13.5 5v15"/><path d="M13.5 9.5H18A1.5 1.5 0 0 1 19.5 11v9"/><line x1="7.5" y1="8" x2="10.5" y2="8"/><line x1="7.5" y1="12" x2="10.5" y2="12"/><line x1="7.5" y1="16" x2="10.5" y2="16"/><line x1="16" y1="13.5" x2="17" y2="13.5"/>', 19, 1.8),
    "journal": _svg('<path d="M14 2.5H6.5A2 2 0 0 0 4.5 4.5v15a2 2 0 0 0 2 2h11a2 2 0 0 0 2-2V8z"/><polyline points="14 2.5 14 8 19.5 8"/><line x1="8.5" y1="13" x2="15.5" y2="13"/><line x1="8.5" y1="17" x2="13" y2="17"/>', 19, 1.8),
    "reports_center": _svg('<line x1="4" y1="20" x2="20" y2="20"/><rect x="5.5" y="11" width="3" height="6.5" rx="0.8"/><rect x="10.5" y="7" width="3" height="10.5" rx="0.8"/><rect x="15.5" y="4" width="3" height="13.5" rx="0.8"/>', 19, 1.8),
    "charts": _svg('<polyline points="4 17 9 11.5 13.5 14.5 20 7"/><polyline points="15 7 20 7 20 12"/>', 19, 1.8),
    "ai_assistant": _svg('<path d="M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9z"/><path d="M18.5 16l.8 2 2 .8-2 .8-.8 2-.8-2-2-.8 2-.8z"/>', 19, 1.8),
    "settings": _svg('<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09a1.65 1.65 0 0 0 1.51-1 1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33h.01a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82v.01a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/>', 19, 1.7),
    "general_ledger": _svg('<path d="M2.5 5.5A2.5 2.5 0 0 1 5 3h5.5A1.5 1.5 0 0 1 12 4.5V20a2 2 0 0 0-2-2H5a2.5 2.5 0 0 1-2.5-2.5z"/><path d="M21.5 5.5A2.5 2.5 0 0 0 19 3h-5.5A1.5 1.5 0 0 0 12 4.5V20a2 2 0 0 1 2-2h5a2.5 2.5 0 0 0 2.5-2.5z"/>', 19, 1.8),
}


def _can_show_group_cockpit_nav(user, ledger_id=None) -> bool:
    """判定侧栏与手机底栏是否应展示「集团总览」入口（仅 admin 或授权账套 >=2 套的内部用户可见）。"""
    if not user or not isinstance(user, dict):
        return False
    role = str(user.get("role") or "").strip()
    if role == "client_portal":
        return False
    eff_lid = ledger_id if ledger_id is not None else getattr(state, "selected_ledger_id", None)
    if not can_access_page(user, "group_cockpit", ledger_id=eff_lid):
        return False
    if role == "admin":
        return True
    try:
        from app.services.auth_service import AuthService
        return len(AuthService.get_authorized_ledger_ids(user)) >= 2
    except Exception:
        return len(user.get("authorized_ledger_ids") or []) >= 2


def get_visible_sidebar_groups(user, ledger_id=None) -> tuple[list[dict], list[tuple]]:
    """按当前角色与多账套数量动态裁剪侧边栏分组、菜单项与底部工具项（多公司与 admin 在工作台第 2 位自动注入「集团总览」）。"""
    if not user or not isinstance(user, dict):
        return [dict(g, items=list(g["items"])) for g in _nav_groups], list(_bottom_items)
    eff_lid = ledger_id if ledger_id is not None else getattr(state, "selected_ledger_id", None)
    show_gc = _can_show_group_cockpit_nav(user, ledger_id=eff_lid)
    visible_groups = []
    for group in _nav_groups:
        allowed_items = [
            item for item in group["items"]
            if can_access_page(user, item[0], ledger_id=eff_lid)
        ]
        if group["key"] == "work" and show_gc:
            gc_entry = ("group_cockpit", "集团总览", "corporate_fare")
            insert_pos = 1 if (allowed_items and allowed_items[0][0] == "dashboard") else 0
            allowed_items.insert(insert_pos, gc_entry)
        if allowed_items:
            visible_groups.append(dict(group, items=allowed_items))
    visible_bottom = [
        item for item in _bottom_items
        if can_access_page(user, item[0], ledger_id=eff_lid)
    ]
    return visible_groups, visible_bottom


def get_visible_bottom_nav_items(user, ledger_id=None) -> list[tuple[str, str]]:
    """按当前角色与多账套授权状态动态生成手机端底部 5 项核心快捷导航（多公司用户第 2 位直达「集团」）。"""
    eff_lid = ledger_id if ledger_id is not None else getattr(state, "selected_ledger_id", None)
    if not user or not isinstance(user, dict):
        return [
            ("dashboard", "首页"),
            ("journal", "凭证"),
            ("reports_center", "报表"),
            ("ai_assistant", "AI"),
            ("general_ledger", "账簿"),
        ]
    from app.services.auth_service import AuthService
    can_bookkeep = AuthService.check_permission(user, "create_voucher", ledger_id=eff_lid)
    can_settings = can_access_page(user, "settings", ledger_id=eff_lid)
    show_gc = _can_show_group_cockpit_nav(user, ledger_id=eff_lid)
    if can_bookkeep:
        if show_gc:
            candidates = [
                ("dashboard", "首页"),
                ("group_cockpit", "集团"),
                ("journal", "凭证"),
                ("reports_center", "报表"),
                ("ai_assistant", "AI"),
                ("settings", "设置"),
            ]
        else:
            candidates = [
                ("dashboard", "首页"),
                ("journal", "凭证"),
                ("reports_center", "报表"),
                ("ai_assistant", "AI"),
                ("settings", "设置"),
                ("general_ledger", "账簿"),
            ]
    elif can_settings:
        # 老板端高管驾驶舱：多公司直达「集团总览」，单公司聚焦经营分析/报表/AI/设置
        candidates = [
            ("dashboard", "首页"),
            ("group_cockpit", "集团") if show_gc else ("charts", "分析"),
            ("reports_center", "报表"),
            ("ai_assistant", "AI"),
            ("settings", "设置"),
        ]
    else:
        # 只读顾问等纯只读角色：多公司第 2 位直达「集团」，单公司聚焦报表与账簿
        if show_gc:
            candidates = [
                ("dashboard", "首页"),
                ("group_cockpit", "集团"),
                ("general_ledger", "账簿"),
                ("reports_center", "报表"),
                ("ai_assistant", "AI"),
            ]
        else:
            candidates = [
                ("dashboard", "首页"),
                ("general_ledger", "账簿"),
                ("reports_center", "报表"),
                ("charts", "分析"),
                ("ai_assistant", "AI"),
            ]
    out = []
    for key, label in candidates:
        if key == "group_cockpit" and not show_gc:
            continue
        if can_access_page(user, key, ledger_id=eff_lid):
            out.append((key, label))
        if len(out) >= 5:
            break
    return out


def _get_item_svg(key: str) -> str:
    """根据二级菜单页面 key 获取对应的侧边栏矢量图标 SVG。"""
    return _ITEM_SVGS.get(key, _svg('<circle cx="12" cy="12" r="3"/>', 14, 1.8))


def _canonical_sidebar_page(page_key: str) -> str:
    """将任意页面标识（含合并别名与非菜单子页）归一化为侧边栏与底部导航对应主菜单标识。"""
    alias = _MERGED_PAGE_ALIASES.get(page_key)
    canonical = alias[0] if alias else page_key
    return _SUBPAGE_SIDEBAR_MAP.get(canonical, canonical)


def _find_owner_group(page_key: str) -> str:
    """查找页面（含集团总览、合并别名与子页映射）所属的一级侧边栏分组键，默认返回 work。"""
    canonical = _canonical_sidebar_page(page_key)
    if canonical == "group_cockpit":
        return "work"
    for group in _nav_groups:
        for k, _label, _icon in group["items"]:
            if k == canonical:
                return group["key"]
    return "work"


def _build_sidebar_content(sidebar_el):
    """构建按角色动态裁剪的语义化侧边栏 DOM（桌面手风琴 + 平板/手机抽屉品牌头与角色身份操作区）"""
    _init_sidebar_state()
    expanded_map = state.sidebar_group_expanded if isinstance(state.sidebar_group_expanded, dict) else {}
    user = state.current_user if isinstance(state.current_user, dict) else None
    lid = resolve_active_ledger_id() if user else state.selected_ledger_id
    canonical_page = _canonical_sidebar_page(state.current_page)
    active_group = _find_owner_group(canonical_page)
    visible_groups, visible_bottom = get_visible_sidebar_groups(user, ledger_id=lid)
    sync = _get_shell_sync()
    sb_btns = {}
    sync["sidebar_buttons"] = sb_btns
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

    # ── 中部可滚动主体（按角色动态呈现有权手风琴分组 + 底部工具入口 + 滑动瓷白胶囊） ──
    with ui.element("div").props('id="sidebarScrollBody"').classes("sidebar-scroll-body"):
        # 滑动选中指示器（由 script.js 驱动位置、拉伸与回弹）
        ui.html('<div id="sidebarGlassCapsule" class="sidebar-active-capsule" aria-hidden="true"></div>', sanitize=False).classes("sidebar-contents")

        # 一级手风琴分组容器（自动隐藏空分组，支持分组级拖拽排序）
        with ui.element("div").props('id="sidebarGroupsContainer"').classes("sidebar-groups-container"):
            for group in visible_groups:
                gkey = group["key"]
                glabel = group["label"]
                items = group["items"]
                group_svg = _GROUP_SVGS.get(gkey, _svg('<circle cx="12" cy="12" r="6"/>'))
                is_expanded = bool(expanded_map.get(gkey, gkey == active_group))
                has_active_child = any(k == canonical_page for k, _, _ in items)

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

                    # 手风琴二级菜单面板（CSS Grid 0fr <-> 1fr 丝滑折展，仅渲染当前角色有权访问的子项）
                    with ui.element("div").classes("sidebar-group-body"):
                        with ui.element("div").props(f'data-group-items="{gkey}"').classes("sidebar-group-body-inner"):
                            for key, label, _item_icon in items:
                                is_active = canonical_page == key
                                btn_classes = "sidebar-menu-item" + (" sidebar-menu-active" if is_active else "")
                                _p = (
                                    f'flat no-caps align="left" draggable="true" '
                                    f'data-page="{key}" data-label="{label}" data-group="{gkey}"'
                                )
                                btn = ui.button(color=None, on_click=lambda k=key: navigate(k)).props(_p).classes(btn_classes)
                                sb_btns[key] = btn
                                with btn:
                                    ui.html(
                                        f'<span class="sidebar-item-grip" title="拖拽排序菜单" aria-hidden="true">{_GRIP_SVG}</span>'
                                        f'<span class="sidebar-item-icon" aria-hidden="true">{_get_item_svg(key)}</span>'
                                        f'<span class="sidebar-menu-label">{label}</span>',
                                        sanitize=False,
                                    ).classes("sidebar-menu-item-inner")

        # 底部工具区（置于滚动主体底部并通过 margin-top:auto 推底，共享同一滑动选中胶囊）
        with ui.element("div").props('id="sidebarUtilitySection"').classes("sidebar-utility-section"):
            if visible_bottom:
                ui.html('<div class="sidebar-group-divider sidebar-bottom-divider" aria-hidden="true"></div>', sanitize=False).classes("sidebar-contents")
                with ui.element("div").props('id="sidebarUtilityList"').classes("sidebar-utility-list"):
                    for key, label, _item_icon in visible_bottom:
                        is_active = canonical_page == key
                        btn_classes = "sidebar-menu-item sidebar-utility-item" + (" sidebar-menu-active" if is_active else "")
                        _p = (
                            f'flat no-caps align="left" draggable="true" '
                            f'data-page="{key}" data-label="{label}" data-utility="true"'
                        )
                        btn = ui.button(color=None, on_click=lambda k=key: navigate(k)).props(_p).classes(btn_classes)
                        sb_btns[key] = btn
                        with btn:
                            ui.html(
                                f'<span class="sidebar-item-grip" title="拖拽排序" aria-hidden="true">{_GRIP_SVG}</span>'
                                f'<span class="sidebar-item-icon sidebar-utility-icon" aria-hidden="true">{_get_item_svg(key)}</span>'
                                f'<span class="sidebar-menu-label">{label}</span>',
                                sanitize=False,
                            ).classes("sidebar-menu-item-inner")

            # 手机端抽屉内用户身份与快捷操作区（角色徽章 + 单/多账套标签 + 搜索 / 待办 / 退出完整可达）
            if user:
                _u_name = user.get("username", "") or "操作员"
                _u_first = _u_name[0].upper() if _u_name else "U"
                _eff_r, _u_role, _u_mode, _u_rcls = _get_user_role_display(user, ledger_id=lid)
                _u_mcls = "header-mode-tag--multi" if _u_mode == "多账套" else "header-mode-tag--single"

                def _drawer_open_search():
                    """收起抽屉后打开全局搜索弹窗。"""
                    _run_js_safe("window.sidebarCtrl&&window.sidebarCtrl.closeDrawer()")
                    open_global_search()

                def _drawer_open_notif():
                    """收起抽屉后打开实时待办中心。"""
                    _run_js_safe("window.sidebarCtrl&&window.sidebarCtrl.closeDrawer()")
                    _open_notification_center()

                def _drawer_open_change_password():
                    """收起抽屉后打开个人自助修改密码弹窗。"""
                    _run_js_safe("window.sidebarCtrl&&window.sidebarCtrl.closeDrawer()")
                    open_change_password_dialog()

                with ui.element("div").classes("sidebar-drawer-account"):
                    with ui.element("div").classes("sidebar-drawer-user-row"):
                        with ui.element("div").classes("sidebar-drawer-avatar"):
                            ui.label(_u_first)
                        with ui.element("div").classes("sidebar-drawer-user-info"):
                            ui.label(_u_name).classes("sidebar-drawer-user-name")
                            with ui.element("div").classes("sidebar-drawer-role-row"):
                                d_role_el = ui.label(_u_role).classes(f"header-role-badge {_u_rcls}")
                                d_mode_el = ui.label(_u_mode).classes(f"header-mode-tag {_u_mcls}")
                                sync["role_badges"].append(d_role_el)
                                sync["mode_badges"].append(d_mode_el)
                    with ui.element("div").classes("sidebar-drawer-actions"):
                        if _can_change_own_password(user):
                            ui.button("修改我的密码", icon="vpn_key", on_click=_drawer_open_change_password) \
                                .props('outline dense no-caps color=primary id="drawerChangePwdBtn"') \
                                .classes("sidebar-drawer-action-btn sidebar-drawer-pwd-btn")
                        ui.button("搜索", icon="search", on_click=_drawer_open_search) \
                            .props("outline dense no-caps color=secondary").classes("sidebar-drawer-action-btn")
                        if _user_has_any_notif_access(user, ledger_id=lid):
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
    """左侧导航菜单 — 创建 sidebar 容器并按当前角色填充内容（幂等；≤900px 复用为固定滑出式抽屉）"""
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


def _populate_bottom_nav(nav_el):
    """按当前角色与活动账套动态填充手机端底部快捷导航栏按钮并注册激活态同步引用。"""
    user = state.current_user if isinstance(state.current_user, dict) else None
    lid = resolve_active_ledger_id() if user else state.selected_ledger_id
    bottom_entries = get_visible_bottom_nav_items(user, ledger_id=lid)
    cur_page = _canonical_sidebar_page(state.current_page)
    sync = _get_shell_sync()
    bn_btns = {}
    sync["bottom_nav_buttons"] = bn_btns
    with nav_el:
        for key, label in bottom_entries:
            is_active = (cur_page == key)
            item_cls = "bottom-nav-item active" if is_active else "bottom-nav-item"
            aria_cur = ' aria-current="page"' if is_active else ""
            btn = ui.element("button").props(
                f'type="button" data-page="{key}" aria-label="{label}"{aria_cur}'
            ).classes(item_cls)
            bn_btns[key] = btn
            btn.on("click", lambda _e=None, k=key: navigate(k))
            with btn:
                icon_svg = _BOTTOM_NAV_SVGS.get(key, _get_item_svg(key))
                ui.html(
                    f'<span class="bottom-nav-icon" aria-hidden="true">{icon_svg}</span>'
                    f'<span class="bottom-nav-label">{label}</span>',
                    sanitize=False,
                ).classes("bottom-nav-item-inner")


def _refresh_mobile_bottom_nav():
    """在多账套切换触发角色变更时原位重建手机端底部快捷导航栏，避免保留无权入口。"""
    sync = _get_shell_sync()
    nav_el = sync.get("bottom_nav_container")
    if nav_el is None:
        return
    try:
        _ = nav_el.client
        nav_el.clear()
        _populate_bottom_nav(nav_el)
    except Exception:
        sync["bottom_nav_container"] = None


def render_mobile_shell():
    """渲染移动端抽屉遮罩层与按角色动态裁剪的固定底部快捷导航栏（真实 NiceGUI SPA 导航，适配安全区）。"""
    # 全屏半透明遮罩（点击外部自动收起抽屉，点击事件由 script.js 幂等绑定）
    ui.html('<div id="drawerOverlay" class="drawer-overlay" aria-hidden="true"></div>', sanitize=False)
    sync = _get_shell_sync()
    nav_el = ui.element("nav").props('id="bottomNav" role="navigation" aria-label="移动端快捷导航"').classes("bottom-nav")
    sync["bottom_nav_container"] = nav_el
    _populate_bottom_nav(nav_el)


def _init_sidebar_state():
    """初始化手风琴分组状态（默认仅展开当前页面所在分组，确保 1440×900 首屏零溢出）"""
    if state.sidebar_group_expanded is None:
        owner = _find_owner_group(state.current_page)
        state.sidebar_group_expanded = {
            g["key"]: (g["key"] == owner) for g in _nav_groups
        }

