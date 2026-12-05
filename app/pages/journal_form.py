"""凭证表单 — 内联页面版（无弹窗，直接在主内容区渲染）"""
from datetime import date as _date
import html as html_mod
import json
import uuid

from nicegui import ui

from app.components.state import state
from app.components import ui_helpers as _ui_helpers
from app.components.ui_components import EmptyState
from app.components.ui_helpers import show_toast, navigate
from app.services import AccountService, AuthService, LedgerService, VoucherService
from app.pages.journal_form_v2 import (
    _FormValidationError, _generate_voucher_no, _collect_entries,
    _dedupe_templates, _build_voucher_editor_html, _register_acct_opts_js,
    _create_voucher_idempotent, _update_voucher_with_actor,
)
from app.utils.error_messages import friendly_error


def _resolve_ledger_id():
    """安全解析当前用户有权限访问的激活账套 ID，避免非管理员越权回落首账套。"""
    resolver = getattr(_ui_helpers, "resolve_active_ledger_id", None)
    if callable(resolver):
        return resolver()
    user = state.current_user if isinstance(state.current_user, dict) else None
    if user and user.get("role") != "admin":
        user_lid = user.get("ledger_id")
        state.selected_ledger_id = int(user_lid) if user_lid is not None else None
        return state.selected_ledger_id
    if not state.selected_ledger_id:
        ledgers = LedgerService.get_all()
        if ledgers:
            state.selected_ledger_id = ledgers[0]["id"]
    return state.selected_ledger_id


def _go_journal_list_delayed():
    """通过短延时安全切换至凭证列表子页，避免同步销毁当前点击槽位。"""
    def _nav():
        """执行延迟跳转至凭证中心列表页签。"""
        try:
            navigate("journal", subtab="list")
        except TypeError:
            navigate("journal_list")
    ui.timer(0.05, _nav, once=True)


def render_journal_form(detail=None):
    """凭证表单内联渲染 — 直接占据主内容区，无弹窗"""
    is_edit = detail is not None

    lid = _resolve_ledger_id()
    if not lid:
        show_toast("请先创建或绑定账套", "error")
        return

    req_perm = "edit_voucher" if is_edit else "create_voucher"
    if not AuthService.check_permission(state.current_user, req_perm, ledger_id=lid):
        with ui.card().classes("w-full"):
            EmptyState(
                icon="lock",
                message="当前角色无权录入或编辑记账凭证",
                hint="如需制单或修改草稿凭证，请由会计或财务主管操作",
                action=_go_journal_list_delayed,
                action_label="返回凭证列表",
            )
        return

    can_direct_post = (
        AuthService.check_permission(state.current_user, "approve_voucher", ledger_id=lid)
        and AuthService.check_permission(state.current_user, "post_voucher", ledger_id=lid)
    )
    snap_gen = getattr(state, "nav_generation", 0)

    # ── 顶部操作栏（返回 + 标题）──
    with ui.row().classes("w-full items-center justify-between mb-3 vc-top-bar"):
        with ui.row().classes("items-center gap-2"):
            ui.button(icon="arrow_left", on_click=_go_journal_list_delayed) \
                .props("flat dense round").classes("text-sm")
            ui.label("编辑凭证" if is_edit else "新增记账凭证") \
                .classes("text-lg font-bold").style("color:var(--c-text-primary)")
        # 右侧：凭证号
        vn = detail.get("voucher_no", "") if is_edit else _generate_voucher_no(lid)
        ui.label(f"No. {vn}") \
            .classes("text-sm font-mono font-bold px-3 py-1 rounded") \
            .style("background:var(--c-primary-light);color:var(--c-primary)")

    # ── 分录明细表格（全局 script.js 已委托绑定 .vctd-num 实时重算） ──
    # ── 科目数据 ──
    _acct_data = AccountService.get_all()
    acct_opts_list = sorted([(a["code"], f"{a['code']} {a['name']}") for a in _acct_data])
    _acct_map = {a["code"]: a for a in _acct_data}
    _acct_disp_map = dict(acct_opts_list)

    # 仅加载一次模板并去重，避免 _pending_template_id 与模板下拉重复查库
    _templates = []
    if not is_edit:
        try:
            _raw_templates = VoucherService.get_templates(lid) or []
        except Exception:
            _raw_templates = []
        _templates = _dedupe_templates(_raw_templates)
    else:
        _raw_templates = []

    # 初始化分录数据（支持从模板页带入 _pending_template_id 或从 AI 副驾驶带入 _pending_ai_voucher_draft 自动预填）
    init_entries = []
    pending_tpl = None
    pending_ai_draft = None
    if not is_edit and getattr(state, "_pending_ai_voucher_draft", None):
        raw_draft = state._pending_ai_voucher_draft
        state._pending_ai_voucher_draft = None
        if isinstance(raw_draft, dict):
            pending_ai_draft = raw_draft
    if not is_edit and getattr(state, "_pending_template_id", None):
        _pending_id = state._pending_template_id
        state._pending_template_id = None
        pending_tpl = next((t for t in _raw_templates if t["id"] == _pending_id), None)

    if is_edit and detail:
        for entry in detail.get("entries", []):
            code = entry.get("account_code", "")
            aname = entry.get("account_name", "")
            if code and code not in _acct_map:
                _acct_map[code] = {"code": code, "name": aname}
            init_entries.append({
                "acct_code": code,
                "acct_name": aname,
                "summary": entry.get("summary", ""),
                "debit": str(entry.get("debit", 0) or ""),
                "credit": str(entry.get("credit", 0) or ""),
            })
    elif pending_ai_draft:
        for entry in (pending_ai_draft.get("entries") or []):
            if not isinstance(entry, dict):
                continue
            code = str(entry.get("account_code") or entry.get("acct_code") or "").strip()
            aname = str(entry.get("account_name") or entry.get("acct_name") or "").strip()
            if code and code not in _acct_map:
                _acct_map[code] = {"code": code, "name": aname}
            elif code and not aname:
                aname = _acct_map[code].get("name", "")
            dr_val = float(entry.get("debit", 0) or 0)
            cr_val = float(entry.get("credit", 0) or 0)
            init_entries.append({
                "acct_code": code,
                "acct_name": aname,
                "summary": str(entry.get("summary") or pending_ai_draft.get("description") or "").strip(),
                "debit": f"{dr_val:.2f}" if dr_val > 0 else "",
                "credit": f"{cr_val:.2f}" if cr_val > 0 else "",
            })
    elif pending_tpl:
        for entry in pending_tpl.get("entries", []):
            code = entry.get("account_code", "")
            aname = entry.get("account_name", "")
            if code and code not in _acct_map:
                _acct_map[code] = {"code": code, "name": aname}
            direction = entry.get("direction", "debit")
            raw_amt = float(entry.get("amount", 0) or 0)
            dr_val = float(entry.get("debit", 0) or 0)
            cr_val = float(entry.get("credit", 0) or 0)
            if dr_val == 0 and cr_val == 0 and raw_amt > 0:
                dr_val = raw_amt if direction == "debit" else 0
                cr_val = raw_amt if direction == "credit" else 0
            init_entries.append({
                "acct_code": code,
                "acct_name": aname,
                "summary": entry.get("summary", ""),
                "debit": f"{dr_val:.2f}" if dr_val > 0 else "",
                "credit": f"{cr_val:.2f}" if cr_val > 0 else "",
            })
    while len(init_entries) < 6:
        init_entries.append({"acct_code": "", "acct_name": "", "summary": "", "debit": "", "credit": ""})

    _acct_opts_base = '<option value="">— 选择科目 —</option>' + ''.join(
        f'<option value="{html_mod.escape(str(c), quote=True)}">{html_mod.escape(disp)}</option>'
        for c, disp in acct_opts_list
    )

    vtype_opts = {"记": "记", "收": "收", "付": "付"}
    default_vtype = detail.get("voucher_type", "记") if is_edit else "记"
    _today = _date.today()
    _default_new_date = (
        _today.isoformat()
        if (_today.year == state.selected_year and _today.month == state.selected_month)
        else f"{state.selected_year:04d}-{state.selected_month:02d}-01"
    )
    _draft_date = str((pending_ai_draft or {}).get("date") or "").strip()
    default_date = detail.get("date", "") if is_edit else (_draft_date or _default_new_date)
    default_desc = (
        detail.get("description", "")
        if is_edit
        else (
            str((pending_ai_draft or {}).get("description") or "").strip()
            or ((pending_tpl.get("description") or pending_tpl.get("name") or "") if pending_tpl else "")
        )
    )
    attach_count = detail.get("attach_count", 0) if is_edit else 0

    def _build_table_html(entries):
        """组装包含桌面分录表格与手机原生卡片流视图的完整凭证编辑器 HTML。"""
        return _build_voucher_editor_html(entries, _acct_disp_map)

    # ── 凭证头部 ──
    with ui.card().classes("w-full"):
        with ui.card_section().classes("vcheader"):
            ui.label("记 账 凭 证").classes("vc-doc-title")
            with ui.row().classes("w-full items-center justify-between"):
                with ui.row().classes("items-center gap-2"):
                    ui.label("凭证字：").classes("vc-field-label")
                    vtype_sel = ui.select(vtype_opts, value=default_vtype).props("outlined dense").classes("vctype-sel")
                with ui.row().classes("items-center gap-2"):
                    ui.label("日期：").classes("vc-field-label")
                    date_input = ui.input(value=default_date).props("type=date outlined dense").classes("vcdate-inp")

        # ── 摘要 + 附件 ──
        with ui.card_section().classes("vcsection-meta"):
            with ui.row().classes("items-center gap-2"):
                ui.label("摘要：").classes("vc-field-label vc-field-label-bold")
                desc_input = ui.input(value=default_desc, placeholder="请输入凭证摘要...").props("outlined dense").classes("vcsummary-inp")
            with ui.row().classes("items-center gap-2"):
                ui.label("附件：").classes("vc-field-label")
                attach_input = ui.number(value=attach_count, precision=0).props("outlined dense").classes("vcattach-inp")
                ui.label("张").classes("vc-field-label")

        # ── 凭证模板（仅新增时，复用已去重列表）──
        if not is_edit and _templates:
            with ui.card_section().classes("vcsection-tpl"):
                ui.icon("description", size="sm").classes("vc-tpl-icon")
                ui.label("模板").classes("vc-tpl-label")
                template_opts = {t["id"]: t["name"] for t in _templates}
                template_select = ui.select(options=template_opts, value=None, label="选择").props("outlined dense clearable").classes("w-44 vc-tpl-select")

                def _on_tpl_apply():
                    """应用所选凭证模板并重建客户端分录表格。"""
                    try:
                        tpl_id = template_select.value
                        if not tpl_id:
                            return
                        tpl = next((t for t in _templates if t["id"] == tpl_id), None)
                        if not tpl:
                            show_toast("模板不存在", "error")
                            return
                        desc_input.value = tpl.get("description", "") or tpl.get("name", "")
                        entries = tpl.get("entries", [])
                        new_entries = []
                        for entry in entries:
                            direction = entry.get("direction", "debit")
                            raw_amt = float(entry.get("amount", 0) or 0)
                            dr_val = float(entry.get("debit", 0) or 0)
                            cr_val = float(entry.get("credit", 0) or 0)
                            if dr_val == 0 and cr_val == 0 and raw_amt > 0:
                                dr_val = raw_amt if direction == "debit" else 0
                                cr_val = raw_amt if direction == "credit" else 0
                            new_entries.append({
                                "acct_code": entry.get("account_code", ""),
                                "summary": entry.get("summary", ""),
                                "debit": f"{dr_val:.2f}" if dr_val > 0 else "",
                                "credit": f"{cr_val:.2f}" if cr_val > 0 else "",
                            })
                        while len(new_entries) < 6:
                            new_entries.append({"acct_code": "", "summary": "", "debit": "", "credit": ""})
                        entries_json = json.dumps(new_entries)
                        ui.run_javascript(
                            f"if (typeof v5rebuildTable === 'function') "
                            f"{{ v5rebuildTable(window.__nivoAcctOptsHtml || '', {entries_json}); }}"
                        )
                        show_toast(f"已应用模板：{tpl['name']}", "success")
                    except Exception as e:
                        show_toast(friendly_error(e, "应用凭证模板"), "error")

                ui.button("应用", on_click=_on_tpl_apply).props("dense color=warning").classes("px-3 text-xs")

        # ── 分录明细表格 ──
        with ui.card_section().classes("vcsection-table").style("padding:0"):
            table_html = _build_table_html(init_entries)
            ui.html(table_html, sanitize=False)
            _register_acct_opts_js(_acct_opts_base)

        # ── 底部签章 + 添加行按钮 ──
        with ui.card_section().classes("vcsection-footer"):
            with ui.row().classes("gap-4 items-center flex-wrap"):
                ui.button(
                    "添加分录行",
                    icon="add",
                    on_click=lambda: ui.run_javascript(
                        "if(window.__nivoVcCards && window.__nivoVcCards.addRowOrCard){window.__nivoVcCards.addRowOrCard();}"
                        "else if(typeof v5addRow==='function'){v5addRow('<option value=\"\">— 选择科目 —</option>');}"
                    ),
                ).props("flat dense no-caps color=primary").classes("text-xs")
                maker = state.current_user.get('username', '') if state.current_user else ''
                ui.label(f"制单人：{maker}").classes("vc-sign-label")
                ui.label("审核人：").classes("vc-sign-label")
                ui.label("记账人：").classes("vc-sign-label")
                ui.label("出纳人：").classes("vc-sign-label")

    # ── 底部操作栏（独立区域，始终可见，手机端双大按钮一键保存草稿/直接过账）──
    submit_lock = {"busy": False, "idem_key": uuid.uuid4().hex}
    with ui.row().classes("w-full items-center justify-between mt-3 vc-bottom-actions"):
        ui.button("返回列表", icon="arrow_left", on_click=_go_journal_list_delayed) \
            .props("flat no-caps").style("font-size:14px")
        with ui.row().classes("gap-3 items-center flex-wrap"):
            ui.button("打印", icon="print", on_click=lambda: ui.run_javascript("window.print();")) \
                .props("dense outline no-caps").style("font-size:14px")
            if is_edit:
                edit_save_btn = ui.button("保存修改", icon="save", color="primary", on_click=None).props("unelevated no-caps")
                async def _on_edit_click():
                    """异步收集前端分录并以单飞锁保护提交保存编辑中的记账凭证。"""
                    if submit_lock["busy"]:
                        return
                    submit_lock["busy"] = True
                    edit_save_btn.disable()
                    edit_save_btn.props("loading")
                    navigated = False
                    try:
                        voucher_no = detail.get("voucher_no", "")
                        date_str = (date_input.value or "").strip()
                        desc = (desc_input.value or "").strip()
                        if not date_str:
                            show_toast("请填写凭证日期", "warning")
                            return
                        entries, total_dr, total_cr = await _collect_entries(_acct_map)
                        if (
                            getattr(edit_save_btn, "is_deleted", False)
                            or state.selected_ledger_id != lid
                            or getattr(state, "nav_generation", 0) != snap_gen
                        ):
                            return
                        _update_voucher_with_actor(
                            voucher_no, date_str=date_str, description=desc,
                            entries=[{"account_code": e["account_code"], "account_name": e["account_name"],
                                       "summary": e["summary"], "debit": e["debit"], "credit": e["credit"]}
                                     for e in entries],
                            user_id=state.current_user.get("id") if state.current_user else None,
                            ledger_id=lid,
                        )
                        state._dashboard_cache = None
                        edit_save_btn.props(remove="loading")
                        show_toast(f"✅ 凭证 {voucher_no} 修改成功！", "success")
                        navigated = True
                        _go_journal_list_delayed()
                    except _FormValidationError:
                        return
                    except Exception as e:
                        if not getattr(edit_save_btn, "is_deleted", False):
                            show_toast(friendly_error(e, "修改凭证"), "error")
                    finally:
                        if not navigated:
                            submit_lock["busy"] = False
                            if not getattr(edit_save_btn, "is_deleted", False):
                                try:
                                    edit_save_btn.props(remove="loading")
                                    edit_save_btn.enable()
                                except Exception:
                                    pass
                edit_save_btn.on_click(_on_edit_click)
            else:
                draft_save_btn = ui.button(
                    "保存草稿",
                    icon="save",
                    color="primary" if not can_direct_post else "secondary",
                    on_click=None,
                ).props("unelevated no-caps" if not can_direct_post else "outline no-caps")
                post_save_btn = (
                    ui.button("直接过账", icon="flash_on", color="primary", on_click=None).props("unelevated no-caps")
                    if can_direct_post
                    else None
                )
                action_btns = [b for b in (draft_save_btn, post_save_btn) if b is not None]

                async def _submit_new_voucher(target_status: str, active_btn):
                    """以单飞防连点锁与表单幂等键收集分录并提交新建记账凭证。"""
                    if submit_lock["busy"]:
                        return
                    if target_status == "posted" and not can_direct_post:
                        show_toast("当前角色无权直接过账，请先保存草稿并提交财务主管审核", "warning")
                        return
                    submit_lock["busy"] = True
                    for b in action_btns:
                        b.disable()
                    active_btn.props("loading")
                    navigated = False
                    try:
                        date_str = (date_input.value or "").strip()
                        desc = (desc_input.value or "").strip()
                        if not date_str:
                            show_toast("请填写凭证日期", "warning")
                            return
                        entries, total_dr, total_cr = await _collect_entries(_acct_map)
                        if (
                            getattr(active_btn, "is_deleted", False)
                            or state.selected_ledger_id != lid
                            or getattr(state, "nav_generation", 0) != snap_gen
                        ):
                            return
                        created = _create_voucher_idempotent(
                            lid, date_str, desc,
                            entries=[{"account_code": e["account_code"], "account_name": e["account_name"],
                                       "summary": e["summary"], "debit": e["debit"], "credit": e["credit"]}
                                     for e in entries],
                            status=target_status,
                            user_id=state.current_user.get("id") if state.current_user else None,
                            idempotency_key=submit_lock["idem_key"],
                        )
                        vn_label = getattr(created, "voucher_no", None) or (created.get("voucher_no") if isinstance(created, dict) else str(created))
                        state._dashboard_cache = None
                        state.selected_voucher_no = vn_label
                        status_txt = "已保存草稿" if target_status == "draft" else "已直接过账"
                        active_btn.props(remove="loading")
                        show_toast(f"✅ 凭证 {vn_label} {status_txt}！", "success")
                        navigated = True
                        _go_journal_list_delayed()
                    except _FormValidationError:
                        return
                    except Exception as e:
                        if not getattr(active_btn, "is_deleted", False):
                            show_toast(friendly_error(e, "保存凭证"), "error")
                    finally:
                        if not navigated:
                            submit_lock["busy"] = False
                            for b in action_btns:
                                if not getattr(b, "is_deleted", False):
                                    try:
                                        b.props(remove="loading")
                                        b.enable()
                                    except Exception:
                                        pass

                draft_save_btn.on_click(lambda: _submit_new_voucher("draft", draft_save_btn))
                if post_save_btn is not None:
                    post_save_btn.on_click(lambda: _submit_new_voucher("posted", post_save_btn))
