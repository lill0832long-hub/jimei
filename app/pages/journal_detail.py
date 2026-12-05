"""凭证详情"""
import os
from nicegui import ui
from app.components.state import state
from app.components.ui_helpers import show_toast, navigate
from app.components.ui_components import EmptyState
from app.services import AuthService, LedgerService, VoucherService
from app.services.print_service import export_a4_vouchers_pdf
from app.utils.error_messages import friendly_error
from app.pages.journal_actions import (
    do_submit_review, do_approve_voucher, do_post_voucher, do_direct_post_voucher,
    show_reverse_dialog, show_reject_dialog, do_delete_voucher,
)


def _back_to_journal_list():
    """安全返回凭证中心列表页签。"""
    try:
        navigate("journal", subtab="list")
    except TypeError:
        navigate("journal_list")


def _print_detail_voucher_a4(voucher_no: str):
    """生成当前凭证的 A4 规范双联套打 PDF 并触发浏览器下载。"""
    try:
        fpath = export_a4_vouchers_pdf(state.selected_ledger_id, voucher_nos=[voucher_no])
        fname = os.path.basename(fpath)
        try:
            ui.download(fpath, filename=fname, media_type="application/pdf")
        except RuntimeError:
            pass
        show_toast(f"✅ A4 凭证套打已生成 → {fname}", "success")
    except Exception as exc:
        show_toast(friendly_error(exc, "生成 A4 凭证套打"), "error")


def render_voucher_detail(voucher_no, *, in_dialog=None):
    """渲染指定凭证的详情卡片、分录明细与按角色控制的流转操作栏；无数据时渲染规范空态卡。"""
    detail = VoucherService.get_detail(state.selected_ledger_id, voucher_no)
    if not detail or not isinstance(detail, dict):
        with ui.card().classes("w-full"):
            EmptyState(
                icon="receipt_long",
                message="未找到该凭证或已切换账套",
                hint="请在左侧凭证列表中重新选择凭证查看详情",
                action=_back_to_journal_list if state.current_page == "voucher_detail" else None,
                action_label="返回凭证列表" if state.current_page == "voucher_detail" else None,
            )
        return
    lid = state.selected_ledger_id
    user = state.current_user
    eff_role = AuthService.get_effective_role(user, ledger_id=lid)
    can_edit = AuthService.check_permission(user, "edit_voucher", ledger_id=lid)
    can_submit = AuthService.check_permission(user, "submit_review", ledger_id=lid)
    can_delete = AuthService.check_permission(user, "delete_voucher", ledger_id=lid)
    can_approve = AuthService.check_permission(user, "approve_voucher", ledger_id=lid)
    can_reject = AuthService.check_permission(user, "reject_voucher", ledger_id=lid)
    can_post = AuthService.check_permission(user, "post_voucher", ledger_id=lid)
    can_reverse = AuthService.check_permission(user, "reverse_voucher", ledger_id=lid)
    can_direct_post = can_approve and can_post

    maker_id = detail.get("created_by")
    cur_uid = user.get("id") if isinstance(user, dict) else None
    is_same_maker = (
        maker_id not in (None, "")
        and cur_uid not in (None, "")
        and int(maker_id) == int(cur_uid)
    )
    is_own_draft = (maker_id in (None, "") or cur_uid in (None, "") or int(maker_id) == int(cur_uid))
    can_edit_this = can_edit and (eff_role not in ("accountant_cashier", "accountant") or is_own_draft)
    can_delete_this = can_delete and (eff_role not in ("accountant_cashier", "accountant") or is_own_draft)
    try:
        self_approval_on = bool(LedgerService.get_self_approval_mode(lid)) if lid else False
    except Exception:
        self_approval_on = False
    sod_blocked = is_same_maker and eff_role != "admin" and not self_approval_on
    status = detail.get("status", "draft")
    status_labels = {
        "draft": "草稿", "pending_review": "待审核", "approved": "已审核",
        "rejected": "已驳回", "posted": "已过账", "reversed": "已冲销",
    }
    status_colors = {
        "draft": "orange", "pending_review": "blue", "approved": "teal",
        "rejected": "deep-orange", "posted": "green", "reversed": "red",
    }

    def _close_host():
        """如当前详情位于窄屏弹窗中，操作完成后关闭宿主弹窗。"""
        if in_dialog is not None and not getattr(in_dialog, "is_deleted", False):
            try:
                in_dialog.close()
            except Exception:
                pass

    # 流程可视化：草稿 → 待审核 → 已审核 → 已过账
    flow_steps = [
        ("draft",          "草稿",   "edit"),
        ("pending_review", "待审核", "hourglass_empty"),
        ("approved",       "已审核", "verified"),
        ("posted",         "已过账", "check_circle"),
    ]
    _order = {"draft": 0, "rejected": 0, "pending_review": 1, "approved": 2, "posted": 3, "reversed": 3}
    cur_rank = _order.get(status, 0)
    with ui.card().classes("w-full").props("flat" if in_dialog is not None else ""):
        # ── 流程进度条 ──
        with ui.card_section().classes("py-1.5 px-3 border-b").style("border-color:var(--c-border-light)"):
            with ui.row().classes("items-center justify-center gap-0 flex-wrap vc-flow-bar"):
                for i, (skey, slabel, sicon) in enumerate(flow_steps):
                    is_active = status == skey
                    is_passed = i < cur_rank
                    if i > 0:
                        ui.element("div").style(
                            f"width:28px;height:2px;background:{'var(--c-success)' if is_passed or is_active else 'var(--c-border)'};flex-shrink:0"
                        )
                    with ui.column().classes("items-center gap-0").style("cursor:default"):
                        ui.icon(sicon).style(
                            f"font-size:20px;color:{'var(--c-success)' if is_passed else 'var(--c-primary)' if is_active else 'var(--c-border)'}"
                        )
                        ui.label(slabel).style(
                            f"font-size:10px;color:{'var(--c-success)' if is_passed else 'var(--c-primary)' if is_active else 'var(--c-text-muted)'}"
                        )

        # ── 头部信息 ──
        with ui.card_section().classes("py-2 px-3 border-b").style("border-color:var(--c-border-light);background:var(--c-bg-hover)"):
            with ui.row().classes("items-center justify-between flex-wrap gap-2"):
                with ui.row().classes("items-center gap-2 flex-wrap"):
                    ui.label(voucher_no).classes("font-bold text-base").style("color:var(--c-text-primary)")
                    ui.badge(status_labels.get(status, status), color=status_colors.get(status, "grey"))
                with ui.row().classes("gap-3 flex-wrap text-xs").style("color:var(--c-text-muted)"):
                    ui.label(f"📅 {detail.get('date', '')}")
                    ui.label(f"📝 {detail.get('description', '')}")

        # ── 分录明细（紧凑 3 列合并科目代码+名称，杜绝窄栏贷方金额裁切）──
        entries = detail.get("entries", [])
        cols = [
            {"name": "account", "label": "科目", "field": "account", "align": "left"},
            {"name": "debit", "label": "借方", "field": "debit", "align": "right", "classes": "tabular-nums"},
            {"name": "credit", "label": "贷方", "field": "credit", "align": "right", "classes": "tabular-nums"},
        ]
        rows = [{
            **e,
            "account": f'{e.get("account_code", "")} {e.get("account_name", "")}'.strip(),
            "debit": f'{e["debit"]:,.2f}' if e.get("debit") else "",
            "credit": f'{e["credit"]:,.2f}' if e.get("credit") else "",
        } for e in entries]
        ui.table(columns=cols, rows=rows, row_key="id", pagination=False).props("dense flat").classes("w-full text-xs voucher-detail-table")

        # ── 合计行 ──
        with ui.card_section().classes("py-1 px-3"):
            with ui.row().classes("justify-end gap-4 text-sm"):
                ui.label(f"借：¥{detail.get('total_debit', 0):,.2f}").style("color:var(--c-danger)")
                ui.label(f"贷：¥{detail.get('total_credit', 0):,.2f}").style("color:var(--c-primary)")

        # ── 操作记录时间线 ──
        try:
            _wf_list = VoucherService.get_workflow_history(state.selected_ledger_id, voucher_no)
        except Exception:
            _wf_list = []
        with ui.card_section().classes("py-2 px-3 border-t"):
            ui.label("操作记录").classes("text-xs font-semibold mb-1").style("color:var(--c-text-secondary)")
            if _wf_list:
                for _wf in _wf_list:
                    _action = _wf.get("action", "")
                    _from = _wf.get("from_status", "")
                    _to = _wf.get("to_status", "")
                    _user = _wf.get("username", "系统")
                    _time = _wf.get("created_at", "")
                    _comment = _wf.get("comment", "")
                    _action_labels = {
                        "create": "创建", "submit": "提交审核", "approve": "审核通过",
                        "reject": "驳回", "post": "过账", "reverse": "冲销", "delete": "删除",
                    }
                    _action_label = _action_labels.get(_action, _action)
                    with ui.row().classes("items-center gap-2 text-xs").style("color:var(--c-text-muted)"):
                        ui.label(f"[{_time}]" if _time else "").classes("text-xs").style("color:var(--c-text-muted);white-space:nowrap")
                        ui.label(f"{_user}").classes("text-xs font-medium").style("color:var(--c-text-secondary)")
                        ui.label(f"{_action_label}").classes("text-xs").style("color:var(--c-primary)")
                        if _from and _to:
                            ui.label(f"({_from} → {_to})").classes("text-xs").style("color:var(--c-text-muted)")
                        if _comment:
                            ui.label(f"备注: {_comment}").classes("text-xs").style("color:var(--c-text-muted)")
            else:
                ui.label("暂无操作记录").classes("text-xs").style("color:var(--c-text-muted)")

        # ── 制单≠审核 职责分离内控友好提示 ──
        show_sod_tip = (
            (status in ("pending_review", "approved") and sod_blocked)
            or (status in ("draft", "rejected") and can_direct_post and sod_blocked)
        )
        if show_sod_tip:
            with ui.card_section().classes("py-1.5 px-3"):
                with ui.row().classes("w-full items-start gap-2 p-2 rounded").style(
                    "background:#FFFBEB;border:1px solid #FDE68A;"
                ):
                    ui.icon("gpp_maybe", color="amber-9", size="18px").classes("shrink-0 mt-0.5")
                    if can_approve or can_post:
                        ui.label(
                            "内控提示（制单 ≠ 审核）：您是本凭证制单人，不可审核或过账本人凭证；"
                            "请由其他财务主管审核，或由老板在「系统设置 → 账套与企业」开启小微单人自审模式。"
                        ).classes("text-xs text-amber-10 flex-1")
                    else:
                        ui.label(
                            "内控提示（制单 ≠ 审核）：本凭证由您制单并提交，请等待财务主管完成审核与过账。"
                        ).classes("text-xs text-amber-10 flex-1")

        # ── 操作按钮（按 RBAC 权限矩阵与状态显示，全状态支持 A4 规范套打）──
        with ui.card_section().classes("py-1.5 px-3"):
            with ui.row().classes("justify-end gap-2 flex-wrap vc-detail-actions"):
                ui.button("A4 套打", icon="print", color="blue", on_click=lambda: _print_detail_voucher_a4(voucher_no)).props("dense outline no-caps")
                if status in ("draft", "rejected"):
                    if can_edit_this:
                        ui.button("编辑", icon="edit", on_click=lambda: (_close_host(), _show_edit_dialog(detail))).props("flat dense no-caps")
                    if can_submit:
                        ui.button("提交审核", color="blue", on_click=lambda: do_submit_review(voucher_no, on_done=_close_host)).props("dense text-sm no-caps")
                    if can_direct_post:
                        dp_btn = ui.button("直接过账", color="green", on_click=lambda: do_direct_post_voucher(voucher_no, on_done=_close_host)).props("dense text-sm no-caps")
                        if sod_blocked:
                            dp_btn.disable()
                            dp_btn.tooltip("制单人不可直接过账本人凭证")
                    if status == "draft" and can_delete_this:
                        ui.button("删除", icon="delete", color="red", on_click=lambda: do_delete_voucher(voucher_no, on_done=_close_host)).props("flat dense no-caps")
                elif status == "pending_review":
                    if can_approve or can_reject:
                        if can_approve:
                            ap_btn = ui.button("审核通过", icon="check", color="green", on_click=lambda: do_approve_voucher(voucher_no, on_done=_close_host)).props("flat dense no-caps")
                            if sod_blocked:
                                ap_btn.disable()
                                ap_btn.tooltip("制单人不可审核本人凭证")
                        if can_reject:
                            rj_btn = ui.button("驳回", icon="close", color="red", on_click=lambda: show_reject_dialog(voucher_no, on_done=_close_host)).props("flat dense no-caps")
                            if sod_blocked:
                                rj_btn.disable()
                                rj_btn.tooltip("制单人不可驳回本人凭证")
                    else:
                        ui.label("等待财务主管审核中...").classes("text-sm").style("color:var(--c-text-muted)")
                elif status == "approved":
                    if can_post:
                        ps_btn = ui.button("过账", icon="check_circle", color="green", on_click=lambda: do_post_voucher(voucher_no, on_done=_close_host)).props("dense text-sm no-caps")
                        if sod_blocked:
                            ps_btn.disable()
                            ps_btn.tooltip("制单人不可过账本人凭证")
                    else:
                        ui.label("已审核，等待财务主管过账...").classes("text-sm").style("color:var(--c-text-muted)")
                elif status == "posted":
                    if can_reverse:
                        ui.button("冲销", icon="undo", color="orange", on_click=lambda: show_reverse_dialog(voucher_no, on_done=_close_host)).props("flat dense no-caps")
                elif status == "reversed":
                    ui.label("已冲销").classes("text-sm").style("color:var(--c-danger)")


def show_voucher_detail_dialog(voucher_no: str):
    """在手机或平板窄屏下以三段式模态弹窗展示完整凭证详情与快捷流转操作。"""
    state.selected_voucher_no = voucher_no
    dlg = ui.dialog()
    with dlg, ui.card().classes("w-[640px] max-w-[95vw] ocr-dialog-card").style(
        "display:flex;flex-direction:column;flex-wrap:nowrap;max-height:88vh;overflow:hidden;padding:0;gap:0;"
    ):
        with ui.card_section().classes("ocr-dialog-header shrink-0").style(
            "flex:0 0 auto;padding:10px 14px;border-bottom:1px solid var(--c-border-light);"
        ):
            with ui.row().classes("w-full items-center justify-between gap-2"):
                with ui.row().classes("items-center gap-2"):
                    ui.icon("receipt_long", color="primary", size="20px")
                    ui.label(f"凭证详情 · {voucher_no}").classes("text-base font-bold")
                ui.button(icon="close", on_click=dlg.close).props("flat round dense")
        with ui.card_section().classes("ocr-dialog-body flex-1 min-h-0 overflow-y-auto").style(
            "flex:1 1 auto;min-height:0;overflow-y:auto;padding:10px 12px;"
        ):
            render_voucher_detail(voucher_no, in_dialog=dlg)
        with ui.card_section().classes("ocr-dialog-footer shrink-0 row justify-end").style(
            "flex:0 0 auto;padding:8px 14px;border-top:1px solid var(--c-border-light);background:#FFFFFF;"
        ):
            ui.button("关闭", on_click=dlg.close).props("flat no-caps")
    dlg.open()


def render_voucher_detail_page():
    """页面路由入口 — 带返回凭证列表导航条与空态引导，避免死胡同。"""
    with ui.row().classes("w-full items-center justify-between mb-3 gap-2 flex-wrap"):
        ui.button("返回凭证列表", icon="arrow_back", color="primary", on_click=_back_to_journal_list).props("flat dense no-caps")
        if state.selected_voucher_no:
            ui.label(f"凭证详情 · {state.selected_voucher_no}").classes("text-sm font-semibold").style("color:var(--c-text-secondary)")
    if state.selected_voucher_no:
        render_voucher_detail(state.selected_voucher_no)
    else:
        with ui.card().classes("w-full"):
            EmptyState(
                icon="receipt_long",
                message="请先选择一张凭证",
                hint="返回凭证列表选择需要查看或编辑的凭证",
                action=_back_to_journal_list,
                action_label="返回凭证列表",
            )


def _show_edit_dialog(detail):
    # deferred to avoid circular import: journal_form_v2 -> ui_helpers -> journal_detail
    """延迟导入并打开凭证编辑弹窗以避免模块循环依赖。"""
    from app.pages.journal_form_v2 import show_edit_voucher_dialog
    show_edit_voucher_dialog(detail)
