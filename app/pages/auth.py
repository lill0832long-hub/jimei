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

                # 底部状态说明
                with ui.element("div").classes("login-footer"):
                    ui.label("本地账套直连 · 请联系管理员获取账号").classes("login-hint-text")
                    ui.label("© 2026 Nivo V5.1").classes("login-hint-copy")


def do_login(username, password, login_btn, remember, username_input):
    """执行登录逻辑"""
    login_btn.props("loading")

    user = AuthService.authenticate(username, password)
    if user:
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
        from app.security import sign_session_cookie
        signed_tok = sign_session_cookie(user, ttl_seconds=86400)
        ui.run_javascript(
            "try{"
            f"var tok={_json.dumps(signed_tok)};"
            "document.cookie='nivo_sess='+tok+';path=/;max-age=86400;SameSite=Lax';"
            "document.cookie='sess='+tok+';path=/;max-age=86400;SameSite=Lax';"
            "window.location.href='/';}catch(e){console.error(e)}"
        )
    else:
        username_input.props("error")
        username_input.props("title=用户名或密码错误")
        show_toast("用户名或密码错误，请重新输入", "error")
        login_btn.props(remove="loading")
