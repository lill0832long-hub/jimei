"""系统设置 — 按角色动态裁剪的账套与企业 / 科目管理 / 成员与多账套权限 / AI 规则 / 审计日志 / 关于系统"""
import json
from nicegui import ui
from app.components.state import state
from app.components import ui_helpers as _ui_helpers
from app.components.ui_helpers import show_toast, refresh_main, resolve_active_ledger_id, navigate
from app.services.ledger_service import LedgerService
from app.services.account_service import AccountService
from app.services.auth_service import (
    AuthService,
    ROLE_ADMIN,
    ROLE_BOSS,
    ROLE_TENANT_ADMIN,
    ROLE_FINANCE_MANAGER,
    ROLE_ACCOUNTANT_CASHIER,
    ROLE_VIEWER,
    ROLE_LABELS,
    ROLE_DESCRIPTIONS,
    ACCOUNT_MODE_LABELS,
)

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


def _require_settings_actor(permission: str = "manage_settings", ledger_id=None):
    """校验当前操作者在目标账套下是否具备指定系统设置权限。"""
    actor = _current_actor()
    if not actor or not AuthService.check_permission(actor, permission, ledger_id=ledger_id):
        return None
    return actor


def _is_global_admin(actor) -> bool:
    """判断给定操作者是否为平台全局管理员。"""
    return bool(actor and actor.get("role") == ROLE_ADMIN)


def _allowed_ledger_id_for_actor(actor, requested_lid=None):
    """按操作者多账套授权范围解析其有权访问的目标账套 ID。"""
    if not actor:
        return None
    if _is_global_admin(actor):
        return requested_lid if requested_lid is not None else state.selected_ledger_id
    target = requested_lid if requested_lid is not None else state.selected_ledger_id
    if target is not None and AuthService.can_access_ledger(actor, int(target)):
        return int(target)
    auth_ids = AuthService.get_authorized_ledger_ids(actor)
    if requested_lid is not None:
        return int(requested_lid) if int(requested_lid) in auth_ids else None
    return int(auth_ids[0]) if auth_ids else None


def _get_self_approval_flag(ledger_id: int, ledger_meta: dict) -> bool:
    """安全读取指定账套的「小微单人自审模式」开关状态。"""
    getter = getattr(LedgerService, "get_self_approval_mode", None)
    if callable(getter):
        try:
            return bool(getter(ledger_id))
        except Exception:
            pass
    return bool(ledger_meta.get("allow_self_approval", False))


def render_settings():
    """渲染系统设置与企业治理中心，按角色（管理员/老板/全能企业主/财务主管）精准裁剪页签与权限操作。"""
    hub_tabs = getattr(state, "_hub_tabs", None)
    if hub_tabs is None:
        state._hub_tabs = {}
        hub_tabs = state._hub_tabs
    active_tab = hub_tabs.get("settings", "ledger")

    lid = resolve_active_ledger_id()
    actor = _require_settings_actor("manage_settings", ledger_id=lid)
    if actor is None:
        if active_tab == "about":
            render_about()
            return
        with ui.card().classes("w-full"):
            with ui.card_section().classes("py-6 px-4"):
                ui.label("无权访问系统设置").classes("text-base font-bold text-negative")
                ui.label("仅管理员、企业负责人或财务主管可访问本企业治理设置与审计日志。").classes("text-sm mt-1").style("color:var(--c-text-muted)")
        return

    is_admin = _is_global_admin(actor)
    ledgers = AuthService.get_authorized_ledgers(actor) or []
    if not ledgers and is_admin:
        ledgers = LedgerService.get_all() or []

    if not lid:
        if ledgers:
            lid = int(ledgers[0]["id"])
            state.selected_ledger_id = lid
        else:
            with ui.card().classes("w-full"):
                with ui.card_section().classes("py-4 px-4"):
                    ui.label("当前账号尚未绑定账套，无法访问账套设置").classes("text-warning")
            return

    current_ledger = next((lg for lg in ledgers if int(lg.get("id", 0)) == int(lid)), None) or LedgerService.get_by_id(lid) or {}
    ledger_meta = _parse_ledger_settings(current_ledger)
    eff_role = AuthService.get_effective_role(actor, ledger_id=lid)
    is_boss_only = (eff_role == ROLE_BOSS)
    is_fm = (eff_role == ROLE_FINANCE_MANAGER)

    can_manage_users = AuthService.check_permission(actor, "manage_users", ledger_id=lid)
    can_manage_accounts = AuthService.check_permission(actor, "manage_accounts", ledger_id=lid)
    can_manage_self_approval = AuthService.check_permission(actor, "manage_self_approval", ledger_id=lid)
    can_manage_ai_rules = AuthService.check_permission(actor, "manage_ai_rules", ledger_id=lid)
    can_view_audit = AuthService.check_permission(actor, "view_audit_log", ledger_id=lid)
    can_create_own_ledger = is_admin or (
        str(actor.get("account_mode") or "single") == "multi"
        and AuthService.check_permission(actor, "manage_own_ledgers", ledger_id=lid)
    )

    # 按角色精准组装可见设置页签
    tabs_spec: list[tuple[str, str, str]] = [
        ("ledger", "账套与企业" if is_boss_only else "账套与期初", "folder"),
    ]
    if can_manage_accounts:
        tabs_spec.append(("account", "科目管理", "list_alt"))
    if can_manage_users:
        tabs_spec.append(("system", "成员与权限", "group"))
    if can_manage_ai_rules:
        tabs_spec.append(("ai_rules", "AI 规则", "psychology"))
    if can_view_audit:
        tabs_spec.append(("audit", "审计日志", "fact_check"))
    tabs_spec.append(("about", "关于系统", "info"))

    valid_keys = [k for k, _, _ in tabs_spec]
    if active_tab not in valid_keys:
        active_tab = valid_keys[0]
        hub_tabs["settings"] = active_tab

    def _render_company_card():
        """渲染当前账套公司基础资料与税号编辑卡片。"""
        with ui.card().classes("w-full"):
            with ui.card_section().classes("py-2 px-3 border-b border-grey-1"):
                with ui.row().classes("items-center gap-1.5"):
                    ui.icon("business", size="18px", color="primary")
                    ui.label("企业基础资料").classes("text-sm font-semibold")
            with ui.card_section().classes("py-2 px-3"):
                with ui.row().classes("gap-2 w-full flex-wrap"):
                    co_name = ui.input("公司名称 *", value=current_ledger.get("company", "") or "").props("dense outlined").classes("flex-1 min-w-[180px]")
                    co_tax = ui.input("纳税人识别号", value=ledger_meta.get("tax_no", "")).props("dense outlined").classes("flex-1 min-w-[180px]")
                with ui.row().classes("gap-2 mt-2 w-full flex-wrap"):
                    co_addr = ui.input("公司地址", value=ledger_meta.get("address", "")).props("dense outlined").classes("flex-1 min-w-[180px]")
                    co_phone = ui.input("联系电话", value=ledger_meta.get("phone", "")).props("dense outlined").classes("flex-1 min-w-[180px]")

                co_busy = {"active": False}

                def _save_company():
                    """校验权限并以防连点锁保存当前账套公司基础资料。"""
                    if co_busy["active"]:
                        return
                    cur_actor = _require_settings_actor("manage_settings", ledger_id=lid)
                    safe_lid = _allowed_ledger_id_for_actor(cur_actor, lid)
                    if cur_actor is None or safe_lid is None:
                        show_toast("无权修改该公司信息", "error")
                        return
                    cname = (co_name.value or "").strip()
                    if not cname:
                        show_toast("公司名称不能为空", "warning")
                        return
                    co_busy["active"] = True
                    save_co_btn.disable()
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
                        show_toast("公司信息已保存到当前账套", "success")
                        refresh_main()
                    except Exception as e:
                        show_toast(friendly_error(e, "保存公司与账套设置"), "error")
                    finally:
                        co_busy["active"] = False
                        if not getattr(save_co_btn, "is_deleted", False):
                            save_co_btn.props(remove="loading")
                            save_co_btn.enable()

                save_co_btn = ui.button("保存企业资料", icon="save", color="primary", on_click=_save_company).props("dense no-caps").classes("mt-2")

    def _render_self_approval_card():
        """渲染「小微单人自审模式」内控开关卡片（仅老板/全能企业主/超级管理员可见）。"""
        cur_enabled = _get_self_approval_flag(lid, ledger_meta)
        with ui.card().classes("w-full mt-3"):
            with ui.card_section().classes("py-2 px-3 border-b border-grey-1"):
                with ui.row().classes("items-center justify-between flex-wrap gap-2"):
                    with ui.row().classes("items-center gap-1.5"):
                        ui.icon("verified_user", size="18px", color="primary")
                        ui.label("凭证内控规则 · 小微单人自审模式").classes("text-sm font-semibold")
                    ui.badge(
                        "已开启自审" if cur_enabled else "默认制单≠审核",
                        color="warning" if cur_enabled else "positive",
                    ).props("outline")
            with ui.card_section().classes("py-2.5 px-3"):
                ui.label(
                    "系统默认执行财务内控「制单人不可审核或过账本人凭证」。若为一人兼岗小微企业，可按需开启本账套自审模式（所有变更写入审计日志）。"
                ).classes("text-xs mb-2").style("color:var(--c-text-secondary)")
                sw_busy = {"active": False}

                def _on_toggle_self_approval(e):
                    """调用后端持久化切换当前账套小微单人自审模式并记录审计日志。"""
                    if sw_busy["active"]:
                        return
                    sw_busy["active"] = True
                    target_val = bool(e.value)
                    try:
                        setter = getattr(LedgerService, "set_self_approval_mode", None)
                        if callable(setter):
                            setter(actor, lid, target_val)
                        else:
                            new_meta = dict(ledger_meta)
                            new_meta["allow_self_approval"] = target_val
                            LedgerService.update(lid, settings=json.dumps(new_meta, ensure_ascii=False))
                        show_toast(
                            "已开启本账套「小微单人自审模式」" if target_val else "已恢复默认「制单≠审核」内控规则",
                            "success",
                        )
                        refresh_main()
                    except Exception as exc:
                        show_toast(friendly_error(exc, "切换小微单人自审模式"), "error")
                    finally:
                        sw_busy["active"] = False

                ui.switch(
                    "允许制单人审核/过账本人凭证（小微单人自审）",
                    value=cur_enabled,
                    on_change=_on_toggle_self_approval,
                ).props("color=primary dense")

    def _render_ledger_panel():
        """按需渲染名下授权账套列表、小微自审内控开关及期初余额或企业资料面板。"""
        with ui.element("div").classes("panel-grid-2"):
            # 左侧：名下授权账套清单
            with ui.card():
                with ui.card_section().classes("py-2 px-3 border-b border-grey-1"):
                    with ui.row().classes("w-full items-center justify-between gap-2"):
                        with ui.row().classes("items-center gap-1.5"):
                            ui.icon("folder_shared", size="18px", color="primary")
                            ui.label("名下授权账套" if not is_admin else "平台账套列表").classes("text-sm font-semibold")
                        acc_mode_lbl = ACCOUNT_MODE_LABELS.get(str(actor.get("account_mode") or "single"), "单账套")
                        ui.badge(acc_mode_lbl, color="primary" if actor.get("account_mode") == "multi" else "grey-7").props("outline")
                with ui.card_section().classes("py-2 px-3"):
                    if ledgers:
                        for lg in ledgers:
                            is_cur = int(lg.get("id", 0)) == int(lid)
                            with ui.row().classes("items-center justify-between py-1.5 border-b border-grey-1 gap-2"):
                                with ui.column().classes("gap-0 min-w-0 flex-1"):
                                    with ui.row().classes("items-center gap-1.5 flex-wrap"):
                                        ui.label(lg.get("name", "")).classes("text-sm font-medium")
                                        if is_cur:
                                            ui.badge("当前", color="primary").props("dense")
                                        if lg.get("is_default"):
                                            ui.badge("默认", color="teal").props("outline dense")
                                    ui.label(lg.get("company", "") or "—").classes("text-xs").style("color:var(--c-text-muted)")
                                ui.label(f"ID:{lg.get('id', '')}").classes("text-xs font-mono").style("color:var(--c-text-muted)")
                    else:
                        ui.label("暂无账套").classes("text-sm").style("color:var(--c-text-muted)")

                    if can_create_own_ledger:
                        ui.button(
                            "新增名下账套" if not is_admin else "新建账套",
                            icon="add",
                            color="primary",
                            on_click=lambda: show_new_ledger_dialog(),
                        ).props("dense unelevated no-caps").classes("w-full mt-2")
                    elif not is_admin and str(actor.get("account_mode") or "single") == "single":
                        ui.label("当前为「单账套」模式，如需同时管理多家公司可在注册多账套账号或由管理员开启多账套模式。").classes("text-xs mt-2").style("color:var(--c-text-muted)")

            # 右侧：老板展示企业资料编辑；会计主管/企业主/管理员展示期初余额配置
            if is_boss_only:
                _render_company_card()
            else:
                accounts = AccountService.get_all(lid) or []
                acct_opts = {a["code"]: f"{a['code']} {a['name']}" for a in sorted(accounts, key=lambda x: x.get("code", ""))}
                with ui.card():
                    with ui.card_section().classes("py-2 px-3 border-b border-grey-1"):
                        with ui.row().classes("items-center gap-1.5"):
                            ui.icon("account_balance_wallet", size="18px", color="primary")
                            ui.label("期初余额").classes("text-sm font-semibold")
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

                            ob_busy = {"active": False}

                            def _save_opening():
                                """校验科目与会计期间并以防连点锁保存当前账套的科目期初余额。"""
                                if ob_busy["active"]:
                                    return
                                code_val = (ob_code.value or "").strip()
                                if not code_val:
                                    show_toast("请选择会计科目", "warning")
                                    return
                                ob_busy["active"] = True
                                ob_btn.disable()
                                try:
                                    _year = int(ob_year.value) if ob_year.value is not None else state.selected_year
                                    _month = int(ob_month.value) if ob_month.value is not None else state.selected_month
                                    if not (2000 <= _year <= 2099) or not (1 <= _month <= 12):
                                        show_toast("年份须在 2000–2099，月份须在 1–12", "warning")
                                        return
                                    do_set_opening_balance(lid, code_val, _year, _month, float(ob_balance.value or 0))
                                except (ValueError, TypeError) as e:
                                    show_toast(friendly_error(e, "保存期初余额"), "error")
                                finally:
                                    ob_busy["active"] = False
                                    if not getattr(ob_btn, "is_deleted", False):
                                        ob_btn.enable()

                            ob_btn = ui.button("保存期初余额", icon="save", color="positive", on_click=_save_opening).props("dense unelevated no-caps").classes("w-full")

        if can_manage_self_approval:
            _render_self_approval_card()
        if not is_boss_only and not can_manage_users:
            with ui.column().classes("w-full mt-3"):
                _render_company_card()

    def _render_account_panel():
        """按需渲染公共会计科目管理面板。"""
        with ui.card().classes("w-full"):
            with ui.card_section().classes("py-2 px-3 border-b border-grey-1"):
                with ui.row().classes("items-center gap-1.5"):
                    ui.icon("list_alt", size="18px", color="primary")
                    ui.label("公共会计科目管理").classes("text-sm font-semibold")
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
                                if not getattr(add_btn, "is_deleted", False):
                                    add_btn.props(remove="loading")

                        add_btn = ui.button("添加科目", icon="add", color="primary", on_click=_do_add_acct).props("dense no-caps").classes("w-full")
                else:
                    ui.label("公共会计科目表由平台超级管理员统一维护").classes("text-sm font-medium")
                    ui.label("当前账套财务主管与企业负责人可正常查阅并在本账套凭证中使用全部标准科目，如需调整期初余额请前往「账套与期初」页签。").classes("text-xs mt-1").style("color:var(--c-text-muted)")

    def _render_system_panel():
        """渲染成员管理、多账套授权、停用与一键重置密码面板（以及企业基础资料卡）。"""
        if not is_boss_only:
            _render_company_card()

        ledger_name_map = {int(lg["id"]): lg.get("name") or f"账套#{lg['id']}" for lg in ledgers if lg.get("id")}
        is_multi_scope = is_admin or str(actor.get("account_mode") or "single") == "multi" or len(ledgers) > 1
        members = AuthService.get_members_for_actor(actor, ledger_id=None if is_multi_scope else lid) or []

        with ui.card().classes("w-full mt-3" if not is_boss_only else "w-full"):
            with ui.card_section().classes("py-2.5 px-3 border-b border-grey-1"):
                with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                    with ui.row().classes("items-center gap-1.5"):
                        ui.icon("groups", size="20px", color="primary")
                        ui.label("成员与多账套权限管理").classes("text-sm font-semibold")
                        ui.badge(f"共 {len(members)} 人", color="grey-7").props("outline")
                    with ui.row().classes("items-center gap-2"):
                        if can_manage_users:
                            ui.button(
                                "新增成员",
                                icon="person_add",
                                color="primary",
                                on_click=lambda: show_add_user_dialog(lid, ledgers=ledgers),
                            ).props("dense unelevated no-caps")
                        ui.button("刷新", icon="refresh", on_click=refresh_main).props("dense outline no-caps")

            with ui.card_section().classes("py-2 px-3 gap-2"):
                if not members:
                    ui.label("暂无团队成员，点击右上角「新增成员」邀请财务主管、会计·出纳或只读顾问加入。").classes("text-xs py-4 text-center").style("color:var(--c-text-muted)")
                else:
                    actor_id = int(actor.get("id") or 0)
                    for m in members:
                        m_id = int(m.get("id") or 0)
                        m_role = str(m.get("role") or ROLE_VIEWER)
                        m_role_lbl = AuthService.get_role_label(m_role)
                        m_mode = str(m.get("account_mode") or "single")
                        m_mode_lbl = ACCOUNT_MODE_LABELS.get(m_mode, "单账套")
                        m_active = bool(m.get("is_active", True))
                        bindings = m.get("ledger_bindings") or []
                        if not bindings and m.get("ledger_id"):
                            bindings = [{"ledger_id": int(m["ledger_id"]), "is_default": True}]
                        m_lids = [int(b["ledger_id"]) for b in bindings if b.get("ledger_id")]
                        can_edit_row = can_manage_users and m_id != actor_id and (
                            is_admin or m_role not in (ROLE_ADMIN, ROLE_BOSS, ROLE_TENANT_ADMIN)
                        )

                        with ui.element("div").classes("w-full p-2.5 rounded-lg mb-2").style(
                            "border:1px solid var(--c-border-light);background:#FFFFFF;"
                        ):
                            with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                                with ui.column().classes("gap-1 min-w-0 flex-1"):
                                    with ui.row().classes("items-center gap-1.5 flex-wrap"):
                                        ui.label(m.get("username") or "—").classes("text-sm font-bold")
                                        if m.get("display_name"):
                                            ui.label(f"({m['display_name']})").classes("text-xs").style("color:var(--c-text-secondary)")
                                        ui.badge(m_role_lbl, color="primary" if m_role in (ROLE_ADMIN, ROLE_BOSS, ROLE_TENANT_ADMIN) else "blue-8")
                                        ui.badge(m_mode_lbl, color="teal" if m_mode == "multi" else "grey-7").props("outline")
                                        ui.badge("启用" if m_active else "已停用", color="positive" if m_active else "negative").props("outline")
                                    with ui.row().classes("items-center gap-1 flex-wrap"):
                                        ui.label("授权账套：").classes("text-xs").style("color:var(--c-text-muted)")
                                        if m_role == ROLE_ADMIN:
                                            ui.badge("全平台账套", color="deep-purple").props("outline dense")
                                        elif m_lids:
                                            for blid in m_lids[:6]:
                                                bname = ledger_name_map.get(blid) or f"账套 #{blid}"
                                                ui.badge(bname, color="grey-8").props("outline dense")
                                            if len(m_lids) > 6:
                                                ui.label(f"+{len(m_lids) - 6} 套").classes("text-xs text-grey-6")
                                        else:
                                            ui.label("未绑定账套").classes("text-xs text-warning")
                                with ui.row().classes("items-center gap-1 flex-wrap"):
                                    if can_edit_row:
                                        ui.button(
                                            "权限与账套",
                                            icon="edit",
                                            color="primary",
                                            on_click=lambda mem=m: _show_edit_member_dialog(actor, mem, ledgers),
                                        ).props("flat dense no-caps size=sm")
                                        ui.button(
                                            "重置密码",
                                            icon="vpn_key",
                                            color="secondary",
                                            on_click=lambda mem=m: _show_reset_member_pwd_dialog(actor, mem),
                                        ).props("flat dense no-caps size=sm")
                                        ui.button(
                                            "停用" if m_active else "启用",
                                            icon="block" if m_active else "check_circle",
                                            color="negative" if m_active else "positive",
                                            on_click=lambda mem=m, nxt=(not m_active): _toggle_member_active(actor, mem, nxt),
                                        ).props("flat dense no-caps size=sm")
                                    elif m_id == actor_id:
                                        ui.label("当前登录账号").classes("text-xs px-2").style("color:var(--c-text-muted)")

    def _render_ai_rules_panel():
        """按需渲染本账套 AI 规则与 Few-Shot 记忆治理面板（限管理员/全能企业主/财务主管）。"""
        from app.repository.ai_repository import invalidate_learned_memory, learn_from_posted_vouchers
        with ui.card().classes("w-full"):
            with ui.card_section().classes("py-2.5 px-3 border-b border-grey-1"):
                with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                    with ui.row().classes("items-center gap-1.5"):
                        ui.icon("psychology", size="20px", color="primary")
                        ui.label("本账套 AI 记账规则与知识库治理").classes("text-sm font-semibold")
                    ui.button("前往 AI 副驾驶", icon="smart_toy", color="primary", on_click=lambda: navigate("ai_assistant")).props("dense outline no-caps")
            with ui.card_section().classes("py-3 px-3 gap-2"):
                try:
                    mem = learn_from_posted_vouchers(lid, 500) or {}
                except Exception:
                    mem = {}
                ui.label(
                    f"已学习本账套 {int(mem.get('vouchers_scanned') or 0)} 笔历史过账凭证，提炼 {int(mem.get('patterns_learned') or 0)} 条往来/摘要→科目映射规则。"
                ).classes("text-sm")
                ui.label("重建记忆将重新扫描当前账套过账凭证并更新 AI 副驾驶智能分录推荐权重。").classes("text-xs").style("color:var(--c-text-muted)")

                def _rebuild_ai_mem():
                    """清理并重建当前账套 Few-Shot AI 学习规则缓存。"""
                    try:
                        invalidate_learned_memory(lid)
                        fresh = learn_from_posted_vouchers(lid, 500) or {}
                        show_toast(
                            f"AI 规则记忆已重建：扫描 {int(fresh.get('vouchers_scanned') or 0)} 笔，习得 {int(fresh.get('patterns_learned') or 0)} 条习惯",
                            "success",
                        )
                        refresh_main()
                    except Exception as exc:
                        show_toast(friendly_error(exc, "重建 AI 学习规则"), "error")

                ui.button("立即重建 AI 学习记忆", icon="refresh", color="primary", on_click=_rebuild_ai_mem).props("dense unelevated no-caps")

    def _render_audit_panel():
        """按需渲染审计日志面板。"""
        from app.pages.audit_log import render_audit_log
        render_audit_log()

    from app.pages.hubs import bind_lazy_tab_panels

    with ui.card().classes("w-full"):
        with ui.card_section().classes("py-2.5 px-4 border-b border-grey-2"):
            with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                with ui.row().classes("items-center gap-2"):
                    ui.icon("settings", size="22px", color="primary")
                    ui.label("系统设置与治理中心").classes("text-base font-bold")
                ui.badge(f"当前身份：{AuthService.get_role_label(eff_role)}", color="primary").props("outline")

        with ui.tabs(
            value=active_tab,
        ).props("inline-label outside-arrows mobile-arrows align=left").classes("w-full reports-tabs") as tabs:
            for tkey, tlabel, ticon in tabs_spec:
                ui.tab(tkey, label=tlabel, icon=ticon).props("no-caps")

        def _on_settings_tab_switch(key: str):
            """记录系统设置中心激活子页签并同步浏览器地址栏 subtab 参数。"""
            state._hub_tabs["settings"] = key
            sync_sub = getattr(_ui_helpers, "sync_url_subtab", None)
            if callable(sync_sub):
                sync_sub("settings", key, replace=True)

        full_render_map = {
            "ledger": _render_ledger_panel,
            "account": _render_account_panel,
            "system": _render_system_panel,
            "ai_rules": _render_ai_rules_panel,
            "audit": _render_audit_panel,
            "about": render_about,
        }
        panel_map = {k: full_render_map[k] for k in valid_keys}
        bind_lazy_tab_panels(
            tabs,
            active_tab,
            panel_map,
            panels_classes="w-full reports-tab-panels",
            panel_classes="",
            on_switch=_on_settings_tab_switch,
        )


def _toggle_member_active(actor: dict, member: dict, next_active: bool):
    """切换目标成员启用或停用状态（停用时递增 token_version 即刻踢下线）。"""
    try:
        AuthService.update_user_member(actor, int(member["id"]), is_active=next_active)
        show_toast(
            f"已{'启用' if next_active else '停用'}成员「{member.get('username')}」",
            "success" if next_active else "warning",
        )
        refresh_main()
    except Exception as exc:
        show_toast(friendly_error(exc, "更新成员状态"), "error")


def _show_reset_member_pwd_dialog(actor: dict, member: dict):
    """弹出为指定团队成员一键重置登录密码的对话框（重置后强制旧会话下线）。"""
    d = ui.dialog()
    busy = {"active": False}
    with d, ui.card().classes("w-[420px] max-w-[95vw]"):
        with ui.card_section():
            ui.label(f"重置密码 · {member.get('username')}").classes("text-base font-bold")
            ui.label("重置后该成员的已有登录会话将立即失效，需使用新密码重新登录。").classes("text-xs mt-1").style("color:var(--c-text-muted)")
        with ui.card_section().classes("pt-0 gap-2"):
            pwd1 = ui.input("新密码（至少 6 位）*", password=True, password_toggle_button=True).props("outlined dense").classes("w-full")
            pwd2 = ui.input("确认新密码 *", password=True, password_toggle_button=True).props("outlined dense").classes("w-full")

        def _do_reset():
            """校验新密码并以防连点锁执行成员密码重置。"""
            if busy["active"]:
                return
            p1 = pwd1.value or ""
            if len(p1) < 6:
                show_toast("新密码长度至少需要 6 位", "warning")
                return
            if p1 != (pwd2.value or ""):
                show_toast("两次输入的新密码不一致", "warning")
                return
            busy["active"] = True
            btn.disable()
            ok = False
            try:
                AuthService.update_user_member(actor, int(member["id"]), reset_password=p1)
                show_toast(f"已重置「{member.get('username')}」密码并使其旧会话失效", "success")
                d.close()
                refresh_main()
                ok = True
            except Exception as exc:
                show_toast(friendly_error(exc, "重置成员密码"), "error")
            finally:
                if not ok:
                    busy["active"] = False
                    if not getattr(btn, "is_deleted", False):
                        btn.enable()

        with ui.card_section().classes("row justify-end gap-2 pt-0"):
            ui.button("取消", on_click=d.close).props("flat no-caps")
            btn = ui.button("确认重置", icon="vpn_key", color="primary", on_click=_do_reset).props("no-caps")
    d.open()


def _show_edit_member_dialog(actor: dict, member: dict, ledgers: list[dict]):
    """弹出编辑团队成员角色与多账套授权勾选对话框。"""
    is_admin = _is_global_admin(actor)
    role_options = (
        {
            ROLE_ADMIN: "超级管理员",
            ROLE_BOSS: "老板 / 企业负责人",
            ROLE_TENANT_ADMIN: "老板兼全能财务",
            ROLE_FINANCE_MANAGER: "财务主管 / 主办会计",
            ROLE_ACCOUNTANT_CASHIER: "记账会计 · 出纳一体",
            ROLE_VIEWER: "只读顾问",
        }
        if is_admin
        else {
            ROLE_FINANCE_MANAGER: "财务主管 / 主办会计",
            ROLE_ACCOUNTANT_CASHIER: "记账会计 · 出纳一体",
            ROLE_VIEWER: "只读顾问",
        }
    )
    cur_role = str(member.get("role") or ROLE_ACCOUNTANT_CASHIER)
    if cur_role == "accountant":
        cur_role = ROLE_ACCOUNTANT_CASHIER
    if cur_role not in role_options:
        role_options[cur_role] = AuthService.get_role_label(cur_role)

    bindings = member.get("ledger_bindings") or []
    cur_lids = {int(b["ledger_id"]) for b in bindings if b.get("ledger_id")}
    if not cur_lids and member.get("ledger_id"):
        cur_lids.add(int(member["ledger_id"]))

    d = ui.dialog()
    busy = {"active": False}
    cb_map: dict[int, ui.checkbox] = {}
    with d, ui.card().classes("w-[480px] max-w-[95vw] max-h-[90vh] overflow-y-auto"):
        with ui.card_section():
            ui.label(f"编辑成员权限 · {member.get('username')}").classes("text-base font-bold")
            ui.label("调整角色或授权账套后将立即生效并刷新成员会话权限。").classes("text-xs mt-1").style("color:var(--c-text-muted)")
        with ui.card_section().classes("pt-0 gap-2.5"):
            role_sel = ui.select(options=role_options, value=cur_role, label="成员角色 *").props("outlined dense").classes("w-full")
            desc_lbl = ui.label(ROLE_DESCRIPTIONS.get(cur_role, "")).classes("text-xs").style("color:var(--c-text-secondary)")
            role_sel.on_value_change(lambda e: setattr(desc_lbl, "text", ROLE_DESCRIPTIONS.get(e.value or "", "")))

            ui.label("授权可访问账套（可单选或多选）*").classes("text-xs font-semibold text-grey-8 mt-1")
            with ui.column().classes("w-full gap-1 p-2 rounded-lg").style("border:1px solid var(--c-border-light);background:#F8FAFC;max-height:200px;overflow-y:auto;"):
                for lg in ledgers:
                    lg_id = int(lg["id"])
                    cb_map[lg_id] = ui.checkbox(
                        f"{lg.get('name', '')}（{lg.get('company', '') or 'ID ' + str(lg_id)}）",
                        value=(lg_id in cur_lids),
                    ).props("dense")

        def _do_save_member():
            """提交更新成员角色、账号单/多账套模式与多账套授权列表。"""
            if busy["active"]:
                return
            sel_lids = [lid_k for lid_k, cb in cb_map.items() if cb.value]
            chosen_role = role_sel.value or cur_role
            if chosen_role != ROLE_ADMIN and not sel_lids:
                show_toast("请至少为该成员勾选 1 套授权账套", "warning")
                return
            busy["active"] = True
            save_btn.disable()
            ok = False
            try:
                acc_mode = "multi" if len(sel_lids) > 1 else "single"
                AuthService.update_user_member(
                    actor,
                    int(member["id"]),
                    role=chosen_role,
                    ledger_ids=sel_lids if chosen_role != ROLE_ADMIN else None,
                    account_mode=acc_mode,
                )
                show_toast(f"成员「{member.get('username')}」权限与授权账套已更新", "success")
                d.close()
                refresh_main()
                ok = True
            except Exception as exc:
                show_toast(friendly_error(exc, "更新成员权限"), "error")
            finally:
                if not ok:
                    busy["active"] = False
                    if not getattr(save_btn, "is_deleted", False):
                        save_btn.enable()

        with ui.card_section().classes("row justify-end gap-2 pt-0"):
            ui.button("取消", on_click=d.close).props("flat no-caps")
            save_btn = ui.button("保存权限", icon="save", color="primary", on_click=_do_save_member).props("no-caps")
    d.open()


def show_add_user_dialog(ledger_id, ledgers=None):
    """新增成员对话框（按执行者权限裁剪角色并支持多账套多选授权）。"""
    actor = _require_settings_actor("manage_users", ledger_id=ledger_id)
    if actor is None:
        show_toast("无权添加成员", "error")
        return
    is_admin = _is_global_admin(actor)
    avail_ledgers = ledgers if ledgers is not None else (AuthService.get_authorized_ledgers(actor) or [])
    role_options = (
        {
            ROLE_ADMIN: "超级管理员",
            ROLE_BOSS: "老板 / 企业负责人",
            ROLE_TENANT_ADMIN: "老板兼全能财务",
            ROLE_FINANCE_MANAGER: "财务主管 / 主办会计",
            ROLE_ACCOUNTANT_CASHIER: "记账会计 · 出纳一体",
            ROLE_VIEWER: "只读顾问",
        }
        if is_admin
        else {
            ROLE_FINANCE_MANAGER: "财务主管 / 主办会计",
            ROLE_ACCOUNTANT_CASHIER: "记账会计 · 出纳一体",
            ROLE_VIEWER: "只读顾问",
        }
    )
    d = ui.dialog()
    busy = {"active": False}
    cb_map: dict[int, ui.checkbox] = {}
    with d, ui.card().classes("w-[480px] max-w-[95vw] max-h-[90vh] overflow-y-auto"):
        with ui.card_section():
            ui.label("新增团队成员").classes("text-lg font-bold")
            ui.label("支持按职责授予财务主管、会计·出纳或只读顾问角色，并可勾选分配名下 1 套或多套账套。").classes("text-xs mt-0.5").style("color:var(--c-text-muted)")
        with ui.card_section().classes("gap-2.5 pt-0"):
            username = ui.input("登录账号 *", placeholder="3-40 位字母、数字或下划线").props("outlined dense").classes("w-full")
            password = ui.input("初始密码（至少 6 位）*", password=True, password_toggle_button=True).props("outlined dense").classes("w-full")
            role_sel = ui.select(
                options=role_options,
                label="角色 *",
                value=ROLE_ACCOUNTANT_CASHIER,
            ).props("outlined dense").classes("w-full")
            desc_lbl = ui.label(ROLE_DESCRIPTIONS.get(ROLE_ACCOUNTANT_CASHIER, "")).classes("text-xs").style("color:var(--c-text-secondary)")
            role_sel.on_value_change(lambda e: setattr(desc_lbl, "text", ROLE_DESCRIPTIONS.get(e.value or "", "")))

            if avail_ledgers:
                ui.label("授权访问账套（可多选）*").classes("text-xs font-semibold text-grey-8 mt-1")
                with ui.column().classes("w-full gap-1 p-2 rounded-lg").style("border:1px solid var(--c-border-light);background:#F8FAFC;max-height:180px;overflow-y:auto;"):
                    for lg in avail_ledgers:
                        lg_id = int(lg["id"])
                        cb_map[lg_id] = ui.checkbox(
                            f"{lg.get('name', '')}（{lg.get('company', '') or 'ID ' + str(lg_id)}）",
                            value=(int(ledger_id) == lg_id if ledger_id else False),
                        ).props("dense")

        def _on_create():
            """以防连点锁提交创建新团队成员及多账套授权。"""
            if busy["active"]:
                return
            sel_lids = [lid_k for lid_k, cb in cb_map.items() if cb.value] if cb_map else ([int(ledger_id)] if ledger_id else [])
            busy["active"] = True
            create_btn.disable()
            ok = False
            try:
                ok = _do_add_user(d, username.value, password.value, role_sel.value, ledger_id, ledger_ids=sel_lids)
            finally:
                if not ok:
                    busy["active"] = False
                    if not getattr(create_btn, "is_deleted", False):
                        create_btn.enable()

        with ui.card_section():
            with ui.row().classes("justify-end gap-2"):
                ui.button("取消", on_click=d.close).props("flat no-caps")
                create_btn = ui.button("创建成员", icon="person_add", color="primary", on_click=_on_create).props("no-caps")
    d.open()


def _do_add_user(d, username, password, role, ledger_id, ledger_ids=None):
    """校验管理权限后创建新的系统成员账号并写入多账套授权，返回是否成功。"""
    actor = _require_settings_actor("manage_users", ledger_id=ledger_id)
    if actor is None:
        show_toast("无权创建用户：仅管理员或企业负责人可操作", "error")
        return False
    clean_user = (username or "").strip()
    clean_pwd = password or ""
    if len(clean_user) < 2:
        show_toast("用户名至少需要 2 个字符", "warning")
        return False
    if len(clean_pwd) < 6:
        show_toast("密码长度至少需要 6 位", "warning")
        return False
    sel_lids = [int(x) for x in (ledger_ids or []) if x]
    if role != ROLE_ADMIN and not sel_lids and ledger_id:
        sel_lids = [int(ledger_id)]
    if role != ROLE_ADMIN and not sel_lids:
        show_toast("请至少勾选 1 套授权账套", "warning")
        return False
    try:
        acc_mode = "multi" if len(sel_lids) > 1 else "single"
        primary_lid = sel_lids[0] if sel_lids else ledger_id
        AuthService.create_for_actor(
            actor,
            clean_user,
            clean_pwd,
            role=role,
            ledger_id=primary_lid,
            ledger_ids=sel_lids if role != ROLE_ADMIN else None,
            account_mode=acc_mode,
        )
        show_toast(f"成员「{clean_user}」创建成功（授权 {len(sel_lids) if role != ROLE_ADMIN else '全部'} 套账套）", "success")
        d.close()
        refresh_main()
        return True
    except Exception as e:
        show_toast(friendly_error(e, "创建用户账号"), "error")
        return False


def show_new_ledger_dialog():
    """校验超级管理员或多账套负责人权限后弹出新建账套对话框。"""
    actor = _current_actor()
    is_admin = _is_global_admin(actor)
    can_multi_own = bool(
        actor
        and str(actor.get("account_mode") or "single") == "multi"
        and AuthService.check_permission(actor, "manage_own_ledgers")
    )
    if not (is_admin or can_multi_own):
        show_toast("仅超级管理员或多账套企业负责人可新增账套", "error")
        return
    d = ui.dialog()
    busy = {"active": False}
    with d, ui.card().classes("w-[420px] max-w-[95vw]"):
        with ui.card_section():
            ui.label("新增名下账套" if not is_admin else "新建账套").classes("text-lg font-bold")
        with ui.card_section().classes("gap-2 pt-0"):
            company_input = ui.input("公司名称 *", placeholder="例：XX科技有限公司").props("outlined dense").classes("w-full")
            name_input = ui.input("账套名称 *", placeholder="例：2026年度账套").props("outlined dense").classes("w-full")
            std_sel = ui.select(
                options={"small_enterprise": "小企业会计准则", "enterprise": "企业会计准则"},
                value="small_enterprise",
                label="会计准则",
            ).props("outlined dense").classes("w-full")
        with ui.card_section():
            with ui.row().classes("justify-end gap-2"):
                ui.button("取消", on_click=d.close).props("flat no-caps")
                create_btn = ui.button("创建", icon="add", color="primary").props("no-caps")

                def _on_create_lg():
                    """以防连点锁提交新增账套并刷新顶栏账套下拉。"""
                    if busy["active"]:
                        return
                    busy["active"] = True
                    create_btn.disable()
                    ok = False
                    try:
                        ok = do_create_ledger(d, name_input.value, company_input.value, accounting_standard=std_sel.value)
                    finally:
                        if not ok:
                            busy["active"] = False
                            if not getattr(create_btn, "is_deleted", False):
                                create_btn.enable()

                create_btn.on_click(_on_create_lg)
    d.open()


def do_create_ledger(d, name, company, accounting_standard: str = "small_enterprise"):
    """校验权限与账套名称后创建新账套（自动写入 user_ledgers 并同步顶栏选择器），返回是否成功。"""
    actor = _current_actor()
    is_admin = _is_global_admin(actor)
    can_multi_own = bool(
        actor
        and str(actor.get("account_mode") or "single") == "multi"
        and AuthService.check_permission(actor, "manage_own_ledgers")
    )
    if not (is_admin or can_multi_own):
        show_toast("仅超级管理员或多账套企业负责人可新建账套", "error")
        return False
    clean_name = (name or "").strip()
    clean_comp = (company or "").strip() or clean_name or "默认公司"
    if not clean_name:
        show_toast("请输入账套名称", "warning")
        return False
    try:
        if hasattr(AuthService, "create_own_ledger"):
            created = AuthService.create_own_ledger(
                actor,
                name=clean_name,
                company=clean_comp,
                accounting_standard=accounting_standard or "small_enterprise",
            )
            lid = int(created["id"]) if isinstance(created, dict) else int(created)
        else:
            lid = LedgerService.create(clean_name, clean_comp)
        # 刷新当前登录态的 authorized_ledger_ids 快照，保证顶栏与鉴权立即可见新账套
        if isinstance(state.current_user, dict) and state.current_user.get("id"):
            refreshed = AuthService.get_by_id(int(state.current_user["id"]))
            if refreshed:
                state.current_user = refreshed
        state.selected_ledger_id = lid
        show_toast(f"账套「{clean_name}」创建成功", "success")
        d.close()
        refresher = getattr(_ui_helpers, "refresh_ledger_selector", None)
        if callable(refresher):
            refresher(select_ledger_id=lid)
        refresh_main()
        return True
    except Exception as e:
        show_toast(friendly_error(e, "创建账套"), "error")
        return False


def do_set_opening_balance(lid, code, year, month, balance):
    """校验账套财务权限后保存指定科目的期初余额。"""
    actor = _require_settings_actor("manage_accounts", ledger_id=lid)
    safe_lid = _allowed_ledger_id_for_actor(actor, lid)
    if actor is None or safe_lid is None:
        show_toast("无权修改该账套期初余额", "error")
        return
    _bal = balance if balance is not None else 0
    LedgerService.set_opening_balance(safe_lid, code, year, month, _bal)
    state._dashboard_cache = None
    acct_name = next((a["name"] for a in AccountService.get_all(safe_lid) if a["code"] == code), code)
    show_toast(f"{acct_name} 期初余额已设置：¥{_bal:,.2f}", "success")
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
