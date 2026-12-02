"""
Nivo V2.1 — 模块化主入口
"""
import sys, os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)

# ── 品牌与版本信息（单一来源：app/version.py） ──
from app.version import APP_TITLE, BRAND_NAME, VERSION, VERSION_NAME

# ── Monkey-patch: 增大 Engine.IO 最大消息体积，防止复杂页面 WebSocket 报错 ──
# 必须在 import nicegui 之前执行，因为 nicegui 在导入时即创建 AsyncServer
import socketio as _sio_mod
_orig_sio_init = _sio_mod.AsyncServer.__init__
def _patched_sio_init(self, *args, **kwargs):
    kwargs.setdefault('max_http_buffer_size', 16 * 1024 * 1024)
    _orig_sio_init(self, *args, **kwargs)
_sio_mod.AsyncServer.__init__ = _patched_sio_init

from database.connection import init_db, init_v3_tables, init_system_templates
from app.services import LedgerService

# ── 初始化数据库 ──
try:
    init_db()
except RuntimeError:
    # 生产环境安全引导校验失败（例如缺少 NIVO_INIT_ADMIN_PASSWORD）必须快速失败，禁止以 0 管理员状态启动服务
    raise
except Exception as e:
    import sqlite3 as _sqlite3
    if (os.getenv("NIVO_ENV") or "").strip().lower() in ("prod", "production") and not isinstance(e, _sqlite3.OperationalError):
        raise
    print(f"init_db warning (DB may be locked by another process): {e}")
try:
    init_v3_tables()
except Exception as e:
    print(f"v3 init: {e}")
try:
    from app.models.schema_upgrade import ensure_customer_backend_schema
    ensure_customer_backend_schema()
except Exception as e:
    print(f"customer backend schema upgrade warning: {e}")
try:
    for ledger in LedgerService.get_all():
        init_system_templates(ledger["id"])
except Exception as e:
    print(f"templates init: {e}")

from nicegui import ui, app

# ── 注册静态文件路由 ──
import os as _os
from starlette.staticfiles import StaticFiles
_STATIC_DIR = _os.path.join(_os.path.dirname(__file__), "app", "static")
# NiceGUI 3.12.0 的 add_static_files 不服务子目录（style/ 下 CSS 全部 404）
# 改用 Starlette StaticFiles mount，递归服务整个 static 目录
app.mount("/static", StaticFiles(directory=_STATIC_DIR, html=False))

# ── 注册 API 路由 ──
from app.routes import register_routes
register_routes(app)

# ── 自动备份 ──
from app.services.backup import start_auto_backup
start_auto_backup()

# ── 导入所有页面渲染函数 ──
from app.config import register_page
from app.pages.dashboard import render_dashboard
from app.pages.journal import render_journal, render_voucher_detail, render_voucher_detail_page
from app.pages.reports import render_accounts
from app.pages.reports_balance_sheet import render_balance_sheet
from app.pages.reports_income_statement import render_income_statement
from app.pages.trial_balance import render_trial_balance
from app.pages.close_period import render_close_period
from app.pages.charts import render_charts
from app.pages.reports_center import render_reports_center
from app.pages.compare import render_compare
from app.pages.ai_assistant import render_ai_assistant
from app.pages.import_export import render_import, render_export
from app.pages.fixed_assets import render_fixed_assets
from app.pages.cashier import render_cashier
from app.pages.auxiliary import render_auxiliary
from app.pages.settings import render_settings, render_about
from app.pages.tax import render_tax
from app.pages.cash_flow import render_cash_flow
from app.pages.budget import render_budget
from app.pages.scheduled_vouchers import render_scheduled_vouchers
from app.pages.invoices import render_invoices
from app.pages.payroll import render_payroll
from app.pages.multi_currency import render_multi_currency
from app.pages.audit_log import render_audit_log
from app.pages.setup_wizard import render_setup_wizard
from app.pages.voucher_template import render_voucher_template
from app.pages.account_ledger import render_account_ledger
from app.pages.general_ledger import render_general_ledger
from app.pages.bank_reconciliation import render_bank_reconciliation
from app.pages.cash_flow_statement import render_cash_flow_statement
from app.pages.auth import render_login
from app.pages.journal_form import render_journal_form
from app.pages.counterparties import render_counterparties_hub
from app.pages.hubs import (
    render_voucher_hub,
    render_invoice_tax_hub,
    render_ledger_hub,
    render_analysis_hub,
    render_cashier_hub,
    render_data_hub,
)
from app.components.ui_helpers import render_header, render_sidebar
from app.components.state import state

# ── 注册页面路由表（主入口使用合并后的一体化多 Tab 工作台，兼容全部旧路由） ──
register_page("dashboard", render_dashboard)
register_page("journal", render_voucher_hub)
register_page("voucher_detail", render_voucher_detail_page)
register_page("accounts", render_accounts)
register_page("balance_sheet", render_balance_sheet)
register_page("trial_balance", render_trial_balance)
register_page("income_statement", render_income_statement)
register_page("close_period", render_close_period)
register_page("charts", render_analysis_hub)
register_page("compare", render_compare)
register_page("ai_assistant", render_ai_assistant)
register_page("import", render_import)
register_page("export", render_export)
register_page("import_export", render_data_hub)
register_page("fixed_assets", render_fixed_assets)
register_page("cashier", render_cashier_hub)
register_page("counterparties", render_counterparties_hub)
register_page("auxiliary", render_auxiliary)
register_page("tax", render_tax)
register_page("cash_flow", render_cash_flow)
register_page("budget", render_budget)
register_page("scheduled_vouchers", render_scheduled_vouchers)
register_page("invoices", render_invoice_tax_hub)
register_page("payroll", render_payroll)
register_page("multi_currency", render_multi_currency)
register_page("setup_wizard", render_setup_wizard)
register_page("voucher_template", render_voucher_template)
register_page("account_ledger", render_account_ledger)
register_page("general_ledger", render_ledger_hub)
register_page("bank_reconciliation", render_bank_reconciliation)
register_page("cash_flow_statement", render_cash_flow_statement)
register_page("about", render_about)
register_page("audit_log", render_audit_log)
register_page("settings", render_settings)
register_page("journal_form", render_journal_form)
register_page("reports_center", render_reports_center)


from app.components.ui_helpers import (
    _PAGE_PERMISSIONS,
    can_access_page as _can_access_page,
    render_guarded_page,
)


def render_page():
    """根据 state.current_page 分发到对应渲染函数（与站内导航共享同一权限与账套边界守卫）"""
    render_guarded_page()


@ui.page("/")
def index():
    import os as _os, time as _time
    # 同步 Quasar / NiceGUI 原生主题色为「瑞士私行 · 冷白 × 银灰 × 正红」，彻底清除默认 #5898d4 浅蓝
    ui.colors(
        primary="#C8102E",
        secondary="#475569",
        accent="#C8102E",
        positive="#0F766E",
        negative="#C8102E",
        info="#475569",
        warning="#B45309",
    )
    # 注入全局 CSS & JS（内联到 head，确保每次页面加载都生效）
    _static_dir = _os.path.join(_os.path.dirname(__file__), "app", "static")
    _css_dir = _os.path.join(_static_dir, "style")
    _css_path = _os.path.join(_css_dir, "index.css")
    _js_path = _os.path.join(_static_dir, "script.js")
    # 用 <link> 标签加载 CSS（支持浏览器缓存刷新），用时间戳强制更新
    _ts = str(int(_time.time()))
    if _os.path.exists(_css_path):
        import re as _re
        with open(_css_path, encoding="utf-8") as _f:
            _css_content = _f.read()
        _imports = _re.findall(r'@import\s+url\(["\']([^"\']+)["\']\);', _css_content)
        if _imports:
            for _imp in _imports:
                _mod_url = f"/static/style/{_imp}?v={_ts}"
                ui.add_head_html(f'<link rel="stylesheet" href="{_mod_url}">')
        else:
            ui.add_head_html(f'<link rel="stylesheet" href="/static/style/index.css?v={_ts}">')
    # JS 延迟到登录后主界面加载，减少登录页初始 HTML 体积
    ui.add_head_html(
        '<link rel="preconnect" href="https://fonts.googleapis.com">'
        '<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>'
        '<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500;600;700&family=Noto+Serif+SC:wght@600;700&display=swap" rel="stylesheet">'
    )

    # 仅接受经 HMAC-SHA256 签名且通过实时黑名单/停用/改密校验的会话 Cookie（彻底移除明文未签名 sess 回退）
    import urllib.parse as _urlparse
    from nicegui import context
    from app.security import (
        LEGACY_COOKIE_NAME as _LEGACY_COOKIE_NAME,
        PORTAL_COOKIE_NAME as _PORTAL_COOKIE_NAME,
        SESSION_COOKIE_NAME as _SESSION_COOKIE_NAME,
        verify_live_user as _verify_live_user,
        verify_portal_cookie as _verify_portal_cookie,
        verify_session_cookie as _verify_session_cookie,
    )
    try:
        # NiceGUI 3.x 的 Client 没有 .cookies（只有 .request.cookies），
        # 旧写法会抛 AttributeError 并被吞掉，导致刷新后永远停回登录页。
        _client = context.client
        _cookies = getattr(getattr(_client, "request", None), "cookies", None)
        if _cookies is None:
            _cookies = getattr(_client, "cookies", None)  # 兼容旧版 NiceGUI
        if _cookies:
            _verified_user = None
            for _cname in (_SESSION_COOKIE_NAME, _LEGACY_COOKIE_NAME, _PORTAL_COOKIE_NAME):
                _raw_tok = _cookies.get(_cname)
                if _raw_tok:
                    _unq = _urlparse.unquote(_raw_tok)
                    _verified_user = (
                        _verify_portal_cookie(_unq)
                        if _cname == _PORTAL_COOKIE_NAME
                        else _verify_session_cookie(_unq)
                    )
                    if _verified_user:
                        break
            if _verified_user and _verify_live_user(_verified_user):
                state.current_user = _verified_user
                if _verified_user.get("role") != "admin":
                    _ulid = _verified_user.get("ledger_id")
                    state.selected_ledger_id = int(_ulid) if _ulid is not None else None
            else:
                state.current_user = None
                state.selected_ledger_id = None
    except Exception:
        state.current_user = None
        state.selected_ledger_id = None

    # 从 URL query parameter 读取导航目标（底部导航栏/抽屉菜单点击后页面重载）
    if state.current_user is not None:
        try:
            _page_param = context.client.request.query_params.get("page")
            if _page_param:
                from app.components.ui_helpers import _MERGED_PAGE_ALIASES
                _alias = _MERGED_PAGE_ALIASES.get(_page_param)
                if _alias:
                    _target_page, _target_sub = _alias[0], _alias[1]
                    if _can_access_page(state.current_user, _target_page, subtab=_target_sub):
                        state.current_page = _target_page
                        if getattr(state, "_hub_tabs", None) is None:
                            state._hub_tabs = {}
                        state._hub_tabs[_target_page] = _target_sub
                    else:
                        state.current_page = "dashboard"
                else:
                    if _can_access_page(state.current_user, _page_param):
                        state.current_page = _page_param
                    else:
                        state.current_page = "dashboard"
        except Exception:
            pass


    # --- fix: reset stale UI container refs on each page load ---
    # state is a global singleton; old refs point to disconnected client DOM.
    # Reusing them causes RuntimeError and breaks page rendering.
    state._sidebar_container = None
    state._tab_bar_container = None
    state._tab_contents = None

    _invite_param = ""
    try:
        _qp = getattr(getattr(context.client, "request", None), "query_params", None)
        if _qp:
            _invite_param = (_qp.get("invite") or "").strip().upper()
    except Exception:
        _invite_param = ""

    if state.current_user is None:
        render_login(invite_code=_invite_param)
    elif state.current_user.get("role") == "client_portal":
        # 统一入口角色分流：外部客户账号直接进入 Nivo 客户自助工作台（严禁加载会计侧边栏与内部账套切换）
        from app.pages.portal import render_client_workspace
        render_client_workspace(state.current_user)
    else:
        # 主界面才加载 JS（登录页不需要）
        if _os.path.exists(_js_path):
            with open(_js_path, encoding="utf-8") as _f:
                ui.add_head_html(f"<script>{_f.read()}</script>")

        render_header()
        with ui.row(wrap=False).classes("w-full main-row"):
            render_sidebar()
            with ui.column().classes("main-content-area flex-1 min-w-0 items-stretch gap-3") as state.main_content:
                # Tab 栏容器（单行横向滚动，绝不折行遮挡首屏内容）+ 初始化当前页 tab
                with ui.row(wrap=False).classes("w-full items-center gap-2 tab-bar-row") as state._tab_bar_container:
                    _pg = state.current_page
                    if not state.tabs or state.tabs[0]["key"] != _pg:
                        state.tabs = [{"key": _pg, "label": state.get_tab_label(_pg)}]
                        state.active_tab_idx = 0
                    from app.components.ui_helpers import _rebuild_tab_bar
                    _rebuild_tab_bar()
                with ui.column().classes("w-full flex-grow items-stretch min-w-0") as state._tab_contents:
                    render_page()



# ── 兼容旧链接：/portal 统一 302 跳转至 Nivo V2.1 单一入口 /（保留 ?invite= 邀请码参数） ──
@ui.page("/portal")
def portal_redirect(invite: str = ""):
    import urllib.parse as _urlparse
    from starlette.responses import RedirectResponse
    _inv = (invite or "").strip()
    target = f"/?invite={_urlparse.quote(_inv)}" if _inv else "/"
    return RedirectResponse(url=target, status_code=302)


# ── 启动 ──
if __name__ == "__main__":
    ui.run(
        title=APP_TITLE,
        favicon=_os.path.join(_STATIC_DIR, "icons", "finance-logo.svg"),
        port=8090,
        host="0.0.0.0",
        reload=False,
        show=False,
        language="zh-CN",
        ws_max_size=16 * 1024 * 1024,  # 16MB WebSocket 消息上限
    )
