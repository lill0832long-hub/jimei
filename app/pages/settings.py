"""系统设置 — 按角色动态裁剪的账套与企业 / 科目管理 / 成员与多账套权限 / AI 规则 / 审计日志 / 关于系统"""
import json
import os
import tempfile
from nicegui import ui
from app.components.state import state
from app.components import ui_helpers as _ui_helpers
from app.components.ui_helpers import show_toast, refresh_main, resolve_active_ledger_id, navigate
from app.services.ledger_service import LedgerService
from app.services.account_service import AccountService
from app.services.entitlement_service import EntitlementService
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
    tabs_spec.append(("billing", "套餐与卡密", "workspace_premium"))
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

                            ui.separator().classes("my-2")
                            ui.label("Excel 批量初始化：下载标准科目期初模板填写后，上传试算借贷平衡并一键批量写入").classes("text-xs").style("color:var(--c-text-muted)")
                            with ui.row().classes("w-full gap-2 flex-wrap"):
                                ui.button(
                                    "下载期初模板 (.xlsx)",
                                    icon="download",
                                    color="primary",
                                    on_click=lambda: _download_opening_balance_template(lid),
                                ).props("dense outline no-caps").classes("flex-1 min-w-[140px]")
                                ui.button(
                                    "Excel 批量导入期初",
                                    icon="upload_file",
                                    color="primary",
                                    on_click=lambda: _show_opening_balance_import_dialog(
                                        actor,
                                        lid,
                                        default_year=int(ob_year.value) if ob_year.value is not None else state.selected_year,
                                        default_month=int(ob_month.value) if ob_month.value is not None else state.selected_month,
                                    ),
                                ).props("dense unelevated no-caps").classes("flex-1 min-w-[140px]")

        if can_manage_self_approval:
            _render_self_approval_card()
        if is_admin:
            _render_admin_hot_backup_card(actor)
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

    def _render_billing_panel():
        """按需渲染企业套餐配额、卡密自助激活与管理员发卡密/租户管理面板。"""
        _render_billing_tab_content(actor, lid, is_admin)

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
            "billing": _render_billing_panel,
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


_BILLING_TONE_COLORS = {
    "danger": "negative",
    "warning": "amber-9",
    "success": "positive",
    "info": "primary",
}

_KEY_STATUS_META = {
    "unused": ("未使用", "positive"),
    "redeemed": ("已兑换", "blue-8"),
    "revoked": ("已作废", "grey-7"),
    "expired": ("已过期", "amber-9"),
}


def _sync_plan_badges():
    """在卡密激活或管理员调整套餐后同步刷新顶栏与侧栏套餐状态徽章。"""
    for fn_name in ("refresh_plan_badge", "refresh_role_badges", "sync_shell_selectors"):
        fn = getattr(_ui_helpers, fn_name, None)
        if callable(fn):
            try:
                fn()
            except Exception:
                pass


def _quota_ratio(used: int, limit: int) -> tuple[str, float, str]:
    """计算配额文案、进度条比例及配色（-1 表示不限）。"""
    u = int(used or 0)
    m = int(limit if limit is not None else -1)
    if m < 0:
        return f"{u} / 不限", 0.0, "positive"
    if m == 0:
        return f"{u} / 0", 1.0 if u > 0 else 0.0, "negative"
    ratio = min(1.0, max(0.0, float(u) / float(m)))
    color = "negative" if ratio >= 0.95 else ("amber-9" if ratio >= 0.75 else "primary")
    return f"{u} / {m}", ratio, color


def _event_single_arg(ev):
    """提取 Quasar 表格自定义事件传递的单值参数。"""
    args = getattr(ev, "args", None)
    if isinstance(args, (list, tuple)) and len(args) == 1:
        return args[0]
    return args


def _render_billing_tab_content(actor: dict, ledger_id: int, is_admin: bool):
    """渲染「套餐与卡密」完整内容：企业套餐与配额卡、卡密自助激活框、以及管理员专属发卡密与租户套餐后台。"""
    try:
        summary = EntitlementService.get_entitlement_summary(actor, ledger_id=ledger_id) or {}
    except Exception as exc:
        show_toast(friendly_error(exc, "加载套餐与配额信息"), "error")
        summary = {}

    plan_name = str(summary.get("plan_name") or "企业基础版")
    badge_label = str(summary.get("badge_label") or "正常")
    badge_color = _BILLING_TONE_COLORS.get(str(summary.get("badge_tone") or "info"), "primary")
    is_readonly = bool(summary.get("is_readonly"))
    expires_at = summary.get("expires_at")
    days_rem = summary.get("days_remaining")

    if summary.get("is_admin_exempt"):
        expire_txt = "平台超级管理免限"
    elif not expires_at:
        expire_txt = "永久有效"
    elif is_readonly:
        expire_txt = f"已于 {str(expires_at)[:10]} 到期（当前只读可导出模式）"
    else:
        rem_part = f" · 剩余 {int(days_rem)} 天" if days_rem is not None else ""
        expire_txt = f"有效期至 {str(expires_at)[:10]}{rem_part}"

    # ── 1. 当前企业套餐与配额卡片 ──
    with ui.card().classes("w-full mb-3"):
        with ui.card_section().classes("py-2.5 px-4 border-b border-grey-1"):
            with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                with ui.row().classes("items-center gap-2 flex-wrap"):
                    ui.icon("workspace_premium", size="22px", color="primary")
                    ui.label(f"当前套餐：{plan_name}").classes("text-base font-bold")
                    ui.badge(badge_label, color=badge_color)
                ui.label(expire_txt).classes("text-xs font-medium").style("color:var(--c-text-secondary)")

        with ui.card_section().classes("py-3 px-4 gap-3"):
            # 3 条核心配额进度条（到期状态已在卡片头部微标与全局壳层横幅呈现，避免双横幅重复堆叠）
            l_txt, l_ratio, l_col = _quota_ratio(summary.get("used_ledgers", 0), summary.get("max_ledgers", -1))
            m_txt, m_ratio, m_col = _quota_ratio(summary.get("used_members", 0), summary.get("max_members", -1))
            o_txt, o_ratio, o_col = _quota_ratio(summary.get("ocr_used_count", 0), summary.get("max_ocr_per_month", -1))
            ocr_mo = str(summary.get("ocr_used_month") or "本月")

            with ui.element("div").classes("billing-quota-grid"):
                for q_title, q_unit, q_txt, q_ratio, q_col, q_icon in [
                    ("授权账套额度", "套", l_txt, l_ratio, l_col, "folder"),
                    ("企业成员额度", "人", m_txt, m_ratio, m_col, "groups"),
                    (f"OCR 识别额度 ({ocr_mo})", "次", o_txt, o_ratio, o_col, "document_scanner"),
                ]:
                    with ui.element("div").classes("billing-quota-box"):
                        with ui.row().classes("w-full items-center justify-between mb-1"):
                            with ui.row().classes("items-center gap-1"):
                                ui.icon(q_icon, size="16px", color="primary")
                                ui.label(q_title).classes("text-xs font-semibold")
                            ui.label(f"{q_txt} {q_unit}").classes("text-xs font-mono font-bold tabular-nums")
                        ui.linear_progress(value=q_ratio, show_value=False, color=q_col).props("rounded size=7px")

            # 功能权益清单
            feat_items = [
                ("客户自助门户", bool(summary.get("allow_portal")), "support_agent"),
                ("多公司集团总览", bool(summary.get("allow_group_cockpit")), "corporate_fare"),
                ("AI 智能生凭证", bool(summary.get("allow_ai_write")), "smart_toy"),
                ("MCP 外部协议", bool(summary.get("allow_mcp")), "hub"),
            ]
            with ui.row().classes("w-full items-center gap-2 flex-wrap pt-1"):
                ui.label("功能权益：").classes("text-xs font-semibold").style("color:var(--c-text-secondary)")
                for flbl, f_on, _ficon in feat_items:
                    with ui.badge(color="positive" if f_on else "grey-5").props("outline"):
                        ui.icon("check_circle" if f_on else "lock", size="13px").classes("mr-1")
                        ui.label(flbl).classes("text-xs")

    # ── 2. 卡密自助激活与续费卡片 ──
    with ui.card().classes("w-full mb-3"):
        with ui.card_section().classes("py-2.5 px-4 border-b border-grey-1"):
            with ui.row().classes("items-center gap-2"):
                ui.icon("vpn_key", size="20px", color="primary")
                ui.label("卡密自助激活 / 续费升级").classes("text-sm font-bold")
        with ui.card_section().classes("py-3 px-4 gap-2"):
            ui.label(
                "输入平台发放的激活卡密（例如 NIVO-BUS-XXXX-XXXX-XXXX），一键升级或顺延套餐有效期并即时解除只读限制。"
            ).classes("text-xs").style("color:var(--c-text-secondary)")
            redeem_busy = {"active": False}
            with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                key_inp = ui.input(
                    label="激活卡密",
                    placeholder="NIVO-PRO-XXXX-XXXX-XXXX",
                ).props("outlined dense clearable").classes("flex-1 min-w-[220px]")

                def _do_redeem():
                    """以单飞防连点锁调用 EntitlementService.redeem_license_key 完成卡密激活并刷新页面与顶栏徽章。"""
                    if redeem_busy["active"]:
                        return
                    raw_code = (key_inp.value or "").strip()
                    if not raw_code:
                        show_toast("请先输入激活卡密", "warning")
                        return
                    redeem_busy["active"] = True
                    redeem_btn.disable()
                    redeem_btn.props("loading")
                    try:
                        res = EntitlementService.redeem_license_key(actor, raw_code)
                        state._dashboard_cache = None
                        state._dashboard_cache_key = None
                        key_inp.value = ""
                        show_toast(str(res.get("message") or "卡密激活成功"), "success", duration=5000)
                        _sync_plan_badges()
                        refresh_main()
                    except Exception as exc:
                        show_toast(friendly_error(exc, "激活卡密"), "error")
                    finally:
                        redeem_busy["active"] = False
                        if not getattr(redeem_btn, "is_deleted", False):
                            redeem_btn.props(remove="loading")
                            redeem_btn.enable()

                redeem_btn = ui.button(
                    "立即激活",
                    icon="verified",
                    color="primary",
                    on_click=_do_redeem,
                ).props("unelevated no-caps")

    # ── 3. 平台超级管理员专属：批量发卡密 + 卡密台账 + 租户套餐总览后台 ──
    if is_admin:
        _render_admin_billing_console(actor)


def _render_admin_billing_console(actor: dict):
    """渲染平台超级管理员专属发卡密、卡密台账作废与租户套餐手工调整后台。"""
    plan_opts = {
        "pro": "专业单公司版（1套 / 3人 / 300次OCR）",
        "business": "多公司集团版（5套 / 10人 / 不限OCR / 含集团总览）",
        "agency": "财税代账机构版（50套 / 不限人 / 不限OCR）",
        "trial": "多公司体验版（5套 / 10人 / 200次OCR）",
    }
    dur_opts = {30: "30 天", 90: "90 天", 180: "180 天", 365: "365 天（1年）"}

    # ── 3A. 批量生成激活卡密 ──
    with ui.card().classes("w-full mb-3"):
        with ui.card_section().classes("py-2.5 px-4 border-b border-grey-1"):
            with ui.row().classes("items-center justify-between flex-wrap gap-2"):
                with ui.row().classes("items-center gap-2"):
                    ui.icon("confirmation_number", size="20px", color="primary")
                    ui.label("管理员发卡台 · 批量生成激活卡密").classes("text-sm font-bold")
                ui.badge("仅平台超级管理员可见", color="deep-orange").props("outline")

        with ui.card_section().classes("py-3 px-4 gap-2.5"):
            with ui.row().classes("w-full gap-2 flex-wrap"):
                gen_plan = ui.select(options=plan_opts, value="business", label="目标套餐 *").props("outlined dense").classes("flex-1 min-w-[220px]")
                gen_dur = ui.select(options=dur_opts, value=365, label="有效天数 *").props("outlined dense").classes("w-40 min-w-[140px]")
                gen_cnt = ui.number("生成张数 (1–20)", value=1, min=1, max=20, precision=0).props("outlined dense").classes("w-36 min-w-[130px]")
            with ui.row().classes("w-full gap-2 flex-wrap"):
                gen_max_l = ui.number("自定义账套上限（0=默认）", value=0, min=0, max=500, precision=0).props("outlined dense").classes("w-48 min-w-[160px]")
                gen_max_m = ui.number("自定义成员上限（0=默认）", value=0, min=0, max=500, precision=0).props("outlined dense").classes("w-48 min-w-[160px]")
                gen_note = ui.input("批次备注（选填）", placeholder="例如：种子内测首批 / 张总续费").props("outlined dense").classes("flex-1 min-w-[180px]")

            gen_out_box = ui.column().classes("w-full gap-2")
            gen_busy = {"active": False}

            def _do_generate_keys():
                """以防连点锁批量生成激活卡密并在页面展示一次性明文复制区。"""
                if gen_busy["active"]:
                    return
                cnt_val = int(gen_cnt.value or 1)
                if cnt_val < 1 or cnt_val > 20:
                    show_toast("单次生成张数须在 1 到 20 张之间", "warning")
                    return
                c_l = int(gen_max_l.value or 0)
                c_m = int(gen_max_m.value or 0)
                gen_busy["active"] = True
                gen_btn.disable()
                gen_btn.props("loading")
                try:
                    created = EntitlementService.generate_license_keys(
                        actor,
                        plan_code=gen_plan.value or "business",
                        duration_days=int(gen_dur.value or 365),
                        count=cnt_val,
                        max_ledgers=(c_l if c_l > 0 else None),
                        max_members=(c_m if c_m > 0 else None),
                        batch_note=(gen_note.value or "").strip(),
                    ) or []
                    codes_list = [str(item.get("code") or "") for item in created if item.get("code")]
                    joined_codes = "\n".join(codes_list)
                    gen_out_box.clear()
                    with gen_out_box:
                        with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                            ui.label(
                                f"已生成 {len(codes_list)} 张卡密（明文仅展示一次，库内仅存 SHA-256 哈希，请立即复制保存）："
                            ).classes("text-xs font-bold text-teal-8")

                            def _copy_all(txt=joined_codes):
                                """将本次生成的全部明文卡密一键复制到剪贴板。"""
                                payload = json.dumps(txt)
                                ui.run_javascript(
                                    f"if(navigator.clipboard&&navigator.clipboard.writeText){{navigator.clipboard.writeText({payload}).catch(function(){{}});}}"
                                )
                                show_toast(f"已复制 {len(codes_list)} 张卡密到剪贴板", "success")

                            ui.button("一键复制全部卡密", icon="content_copy", color="primary", on_click=_copy_all).props("dense outline no-caps size=sm")
                        ui.label(joined_codes).classes("w-full billing-key-output")
                    show_toast(f"成功生成 {len(codes_list)} 张激活卡密", "success")
                    _render_keys_list()
                except Exception as exc:
                    show_toast(friendly_error(exc, "生成激活卡密"), "error")
                finally:
                    gen_busy["active"] = False
                    if not getattr(gen_btn, "is_deleted", False):
                        gen_btn.props(remove="loading")
                        gen_btn.enable()

            with ui.row().classes("w-full justify-end"):
                gen_btn = ui.button("批量生成卡密", icon="add_card", color="primary", on_click=_do_generate_keys).props("unelevated no-caps")

    # ── 3B. 卡密台账列表（支持按状态筛选与作废未使用卡密）──
    key_filter = {"status": "all"}
    with ui.card().classes("w-full mb-3"):
        with ui.card_section().classes("py-2.5 px-4 border-b border-grey-1"):
            with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                with ui.row().classes("items-center gap-2"):
                    ui.icon("receipt_long", size="20px", color="primary")
                    ui.label("卡密台账管理").classes("text-sm font-bold")
                with ui.row().classes("items-center gap-2 flex-wrap"):
                    status_sel = ui.select(
                        options={"all": "全部状态", "unused": "未使用", "redeemed": "已兑换", "revoked": "已作废"},
                        value="all",
                        label="状态筛选",
                    ).props("outlined dense").classes("w-32")
                    ui.button("刷新台账", icon="refresh", on_click=lambda: _render_keys_list()).props("flat dense no-caps size=sm")

        keys_box = ui.column().classes("w-full")

        def _render_keys_list():
            """按状态筛选加载并重绘卡密台账表格。"""
            keys_box.clear()
            st_arg = None if key_filter["status"] == "all" else key_filter["status"]
            try:
                klist = EntitlementService.list_license_keys(actor, status=st_arg, limit=200) or []
            except Exception as exc:
                with keys_box:
                    ui.label(friendly_error(exc, "查询卡密台账")).classes("text-xs text-negative p-3")
                return

            with keys_box:
                if not klist:
                    ui.label("暂无符合条件的卡密记录").classes("text-xs py-4 text-center w-full").style("color:var(--c-text-muted)")
                    return
                k_cols = [
                    {"name": "code_prefix", "label": "脱敏前缀", "field": "code_prefix", "align": "left"},
                    {"name": "plan_name", "label": "套餐", "field": "plan_name", "align": "center"},
                    {"name": "duration_days", "label": "天数", "field": "duration_txt", "align": "center"},
                    {"name": "status", "label": "状态", "field": "status_lbl", "align": "center"},
                    {"name": "redeemed_by", "label": "兑换人", "field": "redeemed_by", "align": "center"},
                    {"name": "batch_note", "label": "批次备注", "field": "batch_note", "align": "left"},
                    {"name": "created_at", "label": "创建时间", "field": "created_at", "align": "center"},
                    {"name": "actions", "label": "操作", "field": "id", "align": "center"},
                ]
                k_rows = []
                for k in klist:
                    sl, sc = _KEY_STATUS_META.get(str(k.get("status") or ""), (str(k.get("status") or ""), "grey"))
                    k_rows.append({
                        "id": int(k["id"]),
                        "code_prefix": str(k.get("code_prefix") or "—"),
                        "plan_name": str(k.get("plan_name") or k.get("plan_code") or "—"),
                        "duration_txt": f"{int(k.get('duration_days') or 0)} 天",
                        "status_lbl": sl,
                        "status_color": sc,
                        "is_unused": str(k.get("status") or "") == "unused",
                        "redeemed_by": str(k.get("redeemed_by_name") or "—"),
                        "batch_note": str(k.get("batch_note") or "—"),
                        "created_at": str(k.get("created_at") or "")[:16],
                    })
                with ui.element("div").classes("gc-table-scroll"):
                    ktbl = ui.table(columns=k_cols, rows=k_rows, row_key="id", pagination={"rowsPerPage": 10}).props("dense flat").classes("w-full text-xs")
                    ktbl.add_slot("body-cell-status", r"""
                        <q-td key="status" :props="props">
                            <q-badge :color="props.row.status_color" :label="props.row.status_lbl" size="sm" />
                        </q-td>
                    """)
                    ktbl.add_slot("body-cell-actions", r"""
                        <q-td key="actions" :props="props">
                            <q-btn v-if="props.row.is_unused" flat dense no-caps size="sm" color="negative" icon="block" label="作废"
                                   @click="$parent.$emit('revoke_key', props.row.id)" />
                            <span v-else class="text-grey-5">—</span>
                        </q-td>
                    """)

                    def _on_revoke(ev):
                        """作废指定的未使用卡密并刷新台账列表。"""
                        kid = int(_event_single_arg(ev))
                        try:
                            EntitlementService.revoke_license_key(actor, kid)
                            show_toast("卡密已作废", "warning")
                            _render_keys_list()
                        except Exception as exc:
                            show_toast(friendly_error(exc, "作废卡密"), "error")

                    ktbl.on("revoke_key", _on_revoke)

        def _on_status_change(e):
            """切换卡密状态筛选器并重新加载台账。"""
            key_filter["status"] = e.value or "all"
            _render_keys_list()

        status_sel.on_value_change(_on_status_change)
        _render_keys_list()

    # ── 3C. 租户套餐总览表（支持管理员手动调整任意企业套餐/延期）──
    with ui.card().classes("w-full"):
        with ui.card_section().classes("py-2.5 px-4 border-b border-grey-1"):
            with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                with ui.row().classes("items-center gap-2"):
                    ui.icon("domain", size="20px", color="primary")
                    ui.label("企业租户套餐总览").classes("text-sm font-bold")
                ui.button("刷新租户", icon="refresh", on_click=lambda: _render_tenants_list()).props("flat dense no-caps size=sm")

        tenants_box = ui.column().classes("w-full")

        def _render_tenants_list():
            """加载并重绘全部企业租户套餐与配额使用情况表。"""
            tenants_box.clear()
            try:
                tlist = EntitlementService.list_tenant_entitlements(actor, limit=200) or []
            except Exception as exc:
                with tenants_box:
                    ui.label(friendly_error(exc, "查询租户套餐总览")).classes("text-xs text-negative p-3")
                return

            with tenants_box:
                if not tlist:
                    ui.label("暂无租户套餐记录").classes("text-xs py-4 text-center w-full").style("color:var(--c-text-muted)")
                    return
                t_by_uid = {int(t["owner_user_id"]): t for t in tlist if t.get("owner_user_id") is not None}
                t_cols = [
                    {"name": "username", "label": "负责人账号", "field": "username_disp", "align": "left"},
                    {"name": "role_label", "label": "角色", "field": "role_label", "align": "center"},
                    {"name": "plan_name", "label": "当前套餐", "field": "plan_name", "align": "center"},
                    {"name": "badge", "label": "状态", "field": "badge_label", "align": "center"},
                    {"name": "expires", "label": "到期日", "field": "expires_txt", "align": "center"},
                    {"name": "ledgers_q", "label": "账套配额", "field": "ledgers_q", "align": "center"},
                    {"name": "members_q", "label": "成员配额", "field": "members_q", "align": "center"},
                    {"name": "ocr_q", "label": "本月OCR", "field": "ocr_q", "align": "center"},
                    {"name": "actions", "label": "操作", "field": "owner_user_id", "align": "center"},
                ]
                t_rows = []
                for t in tlist:
                    ouid = int(t.get("owner_user_id") or 0)
                    uname = str(t.get("username") or f"u#{ouid}")
                    dname = str(t.get("display_name") or "").strip()
                    l_q, _, _ = _quota_ratio(t.get("used_ledgers", 0), t.get("max_ledgers", -1))
                    m_q, _, _ = _quota_ratio(t.get("used_members", 0), t.get("max_members", -1))
                    o_q, _, _ = _quota_ratio(t.get("ocr_used_count", 0), t.get("max_ocr_per_month", -1))
                    t_rows.append({
                        "owner_user_id": ouid,
                        "username_disp": f"{uname} ({dname})" if dname and dname != uname else uname,
                        "role_label": str(t.get("role_label") or t.get("role") or "—"),
                        "plan_name": str(t.get("plan_name") or t.get("plan_code") or "—"),
                        "badge_label": str(t.get("badge_label") or t.get("status") or "正常"),
                        "badge_color": _BILLING_TONE_COLORS.get(str(t.get("badge_tone") or "info"), "primary"),
                        "expires_txt": str(t.get("expires_at") or "永久")[:10],
                        "ledgers_q": l_q,
                        "members_q": m_q,
                        "ocr_q": o_q,
                    })
                with ui.element("div").classes("gc-table-scroll"):
                    ttbl = ui.table(columns=t_cols, rows=t_rows, row_key="owner_user_id", pagination={"rowsPerPage": 12}).props("dense flat").classes("w-full text-xs")
                    ttbl.add_slot("body-cell-badge", r"""
                        <q-td key="badge" :props="props">
                            <q-badge :color="props.row.badge_color" :label="props.row.badge_label" size="sm" />
                        </q-td>
                    """)
                    ttbl.add_slot("body-cell-actions", r"""
                        <q-td key="actions" :props="props">
                            <q-btn flat dense no-caps size="sm" color="primary" icon="tune" label="调整套餐"
                                   @click="$parent.$emit('assign_plan', props.row.owner_user_id)" />
                        </q-td>
                    """)
                    ttbl.on("assign_plan", lambda ev: _show_admin_assign_plan_dialog(
                        actor, t_by_uid.get(int(_event_single_arg(ev))), on_done=_render_tenants_list
                    ))

        _render_tenants_list()


def _show_admin_assign_plan_dialog(actor: dict, tenant_row: dict | None, on_done=None):
    """弹出管理员手动为指定企业租户调整套餐档位、延期天数与状态对话框。"""
    if not tenant_row:
        return
    owner_uid = int(tenant_row["owner_user_id"])
    uname = str(tenant_row.get("username") or f"用户#{owner_uid}")
    plan_opts = {
        "free": "免费基础版（永久 1套/1人/20 OCR）",
        "trial": "多公司体验版（5套/10人/200 OCR）",
        "pro": "专业单公司版（1套/3人/300 OCR）",
        "business": "多公司集团版（5套/10人/不限 OCR）",
        "agency": "财税代账机构版（50套/不限人/不限 OCR）",
    }
    status_opts = {
        "active": "正常启用",
        "expired_readonly": "到期只读保护",
        "suspended": "已暂停",
    }

    dlg = ui.dialog()
    busy = {"active": False}
    with dlg, ui.card().classes("w-[480px] max-w-[95vw] max-h-[90vh] overflow-y-auto"):
        with ui.card_section():
            ui.label(f"调整企业套餐 · {uname}").classes("text-base font-bold")
            ui.label("可手工切换套餐档位、续期天数或调整状态，即时生效并写入审计日志。").classes("text-xs mt-1").style("color:var(--c-text-muted)")
        with ui.card_section().classes("pt-0 gap-2.5"):
            cur_plan = str(tenant_row.get("plan_code") or "business")
            if cur_plan not in plan_opts:
                cur_plan = "business"
            p_sel = ui.select(options=plan_opts, value=cur_plan, label="目标套餐 *").props("outlined dense").classes("w-full")
            d_inp = ui.number("授权有效天数（0 表示免费版永久或按默认）", value=365, min=0, max=3650, precision=0).props("outlined dense").classes("w-full")
            st_cur = str(tenant_row.get("status") or "active")
            if st_cur not in status_opts:
                st_cur = "active"
            s_sel = ui.select(options=status_opts, value=st_cur, label="权益状态").props("outlined dense").classes("w-full")
            n_inp = ui.input("调整备注", value=str(tenant_row.get("note") or ""), placeholder="例如：线下已收年费 / 内测延期").props("outlined dense").classes("w-full")

        def _do_assign():
            """以防连点锁提交管理员手动套餐调整并刷新租户列表。"""
            if busy["active"]:
                return
            busy["active"] = True
            save_btn.disable()
            save_btn.props("loading")
            try:
                pcode = p_sel.value or "business"
                days_val = int(d_inp.value or 0)
                EntitlementService.admin_assign_plan(
                    actor,
                    owner_uid,
                    pcode,
                    duration_days=(days_val if days_val > 0 else None),
                    status=s_sel.value or "active",
                    note=(n_inp.value or "").strip(),
                )
                show_toast(f"已更新「{uname}」的企业套餐配置", "success")
                dlg.close()
                _sync_plan_badges()
                if callable(on_done):
                    on_done()
            except Exception as exc:
                show_toast(friendly_error(exc, "调整租户套餐"), "error")
            finally:
                busy["active"] = False
                if not getattr(save_btn, "is_deleted", False):
                    save_btn.props(remove="loading")
                    save_btn.enable()

        with ui.card_section().classes("row justify-end gap-2 pt-0"):
            ui.button("取消", on_click=dlg.close).props("flat no-caps")
            save_btn = ui.button("确认调整", icon="check_circle", color="primary", on_click=_do_assign).props("unelevated no-caps")
    dlg.open()


def _get_settings_export_dir() -> str:
    """返回系统临时目录下的 Nivo 导出目录路径，确保零源码树落盘污染。"""
    export_dir = os.path.join(tempfile.gettempdir(), "nivo_exports")
    os.makedirs(export_dir, exist_ok=True)
    return export_dir


def _download_opening_balance_template(ledger_id: int):
    """生成当前账套标准科目期初余额 Excel 模板并触发浏览器下载。"""
    try:
        raw_xlsx = AccountService.generate_opening_balance_template_bytes(int(ledger_id))
        export_dir = _get_settings_export_dir()
        fname = f"nivo_opening_balance_template_L{int(ledger_id)}.xlsx"
        out_path = os.path.join(export_dir, fname)
        with open(out_path, "wb") as fp:
            fp.write(raw_xlsx)
        ui.download(out_path, filename=fname)
        show_toast("期初余额 Excel 模板已生成，请填写后点击批量导入", "success")
    except Exception as exc:
        show_toast(friendly_error(exc, "下载期初余额模板"), "error")


def _show_opening_balance_import_dialog(
    actor: dict,
    ledger_id: int,
    default_year: int,
    default_month: int,
):
    """弹出期初余额 Excel 批量导入三段式对话框（上传校验、借贷试算平衡预览与一键批量写入）。"""
    dlg = ui.dialog()
    imp_state = {"preview": None, "busy": False}

    with dlg, ui.card().classes("w-[780px] max-w-[95vw] max-h-[92vh] overflow-y-auto"):
        # 第一段：标题说明
        with ui.card_section().classes("pb-2 border-b border-grey-2"):
            with ui.row().classes("items-center justify-between gap-2"):
                with ui.row().classes("items-center gap-2"):
                    ui.icon("upload_file", size="22px", color="primary")
                    ui.label("Excel 批量导入期初余额").classes("text-base font-bold")
                ui.button(icon="close", on_click=dlg.close).props("flat round dense size=sm")
            ui.label("上传填写完毕的期初余额表（.xlsx / .xls / .csv），系统自动汇总借贷试算平衡并展示明细，确认平衡后一键批量写入。").classes("text-xs mt-1").style("color:var(--c-text-muted)")

        # 第二段：期间选择 + 上传控件 + 实时校验预览区
        with ui.card_section().classes("gap-3 py-3"):
            with ui.row().classes("w-full gap-2 flex-wrap"):
                imp_year = ui.number("导入年份 *", value=int(default_year), min=2000, max=2099, precision=0).props("outlined dense").classes("flex-1 min-w-[130px]")
                imp_month = ui.number("导入月份 *", value=int(default_month), min=1, max=12, precision=0).props("outlined dense").classes("flex-1 min-w-[130px]")
                ui.button(
                    "下载标准模板 (.xlsx)",
                    icon="download",
                    color="primary",
                    on_click=lambda: _download_opening_balance_template(ledger_id),
                ).props("dense outline no-caps")

            preview_box = ui.column().classes("w-full gap-2.5")

            def _render_preview():
                """根据最新解析结果渲染借贷平衡状态汇总卡片、异常明细及有效科目预览表。"""
                preview_box.clear()
                prev = imp_state["preview"]
                if not prev:
                    confirm_btn.disable()
                    with preview_box:
                        ui.label("请先上传 .xlsx / .xls / .csv 期初余额文件进行试算平衡校验。").classes("text-xs py-3 text-center").style("color:var(--c-text-muted)")
                    return

                total_debit = float(prev.get("total_debit") or 0.0)
                total_credit = float(prev.get("total_credit") or 0.0)
                diff = float(prev.get("diff") or 0.0)
                balanced = bool(prev.get("balanced"))
                valid_rows = list(prev.get("valid_rows") or [])
                errors = list(prev.get("errors") or [])
                valid_count = int(prev.get("valid_count") or len(valid_rows))
                error_count = int(prev.get("error_count") or len(errors))

                can_commit = bool(balanced and valid_count > 0)
                if can_commit:
                    confirm_btn.enable()
                else:
                    confirm_btn.disable()

                with preview_box:
                    # 汇总统计条（借方合计 / 贷方合计 / 借贷平衡状态 / 有效行统计）
                    with ui.row().classes("w-full gap-2 flex-wrap"):
                        for k_lbl, k_val, k_color in [
                            ("借方合计", f"¥{total_debit:,.2f}", "#1E293B"),
                            ("贷方合计", f"¥{total_credit:,.2f}", "#1E293B"),
                            ("有效 / 异常行", f"{valid_count} 有效 / {error_count} 异常", "#0F766E" if error_count == 0 else "#B45309"),
                        ]:
                            with ui.element("div").classes("flex-1 min-w-[140px] px-3 py-2 rounded-lg").style(
                                "background:#F8FAFC;border:1px solid #E2E8F0;"
                            ):
                                ui.label(k_lbl).classes("text-xs").style("color:var(--c-text-muted)")
                                ui.label(k_val).classes("text-sm font-bold tabular-nums mt-0.5").style(f"color:{k_color};")

                        bal_bg = "#ECFDF5" if can_commit else "#FEF2F2"
                        bal_bd = "#A7F3D0" if can_commit else "#FECACA"
                        bal_fg = "#047857" if can_commit else "#B91C1C"
                        bal_icon = "check_circle" if can_commit else "error_outline"
                        if can_commit:
                            bal_text = "借贷试算平衡 ✓"
                        elif valid_count == 0:
                            bal_text = "未解析到有效期初科目"
                        else:
                            bal_text = f"借贷不平 · 差额 ¥{abs(diff):,.2f}"
                        with ui.element("div").classes("flex-1 min-w-[170px] px-3 py-2 rounded-lg").style(
                            f"background:{bal_bg};border:1px solid {bal_bd};"
                        ):
                            ui.label("借贷平衡状态").classes("text-xs").style(f"color:{bal_fg};")
                            with ui.row().classes("items-center gap-1 mt-0.5"):
                                ui.icon(bal_icon, size="16px").style(f"color:{bal_fg};")
                                ui.label(bal_text).classes("text-sm font-bold tabular-nums").style(f"color:{bal_fg};")

                    # 错误行提示
                    if errors:
                        with ui.column().classes("w-full gap-1 px-3 py-2 rounded-lg max-h-[140px] overflow-y-auto").style(
                            "background:#FEF2F2;border:1px solid #FECACA;"
                        ):
                            ui.label(f"发现 {len(errors)} 条校验异常（已跳过异常行，请核对后重新上传或确认平衡）：").classes("text-xs font-semibold").style("color:#B91C1C;")
                            for err_msg in errors[:30]:
                                ui.label(f"· {err_msg}").classes("text-xs").style("color:#991B1B;")

                    # 有效科目明细预览表
                    if valid_rows:
                        p_cols = [
                            {"name": "row_no", "label": "行号", "field": "row_no", "align": "center"},
                            {"name": "account_code", "label": "科目代码", "field": "account_code", "align": "left"},
                            {"name": "account_name", "label": "科目名称", "field": "account_name", "align": "left"},
                            {"name": "category", "label": "类别", "field": "category", "align": "center"},
                            {"name": "direction", "label": "方向", "field": "direction", "align": "center"},
                            {"name": "debit_fmt", "label": "借方金额", "field": "debit_fmt", "align": "right"},
                            {"name": "credit_fmt", "label": "贷方金额", "field": "credit_fmt", "align": "right"},
                        ]
                        p_rows = []
                        for r in valid_rows:
                            p_rows.append({
                                "row_no": r.get("row_no", ""),
                                "account_code": r.get("account_code", ""),
                                "account_name": r.get("account_name", ""),
                                "category": r.get("category", ""),
                                "direction": r.get("direction", ""),
                                "debit_fmt": f"¥{float(r.get('debit') or 0.0):,.2f}",
                                "credit_fmt": f"¥{float(r.get('credit') or 0.0):,.2f}",
                            })
                        with ui.element("div").classes("w-full overflow-x-auto"):
                            ui.table(
                                columns=p_cols,
                                rows=p_rows,
                                row_key="account_code",
                                pagination={"rowsPerPage": 8},
                            ).props("dense flat bordered").classes("w-full text-xs")

            async def _on_upload_preview(upload_event):
                """异步读取上传的期初余额表并调用后端试算平衡预览接口。"""
                try:
                    if hasattr(upload_event, "file") and upload_event.file is not None:
                        raw_bytes = await upload_event.file.read()
                        orig_name = getattr(upload_event.file, "name", "") or "opening_balances.xlsx"
                    else:
                        raw_bytes = upload_event.content.read()
                        orig_name = getattr(upload_event, "name", "") or "opening_balances.xlsx"
                    ext = os.path.splitext(orig_name)[1].lower()
                    if ext not in (".xlsx", ".xls", ".csv"):
                        show_toast("仅支持 .xlsx、.xls 或 .csv 期初余额文件", "warning")
                        return
                    prev = AccountService.preview_opening_balances_excel(
                        int(ledger_id),
                        raw_bytes,
                        filename=orig_name,
                    )
                    imp_state["preview"] = prev
                    _render_preview()
                    if prev.get("balanced") and int(prev.get("valid_count") or 0) > 0:
                        show_toast(f"试算平衡通过：解析 {prev.get('valid_count')} 个科目，可点击确认写入", "success")
                    elif int(prev.get("valid_count") or 0) > 0:
                        show_toast(f"借贷不平，差额 ¥{abs(float(prev.get('diff') or 0.0)):,.2f}，请调整后再导入", "warning")
                    else:
                        show_toast("未解析到有效的期初余额行，请检查模板格式", "warning")
                except Exception as exc:
                    show_toast(friendly_error(exc, "解析期初余额文件"), "error")

            ui.upload(
                on_upload=_on_upload_preview,
                auto_upload=True,
                label="点击或拖拽上传期初余额文件 (.xlsx / .xls / .csv)",
                max_file_size=10 * 1024 * 1024,
            ).props("accept=.xlsx,.xls,.csv").classes("w-full")

        # 第三段：确认提交操作区
        with ui.card_section().classes("pt-2 border-t border-grey-2"):
            def _do_commit_opening_balances():
                """校验借贷平衡状态并以防连点锁批量写入期初余额。"""
                if imp_state["busy"]:
                    return
                prev = imp_state["preview"]
                if not prev or not prev.get("valid_rows"):
                    show_toast("请先上传并校验期初余额文件", "warning")
                    return
                if not prev.get("balanced"):
                    show_toast("当前期初余额借贷不平，禁止批量写入", "warning")
                    return
                try:
                    _y = int(imp_year.value) if imp_year.value is not None else int(default_year)
                    _m = int(imp_month.value) if imp_month.value is not None else int(default_month)
                except (TypeError, ValueError):
                    show_toast("请输入有效的会计年份与月份", "warning")
                    return
                if not (2000 <= _y <= 2099) or not (1 <= _m <= 12):
                    show_toast("年份须在 2000–2099，月份须在 1–12", "warning")
                    return

                imp_state["busy"] = True
                confirm_btn.disable()
                confirm_btn.props("loading")
                ok = False
                try:
                    res = AccountService.batch_import_opening_balances(
                        int(ledger_id),
                        _y,
                        _m,
                        prev["valid_rows"],
                        actor=actor,
                        allow_unbalanced=False,
                    )
                    state._dashboard_cache = None
                    cnt = int(res.get("imported_count") or 0)
                    td = float(res.get("total_debit") or 0.0)
                    show_toast(
                        f"已成功写入 {_y}年{_m}月 共 {cnt} 条期初余额（借贷平衡 ¥{td:,.2f}）",
                        "success",
                        duration=5000,
                    )
                    ok = True
                    dlg.close()
                    refresh_main()
                except Exception as exc:
                    show_toast(friendly_error(exc, "批量写入期初余额"), "error")
                finally:
                    if not ok:
                        imp_state["busy"] = False
                        if not getattr(confirm_btn, "is_deleted", False):
                            confirm_btn.props(remove="loading")
                            if imp_state["preview"] and imp_state["preview"].get("balanced"):
                                confirm_btn.enable()

            with ui.row().classes("w-full justify-end gap-2"):
                ui.button("取消", on_click=dlg.close).props("flat no-caps")
                confirm_btn = ui.button(
                    "确认批量写入期初余额",
                    icon="check_circle",
                    color="positive",
                    on_click=_do_commit_opening_balances,
                ).props("unelevated no-caps")

        _render_preview()
    dlg.open()


def _render_admin_hot_backup_card(actor: dict):
    """渲染平台超级管理员专属数据库一键在线热备与 .db.gz 下载卡片（非 admin 严格不可见）。"""
    if not _is_global_admin(actor):
        return

    with ui.card().classes("w-full mt-3"):
        with ui.card_section().classes("py-2 px-3 border-b border-grey-1"):
            with ui.row().classes("items-center justify-between flex-wrap gap-2"):
                with ui.row().classes("items-center gap-1.5"):
                    ui.icon("backup", size="18px", color="primary")
                    ui.label("平台数据库一键热备下载").classes("text-sm font-semibold")
                ui.badge("仅平台管理员可见", color="primary").props("outline")
        with ui.card_section().classes("py-2.5 px-3"):
            ui.label(
                "执行 SQLite 在线一致性热备并采用 gzip 压缩打包为 .db.gz，无需停机、不阻塞线上业务，便于异地归档与灾备迁移。"
            ).classes("text-xs mb-2.5").style("color:var(--c-text-secondary)")

            bk_busy = {"active": False}

            def _do_hot_backup():
                """校验管理员权限并以防连点锁执行数据库在线热备下载。"""
                if bk_busy["active"]:
                    return
                cur_actor = _current_actor()
                if not _is_global_admin(cur_actor):
                    show_toast("仅平台超级管理员可执行数据库热备下载", "error")
                    return
                bk_busy["active"] = True
                bk_btn.disable()
                bk_btn.props("loading")
                try:
                    from app.services.backup import create_hot_backup_gz_bytes
                    filename, gz_bytes = create_hot_backup_gz_bytes(cur_actor)
                    export_dir = _get_settings_export_dir()
                    safe_name = os.path.basename(filename or "nivo_hot_backup.db.gz")
                    out_path = os.path.join(export_dir, safe_name)
                    with open(out_path, "wb") as fp:
                        fp.write(gz_bytes)
                    ui.download(out_path, filename=safe_name)
                    size_kb = max(1, len(gz_bytes) // 1024)
                    show_toast(f"热备完成（{safe_name}，约 {size_kb} KB），正在下载", "success", duration=5000)
                except Exception as exc:
                    show_toast(friendly_error(exc, "一键热备并下载数据库"), "error")
                finally:
                    bk_busy["active"] = False
                    if not getattr(bk_btn, "is_deleted", False):
                        bk_btn.props(remove="loading")
                        bk_btn.enable()

            bk_btn = ui.button(
                "一键热备并下载 .db.gz",
                icon="cloud_download",
                color="primary",
                on_click=_do_hot_backup,
            ).props("dense unelevated no-caps")
