"""登录/登出 — 专业金融终端深色磨砂玻璃版"""
from nicegui import ui
from app.components.state import state
from app.components.ui_helpers import show_toast
from app.services import AuthService, LedgerService
from app.version import APP_TITLE, BRAND_NAME, VERSION_NAME
from app.utils.error_messages import friendly_error


def _reset_session_state():
    """在登录切换或登出时全量重置当前客户端会话状态并清理用户级 AI 对话缓存。"""
    uid = (state.current_user or {}).get("id") if isinstance(state.current_user, dict) else None
    try:
        from app.pages.ai_assistant import clear_user_chat_cache
        clear_user_chat_cache(uid)
    except Exception:
        pass
    reset_fn = getattr(state, "reset_current", None)
    if callable(reset_fn):
        reset_fn(keep_period=False)
    else:
        state.current_user = None
        state.current_page = "dashboard"
        state.selected_voucher_no = None
        state._dashboard_cache = None


def do_logout():
    """统一登出（全量重置客户端状态、清理 AI 缓存并清除 HttpOnly 会话 Cookie 写入 JWT 黑名单）。"""
    _reset_session_state()
    ui.run_javascript(
        "document.cookie='sess=;path=/;max-age=0';"
        "fetch('/api/v1/auth/logout',{method:'POST',credentials:'same-origin'})"
        ".then(function(){window.location.href='/';},function(){window.location.href='/';});"
    )


def render_login(invite_code: str = ""):
    """统一登录与注册入口 — 会计工作台与客户自助工作台合一（按账号角色自动分流）"""
    with ui.element("div").classes("login-page"):
        # 背景氛围层（精密终端网格 + 克制深海蓝/翡翠微光）
        with ui.element("div").classes("login-bg-grid"):
            pass

        # 顶部精简终端状态栏
        with ui.element("header").classes("login-topbar"):
            with ui.element("div").classes("login-topbar-left"):
                ui.element("span").classes("login-status-dot")
                ui.label(f"NIVO FINANCE TERMINAL · {VERSION_NAME}").classes("login-topbar-code")
            with ui.element("div").classes("login-topbar-right"):
                ui.label("LOCAL VAULT · SQLITE").classes("login-topbar-tag")
                ui.label("").props('id="loginClock"').classes("login-topbar-clock")

        # 居中磨砂玻璃登录卡
        with ui.element("div").classes("login-card").props('id="loginGlassCard"'):
            # 光学层：边缘流光 + 光标局部边框提亮 + 内部柔和径向光斑
            ui.element("div").classes("login-beam-glow")
            ui.element("div").classes("login-beam")
            ui.element("div").classes("login-border-glow")
            ui.element("div").classes("login-spotlight")

            with ui.element("div").classes("login-card-inner"):
                # 顶部品牌区
                with ui.element("div").classes("login-header"):
                    with ui.element("div").classes("login-logo-tile"):
                        ui.html(
                            '<img src="/static/icons/finance-logo.svg?v=nivo" alt="Nivo" class="login-logo-img" draggable="false">',
                            sanitize=False,
                        )
                    with ui.element("div").classes("login-title-row"):
                        ui.label(BRAND_NAME).classes("login-title")
                        ui.label(VERSION_NAME).classes("login-ver-pill")
                    ui.label("复式记账 · 往来对账 · 客户自助传票 · AI 财务助手").classes("login-subtitle")
                    with ui.element("div").classes("login-meta-strip"):
                        ui.label("统一入口 · 角色分流").classes("login-meta-chip")
                        ui.label("多账套隔离").classes("login-meta-chip")
                        ui.label("自动定时备份").classes("login-meta-chip")

                # 登录表单区
                with ui.element("div").classes("login-body"):
                    ui.label("账户标识 / USERNAME").classes("login-field-caption")
                    username = ui.input(placeholder="请输入用户名") \
                        .props("outlined dense hide-bottom-space").classes("w-full login-input")
                    with username.add_slot("prepend"):
                        ui.icon("person_outline").classes("login-field-icon")

                    ui.label("访问密钥 / PASSWORD").classes("login-field-caption mt-3")
                    password = ui.input(password=True, password_toggle_button=True,
                                        placeholder="请输入密码") \
                        .props("outlined dense hide-bottom-space").classes("w-full login-input")
                    with password.add_slot("prepend"):
                        ui.icon("lock_outline").classes("login-field-icon")

                    # 记住我 + 快捷键提示
                    with ui.element("div").classes("login-options-row"):
                        remember_me = ui.checkbox("记住我").classes("login-remember")
                        ui.label("Enter 登录").classes("login-kbd-hint")

                    # 主操作按钮（移除 Quasar 默认 bg-primary 浅蓝覆盖）
                    login_btn = ui.button("登 录 系 统", color=None) \
                        .props("unelevated no-caps").classes("login-submit-btn w-full")

                    def _clear_errors():
                        """清除输入框的错误状态"""
                        username.props(remove="error")
                        username.props(remove="title")
                        password.props(remove="error")
                        password.props(remove="title")

                    def _try_login():
                        """校验登录表单并执行账号密码身份验证。"""
                        _clear_errors()
                        u = username.value if username.value is not None else ""
                        u = u.strip()
                        p = password.value if password.value is not None else ""
                        if not u:
                            username.props("error")
                            username.props("title=请输入用户名")
                            show_toast("请输入用户名", "warning")
                            username.run_method("focus")
                            return
                        if not p:
                            password.props("error")
                            password.props("title=请输入密码")
                            show_toast("请输入密码", "warning")
                            password.run_method("focus")
                            return
                        do_login(u, p, login_btn, remember_me.value, username)

                    login_btn.on_click(_try_login)
                    username.on("keydown.enter", _try_login)
                    password.on("keydown.enter", _try_login)

                    # 页面加载：恢复记住的用户名 + 终端时钟 + 光标光斑/局部边框提亮/3D微倾斜(<=3deg)
                    ui.run_javascript("""
                        (function () {
                            // 1. 恢复记住的用户名
                            try {
                                var saved = localStorage.getItem('remembered_username');
                                if (saved) {
                                    setTimeout(function () {
                                        var input = document.querySelector('.login-input input');
                                        if (input) {
                                            var desc = Object.getOwnPropertyDescriptor(
                                                window.HTMLInputElement.prototype, 'value'
                                            );
                                            if (desc && desc.set) {
                                                desc.set.call(input, saved);
                                            } else {
                                                input.value = saved;
                                            }
                                            input.dispatchEvent(new Event('input', { bubbles: true }));
                                        }
                                    }, 260);
                                }
                            } catch (e) {}

                            // 2. 顶部金融终端时钟
                            var clockEl = document.getElementById('loginClock');
                            if (clockEl) {
                                var pad = function (n) { return (n < 10 ? '0' : '') + n; };
                                var updateClock = function () {
                                    var d = new Date();
                                    clockEl.textContent =
                                        d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate()) +
                                        ' ' + pad(d.getHours()) + ':' + pad(d.getMinutes()) + ':' + pad(d.getSeconds());
                                };
                                updateClock();
                                if (window.__loginClockTimer) clearInterval(window.__loginClockTimer);
                                window.__loginClockTimer = setInterval(updateClock, 1000);
                            }

                            // 3. 登录卡片光标径向光斑 + 边框局部提亮 + 3D 微倾斜 (<= 2.8deg) + 平滑复原（仅桌面鼠标触发，避免触控抖动）
                            var card = document.getElementById('loginGlassCard');
                            if (!card || card.__glassBound) return;
                            card.__glassBound = true;

                            var reduced = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
                            var isCoarse = window.matchMedia && (window.matchMedia('(pointer: coarse)').matches || window.matchMedia('(hover: none)').matches);
                            if (reduced || isCoarse || (window.innerWidth || 0) <= 1199) return;

                            var MAX_TILT = 2.8;
                            var hovering = false;
                            var inputFocused = false;
                            var targetRx = 0, targetRy = 0;
                            var curRx = 0, curRy = 0;
                            var rafId = 0;

                            function ensureTick() {
                                if (!rafId) rafId = requestAnimationFrame(tick);
                            }

                            card.addEventListener('focusin', function () {
                                inputFocused = true;
                                targetRx = 0;
                                targetRy = 0;
                                ensureTick();
                            });
                            card.addEventListener('focusout', function () {
                                setTimeout(function () {
                                    inputFocused = card.contains(document.activeElement) &&
                                        (document.activeElement.tagName === 'INPUT' || document.activeElement.tagName === 'TEXTAREA');
                                }, 0);
                            });

                            card.addEventListener('pointerenter', function (e) {
                                if (e.pointerType === 'touch') return;
                                hovering = true;
                                card.classList.add('is-hovering');
                                ensureTick();
                            });

                            card.addEventListener('pointermove', function (e) {
                                if (e.pointerType === 'touch') return;
                                var r = card.getBoundingClientRect();
                                var x = e.clientX - r.left;
                                var y = e.clientY - r.top;
                                card.style.setProperty('--mx', x.toFixed(1) + 'px');
                                card.style.setProperty('--my', y.toFixed(1) + 'px');

                                if (!reduced && !inputFocused) {
                                    var nx = Math.max(-1, Math.min(1, (x / r.width - 0.5) * 2));
                                    var ny = Math.max(-1, Math.min(1, (y / r.height - 0.5) * 2));
                                    targetRy = nx * MAX_TILT;
                                    targetRx = -ny * MAX_TILT;
                                    ensureTick();
                                }
                            });

                            card.addEventListener('pointerleave', function () {
                                hovering = false;
                                targetRx = 0;
                                targetRy = 0;
                                card.classList.remove('is-hovering');
                                ensureTick();
                            });

                            function tick() {
                                rafId = 0;
                                if (!document.body.contains(card)) return;
                                var ease = hovering && !inputFocused ? 0.14 : 0.09;
                                curRx += (targetRx - curRx) * ease;
                                curRy += (targetRy - curRy) * ease;
                                var settled = Math.abs(targetRx - curRx) < 0.015 && Math.abs(targetRy - curRy) < 0.015;
                                if (!hovering && Math.abs(curRx) < 0.015 && Math.abs(curRy) < 0.015) {
                                    curRx = 0;
                                    curRy = 0;
                                    card.style.transform = '';
                                    return;
                                }
                                card.style.transform =
                                    'perspective(1100px) rotateX(' + curRx.toFixed(3) + 'deg) rotateY(' + curRy.toFixed(3) + 'deg) translateZ(0)';
                                if (hovering || !settled) {
                                    rafId = requestAnimationFrame(tick);
                                }
                            }
                        })();
                    """)

                # 底部统一注册入口（企业开账套 / 客户邀请码注册 / 客户申请开通 — 合一入口）
                with ui.element("div").classes("login-footer"):
                    ui.button(
                        "注册新账号 / 邀请码激活 →",
                        color=None,
                        on_click=lambda: _show_unified_register_dialog(init_invite=invite_code),
                    ).props("flat dense no-caps").classes("login-hint-text text-xs").style("color:#C8102E; font-weight:600; padding:4px 6px;")
                    ui.label("会计 · 企业 · 客户统一入口").classes("login-hint-copy text-xs").style("color:#64748B;")

    # 若通过 /?invite=INV-XXXX-XXXX 邀请链接进入，自动弹出统一注册弹窗并定位至「客户邀请码注册」
    if invite_code:
        ui.timer(0.15, lambda: _show_unified_register_dialog(init_invite=invite_code), once=True)


def do_login(username, password, login_btn, remember, username_input):
    """执行登录逻辑（含防暴力破解限流与一次性令牌换取服务端 HttpOnly Cookie）"""
    from fastapi import HTTPException
    from nicegui import context
    from app.security import create_cookie_exchange_token, get_client_ip, login_rate_limiter

    login_btn.props("loading")
    req = getattr(getattr(context, "client", None), "request", None)
    ip = get_client_ip(req)
    try:
        login_rate_limiter.check_allowed(ip, username)
    except HTTPException as exc:
        show_toast(friendly_error(exc, "登录验证"), "error")
        login_btn.props(remove="loading")
        return

    user = AuthService.authenticate(username, password)
    if user:
        if user.get("role") == "client_portal" and not user.get("ledger_id"):
            show_toast("该客户账号尚未绑定企业账套，请联系专属会计", "error")
            login_btn.props(remove="loading")
            return
        login_rate_limiter.record_success(ip, username)
        import json as _json
        if remember:
            ui.run_javascript(
                f"localStorage.setItem('remembered_username', {_json.dumps(username)})"
            )
        else:
            ui.run_javascript("localStorage.removeItem('remembered_username')")

        _reset_session_state()
        state.current_user = user
        state.current_page = "dashboard"
        if user.get("role") == "admin":
            if user.get("ledger_id"):
                state.selected_ledger_id = int(user.get("ledger_id"))
            else:
                ledgers = LedgerService.get_all()
                if ledgers and not state.selected_ledger_id:
                    state.selected_ledger_id = ledgers[0].get("id")
        elif user.get("ledger_id") is not None:
            state.selected_ledger_id = int(user.get("ledger_id"))
        else:
            state.selected_ledger_id = None
        welcome_tip = (
            f"✅ 欢迎，{user.get('username', '')}！正在进入客户自助工作台…"
            if user.get("role") == "client_portal"
            else f"✅ 欢迎，{user.get('username', '')}！"
        )
        show_toast(welcome_tip, "success")
        login_btn.props(remove="loading")
        exchange_tok = create_cookie_exchange_token(user, ttl_seconds=30)
        ui.run_javascript(
            "try{"
            f"var tok={_json.dumps(exchange_tok)};"
            "fetch('/api/v1/auth/exchange-cookie',{"
            "method:'POST',credentials:'same-origin',"
            "headers:{'Content-Type':'application/json'},"
            "body:JSON.stringify({token:tok})"
            "}).then(function(){window.location.href='/';},function(){window.location.href='/';});"
            "}catch(e){console.error(e);window.location.href='/';}"
        )
    else:
        left = login_rate_limiter.record_failure(ip, username)
        hint = f"（还可重试 {left} 次）" if left > 0 else "（账号已临时锁定）"
        username_input.props("error")
        username_input.props("title=用户名或密码错误")
        show_toast(f"用户名或密码错误{hint}", "error")
        login_btn.props(remove="loading")


def _show_unified_register_dialog(init_invite: str = ""):
    """Nivo V2.1 统一三合一注册弹窗（新企业开账套 | 客户邀请码注册 | 客户申请开通）"""
    import json as _json
    import os as _os
    from nicegui import context
    from app.security import create_cookie_exchange_token, get_client_ip
    from app.services import RegistrationService, SmsService

    default_tab = "invite" if init_invite else "saas"

    def _finish_login_cookie(user: dict, ledger_id=None, ok_msg: str = "注册成功，正在进入系统…"):
        """注册成功后全量重置旧会话状态、写入安全认证 Cookie 并跳转系统主页。"""
        _reset_session_state()
        state.current_user = user
        if ledger_id is not None:
            state.selected_ledger_id = ledger_id
        state.current_page = "dashboard"
        exchange_tok = create_cookie_exchange_token(user, ttl_seconds=30)
        show_toast(ok_msg, "success")
        dlg.close()
        ui.run_javascript(
            "try{"
            f"var tok={_json.dumps(exchange_tok)};"
            "fetch('/api/v1/auth/exchange-cookie',{"
            "method:'POST',credentials:'same-origin',"
            "headers:{'Content-Type':'application/json'},"
            "body:JSON.stringify({token:tok})"
            "}).then(function(){window.location.href='/';},function(){window.location.href='/';});"
            "}catch(e){console.error(e);window.location.href='/';}"
        )

    def _send_sms_helper(phone_val: str, purpose: str):
        """调用短信服务发送注册验证码并提示发送结果。"""
        try:
            req = getattr(getattr(context, "client", None), "request", None)
            res = SmsService.send_code(phone_val or "", purpose, client_ip=get_client_ip(req))
            dbg = res.get("debug_code")
            if dbg:
                show_toast(f"验证码已发送（本地模拟验证码：{dbg}，5分钟有效）", "success", duration=8000)
            else:
                show_toast("短信验证码已发送，请注意查收", "success")
        except Exception as exc:
            show_toast(friendly_error(exc, "发送短信验证码"), "error")

    dlg = ui.dialog()
    with dlg, ui.card().classes("w-[560px] max-w-[95vw] max-h-[92vh] overflow-y-auto"):
        with ui.card_section().classes("pb-1"):
            ui.label(f"{APP_TITLE} 统一账号注册").classes("text-lg font-bold")
            ui.label("企业自主开账套、客户邀请码激活与客户自助申请均在此同一入口完成，注册后按角色自动进入专属工作台。").classes("text-xs text-grey-6")

        with ui.tabs(value=default_tab).props("inline-label outside-arrows mobile-arrows align=left").classes("w-full border-b px-3").style("border-color:#E2E8F0") as reg_tabs:
            ui.tab("saas", label="新企业开账套", icon="domain_add").props("no-caps")
            ui.tab("invite", label="客户邀请码注册", icon="vpn_key").props("no-caps")
            ui.tab("apply", label="申请客户账号", icon="how_to_reg").props("no-caps")

        with ui.tab_panels(reg_tabs, value=default_tab).classes("w-full"):
            # ── 1. 新企业开账套（SaaS 多租户独立隔离账套） ──
            with ui.tab_panel("saas").classes("gap-2.5"):
                comp_inp = ui.input("企业名称 *", placeholder="例如：星海智能科技有限公司").props("outlined dense").classes("w-full")
                with ui.row().classes("w-full gap-2 items-center flex-wrap"):
                    phone_inp = ui.input("手机号（11位）*", placeholder="用于接收短信验证码").props("outlined dense").classes("flex-1 min-w-[160px]")
                    ui.button("获取验证码", color="primary", on_click=lambda: _send_sms_helper(phone_inp.value, "saas_register")).props("dense outline no-caps")
                with ui.row().classes("w-full gap-2 flex-wrap"):
                    sms_inp = ui.input("短信验证码（6位）*", placeholder="6 位数字").props("outlined dense").classes("w-40 flex-1 min-w-[130px]")
                    std_sel = ui.select(
                        options={"small_business": "小企业会计准则", "enterprise": "企业会计准则"},
                        value="small_business",
                        label="默认会计准则",
                    ).props("outlined dense").classes("flex-1 min-w-[160px]")
                user_inp = ui.input("管理员账号 *", placeholder="3-40 位字母、数字或下划线").props("outlined dense").classes("w-full")
                with ui.row().classes("w-full gap-2 flex-wrap"):
                    pwd_inp = ui.input("设置密码（≥8位含字母数字）*", password=True, password_toggle_button=True).props("outlined dense").classes("flex-1 min-w-[160px]")
                    pwd2_inp = ui.input("确认密码 *", password=True, password_toggle_button=True).props("outlined dense").classes("flex-1 min-w-[160px]")

                def _do_saas():
                    """提交企业自助开通注册表单并创建初始账套与管理员账号。"""
                    if _os.getenv("NIVO_ALLOW_PUBLIC_SAAS_REGISTER", "true").strip().lower() not in ("1", "true", "yes"):
                        show_toast("当前实例已关闭公开企业自助注册，请联系系统管理员开通账号", "error")
                        return
                    if (pwd_inp.value or "") != (pwd2_inp.value or ""):
                        show_toast("两次输入的密码不一致", "warning")
                        return
                    try:
                        res = RegistrationService.register_saas_enterprise(
                            company_name=(comp_inp.value or "").strip(),
                            username=(user_inp.value or "").strip(),
                            password=pwd_inp.value or "",
                            phone=(phone_inp.value or "").strip(),
                            sms_code=(sms_inp.value or "").strip(),
                            accounting_standard=std_sel.value or "small_business",
                        )
                        _finish_login_cookie(
                            res["user"],
                            ledger_id=res["ledger"]["id"],
                            ok_msg=f"企业账套「{res['ledger']['name']}」创建成功，正在进入工作台…",
                        )
                    except Exception as exc:
                        show_toast(friendly_error(exc, "企业自助注册"), "error")

                with ui.row().classes("w-full justify-end gap-2 mt-2"):
                    ui.button("取消", on_click=dlg.close).props("flat no-caps")
                    ui.button("注册并创建独立账套", color="primary", on_click=_do_saas).props("no-caps")

            # ── 2. 客户邀请码自助设密注册 ──
            with ui.tab_panel("invite").classes("gap-2.5"):
                inv_info = ui.label("").classes("text-xs font-medium")
                inv_code = ui.input("专属邀请码 *", value=init_invite, placeholder="例如：INV-A1B2-C3D4").props("outlined dense").classes("w-full")

                def _check_inv(_e=None):
                    """实时校验邀请码有效性并在界面展示对应账套与角色信息。"""
                    c = (inv_code.value or "").strip()
                    if not c:
                        inv_info.text = ""
                        return
                    try:
                        info = RegistrationService.inspect_portal_invite(c)
                        inv_info.text = f"✓ 已校验：{info['ledger_name']} · {info['counterparty_name']}（有效至 {info['expires_at'][:16]}）"
                        inv_info.style("color:#0F766E")
                    except Exception as exc:
                        inv_info.text = f"✗ {friendly_error(exc, '校验邀请码')}"
                        inv_info.style("color:#C8102E")

                if init_invite:
                    _check_inv()
                inv_code.on("blur", _check_inv)

                with ui.row().classes("w-full gap-2 items-center flex-wrap"):
                    inv_phone = ui.input("手机号（11位）*").props("outlined dense").classes("flex-1 min-w-[160px]")
                    ui.button("获取验证码", color="primary", on_click=lambda: _send_sms_helper(inv_phone.value, "portal_invite")).props("dense outline no-caps")
                with ui.row().classes("w-full gap-2 flex-wrap"):
                    inv_sms = ui.input("短信验证码（6位）*").props("outlined dense").classes("w-40 flex-1 min-w-[130px]")
                    inv_user = ui.input("设置登录账号 *", placeholder="3-40 位字母或数字").props("outlined dense").classes("flex-1 min-w-[160px]")
                with ui.row().classes("w-full gap-2 flex-wrap"):
                    inv_pwd = ui.input("设置密码（≥8位含字母数字）*", password=True, password_toggle_button=True).props("outlined dense").classes("flex-1 min-w-[160px]")
                    inv_pwd2 = ui.input("确认密码 *", password=True, password_toggle_button=True).props("outlined dense").classes("flex-1 min-w-[160px]")

                def _do_invite():
                    """提交受邀成员注册表单并完成账号激活登录。"""
                    if (inv_pwd.value or "") != (inv_pwd2.value or ""):
                        show_toast("两次输入的密码不一致", "warning")
                        return
                    try:
                        user = RegistrationService.register_via_portal_invite(
                            invite_code=(inv_code.value or "").strip(),
                            username=(inv_user.value or "").strip(),
                            password=inv_pwd.value or "",
                            phone=(inv_phone.value or "").strip(),
                            sms_code=(inv_sms.value or "").strip(),
                        )
                        _finish_login_cookie(user, ledger_id=user.get("ledger_id"), ok_msg="客户账号激活成功，正在进入自助工作台…")
                    except Exception as exc:
                        show_toast(friendly_error(exc, "受邀账号注册"), "error")

                with ui.row().classes("w-full justify-end gap-2 mt-2"):
                    ui.button("取消", on_click=dlg.close).props("flat no-caps")
                    ui.button("激活账号并登录", color="primary", on_click=_do_invite).props("no-caps")

            # ── 3. 客户自主提交开通申请（待专属会计审批绑定） ──
            with ui.tab_panel("apply").classes("gap-2.5"):
                ui.label("没有邀请码？填写企业信息提交申请，专属会计审批通过并绑定往来后，即可在当前登录页直接登录。").classes("text-xs text-grey-6")
                ap_comp = ui.input("企业名称 *").props("outlined dense").classes("w-full")
                with ui.row().classes("w-full gap-2 flex-wrap"):
                    ap_tax = ui.input("纳税人识别号（税号）").props("outlined dense").classes("flex-1 min-w-[160px]")
                    ap_contact = ui.input("联系人姓名").props("outlined dense").classes("w-36 flex-1 min-w-[130px]")
                with ui.row().classes("w-full gap-2 items-center flex-wrap"):
                    ap_phone = ui.input("手机号（11位）*").props("outlined dense").classes("flex-1 min-w-[160px]")
                    ui.button("获取验证码", color="primary", on_click=lambda: _send_sms_helper(ap_phone.value, "portal_apply")).props("dense outline no-caps")
                with ui.row().classes("w-full gap-2 flex-wrap"):
                    ap_sms = ui.input("短信验证码（6位）*").props("outlined dense").classes("w-40 flex-1 min-w-[130px]")
                    ap_user = ui.input("期望登录账号 *", placeholder="3-40 位字母或数字").props("outlined dense").classes("flex-1 min-w-[160px]")
                ap_pwd = ui.input("设置密码（≥8位含字母数字）*", password=True, password_toggle_button=True).props("outlined dense").classes("w-full")

                def _do_apply():
                    """提交客户门户自助开通申请单等待会计审核。"""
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
                        show_toast("开通申请已提交！请等待专属会计审批通过后在本页面登录", "success", duration=6000)
                        dlg.close()
                    except Exception as exc:
                        show_toast(friendly_error(exc, "提交客户开通申请"), "error")

                with ui.row().classes("w-full justify-end gap-2 mt-2"):
                    ui.button("取消", on_click=dlg.close).props("flat no-caps")
                    ui.button("提交开通申请", color="primary", on_click=_do_apply).props("no-caps")
    dlg.open()
