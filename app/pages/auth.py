"""登录/登出 — 专业金融终端深色磨砂玻璃版"""
from nicegui import ui
from app.components.state import state
from app.components.ui_helpers import show_toast
from app.services import AuthService, LedgerService


def do_logout():
    """登出（同时清除签名 Cookie 与旧版 Cookie）"""
    state.current_user = None
    state.current_page = "dashboard"
    ui.run_javascript(
        "document.cookie='sess=;path=/;max-age=0';"
        "document.cookie='nivo_sess=;path=/;max-age=0';"
        "fetch('/api/v1/auth/logout',{method:'POST'}).catch(()=>{});"
    )
    ui.navigate.to("/")


def render_login():
    """登录页 — 高信息密度金融终端风 · 克制深色磨砂玻璃 + Border Beam + 光标光斑 + 3D 微倾斜"""
    with ui.element("div").classes("login-page"):
        # 背景氛围层（精密终端网格 + 克制深海蓝/翡翠微光）
        with ui.element("div").classes("login-bg-grid"):
            pass

        # 顶部精简终端状态栏
        with ui.element("header").classes("login-topbar"):
            with ui.element("div").classes("login-topbar-left"):
                ui.element("span").classes("login-status-dot")
                ui.label("AI FINANCE TERMINAL · V5.1.0").classes("login-topbar-code")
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
                        ui.label("Nivo").classes("login-title")
                        ui.label("V5.1").classes("login-ver-pill")
                    ui.label("复式记账 · 自动报表 · 资金对账 · AI 财务助手").classes("login-subtitle")
                    with ui.element("div").classes("login-meta-strip"):
                        ui.label("双栏凭证").classes("login-meta-chip")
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
                                const saved = localStorage.getItem('remembered_username');
                                if (saved) {
                                    setTimeout(() => {
                                        const input = document.querySelector('.login-input input');
                                        if (input) {
                                            const setter = Object.getOwnPropertyDescriptor(
                                                window.HTMLInputElement.prototype, 'value'
                                            ).set;
                                            setter.call(input, saved);
                                            input.dispatchEvent(new Event('input', { bubbles: true }));
                                        }
                                    }, 260);
                                }
                            } catch (e) {}

                            // 2. 顶部金融终端时钟
                            const clockEl = document.getElementById('loginClock');
                            if (clockEl) {
                                const updateClock = () => {
                                    const d = new Date();
                                    const pad = n => String(n).padStart(2, '0');
                                    clockEl.textContent =
                                        d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate()) +
                                        ' ' + pad(d.getHours()) + ':' + pad(d.getMinutes()) + ':' + pad(d.getSeconds());
                                };
                                updateClock();
                                if (window.__loginClockTimer) clearInterval(window.__loginClockTimer);
                                window.__loginClockTimer = setInterval(updateClock, 1000);
                            }

                            // 3. 登录卡片光标径向光斑 + 边框局部提亮 + 3D 微倾斜 (<= 2.8deg) + 平滑复原
                            const card = document.getElementById('loginGlassCard');
                            if (!card || card.__glassBound) return;
                            card.__glassBound = true;

                            const reduced = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
                            const MAX_TILT = 2.8;
                            let hovering = false;
                            let inputFocused = false;
                            let targetRx = 0, targetRy = 0;
                            let curRx = 0, curRy = 0;

                            card.addEventListener('focusin', () => {
                                inputFocused = true;
                                targetRx = 0;
                                targetRy = 0;
                            });
                            card.addEventListener('focusout', () => {
                                setTimeout(() => {
                                    inputFocused = card.contains(document.activeElement) &&
                                        (document.activeElement.tagName === 'INPUT' || document.activeElement.tagName === 'TEXTAREA');
                                }, 0);
                            });

                            card.addEventListener('pointerenter', () => {
                                hovering = true;
                                card.classList.add('is-hovering');
                            });

                            card.addEventListener('pointermove', (e) => {
                                const r = card.getBoundingClientRect();
                                const x = e.clientX - r.left;
                                const y = e.clientY - r.top;
                                card.style.setProperty('--mx', x.toFixed(1) + 'px');
                                card.style.setProperty('--my', y.toFixed(1) + 'px');

                                if (!reduced && !inputFocused) {
                                    const nx = Math.max(-1, Math.min(1, (x / r.width - 0.5) * 2));
                                    const ny = Math.max(-1, Math.min(1, (y / r.height - 0.5) * 2));
                                    targetRy = nx * MAX_TILT;
                                    targetRx = -ny * MAX_TILT;
                                }
                            });

                            card.addEventListener('pointerleave', () => {
                                hovering = false;
                                targetRx = 0;
                                targetRy = 0;
                                card.classList.remove('is-hovering');
                            });

                            function tick() {
                                if (!document.body.contains(card)) return;
                                if (!reduced) {
                                    const ease = hovering && !inputFocused ? 0.14 : 0.09;
                                    curRx += (targetRx - curRx) * ease;
                                    curRy += (targetRy - curRy) * ease;
                                    if (!hovering && Math.abs(curRx) < 0.015 && Math.abs(curRy) < 0.015) {
                                        if (curRx !== 0 || curRy !== 0) {
                                            curRx = 0;
                                            curRy = 0;
                                            card.style.transform = '';
                                        }
                                    } else {
                                        card.style.transform =
                                            'perspective(1100px) rotateX(' + curRx.toFixed(3) + 'deg) rotateY(' + curRy.toFixed(3) + 'deg) translateZ(0)';
                                    }
                                }
                                requestAnimationFrame(tick);
                            }
                            requestAnimationFrame(tick);
                        })();
                    """)

                # 底部状态说明 + SaaS 新企业注册入口
                with ui.element("div").classes("login-footer"):
                    ui.button(
                        "没有账号？免费注册企业账套 →",
                        color=None,
                        on_click=_show_saas_register_dialog,
                    ).props("flat dense no-caps").classes("login-hint-text text-xs").style("color:#FCA5A5; padding:0;")
                    ui.link("客户门户 /portal", "/portal").classes("login-hint-copy text-xs").style("color:#CBD5E1; text-decoration:none;")


def do_login(username, password, login_btn, remember, username_input):
    """执行登录逻辑（含防暴力破解限流与 HTTPS 自动 Secure Cookie）"""
    from fastapi import HTTPException
    from nicegui import context
    from app.security import get_client_ip, login_rate_limiter, sign_session_cookie

    login_btn.props("loading")
    req = getattr(getattr(context, "client", None), "request", None)
    ip = get_client_ip(req)
    try:
        login_rate_limiter.check_allowed(ip, username)
    except HTTPException as exc:
        show_toast(str(exc.detail), "error")
        login_btn.props(remove="loading")
        return

    user = AuthService.authenticate(username, password)
    if user:
        login_rate_limiter.record_success(ip, username)
        import json as _json
        if remember:
            ui.run_javascript(
                f"localStorage.setItem('remembered_username', {_json.dumps(username)})"
            )
        else:
            ui.run_javascript("localStorage.removeItem('remembered_username')")

        state.current_user = user
        state.current_page = "dashboard"
        ledgers = LedgerService.get_all()
        if ledgers and not state.selected_ledger_id:
            state.selected_ledger_id = ledgers[0].get("id")
        show_toast(f"✅ 欢迎，{user.get('username', '')}！", "success")
        login_btn.props(remove="loading")
        signed_tok = sign_session_cookie(user, ttl_seconds=86400)
        ui.run_javascript(
            "try{"
            f"var tok={_json.dumps(signed_tok)};"
            "var sec=(location.protocol==='https:')?';Secure':'';"
            "document.cookie='nivo_sess='+tok+';path=/;max-age=86400;SameSite=Lax'+sec;"
            "document.cookie='sess='+tok+';path=/;max-age=86400;SameSite=Lax'+sec;"
            "window.location.href='/';}catch(e){console.error(e)}"
        )
    else:
        left = login_rate_limiter.record_failure(ip, username)
        hint = f"（还可重试 {left} 次）" if left > 0 else "（账号已临时锁定）"
        username_input.props("error")
        username_input.props("title=用户名或密码错误")
        show_toast(f"用户名或密码错误{hint}", "error")
        login_btn.props(remove="loading")


def _show_saas_register_dialog():
    """SaaS 多租户企业公开注册弹窗（短信验证 -> 自动创建隔离新账套 + 初始化科目 -> 直接登录）"""
    import json as _json
    from nicegui import context
    from app.security import get_client_ip, sign_session_cookie
    from app.services import RegistrationService, SmsService

    dlg = ui.dialog()
    with dlg, ui.card().classes("w-[520px] max-w-full"):
        with ui.card_section().classes("pb-2"):
            ui.label("注册新企业账号（SaaS 独立账套）").classes("text-lg font-bold")
            ui.label("系统将自动为您创建完全隔离的企业账套、初始化会计科目表并直达工作台。").classes("text-xs text-grey-6")
        with ui.card_section().classes("gap-2.5 pt-1"):
            comp_inp = ui.input("企业名称 *", placeholder="例如：星海智能科技有限公司").props("outlined dense").classes("w-full")
            with ui.row().classes("w-full gap-2 items-center"):
                phone_inp = ui.input("手机号（11位）*", placeholder="用于接收短信验证码").props("outlined dense").classes("flex-1")
                def _send_sms():
                    try:
                        req = getattr(getattr(context, "client", None), "request", None)
                        res = SmsService.send_code(phone_inp.value or "", "saas_register", client_ip=get_client_ip(req))
                        dbg = res.get("debug_code")
                        if dbg:
                            show_toast(f"验证码已发送（本地模拟模式验证码：{dbg}，5分钟有效）", "success", duration=8000)
                        else:
                            show_toast("短信验证码已发送，请注意查收", "success")
                    except Exception as exc:
                        show_toast(str(exc), "error")
                ui.button("获取验证码", color="primary", on_click=_send_sms).props("dense outline no-caps")
            with ui.row().classes("w-full gap-2"):
                sms_inp = ui.input("短信验证码（6位）*", placeholder="输入 6 位数字").props("outlined dense").classes("w-44")
                std_sel = ui.select(
                    options={"small_business": "小企业会计准则", "enterprise": "企业会计准则"},
                    value="small_business",
                    label="默认会计准则",
                ).props("outlined dense").classes("flex-1")
            user_inp = ui.input("管理员账号 *", placeholder="3-40 位字母、数字或下划线").props("outlined dense").classes("w-full")
            with ui.row().classes("w-full gap-2"):
                pwd_inp = ui.input("设置密码（≥8位含字母数字）*", password=True, password_toggle_button=True).props("outlined dense").classes("flex-1")
                pwd2_inp = ui.input("确认密码 *", password=True, password_toggle_button=True).props("outlined dense").classes("flex-1")

        def _do_register():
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
                user = res["user"]
                state.current_user = user
                state.selected_ledger_id = res["ledger"]["id"]
                state.current_page = "dashboard"
                signed_tok = sign_session_cookie(user, ttl_seconds=86400)
                show_toast(f"企业账套「{res['ledger']['name']}」创建成功，正在进入工作台…", "success")
                dlg.close()
                ui.run_javascript(
                    "try{"
                    f"var tok={_json.dumps(signed_tok)};"
                    "var sec=(location.protocol==='https:')?';Secure':'';"
                    "document.cookie='nivo_sess='+tok+';path=/;max-age=86400;SameSite=Lax'+sec;"
                    "document.cookie='sess='+tok+';path=/;max-age=86400;SameSite=Lax'+sec;"
                    "window.location.href='/';}catch(e){console.error(e)}"
                )
            except Exception as exc:
                show_toast(str(exc), "error")

        with ui.card_section().classes("row justify-end gap-2 pt-0"):
            ui.button("取消", on_click=dlg.close).props("flat no-caps")
            ui.button("注册并创建账套", color="primary", on_click=_do_register).props("no-caps")
    dlg.open()
