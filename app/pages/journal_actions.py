"""凭证操作 — 过账/冲销/删除/审核"""
from nicegui import ui
from app.components.state import state
from app.components.ui_helpers import show_toast, refresh_main
from app.services import VoucherService
from app.utils.error_messages import friendly_error


def _get_user_id():
    """获取当前登录用户的 ID，未登录时返回 None。"""
    return state.current_user.get("id") if state.current_user else None


def _invalidate_dashboard_cache():
    """凭证状态或数据变更后立即失效仪表盘快照缓存。"""
    state._dashboard_cache = None


def do_submit_review(voucher_no):
    """将指定凭证提交进入待审核状态并刷新界面。"""
    try:
        lid = state.selected_ledger_id
        VoucherService.submit_for_review(lid, voucher_no, user_id=_get_user_id())
        _invalidate_dashboard_cache()
        show_toast(f"凭证 {voucher_no} 已提交审核", "info")
        refresh_main()
    except Exception as e:
        show_toast(friendly_error(e, "提交凭证审核"), "error")


def do_approve_voucher(voucher_no):
    """审核通过指定凭证并刷新界面状态。"""
    try:
        lid = state.selected_ledger_id
        VoucherService.approve(lid, voucher_no, user_id=_get_user_id())
        _invalidate_dashboard_cache()
        show_toast(f"凭证 {voucher_no} 已审核通过，请点击「过账」完成入账", "success")
        refresh_main()
    except Exception as e:
        show_toast(friendly_error(e, "审核凭证"), "error")


def do_direct_post_voucher(voucher_no):
    """草稿/待审核凭证直接审核并过账"""
    try:
        lid = state.selected_ledger_id
        VoucherService.approve_and_post(lid, voucher_no, user_id=_get_user_id())
        _invalidate_dashboard_cache()
        show_toast(f"✅ 凭证 {voucher_no} 已审核并过账", "success")
        refresh_main()
    except Exception as e:
        show_toast(friendly_error(e, "直接过账凭证"), "error")


def do_reject_voucher(voucher_no, reason="审核拒绝"):
    """驳回指定凭证审核并记录驳回原因。"""
    try:
        lid = state.selected_ledger_id
        VoucherService.reject(lid, voucher_no, reason=reason, user_id=_get_user_id())
        _invalidate_dashboard_cache()
        show_toast(f"凭证 {voucher_no} 已退回草稿", "warning")
        refresh_main()
    except Exception as e:
        show_toast(friendly_error(e, "驳回凭证"), "error")


def show_reject_dialog(voucher_no):
    """驳回对话框（带原因输入）"""
    d = ui.dialog()
    with d, ui.card().classes("w-96 max-w-[95vw]"):
        with ui.card_section():
            ui.label(f"❌ 驳回凭证 {voucher_no}").classes("text-lg font-bold").style("color:var(--c-danger)")
            reason_input = ui.input("驳回原因", placeholder="请输入驳回原因").props("outlined").classes("w-full mt-2")
        with ui.card_section():
            with ui.row().classes("justify-end gap-2"):
                ui.button("取消", on_click=d.close)
                ui.button("确认驳回", color="red",
                          on_click=lambda: (do_reject_voucher(voucher_no, reason_input.value), d.close()))
    d.open()


def _extract_voucher_no(result, fallback: str) -> str:
    """从凭证服务返回值（ORM 对象、字典或字符串）中安全提取凭证号文本。"""
    if isinstance(result, str) and result.strip():
        return result.strip()
    if isinstance(result, dict):
        vno = result.get("voucher_no")
        if vno:
            return str(vno)
    vno = getattr(result, "voucher_no", None)
    if vno:
        return str(vno)
    return str(fallback or "")


def do_post_voucher(voucher_no):
    """将已审核凭证正式过账记入总账并刷新缓存。"""
    try:
        lid = state.selected_ledger_id
        VoucherService.post(lid, voucher_no, user_id=_get_user_id())
        _invalidate_dashboard_cache()
        show_toast(f"凭证 {voucher_no} 已过账", "success")
        refresh_main()
    except Exception as e:
        show_toast(friendly_error(e, "凭证过账"), "error")


def do_delete_voucher(voucher_no):
    """删除指定草稿或未过账凭证并刷新凭证列表。"""
    try:
        lid = state.selected_ledger_id
        VoucherService.delete(voucher_no, ledger_id=lid, user_id=_get_user_id())
        _invalidate_dashboard_cache()
        show_toast(f"✅ 凭证 {voucher_no} 已删除", "success")
        state.selected_voucher_no = None
        refresh_main()
    except Exception as e:
        show_toast(friendly_error(e, "删除凭证"), "error")


def show_reverse_dialog(voucher_no):
    """弹出红字冲销已过账凭证的原因录入对话框。"""
    d = ui.dialog()
    with d, ui.card().classes("w-96 max-w-[95vw]"):
        with ui.card_section():
            ui.label(f"🔄 冲销凭证 {voucher_no}").classes("text-lg font-bold")
            ui.label("冲销后该凭证将标记为已冲销，其发生额将从账簿与报表中自动回退").style("color:var(--c-text-secondary)")
            reason_input = ui.input("冲销原因", placeholder="选填").props("outlined").classes("w-full mt-2")
        with ui.card_section():
            with ui.row().classes("justify-end gap-2"):
                ui.button("取消", on_click=d.close)
                ui.button("确认冲销", color="red", on_click=lambda: _do_reverse(d, voucher_no, reason_input.value))
    d.open()


def _do_reverse(d, voucher_no, reason):
    """执行凭证红字冲销并严格按当前账套与操作人落库，完成后刷新页面。"""
    try:
        lid = state.selected_ledger_id
        res = VoucherService.reverse(
            voucher_no,
            reason or "",
            user_id=_get_user_id(),
            ledger_id=lid,
        )
        rev_no = _extract_voucher_no(res, voucher_no)
        _invalidate_dashboard_cache()
        if rev_no and rev_no != str(voucher_no):
            show_toast(f"✅ 凭证 {voucher_no} 已冲销，冲销凭证：{rev_no}", "success")
        else:
            show_toast(f"✅ 凭证 {voucher_no} 已冲销", "success")
        d.close()
        refresh_main()
    except Exception as e:
        show_toast(friendly_error(e, "冲销凭证"), "error")
