"""凭证详情"""
import os
from nicegui import ui
from app.components.state import state
from app.components.ui_helpers import show_toast
from app.services import VoucherService
from app.services.print_service import export_a4_vouchers_pdf
from app.utils.error_messages import friendly_error
from app.pages.journal_actions import (
    do_submit_review, do_approve_voucher, do_post_voucher, do_direct_post_voucher,
    show_reverse_dialog, show_reject_dialog, do_delete_voucher,
)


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


def render_voucher_detail(voucher_no):
    """渲染指定凭证的详情卡片、分录明细与按角色控制的流转操作栏。"""
    detail = VoucherService.get_detail(state.selected_ledger_id, voucher_no)
    if not detail or not isinstance(detail, dict):
        return
    user = state.current_user
    role = user.get("role", "viewer") if user else "viewer"
    status = detail.get("status", "draft")
    status_labels = {
        "draft": "草稿", "pending_review": "待审核", "approved": "已审核",
        "rejected": "已驳回", "posted": "已过账", "reversed": "已冲销",
    }
    status_colors = {
        "draft": "orange", "pending_review": "blue", "approved": "teal",
        "rejected": "deep-orange", "posted": "green", "reversed": "red",
    }

    # 流程可视化：草稿 → 待审核 → 已审核 → 已过账
    flow_steps = [
        ("draft",          "草稿",   "edit"),
        ("pending_review", "待审核", "hourglass_empty"),
        ("approved",       "已审核", "verified"),
        ("posted",         "已过账", "check_circle"),
    ]
    _order = {"draft": 0, "rejected": 0, "pending_review": 1, "approved": 2, "posted": 3, "reversed": 3}
    cur_rank = _order.get(status, 0)
    with ui.card().classes("w-full"):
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

        # ── 操作按钮（按状态显示，全状态支持 A4 规范套打）──
        with ui.card_section().classes("py-1.5 px-3"):
            with ui.row().classes("justify-end gap-2 flex-wrap vc-detail-actions"):
                ui.button("A4 套打", icon="print", color="blue", on_click=lambda: _print_detail_voucher_a4(voucher_no)).props("dense outline no-caps")
                if status in ("draft", "rejected"):
                    if role in ("admin", "accountant"):
                        ui.button("编辑", icon="edit", on_click=lambda: _show_edit_dialog(detail)).props("flat dense")
                        ui.button("提交审核", color="blue", on_click=lambda: do_submit_review(voucher_no)).props("dense text-sm")
                        ui.button("直接过账", color="green", on_click=lambda: do_direct_post_voucher(voucher_no)).props("dense text-sm")
                        if status == "draft":
                            ui.button("删除", icon="delete", color="red", on_click=lambda: do_delete_voucher(voucher_no)).props("flat dense")
                elif status == "pending_review":
                    if role in ("admin", "reviewer"):
                        ui.button("审核通过", icon="check", color="green", on_click=lambda: do_approve_voucher(voucher_no)).props("flat dense")
                        ui.button("驳回", icon="close", color="red", on_click=lambda: show_reject_dialog(voucher_no)).props("flat dense")
                    else:
                        ui.label("等待审核中...").classes("text-sm").style("color:var(--c-text-muted)")
                elif status == "approved":
                    if role in ("admin", "poster", "accountant"):
                        ui.button("过账", icon="check_circle", color="green", on_click=lambda: do_post_voucher(voucher_no)).props("dense text-sm")
                    else:
                        ui.label("已审核，等待过账...").classes("text-sm").style("color:var(--c-text-muted)")
                elif status == "posted":
                    if role in ("admin", "poster"):
                        ui.button("冲销", icon="undo", color="orange", on_click=lambda: show_reverse_dialog(voucher_no)).props("flat dense")
                elif status == "reversed":
                    ui.label("已冲销").classes("text-sm").style("color:var(--c-danger)")


def render_voucher_detail_page():
    """页面路由入口 — 从 state 读取凭证号"""
    if state.selected_voucher_no:
        render_voucher_detail(state.selected_voucher_no)
    else:
        ui.label("请先选择一张凭证").classes("text-center p-8").style("color:var(--c-text-muted)")


def _show_edit_dialog(detail):
    # deferred to avoid circular import: journal_form_v2 -> ui_helpers -> journal_detail
    """延迟导入并打开凭证编辑弹窗以避免模块循环依赖。"""
    from app.pages.journal_form_v2 import show_edit_voucher_dialog
    show_edit_voucher_dialog(detail)
