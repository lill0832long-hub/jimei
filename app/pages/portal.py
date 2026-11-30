"""Nivo V5.1 二期独立外部客户自助门户（/portal · 移动 H5 + 桌面响应式 · 瑞士私行精工美学）

路由完全独立于内部会计工作台（/），使用独立签名 Cookie（nivo_portal_sess），
支持：
1. 首页简报（往来客户账单概览 / 企业老板月度经营与纳税预估简报）
2. 票据自助上传与审核进度追踪（待审 / 已入账+凭证号 / 已退回+原因）
3. 在线往来对账单查看、一键签认或异议自动建工单
4. 专属会计在线工单对话
"""
import json as _json
import urllib.parse as _urlparse
from datetime import date

from nicegui import context, ui

from app.security import (
    PORTAL_COOKIE_NAME,
    sign_portal_cookie,
    verify_portal_cookie,
)
from app.services import (
    AuthService,
    CounterpartyService,
    LedgerService,
    PortalService,
    RegistrationService,
    SmsService,
)

_DOC_CAT_LABELS = {
    "invoice": "发票",
    "bank_slip": "银行回单",
    "contract": "合同协议",
    "other": "其他资料",
}

_DOC_STATUS_META = {
    "pending": ("待会计审核", "orange"),
    "booked": ("已审核入账", "positive"),
    "rejected": ("已退回补传", "negative"),
}

_TICKET_CAT_LABELS = {
    "billing": "账单与开票",
    "tax": "税务咨询",
    "document": "票据上传",
    "reconciliation": "对账异议",
    "general": "综合咨询",
}

_TICKET_STATUS_META = {
    "open": ("待受理", "orange"),
    "in_progress": ("处理中", "blue"),
    "resolved": ("已解决", "positive"),
    "closed": ("已关闭", "grey"),
}

_PORTAL_CSS = """
<style>
  :root {
    --p-bg: #F3F5F8;
    --p-card: #FFFFFF;
    --p-border: #E2E8F0;
    --p-ink: #0F172A;
    --p-muted: #64748B;
    --p-accent: #C8102E;
    --p-accent-soft: #FDF2F4;
  }
  body { background: var(--p-bg) !important; color: var(--p-ink); font-family: 'Inter', -apple-system, BlinkMacSystemFont, 'PingFang SC', 'Microsoft YaHei', sans-serif; }
  .portal-shell { max-width: 980px; margin: 0 auto; width: 100%; padding: 12px 14px 80px; }
  .portal-topbar { background: #FFFFFF; border-bottom: 1px solid var(--p-border); position: sticky; top: 0; z-index: 40; }
  .portal-topbar-inner { max-width: 980px; margin: 0 auto; padding: 10px 14px; display: flex; align-items: center; justify-content: space-between; gap: 10px; }
  .portal-brand-dot { width: 28px; height: 28px; border-radius: 7px; background: var(--p-accent); color: #FFF; font-weight: 700; display: inline-flex; align-items: center; justify-content: center; font-size: 14px; letter-spacing: .5px; }
  .portal-kpi-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; width: 100%; }
  @media (max-width: 760px) { .portal-kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
  .portal-kpi-card { background: var(--p-card); border: 1px solid var(--p-border); border-top: 2px solid var(--p-accent); border-radius: 10px; padding: 12px 14px; }
  .portal-kpi-num { font-family: 'JetBrains Mono', ui-monospace, monospace; font-size: 19px; font-weight: 700; color: var(--p-ink); line-height: 1.25; }
  .portal-card { background: var(--p-card); border: 1px solid var(--p-border); border-radius: 10px; }
  .portal-msg-client { background: var(--p-accent-soft); border: 1px solid #F5C2CB; border-radius: 10px; padding: 10px 12px; max-width: 85%; margin-left: auto; }
  .portal-msg-staff { background: #F8FAFC; border: 1px solid var(--p-border); border-radius: 10px; padding: 10px 12px; max-width: 85%; margin-right: auto; }
  .portal-bottom-nav { display: none; }
  @media (max-width: 640px) {
    .portal-desktop-tabs { display: none !important; }
    .portal-bottom-nav { display: flex !important; position: fixed; bottom: 0; left: 0; right: 0; background: #FFF; border-top: 1px solid var(--p-border); z-index: 50; justify-content: space-around; padding: 6px 4px; }
  }
</style>
"""


def _fmt_yuan(val) -> str:
    try:
        v = float(val or 0)
        return f"¥({abs(v):,.2f})" if v < 0 else f"¥{v:,.2f}"
    except Exception:
        return "¥0.00"


def _fmt_fen(fen) -> str:
    return _fmt_yuan(int(fen or 0) / 100.0)


def _read_portal_user_from_cookie():
    try:
        client = context.client
        cookies = getattr(getattr(client, "request", None), "cookies", None)
        if cookies is None:
            cookies = getattr(client, "cookies", None)
        if not cookies:
            return None
        raw = cookies.get(PORTAL_COOKIE_NAME)
        if not raw:
            return None
        return verify_portal_cookie(_urlparse.unquote(raw))
    except Exception:
        return None


def _toast(msg: str, kind: str = "info"):
    color = {"success": "positive", "error": "negative", "warning": "warning", "info": "primary"}.get(kind, "primary")
    ui.notify(msg, color=color, position="top", timeout=3500)


def render_portal_page():
    """独立 `/portal` H5 响应式客户端入口页。"""
    ui.colors(primary="#C8102E", secondary="#475569", accent="#C8102E", positive="#0F766E", negative="#C8102E")
    ui.add_head_html('<meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0">')
    ui.add_head_html(_PORTAL_CSS)

    puser = _read_portal_user_from_cookie()
    if puser is None:
        _render_portal_login()
        return

    # 校验用户所属账套（admin 预览时默认选首个账套）
    ledger_id = puser.get("ledger_id")
    if not ledger_id:
        ledgers = LedgerService.get_all() or []
        if ledgers:
            ledger_id = ledgers[0]["id"]
    if not ledger_id:
        with ui.column().classes("w-full items-center justify-center py-20"):
            ui.label("尚未配置企业账套，请联系专属会计。").classes("text-base text-grey-7")
        return

    cp_id = puser.get("counterparty_id")
    nav_state = {"tab": "home"}

    def _do_logout():
        ui.run_javascript(
            f"document.cookie='{PORTAL_COOKIE_NAME}=;path=/;max-age=0';"
            "fetch('/api/v1/portal/auth/logout',{method:'POST'}).catch(()=>{});"
            "window.location.href='/portal';"
        )

    def _open_change_pwd():
        dlg = ui.dialog()
        with dlg, ui.card().classes("w-[420px] max-w-full"):
            with ui.card_section():
                ui.label("修改登录密码").classes("text-base font-bold")
                ui.label("修改成功后下次登录请使用新密码。").classes("text-xs").style("color:var(--p-muted)")
            with ui.card_section().classes("gap-2.5 pt-0"):
                old_p = ui.input("当前原密码 *", password=True, password_toggle_button=True).props("outlined dense").classes("w-full")
                new_p = ui.input("新密码（至少 6 位）*", password=True, password_toggle_button=True).props("outlined dense").classes("w-full")
                cfm_p = ui.input("确认新密码 *", password=True, password_toggle_button=True).props("outlined dense").classes("w-full")
            def _do_chg():
                if (new_p.value or "") != (cfm_p.value or ""):
                    _toast("两次输入的新密码不一致", "warning")
                    return
                try:
                    PortalService.change_own_password(int(puser["id"]), old_p.value or "", new_p.value or "")
                    _toast("登录密码已修改成功！", "success")
                    dlg.close()
                except Exception as exc:
                    _toast(str(exc), "error")
            with ui.card_section().classes("row justify-end gap-2 pt-0"):
                ui.button("取消", on_click=dlg.close).props("flat no-caps")
                ui.button("确认修改", color="primary", on_click=_do_chg).props("no-caps")
        dlg.open()

    # ── 顶部固定栏 ──
    with ui.element("header").classes("portal-topbar w-full"):
        with ui.element("div").classes("portal-topbar-inner"):
            with ui.row().classes("items-center gap-2 no-wrap"):
                ui.html('<span class="portal-brand-dot">N</span>', sanitize=False)
                with ui.column().classes("gap-0"):
                    ui.label("Nivo 客户自助门户").classes("text-sm font-bold leading-tight")
                    role_desc = "往来客户视角" if cp_id else ("管理员预览" if puser.get("role") == "admin" else "企业经营视角")
                    ui.label(f"{puser.get('username', '')} · {role_desc}").classes("text-xs").style("color:var(--p-muted)")
            with ui.row().classes("items-center gap-1.5 no-wrap"):
                if puser.get("role") == "admin":
                    ui.button("返回会计端", icon="arrow_back", on_click=lambda: ui.navigate.to("/")).props("flat dense no-caps size=sm color=grey-8")
                ui.button("改密", icon="vpn_key", on_click=_open_change_pwd).props("flat dense no-caps size=sm color=grey-8")
                ui.button("退出", icon="logout", on_click=_do_logout).props("flat dense no-caps size=sm color=negative")

    # ── 主内容区 ──
    with ui.element("main").classes("portal-shell"):
        tab_items = [
            ("home", "首页简报", "dashboard"),
            ("docs", "票据上传", "cloud_upload"),
            ("reconcile", "在线对账", "fact_check"),
            ("tickets", "专属沟通", "support_agent"),
        ]

        content_box = ui.column().classes("w-full gap-3")

        def _switch_tab(target_key: str):
            nav_state["tab"] = target_key
            desktop_tabs.value = target_key
            _render_active()

        with ui.tabs(value="home", on_change=lambda e: _switch_tab(e.value)).classes("w-full bg-white rounded-lg border mb-3 portal-desktop-tabs").style("border-color:var(--p-border)") as desktop_tabs:
            for k, lbl, ico in tab_items:
                ui.tab(k, label=lbl, icon=ico).props("no-caps")

        def _render_active():
            content_box.clear()
            with content_box:
                t = nav_state["tab"]
                if t == "home":
                    _render_home_tab(ledger_id, cp_id, puser, _switch_tab)
                elif t == "docs":
                    _render_docs_tab(ledger_id, cp_id, puser)
                elif t == "reconcile":
                    _render_reconcile_tab(ledger_id, cp_id, puser)
                elif t == "tickets":
                    _render_tickets_tab(ledger_id, cp_id, puser)

        _render_active()

    # ── 移动端 H5 底部导航栏 ──
    with ui.element("nav").classes("portal-bottom-nav"):
        for k, lbl, ico in tab_items:
            ui.button(lbl, icon=ico, on_click=lambda key=k: _switch_tab(key)).props("flat dense stack no-caps size=sm color=grey-9")


def _render_portal_login():
    from app.security import get_client_ip, login_rate_limiter

    # 自动识别 /portal?invite=INV-XXXX-XXXX 邀请链接参数
    init_invite = ""
    try:
        qp = getattr(getattr(context.client, "request", None), "query_params", None)
        if qp:
            init_invite = (qp.get("invite") or "").strip().upper()
    except Exception:
        init_invite = ""

    default_tab = "invite" if init_invite else "login"

    with ui.column().classes("w-full min-h-screen items-center justify-center px-4 py-6"):
        with ui.card().classes("w-full max-w-[440px] p-5 portal-card"):
            with ui.row().classes("items-center gap-2.5 mb-1"):
                ui.html('<span class="portal-brand-dot">N</span>', sanitize=False)
                ui.label("Nivo 客户自助门户").classes("text-lg font-bold")
            ui.label("传票进度追踪 · 经营与纳税简报 · 在线对账签认 · 专属会计沟通").classes("text-xs mb-3").style("color:var(--p-muted)")

            with ui.tabs(value=default_tab).classes("w-full border-b mb-3").style("border-color:var(--p-border)") as auth_tabs:
                ui.tab("login", label="账号登录").props("no-caps")
                ui.tab("invite", label="邀请码注册").props("no-caps")
                ui.tab("apply", label="申请开通").props("no-caps")

            with ui.tab_panels(auth_tabs, value=default_tab).classes("w-full bg-transparent"):
                # 1) 账号登录
                with ui.tab_panel("login").classes("p-0"):
                    uname = ui.input("客户登录账号", placeholder="请输入专属会计开通或自注册的账号").props("outlined dense").classes("w-full mb-3")
                    pwd = ui.input("密码", password=True, password_toggle_button=True, placeholder="请输入密码").props("outlined dense").classes("w-full mb-4")

                    def _submit():
                        from fastapi import HTTPException
                        u = (uname.value or "").strip()
                        p = pwd.value or ""
                        if not u or not p:
                            _toast("请输入账号和密码", "warning")
                            return
                        req = getattr(getattr(context, "client", None), "request", None)
                        ip = get_client_ip(req)
                        try:
                            login_rate_limiter.check_allowed(ip, u)
                        except HTTPException as exc:
                            _toast(str(exc.detail), "error")
                            return
                        user = AuthService.authenticate(u, p)
                        if not user:
                            left = login_rate_limiter.record_failure(ip, u)
                            hint = f"（还可重试 {left} 次）" if left > 0 else "（账号已临时锁定）"
                            _toast(f"账号或密码错误{hint}", "error")
                            return
                        if user.get("role") not in ("client_portal", "admin"):
                            _toast("内部财务账号请从主工作台登录", "warning")
                            return
                        if user.get("role") == "client_portal" and not user.get("ledger_id"):
                            _toast("该门户账号未绑定账套，请联系专属会计", "error")
                            return
                        login_rate_limiter.record_success(ip, u)
                        tok = sign_portal_cookie(user, ttl_seconds=86400)
                        ui.run_javascript(
                            f"var tok={_json.dumps(tok)};"
                            "var sec=(location.protocol==='https:')?';Secure':'';"
                            f"document.cookie='{PORTAL_COOKIE_NAME}='+tok+';path=/;max-age=86400;SameSite=Lax'+sec;"
                            "window.location.href='/portal';"
                        )

                    uname.on("keydown.enter", _submit)
                    pwd.on("keydown.enter", _submit)
                    ui.button("登录客户门户", color="primary", on_click=_submit).props("unelevated no-caps").classes("w-full")

                # 2) 邀请码自助设密注册
                with ui.tab_panel("invite").classes("p-0 gap-2.5"):
                    inv_info_lbl = ui.label("").classes("text-xs font-medium mb-1")
                    inv_code_inp = ui.input("专属邀请码 *", value=init_invite, placeholder="例如：INV-A1B2-C3D4").props("outlined dense").classes("w-full mb-2")

                    def _check_invite(_e=None):
                        c = (inv_code_inp.value or "").strip()
                        if not c:
                            inv_info_lbl.text = ""
                            return
                        try:
                            info = RegistrationService.inspect_portal_invite(c)
                            inv_info_lbl.text = f"✓ 已校验：{info['ledger_name']} · {info['counterparty_name']}（有效至 {info['expires_at'][:16]}）"
                            inv_info_lbl.style("color:#0F766E")
                        except Exception as exc:
                            inv_info_lbl.text = f"✗ {exc}"
                            inv_info_lbl.style("color:#C8102E")

                    if init_invite:
                        _check_invite()
                    inv_code_inp.on("blur", _check_invite)

                    with ui.row().classes("w-full gap-2 items-center mb-2"):
                        inv_phone = ui.input("手机号（11位）*").props("outlined dense").classes("flex-1")
                        def _send_inv_sms():
                            try:
                                req = getattr(getattr(context, "client", None), "request", None)
                                res = SmsService.send_code(inv_phone.value or "", "portal_invite", client_ip=get_client_ip(req))
                                dbg = res.get("debug_code")
                                _toast(f"验证码已发送（模拟验证码：{dbg}）" if dbg else "验证码已发送", "success")
                            except Exception as exc:
                                _toast(str(exc), "error")
                        ui.button("获取验证码", color="primary", on_click=_send_inv_sms).props("dense outline no-caps")

                    inv_sms = ui.input("短信验证码（6位）*").props("outlined dense").classes("w-full mb-2")
                    inv_user = ui.input("设置登录账号 *", placeholder="3-40 位字母、数字或下划线").props("outlined dense").classes("w-full mb-2")
                    inv_pwd = ui.input("设置密码（≥8位含字母数字）*", password=True, password_toggle_button=True).props("outlined dense").classes("w-full mb-2")
                    inv_pwd2 = ui.input("确认密码 *", password=True, password_toggle_button=True).props("outlined dense").classes("w-full mb-3")

                    def _submit_invite():
                        if (inv_pwd.value or "") != (inv_pwd2.value or ""):
                            _toast("两次输入的密码不一致", "warning")
                            return
                        try:
                            user = RegistrationService.register_via_portal_invite(
                                invite_code=(inv_code_inp.value or "").strip(),
                                username=(inv_user.value or "").strip(),
                                password=inv_pwd.value or "",
                                phone=(inv_phone.value or "").strip(),
                                sms_code=(inv_sms.value or "").strip(),
                            )
                            tok = sign_portal_cookie(user, ttl_seconds=86400)
                            _toast("邀请注册成功，正在进入客户门户…", "success")
                            ui.run_javascript(
                                f"var tok={_json.dumps(tok)};"
                                "var sec=(location.protocol==='https:')?';Secure':'';"
                                f"document.cookie='{PORTAL_COOKIE_NAME}='+tok+';path=/;max-age=86400;SameSite=Lax'+sec;"
                                "window.location.href='/portal';"
                            )
                        except Exception as exc:
                            _toast(str(exc), "error")

                    ui.button("完成注册并进入门户", color="primary", on_click=_submit_invite).props("unelevated no-caps").classes("w-full")

                # 3) 自主申请开通（待专属会计审批绑定）
                with ui.tab_panel("apply").classes("p-0"):
                    ui.label("没有邀请码？填写企业信息提交申请，专属会计核对税号并审批通过后即可登录。").classes("text-[11px] mb-2").style("color:var(--p-muted)")
                    ap_comp = ui.input("企业名称 *").props("outlined dense").classes("w-full mb-2")
                    with ui.row().classes("w-full gap-2 mb-2"):
                        ap_tax = ui.input("纳税人识别号（税号）").props("outlined dense").classes("flex-1")
                        ap_contact = ui.input("联系人姓名").props("outlined dense").classes("w-32")
                    with ui.row().classes("w-full gap-2 items-center mb-2"):
                        ap_phone = ui.input("手机号（11位）*").props("outlined dense").classes("flex-1")
                        def _send_ap_sms():
                            try:
                                req = getattr(getattr(context, "client", None), "request", None)
                                res = SmsService.send_code(ap_phone.value or "", "portal_apply", client_ip=get_client_ip(req))
                                dbg = res.get("debug_code")
                                _toast(f"验证码已发送（模拟验证码：{dbg}）" if dbg else "验证码已发送", "success")
                            except Exception as exc:
                                _toast(str(exc), "error")
                        ui.button("获取验证码", color="primary", on_click=_send_ap_sms).props("dense outline no-caps")
                    ap_sms = ui.input("短信验证码（6位）*").props("outlined dense").classes("w-full mb-2")
                    ap_user = ui.input("期望登录账号 *", placeholder="3-40 位字母、数字或下划线").props("outlined dense").classes("w-full mb-2")
                    ap_pwd = ui.input("设置密码（≥8位含字母数字）*", password=True, password_toggle_button=True).props("outlined dense").classes("w-full mb-3")

                    def _submit_apply():
                        try:
                            RegistrationService.submit_portal_application(
                                company_name=(ap_comp.value or "").strip(),
                                tax_no=(ap_tax.value or "").strip(),
                                contact_name=(ap_contact.value or "").strip(),
                                phone=(ap_phone.value or "").strip(),
                                sms_code=(ap_sms.value or "").strip(),
                                desired_username=(ap_user.value or "").strip(),
                                password=ap_pwd.value or "",
                            )
                            _toast("申请已提交！请等待专属会计审核通过后登录", "success")
                            auth_tabs.value = "login"
                        except Exception as exc:
                            _toast(str(exc), "error")

                    ui.button("提交开通申请", color="primary", on_click=_submit_apply).props("unelevated no-caps").classes("w-full")

            ui.separator().classes("my-4")
            with ui.row().classes("w-full items-center justify-between text-xs").style("color:var(--p-muted)"):
                ui.label("Nivo V5.1 · Client Portal")
                ui.link("会计工作台入口 →", "/").classes("text-primary font-medium")


# ═══════════════════════════════════════
#  Tab 1: 首页简报
# ═══════════════════════════════════════

def _render_home_tab(ledger_id: int, cp_id, puser: dict, switch_tab):
    today = date.today()
    period_state = {"year": today.year, "month": today.month}
    summary_box = ui.column().classes("w-full gap-3")

    def _load():
        summary_box.clear()
        data = PortalService.get_summary(
            ledger_id, counterparty_id=cp_id, year=period_state["year"], month=period_state["month"]
        )
        bills = data.get("bills") or {}
        docs = data.get("documents") or {}
        tks = data.get("tickets") or {}
        brief = data.get("briefing")

        with summary_box:
            # 顶部身份/期间横幅
            with ui.element("div").classes("portal-card p-4 w-full"):
                with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                    with ui.column().classes("gap-0.5"):
                        title_txt = data["counterparty"]["name"] if data.get("counterparty") else data.get("company_name") or "企业账套"
                        ui.label(title_txt).classes("text-base font-bold")
                        sub_txt = (
                            f"往来编码 {data['counterparty']['code']} · 默认账期 {data['counterparty']['payment_term_days']} 天"
                            if data.get("counterparty")
                            else f"账套：{data.get('ledger_name')} · 报表期间 {data.get('period')}"
                        )
                        ui.label(sub_txt).classes("text-xs").style("color:var(--p-muted)")
                    if data["mode"] == "enterprise":
                        with ui.row().classes("items-center gap-1.5"):
                            yr_sel = ui.select(list(range(2023, 2031)), value=period_state["year"]).props("outlined dense").classes("w-24")
                            mn_sel = ui.select(list(range(1, 13)), value=period_state["month"]).props("outlined dense").classes("w-20")
                            def _on_period(_e=None):
                                period_state["year"] = int(yr_sel.value)
                                period_state["month"] = int(mn_sel.value)
                                _load()
                            yr_sel.on_value_change(_on_period)
                            mn_sel.on_value_change(_on_period)

            # 4 格核心 KPI
            with ui.element("div").classes("portal-kpi-grid"):
                if data["mode"] == "enterprise" and brief is not None:
                    kpis = [
                        ("本月营业收入", _fmt_yuan(brief["revenue"]), f"{data['period']} 已过账口径"),
                        ("本月净利润", _fmt_yuan(brief["net_profit"]), f"费用 {_fmt_yuan(brief['expense'])}"),
                        ("货币资金余额", _fmt_yuan(brief["cash_balance"]), "现金 + 银行存款"),
                        ("应交增值税预估", _fmt_yuan(brief["est_vat_payable"]), "以申报表最终确认为准"),
                    ]
                else:
                    out_fen = int(bills.get("receivable_remaining_fen") or 0) + int(bills.get("payable_remaining_fen") or 0)
                    kpis = [
                        ("未结往来余额", _fmt_fen(out_fen), f"未结账单 {bills.get('open_count', 0)} 笔"),
                        ("逾期金额", _fmt_fen(bills.get("overdue_fen")), f"待签认账单 {bills.get('unconfirmed_count', 0)} 笔"),
                        ("票据审核进度", f"{docs.get('booked', 0)} / {docs.get('total', 0)}", f"待审 {docs.get('pending', 0)} · 退回 {docs.get('rejected', 0)}"),
                        ("沟通工单", f"{tks.get('open', 0)} 处理中", f"累计共 {tks.get('total', 0)} 个工单"),
                    ]
                for lbl, val, sub in kpis:
                    with ui.element("div").classes("portal-kpi-card"):
                        ui.label(lbl).classes("text-xs").style("color:var(--p-muted)")
                        ui.label(val).classes("portal-kpi-num mt-1")
                        ui.label(sub).classes("text-[11px] mt-1").style("color:var(--p-muted)")

            # 快捷功能卡片
            with ui.element("div").classes("portal-card p-4 w-full"):
                ui.label("常用自助服务").classes("text-sm font-bold mb-2.5")
                with ui.row().classes("w-full gap-2 flex-wrap"):
                    ui.button("拍照 / 上传票据", icon="cloud_upload", color="primary", on_click=lambda: switch_tab("docs")).props("unelevated no-caps")
                    ui.button("查看并签认对账单", icon="fact_check", color="secondary", on_click=lambda: switch_tab("reconcile")).props("outline no-caps")
                    ui.button("联系专属会计", icon="support_agent", color="secondary", on_click=lambda: switch_tab("tickets")).props("outline no-caps")

            # 最近进度提示
            if docs.get("rejected", 0) > 0:
                with ui.element("div").classes("portal-card p-3 w-full").style("border-left: 4px solid #C8102E; background: #FDF2F4;"):
                    ui.label(f"提醒：您有 {docs['rejected']} 份票据被会计退回，请前往「票据上传」查看退回原因并补传。").classes("text-xs font-medium").style("color:#9F1239")

    _load()


# ═══════════════════════════════════════
#  Tab 2: 票据上传与审核进度
# ═══════════════════════════════════════

def _render_docs_tab(ledger_id: int, cp_id, puser: dict):
    with ui.element("div").classes("portal-card p-4 w-full"):
        ui.label("上传财务票据（发票 / 银行回单 / 合同）").classes("text-sm font-bold mb-2")
        with ui.row().classes("w-full gap-2 flex-wrap mb-2"):
            cat_sel = ui.select(options=_DOC_CAT_LABELS, value="invoice", label="票据类型").props("outlined dense").classes("w-40")
            note_inp = ui.input("票据说明（选填）", placeholder="例如：11月办公房租发票 / 招行付款回单").props("outlined dense").classes("flex-1 min-w-[200px]")

        list_box = ui.column().classes("w-full gap-2 mt-3")

        def _render_docs_list():
            list_box.clear()
            docs = PortalService.list_documents(ledger_id, counterparty_id=cp_id, limit=100) or []
            with list_box:
                if not docs:
                    ui.label("暂无上传票据记录，请在上方选择文件上传。").classes("text-xs py-6 text-center w-full").style("color:var(--p-muted)")
                    return
                for d in docs:
                    st_lbl, st_col = _DOC_STATUS_META.get(d.get("review_status"), ("待审核", "orange"))
                    with ui.element("div").classes("portal-card p-3 w-full"):
                        with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                            with ui.column().classes("gap-0.5 min-w-0 flex-1"):
                                with ui.row().classes("items-center gap-1.5 flex-wrap"):
                                    ui.badge(_DOC_CAT_LABELS.get(d.get("doc_category"), "其他"), color="grey-7").props("outline")
                                    ui.label(d["file_name"]).classes("text-sm font-semibold")
                                meta = f"上传时间：{d.get('created_at') or '—'} ｜ 大小：{round((d.get('file_size') or 0)/1024, 1)} KB"
                                ui.label(meta).classes("text-[11px]").style("color:var(--p-muted)")
                                if d.get("client_note"):
                                    ui.label(f"我的备注：{d['client_note']}").classes("text-xs").style("color:var(--p-muted)")
                                if d.get("linked_voucher_no"):
                                    ui.label(f"已关联记账凭证：{d['linked_voucher_no']}").classes("text-xs font-medium text-teal-8")
                                if d.get("review_note"):
                                    color_style = "color:#B91C1C" if d.get("review_status") == "rejected" else "color:#475569"
                                    ui.label(f"会计批注：{d['review_note']}").classes("text-xs font-medium").style(color_style)
                            with ui.row().classes("items-center gap-1.5"):
                                ui.badge(st_lbl, color=st_col)
                                if d.get("file_path"):
                                    ui.link("下载", f"/api/v1/portal/documents/{d['id']}/download", new_tab=True).classes("text-xs text-primary font-medium ml-1")

        async def _on_upload(event):
            try:
                fobj = getattr(event, "file", None)
                if fobj is not None:
                    fname = fobj.name
                    raw = await fobj.read()
                else:
                    fname = getattr(event, "name", "upload.pdf")
                    raw = event.content.read()
                PortalService.upload_document(
                    ledger_id=ledger_id,
                    file_name=fname,
                    content=raw,
                    doc_category=cat_sel.value or "invoice",
                    client_note=(note_inp.value or "").strip(),
                    uploaded_by=puser.get("id"),
                    counterparty_id=cp_id,
                )
                note_inp.value = ""
                _toast(f"「{fname}」已上传，等待专属会计审核", "success")
                _render_docs_list()
            except Exception as exc:
                _toast(str(exc), "error")

        ui.upload(
            label="点击选择或拖拽上传（支持 JPG/PNG/PDF/Excel，≤10MB）",
            auto_upload=True,
            on_upload=_on_upload,
        ).props("accept=.jpg,.jpeg,.png,.webp,.pdf,.xlsx,.xls,.csv flat bordered").classes("w-full")

        ui.separator().classes("my-3")
        ui.label("我的传票进度").classes("text-sm font-bold")
        _render_docs_list()


# ═══════════════════════════════════════
#  Tab 3: 在线对账单查看与一键签认
# ═══════════════════════════════════════

def _render_reconcile_tab(ledger_id: int, cp_id, puser: dict):
    target_cp_id = cp_id
    cps = []
    if target_cp_id is None:
        cps = CounterpartyService.list(ledger_id, active_only=False) or []
        if not cps:
            with ui.element("div").classes("portal-card p-6 text-center w-full"):
                ui.label("当前账套暂无往来单位对账单数据").classes("text-sm").style("color:var(--p-muted)")
            return
        target_cp_id = cps[0]["id"]

    today = date.today()
    sel_state = {
        "cp_id": target_cp_id,
        "bill_type": "receivable",
        "start_date": date(today.year, 1, 1).isoformat(),
        "end_date": today.isoformat(),
    }

    with ui.element("div").classes("portal-card p-4 w-full"):
        ui.label("在线往来对账与电子签认").classes("text-sm font-bold mb-2.5")
        with ui.row().classes("w-full gap-2 flex-wrap items-center"):
            if cp_id is None and cps:
                cp_sel = ui.select(
                    options={c["id"]: f"{c['code']} · {c['name']}" for c in cps},
                    value=sel_state["cp_id"],
                    label="选择往来单位",
                ).props("outlined dense").classes("w-52")
                cp_sel.on_value_change(lambda e: (sel_state.__setitem__("cp_id", int(e.value)), _load_stmt()))
            bt_sel = ui.select(
                options={"receivable": "应收账单", "payable": "应付账单"},
                value="receivable",
                label="对账方向",
            ).props("outlined dense").classes("w-32")
            s_inp = ui.input("开始日期", value=sel_state["start_date"]).props("type=date outlined dense").classes("w-36")
            e_inp = ui.input("结束日期", value=sel_state["end_date"]).props("type=date outlined dense").classes("w-36")
            q_btn = ui.button("刷新对账单", color="primary", icon="refresh").props("dense no-caps")

    stmt_area = ui.column().classes("w-full gap-3")

    def _open_sign_dialog(status_mode: str, stmt_data: dict):
        is_confirm = status_mode == "confirmed"
        dlg = ui.dialog()
        with dlg, ui.card().classes("w-[440px] max-w-full"):
            with ui.card_section():
                ui.label("确认对账单无误" if is_confirm else "提交对账异议").classes("text-base font-bold")
                ui.label(
                    f"期间：{stmt_data['start_date']} ~ {stmt_data['end_date']} ｜ 期末余额：{_fmt_fen(stmt_data['closing_balance_fen'])}"
                ).classes("text-xs mt-1").style("color:var(--p-muted)")
            with ui.card_section().classes("pt-0"):
                cmt = ui.textarea(
                    label="签认备注（选填）" if is_confirm else "异议说明（必填，系统将自动生成紧急工单通知会计）*",
                    placeholder="请说明哪一笔金额或收付款存在差异..." if not is_confirm else "例如：核对一致，确认无误",
                ).props("outlined dense rows=3").classes("w-full")
            def _do_sign():
                try:
                    PortalService.confirm_statement(
                        ledger_id=ledger_id,
                        counterparty_id=int(sel_state["cp_id"]),
                        bill_type=sel_state["bill_type"],
                        start_date=stmt_data["start_date"],
                        end_date=stmt_data["end_date"],
                        status=status_mode,
                        user_id=int(puser.get("id") or 0),
                        user_name=puser.get("username") or "",
                        client_comment=(cmt.value or "").strip(),
                    )
                    _toast("已完成电子签认！" if is_confirm else "已提交对账异议并自动通知专属会计", "success")
                    dlg.close()
                    _load_stmt()
                except Exception as exc:
                    _toast(str(exc), "error")
            with ui.card_section().classes("row justify-end gap-2 pt-0"):
                ui.button("取消", on_click=dlg.close).props("flat no-caps")
                ui.button(
                    "确认签认" if is_confirm else "提交异议",
                    color="positive" if is_confirm else "negative",
                    on_click=_do_sign,
                ).props("no-caps")
        dlg.open()

    def _load_stmt():
        stmt_area.clear()
        sel_state["bill_type"] = bt_sel.value or "receivable"
        sel_state["start_date"] = (s_inp.value or "").strip()
        sel_state["end_date"] = (e_inp.value or "").strip()
        try:
            stmt = PortalService.get_statement(
                ledger_id,
                int(sel_state["cp_id"]),
                bill_type=sel_state["bill_type"],
                start_date=sel_state["start_date"],
                end_date=sel_state["end_date"],
            )
        except Exception as exc:
            _toast(str(exc), "error")
            return

        with stmt_area:
            with ui.element("div").classes("portal-kpi-grid"):
                for lbl, fen_v in [
                    ("期初余额", stmt["opening_balance_fen"]),
                    ("本期新增", stmt["period_billed_fen"]),
                    ("本期核销", stmt["period_settled_fen"]),
                    ("期末结存", stmt["closing_balance_fen"]),
                ]:
                    with ui.element("div").classes("portal-kpi-card"):
                        ui.label(lbl).classes("text-xs").style("color:var(--p-muted)")
                        ui.label(_fmt_fen(fen_v)).classes("portal-kpi-num mt-1")

            with ui.element("div").classes("portal-card p-4 w-full"):
                with ui.row().classes("w-full items-center justify-between flex-wrap gap-2 mb-3"):
                    ui.label(f"{stmt['counterparty']['name']} · 往来明细").classes("text-sm font-bold")
                    with ui.row().classes("gap-2"):
                        ui.button("确认对账无误", icon="verified", color="positive", on_click=lambda: _open_sign_dialog("confirmed", stmt)).props("dense unelevated no-caps")
                        ui.button("提交异议", icon="report_problem", color="negative", on_click=lambda: _open_sign_dialog("disputed", stmt)).props("dense outline no-caps")

                lines = stmt.get("lines") or []
                if not lines:
                    ui.label("该期间无往来发生明细").classes("text-xs py-4 text-center w-full").style("color:var(--p-muted)")
                else:
                    cols = [
                        {"name": "date", "label": "日期", "field": "date", "align": "center"},
                        {"name": "doc_type", "label": "类型", "field": "doc_type", "align": "center"},
                        {"name": "doc_no", "label": "单号", "field": "doc_no", "align": "left"},
                        {"name": "summary", "label": "摘要", "field": "summary", "align": "left"},
                        {"name": "billed", "label": "新增", "field": "billed", "align": "right"},
                        {"name": "settled", "label": "核销", "field": "settled", "align": "right"},
                        {"name": "balance", "label": "结存", "field": "balance", "align": "right"},
                    ]
                    rows = [
                        {
                            "id": f"l-{i}",
                            "date": ln["date"],
                            "doc_type": ln["doc_type"],
                            "doc_no": ln["doc_no"],
                            "summary": ln.get("summary") or "—",
                            "billed": _fmt_fen(ln["billed_fen"]) if ln.get("billed_fen") else "—",
                            "settled": _fmt_fen(ln["settled_fen"]) if ln.get("settled_fen") else "—",
                            "balance": _fmt_fen(ln["balance_fen"]),
                        }
                        for i, ln in enumerate(lines, 1)
                    ]
                    ui.table(columns=cols, rows=rows, row_key="id").classes("w-full text-xs").props("flat bordered dense")

            confs = stmt.get("confirmations") or []
            if confs:
                with ui.element("div").classes("portal-card p-4 w-full"):
                    ui.label("电子签认记录").classes("text-sm font-bold mb-2")
                    for cf in confs[:8]:
                        is_ok = cf["status"] == "confirmed"
                        with ui.row().classes("w-full items-center justify-between py-1.5 border-b text-xs").style("border-color:var(--p-border)"):
                            with ui.column().classes("gap-0"):
                                ui.label(f"{cf['start_date']} ~ {cf['end_date']} ｜ 期末 {_fmt_fen(cf['closing_balance_fen'])}").classes("font-medium")
                                if cf.get("client_comment"):
                                    ui.label(f"备注：{cf['client_comment']}").style("color:var(--p-muted)")
                            with ui.row().classes("items-center gap-2"):
                                ui.badge("已确认" if is_ok else "有异议", color="positive" if is_ok else "negative")
                                ui.label(cf["confirmed_at"][:16]).style("color:var(--p-muted)")

    q_btn.on_click(_load_stmt)
    bt_sel.on_value_change(lambda _e: _load_stmt())
    _load_stmt()


# ═══════════════════════════════════════
#  Tab 4: 专属会计工单与对话
# ═══════════════════════════════════════

def _render_tickets_tab(ledger_id: int, cp_id, puser: dict):
    selected_state = {"ticket_id": None}

    with ui.row().classes("w-full items-center justify-between mb-1"):
        ui.label("专属会计在线沟通工单").classes("text-sm font-bold")
        ui.button("+ 发起新咨询", color="primary", on_click=lambda: _open_new_ticket()).props("dense unelevated no-caps")

    list_and_chat = ui.column().classes("w-full gap-3")

    def _open_new_ticket():
        dlg = ui.dialog()
        with dlg, ui.card().classes("w-[480px] max-w-full"):
            with ui.card_section():
                ui.label("发起咨询工单").classes("text-base font-bold")
            with ui.card_section().classes("gap-2.5 pt-0"):
                title_inp = ui.input("咨询主题 *", placeholder="例如：请问11月专票抵扣情况？").props("outlined dense").classes("w-full")
                with ui.row().classes("w-full gap-2"):
                    cat_sel = ui.select(options=_TICKET_CAT_LABELS, value="general", label="问题类型").props("outlined dense").classes("flex-1")
                    prio_sel = ui.select(options={"normal": "普通", "urgent": "加急"}, value="normal", label="紧急度").props("outlined dense").classes("w-32")
                body_inp = ui.textarea("详细描述 *", placeholder="请描述您的问题，专属会计将尽快回复...").props("outlined dense rows=4").classes("w-full")

            def _submit():
                try:
                    tk = PortalService.create_ticket(
                        ledger_id=ledger_id,
                        title=(title_inp.value or "").strip(),
                        body=(body_inp.value or "").strip(),
                        created_by=puser.get("id"),
                        created_by_name=puser.get("username") or "",
                        sender_role=puser.get("role") or "client_portal",
                        counterparty_id=cp_id,
                        category=cat_sel.value or "general",
                        priority=prio_sel.value or "normal",
                    )
                    selected_state["ticket_id"] = tk["id"]
                    _toast(f"工单 {tk['ticket_no']} 已创建", "success")
                    dlg.close()
                    _render_body()
                except Exception as exc:
                    _toast(str(exc), "error")

            with ui.card_section().classes("row justify-end gap-2 pt-0"):
                ui.button("取消", on_click=dlg.close).props("flat no-caps")
                ui.button("提交工单", color="primary", on_click=_submit).props("no-caps")
        dlg.open()

    def _render_body():
        list_and_chat.clear()
        tickets = PortalService.list_tickets(ledger_id, counterparty_id=cp_id, limit=50) or []
        if tickets and selected_state["ticket_id"] is None:
            selected_state["ticket_id"] = tickets[0]["id"]

        with list_and_chat:
            if not tickets:
                with ui.element("div").classes("portal-card p-6 text-center w-full"):
                    ui.label("暂无沟通工单，点击右上角「+ 发起新咨询」联系专属会计。").classes("text-xs").style("color:var(--p-muted)")
                return

            # 工单列表
            with ui.element("div").classes("portal-card p-3 w-full"):
                for tk in tickets:
                    st_lbl, st_col = _TICKET_STATUS_META.get(tk["status"], ("处理中", "blue"))
                    is_sel = tk["id"] == selected_state["ticket_id"]
                    bg = "background:#FDF2F4; border-left:3px solid #C8102E;" if is_sel else "border-bottom:1px solid #F1F5F9;"
                    with ui.row().classes("w-full items-center justify-between p-2 rounded cursor-pointer gap-2").style(bg).on(
                        "click", lambda _e, tid=tk["id"]: (selected_state.__setitem__("ticket_id", tid), _render_body())
                    ):
                        with ui.column().classes("gap-0 min-w-0 flex-1"):
                            with ui.row().classes("items-center gap-1.5"):
                                ui.label(tk["ticket_no"]).classes("text-[11px] font-mono").style("color:var(--p-muted)")
                                if tk.get("priority") == "urgent":
                                    ui.badge("加急", color="negative")
                                ui.label(tk["title"]).classes("text-sm font-semibold")
                            ui.label(tk.get("last_message") or "").classes("text-xs truncate").style("color:var(--p-muted)")
                        ui.badge(st_lbl, color=st_col)

            # 对话详情区
            if selected_state["ticket_id"]:
                detail = PortalService.get_ticket_detail(
                    ledger_id, selected_state["ticket_id"], counterparty_id=cp_id, viewer_role=puser.get("role")
                )
                if detail:
                    st_lbl, st_col = _TICKET_STATUS_META.get(detail["status"], ("处理中", "blue"))
                    with ui.element("div").classes("portal-card p-4 w-full"):
                        with ui.row().classes("w-full items-center justify-between mb-3 flex-wrap gap-2"):
                            with ui.column().classes("gap-0"):
                                ui.label(f"{detail['ticket_no']} · {detail['title']}").classes("text-sm font-bold")
                                ui.label(f"分类：{_TICKET_CAT_LABELS.get(detail['category'], detail['category'])} ｜ 创建时间：{detail['created_at']}").classes("text-[11px]").style("color:var(--p-muted)")
                            with ui.row().classes("items-center gap-2"):
                                ui.badge(st_lbl, color=st_col)
                                if detail["status"] not in ("resolved", "closed"):
                                    def _mark_resolved(tid=detail["id"]):
                                        PortalService.update_ticket_status(ledger_id, tid, "resolved", counterparty_id=cp_id)
                                        _toast("工单已标记为已解决", "success")
                                        _render_body()
                                    ui.button("标记已解决", on_click=_mark_resolved).props("flat dense no-caps size=sm color=positive")

                        with ui.column().classes("w-full gap-2.5 mb-3"):
                            for m in detail.get("messages") or []:
                                is_client = m.get("sender_role") == "client_portal"
                                cls = "portal-msg-client" if is_client else "portal-msg-staff"
                                role_tag = "客户" if is_client else "专属会计"
                                with ui.element("div").classes(cls):
                                    ui.label(f"{m.get('sender_name') or role_tag}（{role_tag}） · {m.get('created_at', '')[:16]}").classes("text-[11px] font-medium mb-1").style("color:var(--p-muted)")
                                    ui.label(m["body"]).classes("text-sm whitespace-pre-wrap")
                                    if m.get("attachment_path"):
                                        att_lbl = m.get("attachment_name") or "查看附件"
                                        ui.link(
                                            f"📎 {att_lbl}",
                                            f"/api/v1/portal/messages/{m['id']}/attachment",
                                            new_tab=True,
                                        ).classes("text-xs text-primary font-medium mt-1 inline-block")

                        if detail["status"] != "closed":
                            with ui.column().classes("w-full gap-2"):
                                with ui.row().classes("w-full items-end gap-2"):
                                    reply_inp = ui.input(placeholder="输入补充说明或回复...").props("outlined dense").classes("flex-1")
                                    def _send_reply(tid=detail["id"]):
                                        txt = (reply_inp.value or "").strip()
                                        if not txt:
                                            return
                                        try:
                                            PortalService.post_message(
                                                ledger_id=ledger_id,
                                                ticket_id=tid,
                                                body=txt,
                                                sender_id=puser.get("id"),
                                                sender_name=puser.get("username") or "",
                                                sender_role=puser.get("role") or "client_portal",
                                                counterparty_id=cp_id,
                                            )
                                            _render_body()
                                        except Exception as exc:
                                            _toast(str(exc), "error")
                                    reply_inp.on("keydown.enter", _send_reply)
                                    ui.button("发送", color="primary", icon="send", on_click=_send_reply).props("dense unelevated no-caps")

                                async def _upload_msg_file(event, tid=detail["id"]):
                                    try:
                                        fobj = getattr(event, "file", None)
                                        if fobj is not None:
                                            fname = fobj.name
                                            raw = await fobj.read()
                                        else:
                                            fname = getattr(event, "name", "attachment.pdf")
                                            raw = event.content.read()
                                        PortalService.post_message_with_attachment(
                                            ledger_id=ledger_id,
                                            ticket_id=tid,
                                            body=(reply_inp.value or "").strip(),
                                            sender_id=puser.get("id"),
                                            sender_name=puser.get("username") or "",
                                            sender_role=puser.get("role") or "client_portal",
                                            counterparty_id=cp_id,
                                            file_name=fname,
                                            file_bytes=raw,
                                        )
                                        _toast(f"附件「{fname}」已发送", "success")
                                        _render_body()
                                    except Exception as exc:
                                        _toast(str(exc), "error")

                                ui.upload(
                                    label="📎 直接发送图片 / PDF / 表格附件（≤10MB）",
                                    auto_upload=True,
                                    on_upload=_upload_msg_file,
                                ).props("accept=.jpg,.jpeg,.png,.webp,.pdf,.xlsx,.xls,.csv flat bordered dense").classes("w-full")

    _render_body()
