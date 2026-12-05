"""
Nivo V2.1 — 模块化主入口
"""
import logging, sys, os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)
_logger = logging.getLogger(__name__)

# ── 品牌与版本信息（单一来源：app/version.py） ──
from app.version import APP_TITLE

# ── Monkey-patch: 增大 Engine.IO 最大消息体积，防止复杂页面 WebSocket 报错 ──
# 必须在 import nicegui 之前执行，因为 nicegui 在导入时即创建 AsyncServer
import socketio as _sio_mod
_orig_sio_init = _sio_mod.AsyncServer.__init__
def _patched_sio_init(self, *args, **kwargs):
    """为 Engine.IO AsyncServer 默认提升单条 WebSocket 消息上限至 16MB。"""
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

# ── 注册静态文件路由（带长效强缓存头与指纹版本） ──
import os as _os
import re as _re
from urllib.parse import parse_qs as _parse_qs
from fastapi.middleware.gzip import GZipMiddleware
from starlette.staticfiles import StaticFiles

_STATIC_DIR = _os.path.join(_os.path.dirname(__file__), "app", "static")
_CSS_IMPORTS_CACHE = {"mtime": None, "imports": None}


class _CachedStaticFiles(StaticFiles):
    """带长效强缓存头的静态资源服务（字体文件与带 ?v= 指纹资源启用 immutable 强缓存）。"""

    async def get_response(self, path: str, scope):
        """返回静态资源响应并按路径与精确解析的 v 版本查询参数附加 Cache-Control 响应头。"""
        response = await super().get_response(path, scope)
        if response.status_code == 200:
            qs = (scope.get("query_string") or b"").decode("latin-1", errors="ignore")
            params = _parse_qs(qs, keep_blank_values=False)
            norm = path.lstrip("/").replace("\\", "/").lower()
            if norm.startswith("fonts/") or bool(params.get("v")):
                response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            else:
                response.headers["Cache-Control"] = "public, max-age=3600"
        return response


def _asset_version(rel_path: str) -> str:
    """按静态文件 mtime 与字节数生成稳定指纹，未改文件命中浏览器强缓存、改动后自动失效。"""
    try:
        st = _os.stat(_os.path.join(_STATIC_DIR, rel_path))
        return f"{int(st.st_mtime)}-{st.st_size}"
    except OSError:
        return "1"


def _get_css_imports() -> list[str]:
    """读取并缓存 style/index.css 中的模块导入顺序，避免每次页面加载重复磁盘读取与正则解析。"""
    css_path = _os.path.join(_STATIC_DIR, "style", "index.css")
    try:
        mtime = _os.path.getmtime(css_path)
    except OSError:
        return []
    if _CSS_IMPORTS_CACHE["mtime"] == mtime and _CSS_IMPORTS_CACHE["imports"] is not None:
        return _CSS_IMPORTS_CACHE["imports"]
    with open(css_path, encoding="utf-8") as _f:
        imports = _re.findall(r'@import\s+url\(["\']([^"\']+)["\']\);', _f.read())
    _CSS_IMPORTS_CACHE["mtime"] = mtime
    _CSS_IMPORTS_CACHE["imports"] = imports
    return imports


def _make_gzip_middleware(_asgi_app):
    """构造均衡压缩级别（level=6, >=500B）的 GZip 中间件，兼顾弱算力平板传输体积与服务端压缩耗时。"""
    return GZipMiddleware(_asgi_app, minimum_size=500, compresslevel=6)


# NiceGUI 3.12.0 的 add_static_files 不服务子目录（style/ 下 CSS 全部 404）
# 改用带长效缓存头的 Starlette StaticFiles mount，递归服务整个 static 目录
app.mount("/static", _CachedStaticFiles(directory=_STATIC_DIR, html=False))

# ── 注册 API 路由 ──
from app.routes import register_routes
register_routes(app)

# ── 自动备份 ──
from app.services.backup import start_auto_backup
start_auto_backup()

# ── 导入所有页面渲染函数 ──
from app.config import get_page_render, register_page
from app.pages.dashboard import render_dashboard
from app.pages.journal import render_voucher_detail_page
from app.pages.reports import render_accounts
from app.pages.reports_balance_sheet import render_balance_sheet
from app.pages.reports_income_statement import render_income_statement
from app.pages.trial_balance import render_trial_balance
from app.pages.close_period import render_close_period
from app.pages.reports_center import render_reports_center
from app.pages.compare import render_compare
from app.pages.ai_assistant import render_ai_assistant
from app.pages.import_export import render_import, render_export
from app.pages.fixed_assets import render_fixed_assets
from app.pages.auxiliary import render_auxiliary
from app.pages.settings import render_settings, render_about
from app.pages.tax import render_tax
from app.pages.cash_flow import render_cash_flow
from app.pages.budget import render_budget
from app.pages.scheduled_vouchers import render_scheduled_vouchers
from app.pages.payroll import render_payroll
from app.pages.multi_currency import render_multi_currency
from app.pages.audit_log import render_audit_log
from app.pages.setup_wizard import render_setup_wizard
from app.pages.voucher_template import render_voucher_template
from app.pages.account_ledger import render_account_ledger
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
from app.components.ui_helpers import (
    render_header,
    render_mobile_context_bar,
    render_mobile_shell,
    render_sidebar,
)
from app.components.state import state

# ── 移动端视口标准配置（含刘海/底部安全区支持） ──
_MOBILE_VIEWPORT = "width=device-width, initial-scale=1, viewport-fit=cover"


def _inject_mobile_head_meta():
    """注入移动端触控体验、安全区主题色与 WebApp 基础元标签。"""
    ui.add_head_html(
        '<meta name="theme-color" content="#F3F5F8">'
        '<meta name="apple-mobile-web-app-capable" content="yes">'
        '<meta name="mobile-web-app-capable" content="yes">'
        '<meta name="apple-mobile-web-app-status-bar-style" content="default">'
        '<meta name="format-detection" content="telephone=no">'
    )

# ── 注册页面路由表（主入口使用合并后的一体化多 Tab 工作台，兼容全部旧路由） ──
def _render_group_cockpit_entry(*args, **kwargs):
    """延迟加载并渲染「多公司集团总览驾驶舱」页面，确保与页面模块热同步且零启动循环依赖。"""
    from app.pages.group_cockpit import render_group_cockpit
    return render_group_cockpit(*args, **kwargs)


register_page("dashboard", render_dashboard)
register_page("group_cockpit", _render_group_cockpit_entry)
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
    can_access_page as _can_access_page,
    navigate as _navigate_page,
    render_guarded_page,
    show_page_error,
)
from app.utils.error_messages import friendly_error


def render_page():
    """根据 state.current_page 分发到对应渲染函数（与站内导航共享同一权限与账套边界守卫，异常统一脱敏展示）。"""
    try:
        render_guarded_page()
    except Exception as e:
        msg = friendly_error(e, "页面加载", logger_obj=_logger)
        if state._tab_contents is not None:
            show_page_error(
                state._tab_contents,
                title="页面加载失败",
                message=msg,
                retry_fn=render_page,
            )
        else:
            ui.label(msg).classes("text-sm text-negative p-4")


@ui.page("/", viewport=_MOBILE_VIEWPORT)
def index():
    """应用统一主入口：完成主题与静态资源注入、HMAC 会话校验、角色分流及主工作台壳层装配。"""
    _inject_mobile_head_meta()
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
    # 注入全局 CSS（基于文件 mtime-size 指纹的稳定版本串，支持 immutable 强缓存与变更即刷新）
    _css_imports = _get_css_imports()
    if _css_imports:
        _head_links = "".join(
            f'<link rel="stylesheet" href="/static/style/{_imp}?v={_asset_version(_os.path.join("style", _imp))}">'
            for _imp in _css_imports
        )
        ui.add_head_html(_head_links)
    elif _os.path.exists(_os.path.join(_STATIC_DIR, "style", "index.css")):
        _idx_ver = _asset_version(_os.path.join("style", "index.css"))
        ui.add_head_html(f'<link rel="stylesheet" href="/static/style/index.css?v={_idx_ver}">')
    # 加载本地同源轻量免费可商用字体表（Inter/JetBrains Mono WOFF2，零外部 CDN 依赖）
    _fonts_ver = _asset_version(_os.path.join("fonts", "fonts.css"))
    ui.add_head_html(f'<link rel="stylesheet" href="/static/fonts/fonts.css?v={_fonts_ver}">')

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
    # 绑定当前 NiceGUI 客户端断连自动清理钩子，防止断连会话滞留内存
    try:
        _active_client = context.client
        _active_cid = getattr(_active_client, "id", None)
        if _active_client is not None and _active_cid and hasattr(_active_client, "on_disconnect"):
            def _on_client_disconnect(_cid=_active_cid):
                """客户端 WebSocket 断开时主动从状态代理中注销该会话实例。"""
                drop_fn = getattr(state, "drop_client", None)
                if callable(drop_fn):
                    drop_fn(_cid)
            _active_client.on_disconnect(_on_client_disconnect)
    except Exception:
        pass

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
                from app.services.auth_service import AuthService as _AuthSvc
                _live_uid = int(_verified_user.get("id") or 0)
                _live_u = _AuthSvc.get_by_id(_live_uid) if _live_uid > 0 else None
                if _live_u:
                    _verified_user = {**_verified_user, **_live_u}
                state.current_user = _verified_user
                if _verified_user.get("role") != "admin":
                    _auth_lids = _AuthSvc.get_authorized_ledger_ids(_verified_user)
                    if not _auth_lids:
                        state.selected_ledger_id = None
                    elif state.selected_ledger_id not in _auth_lids:
                        _def_lid = _verified_user.get("ledger_id")
                        state.selected_ledger_id = (
                            int(_def_lid) if (_def_lid in _auth_lids) else int(_auth_lids[0])
                        )
            else:
                _reset_fn = getattr(state, "reset_current", None)
                if callable(_reset_fn):
                    _reset_fn(keep_period=True)
                state.current_user = None
                state.selected_ledger_id = None
        else:
            _reset_fn = getattr(state, "reset_current", None)
            if callable(_reset_fn):
                _reset_fn(keep_period=True)
            state.current_user = None
            state.selected_ledger_id = None
    except Exception:
        state.current_user = None
        state.selected_ledger_id = None

    # 从 URL query parameter 恢复导航目标与子标签（支持 F5 刷新保页、严控非法 page 回退仪表盘）
    _restored_subtab = None
    if state.current_user is not None and state.current_user.get("role") != "client_portal":
        try:
            _qp_nav = getattr(getattr(context.client, "request", None), "query_params", None)
            _page_param = (_qp_nav.get("page") or "").strip() if _qp_nav else ""
            _subtab_param = (_qp_nav.get("subtab") or "").strip() if _qp_nav else ""
            if _page_param:
                from app.components.ui_helpers import _MERGED_PAGE_ALIASES
                def _allow_restored(pg: str, sub: str | None) -> bool:
                    """兼容校验首屏 URL 恢复目标页与子页签权限（优先传入活动账套 ID）。"""
                    try:
                        return _can_access_page(state.current_user, pg, subtab=sub, ledger_id=state.selected_ledger_id)
                    except TypeError:
                        return _can_access_page(state.current_user, pg, subtab=sub)

                _alias = _MERGED_PAGE_ALIASES.get(_page_param)
                if _alias:
                    _target_page, _target_sub = _alias[0], (_subtab_param or _alias[1])
                    if get_page_render(_target_page) is not None and _allow_restored(_target_page, _target_sub):
                        state.current_page = _target_page
                        if getattr(state, "_hub_tabs", None) is None:
                            state._hub_tabs = {}
                        state._hub_tabs[_target_page] = _target_sub
                        _restored_subtab = _target_sub
                    else:
                        state.current_page = "dashboard"
                elif get_page_render(_page_param) is not None and _allow_restored(_page_param, _subtab_param or None):
                    state.current_page = _page_param
                    if _subtab_param:
                        if getattr(state, "_hub_tabs", None) is None:
                            state._hub_tabs = {}
                        state._hub_tabs[_page_param] = _subtab_param
                        _restored_subtab = _subtab_param
                else:
                    state.current_page = "dashboard"
        except Exception:
            state.current_page = "dashboard"


    # --- fix: reset stale UI container refs on each page load ---
    # state is a global singleton; old refs point to disconnected client DOM.
    # Reusing them causes RuntimeError and breaks page rendering.
    state._sidebar_container = None
    state._tab_bar_container = None
    state._tab_bar_elements = None
    state._tab_contents = None
    state._shell_sync = None
    state._syncing_shell = False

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
        # 主界面以外链强缓存方式加载 script.js（避免每请求内联 60KB JS，命中 GZip 与 immutable 缓存）
        _js_path = _os.path.join(_STATIC_DIR, "script.js")
        if _os.path.exists(_js_path):
            _js_ver = _asset_version("script.js")
            ui.add_head_html(f'<script src="/static/script.js?v={_js_ver}"></script>')

        render_header()
        with ui.row(wrap=False).classes("w-full main-row"):
            render_sidebar()
            with ui.column().classes("main-content-area flex-1 min-w-0 items-stretch gap-3") as state.main_content:
                # 手机端（≤767px）账套与会计期间快捷切换上下文条（与顶栏实时同步）
                render_mobile_context_bar()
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
        # 移动端抽屉遮罩与固定底部快捷导航栏
        render_mobile_shell()

        # 接管浏览器前进/后退 popstate 事件（由 script.js window.nivoRouter 派发，不重复压栈）
        def _handle_popstate(e):
            """响应浏览器 Back/Forward `nivo-popstate` 事件，校验目标页合法性后无压栈回放。"""
            if state.current_user is None:
                return
            payload = e.args if isinstance(getattr(e, "args", None), dict) else {}
            target_pg = str(payload.get("page") or "dashboard").strip() or "dashboard"
            raw_sub = payload.get("subtab")
            target_sub = str(raw_sub).strip() if raw_sub else None
            from app.components.ui_helpers import _MERGED_PAGE_ALIASES
            if target_pg not in _MERGED_PAGE_ALIASES and get_page_render(target_pg) is None:
                target_pg = "dashboard"
                target_sub = None
            try:
                _navigate_page(target_pg, subtab=target_sub, push_history=False)
            except TypeError:
                _navigate_page(target_pg)

        ui.on("nivo-popstate", _handle_popstate)

        # 首屏 URL 规范化（replaceState 对齐当前 page/subtab，确保首屏即具备干净历史基准态）
        import json as _json
        _init_pg_js = _json.dumps(str(state.current_page or "dashboard"))
        _init_sub_js = _json.dumps(str(_restored_subtab)) if _restored_subtab else "null"
        ui.run_javascript(
            f"window.nivoRouter&&window.nivoRouter.syncUrl({_init_pg_js},{_init_sub_js},true);"
            f"window.sidebarCtrl&&window.sidebarCtrl.setActiveItem({_init_pg_js});"
        )



# ── 兼容旧链接与常用功能直达入口：统一 302 跳转至 Nivo V2.1 单一入口 / ──
@ui.page("/portal")
def portal_redirect(invite: str = ""):
    """兼容旧版客户门户路径 `/portal`，302 重定向至统一入口 `/` 并保留邀请码查询参数。"""
    import urllib.parse as _urlparse
    from starlette.responses import RedirectResponse
    _inv = (invite or "").strip()
    target = f"/?invite={_urlparse.quote(_inv)}" if _inv else "/"
    return RedirectResponse(url=target, status_code=302)


@ui.page("/login")
def login_redirect():
    """直达路径 `/login` 302 重定向至统一登录/工作台入口 `/`。"""
    from starlette.responses import RedirectResponse
    return RedirectResponse(url="/", status_code=302)


@ui.page("/ai")
def ai_redirect():
    """直达路径 `/ai` 302 重定向至统一入口 AI 财务副驾驶页 `/?page=ai_assistant`。"""
    from starlette.responses import RedirectResponse
    return RedirectResponse(url="/?page=ai_assistant", status_code=302)


@ui.page("/journal")
def journal_redirect():
    """直达路径 `/journal` 302 重定向至统一入口凭证中心 `/?page=journal`。"""
    from starlette.responses import RedirectResponse
    return RedirectResponse(url="/?page=journal", status_code=302)


@ui.page("/invoices")
def invoices_redirect():
    """直达路径 `/invoices` 302 重定向至统一入口发票与税务工作台 `/?page=invoices`。"""
    from starlette.responses import RedirectResponse
    return RedirectResponse(url="/?page=invoices", status_code=302)


@ui.page("/group")
def group_cockpit_redirect():
    """直达路径 `/group` 302 重定向至统一入口多公司集团总览驾驶舱 `/?page=group_cockpit`。"""
    from starlette.responses import RedirectResponse
    return RedirectResponse(url="/?page=group_cockpit", status_code=302)


@ui.page("/bank-reconciliation")
def bank_reconciliation_redirect():
    """直达路径 `/bank-reconciliation` 302 重定向至统一入口银行对账页 `/?page=bank_reconciliation`。"""
    from starlette.responses import RedirectResponse
    return RedirectResponse(url="/?page=bank_reconciliation", status_code=302)


# ── 启动 ──
if __name__ == "__main__":
    ui.run(
        title=APP_TITLE,
        viewport=_MOBILE_VIEWPORT,
        favicon=_os.path.join(_STATIC_DIR, "icons", "finance-logo.svg"),
        port=int(_os.getenv("NIVO_PORT", "8090")),
        host=(_os.getenv("NIVO_HOST") or "0.0.0.0").strip(),
        reload=False,
        show=False,
        language="zh-CN",
        gzip_middleware_factory=_make_gzip_middleware,
        ws_max_size=16 * 1024 * 1024,  # 16MB WebSocket 消息上限
    )
