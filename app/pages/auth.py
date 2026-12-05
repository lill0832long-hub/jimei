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


def _resolve_vault_display_tag() -> str:
    """读取当前实例的数据库类型与部署模式展示标签，替代静态本地文案。"""
    try:
        from app.routes import get_vault_display_tag
        tag = get_vault_display_tag()
        if tag:
            return str(tag)
    except Exception:
        pass
    return "LOCAL VAULT · ENCRYPTED"


def _resolve_icp_footer_info() -> dict:
    """读取实例配置的 ICP 与公安联网备案信息，未配置时返回空字典。"""
    try:
        from app.services import RegistrationService
        info = RegistrationService.get_icp_footer_info()
        if isinstance(info, dict):
            return info
    except Exception:
        pass
    return {}


def _show_legal_document_dialog(title: str, subtitle: str, sections: list[tuple[str, str]]):
    """渲染内置中文法律合规阅读弹窗（用户服务协议 / 隐私政策）。"""
    dlg = ui.dialog()
    with dlg, ui.card().classes("auth-dialog-card w-[560px] max-w-[95vw] max-h-[88vh] overflow-y-auto"):
        with ui.card_section().classes("pb-2 border-b border-grey-2"):
            with ui.row().classes("items-center justify-between gap-2"):
                with ui.row().classes("items-center gap-2"):
                    ui.icon("gavel", size="20px", color="primary")
                    ui.label(title).classes("text-base font-bold")
                ui.button(icon="close", on_click=dlg.close).props("flat round dense size=sm")
            ui.label(subtitle).classes("text-xs text-grey-6 mt-1")
        with ui.card_section().classes("gap-3 py-3"):
            for sec_title, sec_body in sections:
                with ui.column().classes("w-full gap-1"):
                    ui.label(sec_title).classes("text-sm font-semibold text-grey-9")
                    ui.label(sec_body).classes("text-xs text-grey-8 leading-relaxed")
        with ui.card_section().classes("pt-1 border-t border-grey-2"):
            with ui.row().classes("w-full justify-end"):
                ui.button("我已阅读", color="primary", on_click=dlg.close).props("unelevated dense no-caps")
    dlg.open()


def _show_terms_dialog():
    """弹出《用户服务协议》全文阅读对话框。"""
    _show_legal_document_dialog(
        title=f"{BRAND_NAME}《用户服务协议》",
        subtitle="适用于 Nivo 企业智能财务记账与多公司经营分析服务",
        sections=[
            (
                "一、服务范围与账号注册",
                "Nivo 为合法设立的企业、个体工商户及授权财务人员提供复式记账、凭证管理、财务报表、往来对账、税务辅助及多账套经营分析服务。您承诺使用真实有效的企业信息与本人手机号完成注册，并妥善保管登录密码与操作权限。",
            ),
            (
                "二、账簿数据所有权与只读导出保障",
                "您在 Nivo 中录入及生成的全部会计凭证、账簿、报表及附件的数据所有权完全归您所在企业所有。体验版或付费套餐到期后，系统自动转为只读可导出模式，绝不删除历史账簿数据，您可随时导出标准财务报表与凭证备份。",
            ),
            (
                "三、合规使用与内控责任",
                "您应遵守国家会计法、税法及相关法律法规，确保记账凭证与原始单据真实、合法、完整。因您自身泄露账号凭证、违规授权或录入虚假财务数据造成的损失，由使用方自行承担相应责任。",
            ),
            (
                "四、系统可用性与安全维护",
                "系统采取多账套逻辑隔离、密码加盐哈希、会话吊销及定期热备等安全措施保障服务稳定运行。因例行维护、不可抗力或第三方云基础网络故障导致的服务中断，我们将及时公告并尽快恢复。",
            ),
        ],
    )


def _show_privacy_dialog():
    """弹出《隐私政策》全文阅读对话框。"""
    _show_legal_document_dialog(
        title=f"{BRAND_NAME}《隐私政策》",
        subtitle="说明我们如何收集、使用、存储及保护您的个人信息与企业财务数据",
        sections=[
            (
                "一、信息收集范围",
                "为完成账号注册、身份鉴权、密码找回及企业开账套，我们仅收集必要信息：登录用户名、加密存储的密码摘要、绑定手机号、企业名称/税号（选填）以及安全审计日志（操作人、时间与来源 IP）。",
            ),
            (
                "二、数据存储与加密隔离",
                "不同企业的财务账套实行严格的多租户账套级隔离与基于角色的访问控制（RBAC）。所有登录密码均采用不可逆强哈希存储，会话采用 HttpOnly 安全 Cookie 与令牌版本吊销机制。",
            ),
            (
                "三、数据不对外出售与最小化使用",
                "我们不会向任何无关第三方出售、出租或共享您的手机号及企业财务数据。仅在您主动触发短信验证码发送、AI 财务辅助分析（经脱敏配置）或法律法规强制要求的情况下依法处理。",
            ),
            (
                "四、您的导出、更正与注销权利",
                "您随时可在系统内修改密码、调整成员权限或全量导出账簿与报表数据；如需停用或注销账号，可通过企业管理员或联系平台客服核验身份后办理。",
            ),
        ],
    )


def _show_reset_password_dialog():
    """渲染忘记密码短信找回三段式弹窗（公开注册关闭时依然允许已绑定手机账号自助找回）。"""
    from nicegui import context
    from app.security import get_client_ip
    from app.services import RegistrationService, SmsService

    dlg = ui.dialog()
    rp_state = {"sms_busy": False, "submit_busy": False}

    with dlg, ui.card().classes("auth-dialog-card w-[460px] max-w-[95vw] max-h-[92vh] overflow-y-auto"):
        # 第一段：标题与安全说明
        with ui.card_section().classes("pb-2 border-b border-grey-2"):
            with ui.row().classes("items-center justify-between gap-2"):
                with ui.row().classes("items-center gap-2"):
                    ui.icon("lock_reset", size="22px", color="primary")
                    ui.label("短信找回 / 重置密码").classes("text-base font-bold")
                ui.button(icon="close", on_click=dlg.close).props("flat round dense size=sm")
            ui.label("通过账号绑定的 11 位手机号验证重置登录密码，重置后旧登录会话将立即失效。").classes("text-xs text-grey-6 mt-1")

        # 第二段：验证码与新密码表单
        with ui.card_section().classes("gap-2.5 py-3"):
            with ui.row().classes("w-full gap-2 items-center flex-wrap"):
                rp_phone = ui.input(
                    "绑定手机号（11位）*",
                    placeholder="请输入绑定的 11 位手机号",
                ).props("outlined dense").classes("flex-1 min-w-[160px]")

                def _send_reset_sms():
                    """发送密码重置专用短信验证码（purpose=reset_password，防连点）。"""
                    if rp_state["sms_busy"]:
                        return
                    phone_val = (rp_phone.value or "").strip()
                    if not phone_val:
                        show_toast("请先输入绑定的 11 位手机号", "warning")
                        return
                    rp_state["sms_busy"] = True
                    sms_btn.disable()
                    try:
                        req = getattr(getattr(context, "client", None), "request", None)
                        res = SmsService.send_code(phone_val, "reset_password", client_ip=get_client_ip(req))
                        dbg = res.get("debug_code") if isinstance(res, dict) else None
                        if dbg:
                            show_toast(f"重置验证码已发送（本地模拟验证码：{dbg}，5分钟有效）", "success", duration=8000)
                        else:
                            show_toast("重置验证码已发送至绑定手机，请注意查收", "success")
                    except Exception as exc:
                        show_toast(friendly_error(exc, "发送重置密码验证码"), "error")
                    finally:
                        rp_state["sms_busy"] = False
                        if not getattr(sms_btn, "is_deleted", False):
                            sms_btn.enable()

                sms_btn = ui.button(
                    "获取验证码",
                    icon="sms",
                    color="primary",
                    on_click=_send_reset_sms,
                ).props("dense outline no-caps")

            rp_code = ui.input(
                "短信验证码（6位）*",
                placeholder="请输入 6 位数字验证码",
            ).props("outlined dense").classes("w-full")

            rp_pwd = ui.input(
                "新密码（≥8位含字母和数字）*",
                password=True,
                password_toggle_button=True,
                placeholder="请输入新登录密码",
            ).props("outlined dense").classes("w-full")

            rp_pwd2 = ui.input(
                "确认新密码 *",
                password=True,
                password_toggle_button=True,
                placeholder="请再次输入新密码",
            ).props("outlined dense").classes("w-full")

            rp_username = ui.input(
                "指定用户名（选填，同手机号多账号时必填）",
                placeholder="若该手机号绑定多个账号，请填写待重置的用户名",
            ).props("outlined dense").classes("w-full")

        # 第三段：底部操作区
        with ui.card_section().classes("pt-2 border-t border-grey-2"):
            def _do_reset():
                """校验短信重置密码表单并提交后端更新密码与 token_version。"""
                if rp_state["submit_busy"]:
                    return
                phone_val = (rp_phone.value or "").strip()
                code_val = (rp_code.value or "").strip()
                new_pwd_val = rp_pwd.value or ""
                confirm_val = rp_pwd2.value or ""
                uname_val = (rp_username.value or "").strip()
                if not phone_val:
                    show_toast("请输入绑定的手机号", "warning")
                    return
                if not code_val:
                    show_toast("请输入短信验证码", "warning")
                    return
                if not new_pwd_val:
                    show_toast("请输入新密码", "warning")
                    return
                if new_pwd_val != confirm_val:
                    show_toast("两次输入的新密码不一致", "warning")
                    return
                rp_state["submit_busy"] = True
                submit_btn.disable()
                submit_btn.props("loading")
                ok = False
                try:
                    res = RegistrationService.reset_password_by_sms(
                        phone_val,
                        code_val,
                        new_pwd_val,
                        username=uname_val,
                    )
                    msg = (res.get("message") if isinstance(res, dict) else "") or "密码重置成功，请使用新密码登录"
                    show_toast(msg, "success", duration=5000)
                    ok = True
                    dlg.close()
                except Exception as exc:
                    show_toast(friendly_error(exc, "短信重置密码"), "error")
                finally:
                    if not ok:
                        rp_state["submit_busy"] = False
                        if not getattr(submit_btn, "is_deleted", False):
                            submit_btn.props(remove="loading")
                            submit_btn.enable()

            with ui.row().classes("w-full justify-end gap-2"):
                ui.button("取消", on_click=dlg.close).props("flat no-caps")
                submit_btn = ui.button(
                    "确认重置密码",
                    icon="check_circle",
                    color="primary",
                    on_click=_do_reset,
                ).props("unelevated no-caps")

    dlg.open()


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
                ui.label(_resolve_vault_display_tag()).classes("login-topbar-tag")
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

                    # 记住我 + 忘记密码 + 快捷键提示
                    with ui.element("div").classes("login-options-row"):
                        remember_me = ui.checkbox("记住我").classes("login-remember")
                        with ui.row().classes("items-center gap-2"):
                            ui.button(
                                "忘记密码？",
                                color=None,
                                on_click=_show_reset_password_dialog,
                            ).props("flat dense no-caps").classes("login-forgot-btn text-xs")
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

        # 可选 ICP / 公安联网备案号页脚（未配置时不渲染任何占位节点）
        icp_info = _resolve_icp_footer_info()
        if icp_info.get("has_record"):
            with ui.element("footer").classes("login-icp-footer"):
                icp_rec = (icp_info.get("icp_record") or "").strip()
                icp_url = (icp_info.get("icp_url") or "https://beian.miit.gov.cn/").strip()
                psb_rec = (icp_info.get("psb_record") or "").strip()
                if icp_rec:
                    ui.link(icp_rec, icp_url, new_tab=True).classes("login-icp-link")
                if psb_rec:
                    ui.label(psb_rec).classes("login-icp-link")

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
        else:
            auth_lids = AuthService.get_authorized_ledger_ids(user) if hasattr(AuthService, "get_authorized_ledger_ids") else []
            if user.get("ledger_id") is not None and (not auth_lids or int(user.get("ledger_id")) in auth_lids):
                state.selected_ledger_id = int(user.get("ledger_id"))
            elif auth_lids:
                state.selected_ledger_id = int(auth_lids[0])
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
    public_reg_enabled = True
    try:
        public_reg_enabled = bool(RegistrationService.is_public_register_enabled())
    except Exception:
        public_reg_enabled = _os.getenv("NIVO_ALLOW_PUBLIC_SAAS_REGISTER", "true").strip().lower() in ("1", "true", "yes")

    with dlg, ui.card().classes("auth-dialog-card w-[560px] max-w-[95vw] max-h-[92vh] overflow-y-auto"):
        with ui.card_section().classes("pb-1"):
            ui.label(f"{APP_TITLE} 统一账号注册").classes("text-lg font-bold")
            ui.label("企业自主开账套、客户邀请码激活与客户自助申请均在此同一入口完成，注册后按角色自动进入专属工作台。").classes("text-xs text-grey-6")

        with ui.tabs(value=default_tab).props("inline-label outside-arrows mobile-arrows align=left").classes("w-full border-b px-3").style("border-color:#E2E8F0") as reg_tabs:
            ui.tab("saas", label="新企业开账套", icon="domain_add").props("no-caps")
            ui.tab("invite", label="客户邀请码注册", icon="vpn_key").props("no-caps")
            ui.tab("apply", label="申请客户账号", icon="how_to_reg").props("no-caps")

        with ui.tab_panels(reg_tabs, value=default_tab).classes("w-full"):
            # ── 1. 新企业开账套（支持灵活单一/多账套配置与身份角色选择，严禁自注册 admin） ──
            with ui.tab_panel("saas").classes("gap-2.5"):
                if not public_reg_enabled:
                    with ui.column().classes("w-full items-center text-center py-6 px-4 gap-3 rounded-lg").style(
                        "background:#F8FAFC;border:1px solid #E2E8F0;"
                    ):
                        ui.icon("lock_person", size="42px", color="primary")
                        ui.label("当前实例为内测邀请制，已关闭公开企业自助注册").classes("text-base font-bold text-grey-9")
                        ui.label(
                            "为保障公测期服务质量与数据合规，当前暂不开放匿名企业自助开账套。"
                            "如您持有专属邀请码，可立即切换至「客户邀请码注册」激活账号；如需企业试用开通，请联系管理员。"
                        ).classes("text-xs text-grey-7 leading-relaxed max-w-[420px]")
                        with ui.row().classes("gap-2 flex-wrap justify-center mt-1"):
                            ui.button(
                                "前往邀请码激活",
                                icon="vpn_key",
                                color="primary",
                                on_click=lambda: reg_tabs.set_value("invite"),
                            ).props("unelevated dense no-caps")
                            ui.button("关闭", on_click=dlg.close).props("flat dense no-caps")
                else:
                    import inspect as _inspect
                    from app.services.auth_service import (
                        ROLE_BOSS,
                        ROLE_TENANT_ADMIN,
                        ROLE_FINANCE_MANAGER,
                        ROLE_ACCOUNTANT_CASHIER,
                        ROLE_DESCRIPTIONS,
                    )

                    _REG_ROLE_OPTS = {
                        ROLE_TENANT_ADMIN: "老板兼全能财务（小微单人推荐）",
                        ROLE_BOSS: "老板 / 企业负责人（经营与成员管理）",
                        ROLE_FINANCE_MANAGER: "财务主管 / 主办会计（做账审过结账）",
                        ROLE_ACCOUNTANT_CASHIER: "记账会计 · 出纳一体（制单票据对账）",
                    }
                    _REG_ROLE_ICONS = {
                        ROLE_TENANT_ADMIN: "workspace_premium",
                        ROLE_BOSS: "supervisor_account",
                        ROLE_FINANCE_MANAGER: "verified_user",
                        ROLE_ACCOUNTANT_CASHIER: "receipt_long",
                    }
                    _STD_OPTS = {
                        "small_business": "小企业会计准则",
                        "enterprise": "企业会计准则",
                    }

                    reg_state = {
                        "account_mode": "single",
                        "account_role": ROLE_TENANT_ADMIN,
                        "multi_rows": [
                            {"company_name": "", "ledger_name": "", "accounting_standard": "small_business"},
                            {"company_name": "", "ledger_name": "", "accounting_standard": "small_business"},
                        ],
                        "busy": False,
                    }

                    # 新企业免费 14 天多公司体验版权益说明横幅
                    with ui.row().classes("w-full items-start gap-2 px-3 py-2 rounded-lg").style(
                        "background:#EFF6FF;border:1px solid #BFDBFE;"
                    ):
                        ui.icon("workspace_premium", size="18px", color="primary").classes("mt-0.5 shrink-0")
                        ui.label(
                            "新企业注册免费赠送 14 天多公司体验版（5 套账套 / 10 成员 / 200 次月 OCR / 全功能开放），到期自动转只读可导出、绝不丢账。"
                        ).classes("text-xs font-medium flex-1").style("color:#1E3A8A;")

                    # ① 账套模式切换：单一账套 vs 多账套
                    with ui.column().classes("w-full gap-1"):
                        ui.label("第一步：选择账套模式").classes("text-xs font-bold text-grey-8")
                        mode_toggle = ui.toggle(
                            {"single": "单一账套（单公司）", "multi": "多账套（多公司 / 集团 / 代账）"},
                            value="single",
                        ).props("unelevated dense no-caps spread toggle-color=primary color=grey-2 text-color=grey-9").classes("w-full")

                    # 单一/多账套动态表单区
                    ledger_cfg_box = ui.column().classes("w-full gap-2")
                    single_refs = {"comp": None, "ledger": None, "std": None}

                    def _render_ledger_cfg():
                        """按单账套或多账套模式动态渲染企业与账套配置输入区。"""
                        ledger_cfg_box.clear()
                        with ledger_cfg_box:
                            if reg_state["account_mode"] == "single":
                                single_refs["comp"] = ui.input(
                                    "企业名称 *",
                                    placeholder="例如：星海智能科技有限公司",
                                ).props("outlined dense").classes("w-full")
                                with ui.row().classes("w-full gap-2 flex-wrap"):
                                    single_refs["ledger"] = ui.input(
                                        "账套名称（选填）",
                                        placeholder="默认自动生成「企业名-主账套」",
                                    ).props("outlined dense").classes("flex-1 min-w-[160px]")
                                    single_refs["std"] = ui.select(
                                        options=_STD_OPTS,
                                        value="small_business",
                                        label="默认会计准则",
                                    ).props("outlined dense").classes("flex-1 min-w-[150px]")
                            else:
                                rows_list = reg_state["multi_rows"]
                                with ui.row().classes("w-full items-center justify-between gap-2"):
                                    ui.label(f"多账套清单（已配置 {len(rows_list)} 套 · 支持 1–10 套，首套为默认账套）").classes("text-xs font-semibold text-primary")

                                    def _add_ledger_row():
                                        """在多账套注册模式下新增一套企业账套配置行。"""
                                        if len(reg_state["multi_rows"]) >= 10:
                                            show_toast("单次注册最多同时开通 10 套账套", "warning")
                                            return
                                        reg_state["multi_rows"].append(
                                            {"company_name": "", "ledger_name": "", "accounting_standard": "small_business"}
                                        )
                                        _render_ledger_cfg()

                                    ui.button("新增一套账套", icon="add", color="primary", on_click=_add_ledger_row).props("flat dense no-caps size=sm")

                                for idx, ritem in enumerate(rows_list):
                                    with ui.element("div").classes("w-full p-2.5 rounded-lg").style(
                                        "border:1px solid #DCE2EB;background:#F8FAFC;"
                                    ):
                                        with ui.row().classes("w-full items-center justify-between mb-1.5"):
                                            badge_txt = f"账套 #{idx + 1}" + ("（默认主账套）" if idx == 0 else "")
                                            ui.label(badge_txt).classes("text-xs font-bold text-grey-8")
                                            if len(rows_list) > 1:
                                                def _rm_row(rm_idx=idx):
                                                    """移除多账套配置清单中的指定账套行。"""
                                                    if len(reg_state["multi_rows"]) > 1:
                                                        reg_state["multi_rows"].pop(rm_idx)
                                                        _render_ledger_cfg()
                                                ui.button(icon="delete_outline", color="grey-7", on_click=_rm_row).props("flat round dense size=sm")
                                        with ui.row().classes("w-full gap-2 flex-wrap"):
                                            ui.input(
                                                "企业名称 *",
                                                value=ritem.get("company_name", ""),
                                                placeholder=f"第 {idx + 1} 家公司名称",
                                                on_change=lambda e, d=ritem: d.__setitem__("company_name", (e.value or "").strip()),
                                            ).props("outlined dense").classes("flex-1 min-w-[160px]")
                                            ui.input(
                                                "账套名称（选填）",
                                                value=ritem.get("ledger_name", ""),
                                                placeholder="留空自动命名",
                                                on_change=lambda e, d=ritem: d.__setitem__("ledger_name", (e.value or "").strip()),
                                            ).props("outlined dense").classes("flex-1 min-w-[140px]")
                                            ui.select(
                                                options=_STD_OPTS,
                                                value=ritem.get("accounting_standard", "small_business"),
                                                label="会计准则",
                                                on_change=lambda e, d=ritem: d.__setitem__("accounting_standard", e.value or "small_business"),
                                            ).props("outlined dense").classes("w-36 min-w-[130px]")

                    def _on_mode_change(e):
                        """响应单账套与多账套模式切换并重绘配置表单。"""
                        reg_state["account_mode"] = e.value or "single"
                        _render_ledger_cfg()

                    mode_toggle.on_value_change(_on_mode_change)
                    _render_ledger_cfg()

                    # ② 账户身份类型选择（严格白名单，附一句话职责说明）
                    with ui.column().classes("w-full gap-1"):
                        ui.label("第二步：选择您的账户身份类型").classes("text-xs font-bold text-grey-8")
                        role_sel = ui.select(
                            options=_REG_ROLE_OPTS,
                            value=ROLE_TENANT_ADMIN,
                            label="账户身份类型 *",
                        ).props("outlined dense").classes("w-full")
                        role_desc_box = ui.row().classes("w-full items-start gap-2 px-2.5 py-2 rounded-lg").style(
                            "background:#F8FAFC;border:1px solid #E2E8F0;"
                        )

                        def _render_role_desc():
                            """按所选账户身份刷新职责权限说明卡片。"""
                            role_desc_box.clear()
                            rkey = reg_state["account_role"]
                            with role_desc_box:
                                ui.icon(_REG_ROLE_ICONS.get(rkey, "badge"), size="18px", color="primary").classes("mt-0.5 shrink-0")
                                ui.label(ROLE_DESCRIPTIONS.get(rkey, "")).classes("text-xs text-grey-8 flex-1")

                        def _on_role_change(e):
                            """更新所选注册身份并同步展示职责说明。"""
                            reg_state["account_role"] = e.value or ROLE_TENANT_ADMIN
                            _render_role_desc()

                        role_sel.on_value_change(_on_role_change)
                        _render_role_desc()

                    # ③ 短信校验与账号密码
                    with ui.row().classes("w-full gap-2 items-center flex-wrap"):
                        phone_inp = ui.input("手机号（11位）*", placeholder="用于接收短信验证码").props("outlined dense").classes("flex-1 min-w-[160px]")
                        ui.button("获取验证码", icon="sms", color="primary", on_click=lambda: _send_sms_helper(phone_inp.value, "saas_register")).props("dense outline no-caps")
                    with ui.row().classes("w-full gap-2 flex-wrap"):
                        sms_inp = ui.input("短信验证码（6位）*", placeholder="6 位数字").props("outlined dense").classes("w-40 flex-1 min-w-[130px]")
                        user_inp = ui.input("登录账号 *", placeholder="3-40 位字母、数字或下划线").props("outlined dense").classes("flex-1 min-w-[160px]")
                    with ui.row().classes("w-full gap-2 flex-wrap"):
                        pwd_inp = ui.input("设置密码（≥8位含字母数字）*", password=True, password_toggle_button=True).props("outlined dense").classes("flex-1 min-w-[160px]")
                        pwd2_inp = ui.input("确认密码 *", password=True, password_toggle_button=True).props("outlined dense").classes("flex-1 min-w-[160px]")

                    # ④ 法律合规勾选：用户服务协议与隐私政策（必选）
                    with ui.row().classes("w-full items-center gap-0.5 flex-wrap mt-1"):
                        agree_cb = ui.checkbox("我已阅读并同意").props("dense").classes("text-xs text-grey-8")
                        ui.button(
                            "《用户服务协议》",
                            color=None,
                            on_click=_show_terms_dialog,
                        ).props("flat dense no-caps").classes("text-xs px-1").style("color:#C8102E;font-weight:600;min-height:28px;")
                        ui.label("与").classes("text-xs text-grey-7")
                        ui.button(
                            "《隐私政策》",
                            color=None,
                            on_click=_show_privacy_dialog,
                        ).props("flat dense no-caps").classes("text-xs px-1").style("color:#C8102E;font-weight:600;min-height:28px;")

                    def _do_saas():
                        """提交灵活单/多账套与角色注册表单并自动登录带出全部新账套。"""
                        if reg_state["busy"]:
                            return
                        if not RegistrationService.is_public_register_enabled():
                            show_toast("当前实例已关闭公开企业自助注册，请联系系统管理员开通账号", "error")
                            return
                        if not agree_cb.value:
                            show_toast("请先阅读并勾选同意《用户服务协议》与《隐私政策》", "warning")
                            return
                        if (pwd_inp.value or "") != (pwd2_inp.value or ""):
                            show_toast("两次输入的密码不一致", "warning")
                            return

                        acc_mode = reg_state["account_mode"]
                        acc_role = reg_state["account_role"]
                        ledgers_payload = None
                        if acc_mode == "multi":
                            cleaned_rows = []
                            for idx, row in enumerate(reg_state["multi_rows"], 1):
                                cname = (row.get("company_name") or "").strip()
                                if not cname:
                                    show_toast(f"请填写第 {idx} 套账套的企业名称", "warning")
                                    return
                                cleaned_rows.append({
                                    "company_name": cname,
                                    "ledger_name": (row.get("ledger_name") or "").strip() or f"{cname}-主账套",
                                    "accounting_standard": row.get("accounting_standard") or "small_business",
                                })
                            if not cleaned_rows:
                                show_toast("多账套模式至少需要填写 1 套企业账套", "warning")
                                return
                            first_comp = cleaned_rows[0]["company_name"]
                            first_std = cleaned_rows[0]["accounting_standard"]
                            ledgers_payload = cleaned_rows
                        else:
                            first_comp = ((single_refs["comp"].value if single_refs["comp"] else "") or "").strip()
                            if not first_comp:
                                show_toast("请填写企业名称", "warning")
                                return
                            first_std = (single_refs["std"].value if single_refs["std"] else "small_business") or "small_business"
                            custom_lname = ((single_refs["ledger"].value if single_refs["ledger"] else "") or "").strip()
                            if custom_lname:
                                ledgers_payload = [{
                                    "company_name": first_comp,
                                    "ledger_name": custom_lname,
                                    "accounting_standard": first_std,
                                }]

                        reg_state["busy"] = True
                        saas_btn.disable()
                        ok = False
                        try:
                            kwargs = {
                                "company_name": first_comp,
                                "username": (user_inp.value or "").strip(),
                                "password": pwd_inp.value or "",
                                "phone": (phone_inp.value or "").strip(),
                                "sms_code": (sms_inp.value or "").strip(),
                                "accounting_standard": first_std,
                            }
                            try:
                                sig = _inspect.signature(RegistrationService.register_saas_enterprise)
                                if "account_mode" in sig.parameters:
                                    kwargs["account_mode"] = acc_mode
                                if "account_role" in sig.parameters:
                                    kwargs["account_role"] = acc_role
                                if "ledgers" in sig.parameters and ledgers_payload:
                                    kwargs["ledgers"] = ledgers_payload
                            except Exception:
                                pass
                            res = RegistrationService.register_saas_enterprise(**kwargs)
                            created_list = res.get("ledgers") or ([res["ledger"]] if res.get("ledger") else [])
                            if len(created_list) > 1:
                                msg = f"已开通 {len(created_list)} 套企业账套，正在进入工作台…"
                            else:
                                msg = f"企业账套「{res['ledger']['name']}」创建成功，正在进入工作台…"
                            _finish_login_cookie(
                                res["user"],
                                ledger_id=res["ledger"]["id"],
                                ok_msg=msg,
                            )
                            ok = True
                        except Exception as exc:
                            show_toast(friendly_error(exc, "企业自助注册"), "error")
                        finally:
                            if not ok:
                                reg_state["busy"] = False
                                if not getattr(saas_btn, "is_deleted", False):
                                    saas_btn.enable()

                    with ui.row().classes("w-full justify-end gap-2 mt-2"):
                        ui.button("取消", on_click=dlg.close).props("flat no-caps")
                        saas_btn = ui.button("注册并开通工作台", icon="check_circle", color="primary", on_click=_do_saas).props("unelevated no-caps")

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
