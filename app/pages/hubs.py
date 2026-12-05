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
import logging

from nicegui import ui

from app.components.state import state
from app.components import ui_helpers as _ui_helpers
from app.components.ui_helpers import ensure_user_ledger_id

logger = logging.getLogger(__name__)


def _ensure_ledger():
    """获取或自动初始化当前用户可用的账套 ID。"""
    resolver = getattr(_ui_helpers, "resolve_active_ledger_id", None)
    if callable(resolver):
        return resolver()
    return ensure_user_ledger_id()


def _get_hub_tab(hub_key: str, default_tab: str, valid_tabs: set) -> str:
    """读取指定二级模块中心当前有效激活的子页签键值。"""
    hub_tabs = getattr(state, "_hub_tabs", None)
    if hub_tabs is None:
        state._hub_tabs = {}
        hub_tabs = state._hub_tabs
    val = hub_tabs.get(hub_key, default_tab)
    return val if val in valid_tabs else default_tab


def _set_hub_tab(hub_key: str, tab_key: str):
    """记录指定二级模块中心切换后的子页签键值并同步浏览器 URL 子页签参数。"""
    if getattr(state, "_hub_tabs", None) is None:
        state._hub_tabs = {}
    state._hub_tabs[hub_key] = tab_key
    sync_sub = getattr(_ui_helpers, "sync_url_subtab", None)
    if callable(sync_sub):
        sync_sub(hub_key, tab_key, replace=True)


def bind_lazy_tab_panels(
    tabs_widget,
    active_key: str,
    render_map: dict,
    *,
    panels_classes: str = "w-full reports-tab-panels",
    panel_classes: str = "reports-tab-panel",
    on_switch=None,
    resize_charts: bool = False,
    keep_alive_keys=None,
):
    """按需懒渲染单活动 Tab 面板，支持保留指定草稿面板（keep_alive_keys）与异常后同页签可重试。"""
    panel_refs = {}
    state_holder = {"key": None}
    keep_alive = set(keep_alive_keys or ())
    mounted_keys = set()

    def _schedule_chart_resize():
        """在启用图表重排时异步通知前端重新测算可见 ECharts 画布尺寸。"""
        if resize_charts:
            ui.run_javascript(
                "if(window.nivoResponsive&&window.nivoResponsive.scheduleChartResize)"
                "{window.nivoResponsive.scheduleChartResize(80);}"
                "else{setTimeout(function(){window.dispatchEvent(new Event('resize'));},80);}"
            )

    def _retry_mount_key(target_key: str):
        """在目标页签此前挂载失败后执行显式重试并按需触发图表重排。"""
        if not target_key or target_key not in panel_refs:
            return
        if callable(on_switch):
            on_switch(target_key)
        _mount(target_key)
        if state_holder["key"] == target_key:
            _schedule_chart_resize()

    def _mount(target_key: str):
        """挂载目标页签内容；保留 keep_alive 面板实例，失败时在面板内降级渲染可重试态而不向外抛出 500。"""
        if target_key not in panel_refs or state_holder["key"] == target_key:
            return
        for key, panel in panel_refs.items():
            if key != target_key and key not in keep_alive:
                panel.clear()
                mounted_keys.discard(key)
        if target_key in keep_alive and target_key in mounted_keys:
            state_holder["key"] = target_key
            return
        target_panel = panel_refs[target_key]
        target_panel.clear()
        state_holder["key"] = None
        try:
            with target_panel:
                render_map[target_key]()
        except Exception:
            logger.exception("懒渲染页签 %s 挂载失败", target_key)
            state_holder["key"] = None
            mounted_keys.discard(target_key)
            target_panel.clear()
            with target_panel:
                with ui.card().classes("w-full"):
                    with ui.card_section().classes("py-6 text-center"):
                        ui.icon("error_outline", size="32px").classes("text-negative")
                        ui.label("页面内容加载失败，请点击重试或稍后联系管理员。").classes("text-sm text-negative mt-2")
                        ui.button(
                            "点击重试",
                            icon="refresh",
                            color="primary",
                            on_click=lambda _e=None, k=target_key: _retry_mount_key(k),
                        ).props("dense outline no-caps").classes("mt-3")
            return
        state_holder["key"] = target_key
        mounted_keys.add(target_key)

    def _handle_change(e):
        """响应页签切换事件，持久化当前子页签并按需触发图表重排。"""
        new_key = getattr(e.value, "name", e.value)
        if not new_key or new_key not in panel_refs:
            return
        if callable(on_switch):
            on_switch(new_key)
        if new_key == state_holder["key"]:
            return
        _mount(new_key)
        if state_holder["key"] == new_key:
            _schedule_chart_resize()

    def _handle_retry_click(_e=None):
        """在当前页签上次渲染异常未落位时，响应同页签重复点击立即重试挂载。"""
        if state_holder["key"] is not None:
            return
        raw_val = getattr(tabs_widget, "value", None)
        cur_key = getattr(raw_val, "name", raw_val)
        _retry_mount_key(cur_key)

    tabs_widget.on_value_change(_handle_change)
    if hasattr(tabs_widget, "on"):
        tabs_widget.on("click", _handle_retry_click, args=[])
    panels_el = ui.tab_panels(tabs_widget, value=active_key).classes(panels_classes)
    if keep_alive:
        panels_el.props("keep-alive")
    with panels_el:
        for key in render_map:
            panel = ui.tab_panel(key)
            if panel_classes:
                panel.classes(panel_classes)
            panel_refs[key] = panel
    _mount(active_key)
    return panel_refs


def _render_hub_shell(
    hub_key: str,
    title: str,
    icon: str,
    tabs_spec: list,
    *,
    keep_alive_keys=None,
):
    """通用多 Tab 合并工作台外壳（瑞士私行统一视觉 · 按需单面板懒渲染）

    Args:
        tabs_spec: list of (tab_key, tab_label, tab_icon, render_fn)
        keep_alive_keys: 切换页签时保留 DOM 与草稿输入的页签 key 集合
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
    ).props("inline-label outside-arrows mobile-arrows align=left").classes("w-full reports-tabs") as tabs:
        for tkey, tlabel, ticon, _ in tabs_spec:
            ui.tab(tkey, label=tlabel, icon=ticon).props("no-caps")

    render_map = {tkey: render_fn for tkey, _, _, render_fn in tabs_spec}
    bind_lazy_tab_panels(
        tabs,
        active_key,
        render_map,
        panels_classes="w-full reports-tab-panels",
        panel_classes="reports-tab-panel",
        on_switch=lambda key: _set_hub_tab(hub_key, key),
        resize_charts=(hub_key == "charts"),
        keep_alive_keys=keep_alive_keys,
    )


def render_voucher_hub():
    """凭证中心 = 按权限裁剪的凭证列表 + 凭证录入 + 模板与定时任务（只读角色仅显示凭证列表）"""
    from app.services import AuthService
    from app.pages.journal_list import render_journal
    from app.pages.journal_form import render_journal_form
    from app.pages.scheduled_vouchers import render_scheduled_vouchers

    lid = _ensure_ledger()
    user = state.current_user
    tabs_spec = [("list", "凭证列表", "receipt_long", render_journal)]
    keep_keys = set()
    if AuthService.check_permission(user, "create_voucher", ledger_id=lid):
        tabs_spec.append(("entry", "凭证录入", "post_add", render_journal_form))
        keep_keys.add("entry")
    if AuthService.check_permission(user, "manage_voucher_template", ledger_id=lid):
        tabs_spec.append(("templates", "模板与定时", "schedule_send", render_scheduled_vouchers))

    _render_hub_shell(
        "journal",
        "凭证中心",
        "edit_note",
        tabs_spec,
        keep_alive_keys=keep_keys or None,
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
    """数据中心 = 按权限裁剪的批量导入 + 数据导出（只读角色仅显示数据导出）"""
    from app.services import AuthService
    from app.pages.import_export import render_import, render_export

    lid = _ensure_ledger()
    user = state.current_user
    tabs_spec = []
    if AuthService.check_permission(user, "import_data", ledger_id=lid):
        tabs_spec.append(("import", "批量导入", "cloud_upload", render_import))
    tabs_spec.append(("export", "数据导出", "cloud_download", render_export))

    _render_hub_shell(
        "import_export",
        "数据中心",
        "import_export",
        tabs_spec,
    )
