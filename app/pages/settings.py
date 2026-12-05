"""系统设置 — 合并账套与期初 / 科目管理 / 公司与权限 / 审计日志 / 关于系统"""
import json
from nicegui import ui
from app.components.state import state
from app.components.ui_helpers import show_toast, refresh_main
from app.services.ledger_service import LedgerService
from app.services.account_service import AccountService
from app.services.auth_service import AuthService

# 品牌与版本信息（单一来源：app/version.py）
from app.version import BRAND_NAME, VERSION, VERSION_NAME
from app.utils.error_messages import friendly_error


def _parse_ledger_settings(ledger_dict):
    """安全解析账套记录中的 JSON 扩展设置字段为字典。"""
    raw = ledger_dict.get("settings") if isinstance(ledger_dict, dict) else None
    if not raw:
        return {}
    if isinstance(raw, dict):
        return dict(raw)
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _current_actor():
    """返回当前已登录用户字典，未登录时返回 None。"""
    return state.current_user if isinstance(state.current_user, dict) else None


def _require_settings_actor(permission: str = "manage_settings"):
    """校验当前操作者是否具备指定系统设置权限。"""
    actor = _current_actor()
    if not actor or not AuthService.check_permission(actor, permission):
        return None
    return actor


def _is_global_admin(actor) -> bool:
    """判断给定操作者是否为平台全局管理员。"""
    return bool(actor and actor.get("role") == "admin")


def _allowed_ledger_id_for_actor(actor, requested_lid=None):
    """按操作者角色范围解析其有权访问的目标账套 ID。"""
    if not actor:
        return None
    if _is_global_admin(actor):
        return requested_lid if requested_lid is not None else state.selected_ledger_id
    actor_lid = actor.get("ledger_id")
    if actor_lid is None:
        return None
    if requested_lid is not None and int(requested_lid) != int(actor_lid):
        return None
    return int(actor_lid)


def render_settings():
    """渲染系统设置中心，整合账套期初、科目、权限与关于信息页签。"""
    hub_tabs = getattr(state, "_hub_tabs", None)
    if hub_tabs is None:
        state._hub_tabs = {}
        hub_tabs = state._hub_tabs
    active_tab = hub_tabs.get("settings", "ledger")

    # 普通内部用户访问「关于系统」别名时仅展示关于页，严禁泄露任何系统设置或用户管理界面
    actor = _require_settings_actor("manage_settings")
    if actor is None:
        if active_tab == "about":
            render_about()
            return
        with ui.card().classes("w-full"):
            with ui.card_section().classes("py-6 px-4"):
                ui.label("⛔ 无权访问系统设置").classes("text-base font-bold text-negative")
                ui.label("仅管理员或企业管理员可管理系统设置、用户权限与审计日志。").classes("text-sm mt-1").style("color:var(--c-text-muted)")
        return

    is_admin = _is_global_admin(actor)
    if is_admin:
        ledgers = LedgerService.get_all() or []
        if not state.selected_ledger_id and ledgers:
            state.selected_ledger_id = ledgers[0]["id"]
        lid = state.selected_ledger_id
    else:
        actor_lid = actor.get("ledger_id")
        if not actor_lid:
            with ui.card().classes("w-full"):
                with ui.card_section().classes("py-4 px-4"):
                    ui.label("⚠️ 当前账号未绑定账套，无法访问账套设置").classes("text-warning")
            return
        state.selected_ledger_id = int(actor_lid)
        lid = int(actor_lid)
        own_ledger = LedgerService.get_by_id(lid)
        ledgers = [own_ledger] if own_ledger else []

    if not lid:
        return

    current_ledger = next((lg for lg in ledgers if lg.get("id") == lid), None) or LedgerService.get_by_id(lid) or {}
    ledger_meta = _parse_ledger_settings(current_ledger)

    if active_tab not in ("ledger", "account", "system", "audit", "about"):
        active_tab = "ledger"

    def _render_ledger_panel():
        """按需渲染账套列表与期初余额设置面板。"""
        accounts = AccountService.get_all(lid) or []
        acct_opts = {a["code"]: f"{a['code']} {a['name']}" for a in sorted(accounts, key=lambda x: x.get("code", ""))}
        with ui.element("div").classes("panel-grid-2"):
            # 账套列表
            with ui.card():
                with ui.card_section().classes("py-2 px-3 border-b border-grey-1"):
                    ui.label("📁 账套列表").classes("text-sm font-semibold")
                with ui.card_section().classes("py-2 px-3"):
                    if ledgers:
                        for lg in ledgers:
                            with ui.row().classes("items-center justify-between py-1 border-b border-grey-1"):
                                with ui.column().classes("gap-0"):
                                    ui.label(lg.get("name", "")).classes("text-sm font-medium")
                                    ui.label(lg.get("company", "")).classes("text-xs").style("color:var(--c-text-muted)")
                                ui.label(f"ID: {lg.get('id', '')}").classes("text-xs font-mono").style("color:var(--c-text-muted)")
                    else:
                        ui.label("暂无账套").classes("text-sm").style("color:var(--c-text-muted)")
                    if AuthService.check_permission(actor, "manage_ledger"):
                        ui.button("➕ 新建账套", color="primary", on_click=show_new_ledger_dialog).props("dense").classes("w-full mt-2")

            # 期初余额（升级为科目下拉选择 + 期间校验）
            with ui.card():
                with ui.card_section().classes("py-2 px-3 border-b border-grey-1"):
                    ui.label("💰 期初余额").classes("text-sm font-semibold")
                with ui.card_section().classes("py-2 px-3"):
                    ui.label("选择科目并设置指定会计期间的期初余额").classes("text-xs").style("color:var(--c-text-muted)")
                    with ui.column().classes("gap-2 mt-2"):
                        default_code = "1002" if "1002" in acct_opts else (next(iter(acct_opts), None))
                        ob_code = ui.select(
                            options=acct_opts,
                            value=default_code,
                            label="会计科目 *",
                        ).props("outlined dense use-input input-debounce=0").classes("w-full")
                        with ui.row().classes("w-full gap-2"):
                            ob_year = ui.number("年份", value=state.selected_year, min=2000, max=2099, precision=0).props("outlined dense").classes("flex-1")
                            ob_month = ui.number("月份", value=state.selected_month, min=1, max=12, precision=0).props("outlined dense").classes("flex-1")
                        ob_balance = ui.number("期初余额（元）", value=0, precision=2).props("outlined dense").classes("w-full")

                        def _save_opening():
                            """校验科目与会计期间并保存当前账套的科目期初余额。"""
                            code_val = (ob_code.value or "").strip()
                            if not code_val:
                                show_toast("请选择会计科目", "warning")
                                return
                            try:
                                _year = int(ob_year.value) if ob_year.value is not None else state.selected_year
                                _month = int(ob_month.value) if ob_month.value is not None else state.selected_month
                                if not (2000 <= _year <= 2099) or not (1 <= _month <= 12):
                                    show_toast("年份须在 2000–2099，月份须在 1–12", "warning")
                                    return
                                do_set_opening_balance(lid, code_val, _year, _month, float(ob_balance.value or 0))
                            except (ValueError, TypeError) as e:
                                show_toast(friendly_error(e, "保存期初余额"), "error")

                        ui.button("💾 保存期初余额", color="green", on_click=_save_opening).props("dense").classes("w-full")

    def _render_account_panel():
        """按需渲染公共会计科目管理面板。"""
        with ui.card().classes("w-full"):
            with ui.card_section().classes("py-2 px-3 border-b border-grey-1"):
                ui.label("📚 公共会计科目管理").classes("text-sm font-semibold")
            with ui.card_section().classes("py-2 px-3"):
                if AuthService.check_permission(actor, "manage_global_accounts"):
                    with ui.column().classes("gap-2 mt-1"):
                        ac_code = ui.input("科目代码 *", placeholder="如：100201").props("outlined dense").classes("w-full")
                        ac_name = ui.input("科目名称 *", placeholder="如：中国银行基本户").props("outlined dense").classes("w-full")
                        ac_cat = ui.select(options=["资产", "负债", "权益", "收入", "费用"], label="科目类别", value="资产").props("outlined dense").classes("w-full")

                        def _do_add_acct():
                            """提交新增公共会计科目表单并在完成后恢复按钮状态。"""
                            add_btn.props("loading")
                            try:
                                do_add_account((ac_code.value or "").strip(), (ac_name.value or "").strip(), ac_cat.value)
                            finally:
                                add_btn.props(remove="loading")

                        add_btn = ui.button("➕ 添加科目", color="primary", on_click=_do_add_acct).props("dense").classes("w-full")
                else:
                    ui.label("🔒 公共会计科目表由平台全局管理员统一维护").classes("text-sm font-medium")
                    ui.label("当前企业管理员可正常查阅并在本账套凭证中使用现有会计科目，但不可新增或变更全局共享科目。").classes("text-xs mt-1").style("color:var(--c-text-muted)")

    def _render_system_panel():
        """按需渲染公司信息、凭证字设置与用户权限管理面板。"""
        with ui.card().classes("w-full"):
            with ui.card_section().classes("py-2 px-3 border-b border-grey-1"):
                ui.label("🏢 公司信息").classes("text-sm font-semibold")
            with ui.card_section().classes("py-2 px-3"):
                with ui.row().classes("gap-2 w-full flex-wrap"):
                    co_name = ui.input("公司名称 *", value=current_ledger.get("company", "") or "").props("dense outlined").classes("flex-1 min-w-[180px]")
                    co_tax = ui.input("纳税人识别号", value=ledger_meta.get("tax_no", "")).props("dense outlined").classes("flex-1 min-w-[180px]")
                with ui.row().classes("gap-2 mt-2 w-full flex-wrap"):
                    co_addr = ui.input("公司地址", value=ledger_meta.get("address", "")).props("dense outlined").classes("flex-1 min-w-[180px]")
                    co_phone = ui.input("联系电话", value=ledger_meta.get("phone", "")).props("dense outlined").classes("flex-1 min-w-[180px]")

                def _save_company():
                    """校验权限并持久化保存当前账套的公司基础信息。"""
                    cur_actor = _require_settings_actor("manage_settings")
                    safe_lid = _allowed_ledger_id_for_actor(cur_actor, lid)
                    if cur_actor is None or safe_lid is None:
                        show_toast("⛔ 无权修改该公司信息", "error")
                        return
                    cname = (co_name.value or "").strip()
                    if not cname:
                        show_toast("公司名称不能为空", "warning")
                        return
                    save_co_btn.props("loading")
                    try:
                        updated_meta = dict(ledger_meta)
                        updated_meta["tax_no"] = (co_tax.value or "").strip()
                        updated_meta["address"] = (co_addr.value or "").strip()
                        updated_meta["phone"] = (co_phone.value or "").strip()
                        LedgerService.update(
                            safe_lid,
                            company=cname,
                            settings=json.dumps(updated_meta, ensure_ascii=False),
                        )
                        show_toast("✅ 公司信息已保存到当前账套", "success")
                        refresh_main()
                    except Exception as e:
                        show_toast(friendly_error(e, "保存公司与账套设置"), "error")
                    finally:
                        save_co_btn.props(remove="loading")

                save_co_btn = ui.button("💾 保存公司信息", color="primary", on_click=_save_company).props("dense").classes("mt-2")

        # 凭证字设置
        with ui.card().classes("w-full mt-3"):
            with ui.card_section().classes("py-2 px-3 border-b border-grey-1"):
                ui.label("📝 凭证字设置").classes("text-sm font-semibold")
            with ui.card_section().classes("py-2 px-3"):
                cols_vt = [
                    {"name": "vt", "label": "凭证字", "field": "vt", "align": "center", "headerClasses": "table-header-cell"},
                    {"name": "prefix", "label": "前缀", "field": "prefix", "align": "center", "headerClasses": "table-header-cell"},
                    {"name": "no", "label": "当前编号", "field": "no", "align": "right", "classes": "tabular-nums", "headerClasses": "table-header-cell"},
                ]
                rows_vt = [
                    {"vt": "记账凭证", "prefix": "记", "no": "0001"},
                    {"vt": "收款凭证", "prefix": "收", "no": "0001"},
                    {"vt": "付款凭证", "prefix": "付", "no": "0001"},
                ]
                ui.table(columns=cols_vt, rows=rows_vt, row_key="vt", pagination=False).classes("w-full text-sm")

        # 用户与权限
        with ui.card().classes("w-full mt-3"):
            with ui.card_section().classes("py-2 px-3 border-b border-grey-1"):
                ui.label("👥 用户与权限").classes("text-sm font-semibold")
            with ui.card_section().classes("py-2 px-3"):
                role_labels = {
                    "admin": "管理员",
                    "tenant_admin": "企业管理员",
                    "accountant": "制单人",
                    "reviewer": "审核人",
                    "poster": "过账人",
                    "viewer": "查看者",
                }
                users = AuthService.get_all() if is_admin else AuthService.get_all(ledger_id=lid)
                user_cols = [
                    {"name": "username", "label": "用户名", "field": "username", "align": "left", "headerClasses": "table-header-cell text-uppercase"},
                    {"name": "role", "label": "角色", "field": "role", "align": "center", "headerClasses": "table-header-cell text-uppercase"},
                    {"name": "status", "label": "状态", "field": "is_active", "align": "center", "headerClasses": "table-header-cell text-uppercase"},
                    {"name": "created", "label": "创建时间", "field": "created_at", "align": "center", "headerClasses": "table-header-cell text-uppercase"},
                ]
                user_rows = [{**u, "role": role_labels.get(u["role"], u["role"]),
                              "status": "启用" if u["is_active"] else "禁用"} for u in (users or [])]
                ui.table(columns=user_cols, rows=user_rows, row_key="id", pagination=False).classes("w-full text-sm")
                with ui.row().classes("gap-1 mt-2"):
                    if AuthService.check_permission(actor, "manage_users"):
                        ui.button("➕ 添加用户", color="primary", on_click=lambda: show_add_user_dialog(lid)).props("dense")
                    ui.button("🔄 刷新", on_click=refresh_main).props("dense outline")

    def _render_audit_panel():
        """按需渲染审计日志面板。"""
        from app.pages.audit_log import render_audit_log
        render_audit_log()

    from app.pages.hubs import bind_lazy_tab_panels

    with ui.card().classes("w-full"):
        with ui.card_section().classes("py-2.5 px-4 border-b border-grey-2"):
            ui.label("⚙️ 系统设置与治理中心").classes("text-base font-bold")

        # ── 5 合 1 Tab 导航（按需单面板懒渲染，合并原独立审计日志与关于页） ──
        with ui.tabs(
            value=active_tab,
        ).props("inline-label outside-arrows mobile-arrows align=left").classes("w-full reports-tabs") as tabs:
            ui.tab("ledger", label="账套与期初", icon="folder").props("no-caps")
            ui.tab("account", label="科目管理", icon="list").props("no-caps")
            ui.tab("system", label="公司与权限", icon="settings").props("no-caps")
            ui.tab("audit", label="审计日志", icon="fact_check").props("no-caps")
            ui.tab("about", label="关于系统", icon="info").props("no-caps")

        def _on_settings_tab_switch(key: str):
            """记录系统设置中心激活子页签并同步浏览器地址栏 subtab 参数。"""
            from app.components import ui_helpers as _ui_helpers
            state._hub_tabs["settings"] = key
            sync_sub = getattr(_ui_helpers, "sync_url_subtab", None)
            if callable(sync_sub):
                sync_sub("settings", key, replace=True)

        bind_lazy_tab_panels(
            tabs,
            active_tab,
            {
                "ledger": _render_ledger_panel,
                "account": _render_account_panel,
                "system": _render_system_panel,
                "audit": _render_audit_panel,
                "about": render_about,
            },
            panels_classes="w-full reports-tab-panels",
            panel_classes="",
            on_switch=_on_settings_tab_switch,
        )


def show_add_user_dialog(ledger_id):
    """添加用户对话框（按执行者权限裁剪可授予角色）"""
    actor = _require_settings_actor("manage_users")
    if actor is None:
        show_toast("⛔ 无权添加用户", "error")
        return
    role_options = (
        {"admin": "管理员", "tenant_admin": "企业管理员", "accountant": "制单人", "reviewer": "审核人", "poster": "过账人", "viewer": "查看者"}
        if _is_global_admin(actor)
        else {"accountant": "制单人", "reviewer": "审核人", "poster": "过账人", "viewer": "查看者"}
    )
    d = ui.dialog()
    with d, ui.card().classes("w-96 max-w-[95vw]"):
        with ui.card_section():
            ui.label("➕ 添加用户").classes("text-lg font-bold")
        with ui.card_section().classes("gap-2"):
            username = ui.input("用户名").props("outlined dense").classes("w-full")
            password = ui.input("密码", password=True).props("outlined dense").classes("w-full")
            role_sel = ui.select(
                options=role_options,
                label="角色", value="accountant"
            ).props("outlined dense").classes("w-full")
        with ui.card_section():
            with ui.row().classes("justify-end gap-2"):
                ui.button("取消", on_click=d.close)
                ui.button("✅ 创建", color="primary", on_click=lambda: _do_add_user(d, username.value, password.value, role_sel.value, ledger_id))
    d.open()


def _do_add_user(d, username, password, role, ledger_id):
    """校验管理权限后创建新的系统登录账号。"""
    actor = _require_settings_actor("manage_users")
    if actor is None:
        show_toast("⛔ 无权创建用户：仅管理员或企业管理员可操作", "error")
        return
    clean_user = (username or "").strip()
    clean_pwd = password or ""
    if len(clean_user) < 2:
        show_toast("用户名至少需要 2 个字符", "warning")
        return
    if len(clean_pwd) < 6:
        show_toast("密码长度至少需要 6 位", "warning")
        return
    try:
        AuthService.create_for_actor(actor, clean_user, clean_pwd, role=role, ledger_id=ledger_id)
        show_toast(f"✅ 用户 {clean_user} 创建成功", "success")
        d.close()
        refresh_main()
    except Exception as e:
        show_toast(friendly_error(e, "创建用户账号"), "error")


def show_new_ledger_dialog():
    """校验全局管理员权限后弹出新建账套对话框。"""
    if _require_settings_actor("manage_ledger") is None:
        show_toast("⛔ 仅全局管理员可新建账套", "error")
        return
    d = ui.dialog()
    with d, ui.card().classes("w-96 max-w-[95vw]"):
        with ui.card_section():
            ui.label("📁 新建账套").classes("text-lg font-bold")
        with ui.card_section():
            name_input = ui.input("账套名称", placeholder="例：2026年度账套").props("outlined").classes("w-full")
            company_input = ui.input("公司名称", placeholder="例：XX科技有限公司").props("outlined").classes("w-full")
        with ui.card_section():
            with ui.row().classes("justify-end gap-2"):
                ui.button("取消", on_click=d.close)
                ui.button("创建", color="primary", on_click=lambda: do_create_ledger(d, name_input.value, company_input.value))
    d.open()


def do_create_ledger(d, name, company):
    """校验权限与账套名称后创建新账套，并同步刷新顶栏与手机端账套选择器。"""
    from app.components import ui_helpers as _ui_helpers
    if _require_settings_actor("manage_ledger") is None:
        show_toast("⛔ 仅全局管理员可新建账套", "error")
        return
    clean_name = (name or "").strip()
    if not clean_name:
        show_toast("请输入账套名称", "warning")
        return
    try:
        lid = LedgerService.create(clean_name, (company or "").strip() or "默认公司")
        state.selected_ledger_id = lid
        show_toast(f"✅ 账套 {clean_name} 创建成功", "success")
        d.close()
        refresher = getattr(_ui_helpers, "refresh_ledger_selector", None)
        if callable(refresher):
            refresher(select_ledger_id=lid)
        refresh_main()
    except Exception as e:
        show_toast(friendly_error(e, "创建账套"), "error")


def do_set_opening_balance(lid, code, year, month, balance):
    """校验账套权限后保存指定科目的期初余额。"""
    actor = _require_settings_actor("manage_settings")
    safe_lid = _allowed_ledger_id_for_actor(actor, lid)
    if actor is None or safe_lid is None:
        show_toast("⛔ 无权修改该账套期初余额", "error")
        return
    _bal = balance if balance is not None else 0
    LedgerService.set_opening_balance(safe_lid, code, year, month, _bal)
    state._dashboard_cache = None
    acct_name = next((a["name"] for a in AccountService.get_all(safe_lid) if a["code"] == code), code)
    show_toast(f"✅ {acct_name} 期初余额已设置：¥{_bal:,.2f}", "success")
    refresh_main()


def do_add_account(code, name, category):
    """校验全局管理员权限后向公共科目表新增会计科目。"""
    actor = _require_settings_actor("manage_global_accounts")
    if actor is None or not _is_global_admin(actor):
        show_toast("⛔ 仅全局管理员可新增公共会计科目", "error")
        return
    safe_lid = _allowed_ledger_id_for_actor(actor, state.selected_ledger_id)
    if not code or not name:
        show_toast("请填写科目代码和名称", "warning")
        return
    try:
        AccountService.add(safe_lid, code, name, category)
        show_toast(f"✅ 科目 {code} {name} 添加成功", "success")
        refresh_main()
    except Exception as e:
        show_toast(friendly_error(e, "新增会计科目"), "error")


def render_about():
    """关于页面 — 版本信息与开发日志"""
    with ui.card().classes("w-full"):
        with ui.card_section().classes("py-2.5 px-4 border-b border-grey-2"):
            ui.label("ℹ️ 关于").classes("text-base font-bold")

        with ui.card_section().classes("py-3 px-4"):
            with ui.row().classes("items-center gap-3"):
                ui.icon("account_balance", size="xl").style("color:var(--c-primary)")
                with ui.column().classes("gap-0"):
                    ui.label(BRAND_NAME).classes("text-lg font-bold")
                    ui.label(f"{VERSION_NAME} (v{VERSION})").classes("text-sm font-mono").style("color:var(--c-text-muted)")

            ui.separator().classes("my-3")

            with ui.column().classes("gap-1"):
                ui.label("📋 开发日志").classes("text-sm font-semibold")
                ui.label("V2.1: Nivo 品牌统一 · 会计与客户自助统一入口 · 多租户注册与生产级安全加固").classes("text-xs font-medium")
                ui.label("Week 5: UI 精美修改 + CSS 动画").classes("text-xs").style("color:var(--c-text-muted)")
                ui.label("Week 4: 固定资产 CRUD").classes("text-xs").style("color:var(--c-text-muted)")
                ui.label("Week 3: 消除 database_v3 直接依赖").classes("text-xs").style("color:var(--c-text-muted)")
                ui.label("Week 2: Repository + Service 层迁移").classes("text-xs").style("color:var(--c-text-muted)")
                ui.label("Week 1: SQLAlchemy ORM 模型层（32 表）").classes("text-xs").style("color:var(--c-text-muted)")

            ui.separator().classes("my-3")

            with ui.column().classes("gap-1"):
                ui.label("🔧 技术栈").classes("text-sm font-semibold")
                ui.label("Python / NiceGUI / FastAPI / SQLAlchemy / SQLite").classes("text-xs").style("color:var(--c-text-muted)")
