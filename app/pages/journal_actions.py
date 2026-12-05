"""凭证操作 — 过账/冲销/删除/审核（严格校验细粒度 RBAC 与制单≠审核内控）"""
import inspect
from nicegui import ui
from app.components.state import state
from app.components.ui_helpers import show_toast, refresh_main, navigate
from app.services import AuthService, VoucherService
from app.utils.error_messages import friendly_error

_IN_FLIGHT_ACTIONS: set = set()


def _get_actor():
    """获取当前已登录操作者字典，未登录时返回 None。"""
    return state.current_user if isinstance(state.current_user, dict) else None


def _get_user_id():
    """获取当前登录用户的 ID，未登录时返回 None。"""
    return state.current_user.get("id") if state.current_user else None


def _call_with_actor(fn, *args, **kwargs):
    """兼容透传 actor 参数调用凭证服务层方法，自动适配服务端 RBAC 与制单≠审核校验。"""
    actor = _get_actor()
    if actor is not None:
        try:
            sig = inspect.signature(fn)
            if "actor" in sig.parameters:
                kwargs["actor"] = actor
        except Exception:
            pass
    return fn(*args, **kwargs)


def _invalidate_dashboard_cache():
    """凭证状态或数据变更后立即失效仪表盘快照缓存。"""
    state._dashboard_cache = None


def _navigate_journal_list_safe():
    """通过短延时安全返回凭证列表子页，避免详情页删单后滞留空屏。"""
    def _go():
        """执行延迟切换至凭证中心列表页签。"""
        try:
            navigate("journal", subtab="list")
        except TypeError:
            navigate("journal_list")
    ui.timer(0.05, _go, once=True)


def do_submit_review(voucher_no, on_done=None):
    """将指定凭证提交进入待审核状态并刷新界面（内置并发防连点锁与权限校验）。"""
    lid = state.selected_ledger_id
    if not AuthService.check_permission(_get_actor(), "submit_review", ledger_id=lid):
        show_toast("当前角色无权提交凭证审核", "error")
        return False
    lock_key = ("submit", lid, str(voucher_no))
    if lock_key in _IN_FLIGHT_ACTIONS:
        return False
    _IN_FLIGHT_ACTIONS.add(lock_key)
    try:
        _call_with_actor(VoucherService.submit_for_review, lid, voucher_no, user_id=_get_user_id())
        _invalidate_dashboard_cache()
        show_toast(f"凭证 {voucher_no} 已提交审核", "info")
        if callable(on_done):
            on_done()
        refresh_main()
        return True
    except Exception as e:
        show_toast(friendly_error(e, "提交凭证审核"), "error")
        return False
    finally:
        _IN_FLIGHT_ACTIONS.discard(lock_key)


def do_approve_voucher(voucher_no, on_done=None):
    """审核通过指定凭证并刷新界面状态（内置并发防连点锁与制单≠审核校验）。"""
    lid = state.selected_ledger_id
    if not AuthService.check_permission(_get_actor(), "approve_voucher", ledger_id=lid):
        show_toast("当前角色无权审核凭证", "error")
        return False
    lock_key = ("approve", lid, str(voucher_no))
    if lock_key in _IN_FLIGHT_ACTIONS:
        return False
    _IN_FLIGHT_ACTIONS.add(lock_key)
    try:
        _call_with_actor(VoucherService.approve, lid, voucher_no, user_id=_get_user_id())
        _invalidate_dashboard_cache()
        show_toast(f"凭证 {voucher_no} 已审核通过，请点击「过账」完成入账", "success")
        if callable(on_done):
            on_done()
        refresh_main()
        return True
    except Exception as e:
        show_toast(friendly_error(e, "审核凭证"), "error")
        return False
    finally:
        _IN_FLIGHT_ACTIONS.discard(lock_key)


def do_direct_post_voucher(voucher_no, on_done=None):
    """草稿/待审核凭证直接审核并过账（内置并发防连点锁与制单≠审核校验）。"""
    lid = state.selected_ledger_id
    actor = _get_actor()
    if not (
        AuthService.check_permission(actor, "approve_voucher", ledger_id=lid)
        and AuthService.check_permission(actor, "post_voucher", ledger_id=lid)
    ):
        show_toast("当前角色无权直接审核并过账凭证，请点击「提交审核」交由财务主管审批", "error")
        return False
    lock_key = ("direct_post", lid, str(voucher_no))
    if lock_key in _IN_FLIGHT_ACTIONS:
        return False
    _IN_FLIGHT_ACTIONS.add(lock_key)
    try:
        _call_with_actor(VoucherService.approve_and_post, lid, voucher_no, user_id=_get_user_id())
        _invalidate_dashboard_cache()
        show_toast(f"凭证 {voucher_no} 已审核并过账", "success")
        if callable(on_done):
            on_done()
        refresh_main()
        return True
    except Exception as e:
        show_toast(friendly_error(e, "直接过账凭证"), "error")
        return False
    finally:
        _IN_FLIGHT_ACTIONS.discard(lock_key)


def do_reject_voucher(voucher_no, reason="审核拒绝", *, auto_refresh: bool = True):
    """驳回指定凭证审核并记录驳回原因，返回是否成功供弹窗控制关闭时序。"""
    lid = state.selected_ledger_id
    if not AuthService.check_permission(_get_actor(), "reject_voucher", ledger_id=lid):
        show_toast("当前角色无权驳回凭证", "error")
        return False
    lock_key = ("reject", lid, str(voucher_no))
    if lock_key in _IN_FLIGHT_ACTIONS:
        return False
    _IN_FLIGHT_ACTIONS.add(lock_key)
    try:
        _call_with_actor(VoucherService.reject, lid, voucher_no, reason=reason, user_id=_get_user_id())
        _invalidate_dashboard_cache()
        show_toast(f"凭证 {voucher_no} 已退回草稿", "warning")
        if auto_refresh:
            refresh_main()
        return True
    except Exception as e:
        show_toast(friendly_error(e, "驳回凭证"), "error")
        return False
    finally:
        _IN_FLIGHT_ACTIONS.discard(lock_key)


def show_reject_dialog(voucher_no, on_done=None):
    """驳回对话框（带原因输入，仅成功提交后先关窗再刷新且带防连点锁）。"""
    d = ui.dialog()
    busy = {"active": False}
    with d, ui.card().classes("w-96 max-w-[95vw]"):
        with ui.card_section():
            ui.label(f"驳回凭证 {voucher_no}").classes("text-lg font-bold").style("color:var(--c-danger)")
            reason_input = ui.input("驳回原因", placeholder="请输入驳回原因").props("outlined").classes("w-full mt-2")
        with ui.card_section():
            with ui.row().classes("justify-end gap-2"):
                ui.button("取消", on_click=d.close).props("flat no-caps")
                confirm_btn = ui.button("确认驳回", color="red").props("no-caps")

                def _on_confirm():
                    """执行驳回提交，仅在成功后关闭对话框并刷新页面。"""
                    if busy["active"]:
                        return
                    busy["active"] = True
                    confirm_btn.disable()
                    ok = False
                    try:
                        ok = do_reject_voucher(voucher_no, reason_input.value or "审核拒绝", auto_refresh=False)
                        if ok:
                            d.close()
                            if callable(on_done):
                                on_done()
                            refresh_main()
                    finally:
                        if not ok:
                            busy["active"] = False
                            if not getattr(confirm_btn, "is_deleted", False):
                                confirm_btn.enable()

                confirm_btn.on_click(_on_confirm)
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


def do_post_voucher(voucher_no, on_done=None):
    """将已审核凭证正式过账记入总账并刷新缓存（内置并发防连点锁与权限校验）。"""
    lid = state.selected_ledger_id
    if not AuthService.check_permission(_get_actor(), "post_voucher", ledger_id=lid):
        show_toast("当前角色无权执行凭证过账", "error")
        return False
    lock_key = ("post", lid, str(voucher_no))
    if lock_key in _IN_FLIGHT_ACTIONS:
        return False
    _IN_FLIGHT_ACTIONS.add(lock_key)
    try:
        _call_with_actor(VoucherService.post, lid, voucher_no, user_id=_get_user_id())
        _invalidate_dashboard_cache()
        show_toast(f"凭证 {voucher_no} 已过账", "success")
        if callable(on_done):
            on_done()
        refresh_main()
        return True
    except Exception as e:
        show_toast(friendly_error(e, "凭证过账"), "error")
        return False
    finally:
        _IN_FLIGHT_ACTIONS.discard(lock_key)


def do_delete_voucher(voucher_no, on_done=None):
    """删除指定草稿或未过账凭证；若位于独立详情页则自动退回凭证列表。"""
    lid = state.selected_ledger_id
    if not AuthService.check_permission(_get_actor(), "delete_voucher", ledger_id=lid):
        show_toast("当前角色无权删除凭证", "error")
        return False
    lock_key = ("delete", lid, str(voucher_no))
    if lock_key in _IN_FLIGHT_ACTIONS:
        return False
    _IN_FLIGHT_ACTIONS.add(lock_key)
    try:
        _call_with_actor(VoucherService.delete, voucher_no, ledger_id=lid, user_id=_get_user_id())
        _invalidate_dashboard_cache()
        show_toast(f"凭证 {voucher_no} 已删除", "success")
        state.selected_voucher_no = None
        if callable(on_done):
            on_done()
        if state.current_page == "voucher_detail":
            _navigate_journal_list_safe()
        else:
            refresh_main()
        return True
    except Exception as e:
        show_toast(friendly_error(e, "删除凭证"), "error")
        return False
    finally:
        _IN_FLIGHT_ACTIONS.discard(lock_key)


def show_reverse_dialog(voucher_no, on_done=None):
    """弹出红字冲销已过账凭证的原因录入对话框（含防连点锁与安全关窗时序）。"""
    d = ui.dialog()
    busy = {"active": False}
    with d, ui.card().classes("w-96 max-w-[95vw]"):
        with ui.card_section():
            ui.label(f"冲销凭证 {voucher_no}").classes("text-lg font-bold")
            ui.label("冲销后该凭证将标记为已冲销，其发生额将从账簿与报表中自动回退").style("color:var(--c-text-secondary)")
            reason_input = ui.input("冲销原因", placeholder="选填").props("outlined").classes("w-full mt-2")
        with ui.card_section():
            with ui.row().classes("justify-end gap-2"):
                ui.button("取消", on_click=d.close).props("flat no-caps")
                confirm_btn = ui.button("确认冲销", color="red").props("no-caps")

                def _on_confirm():
                    """执行防连点红字冲销提交。"""
                    if busy["active"]:
                        return
                    busy["active"] = True
                    confirm_btn.disable()
                    ok = False
                    try:
                        ok = _do_reverse(d, voucher_no, reason_input.value, on_done=on_done)
                    finally:
                        if not ok:
                            busy["active"] = False
                            if not getattr(confirm_btn, "is_deleted", False):
                                confirm_btn.enable()

                confirm_btn.on_click(_on_confirm)
    d.open()


def _do_reverse(d, voucher_no, reason, on_done=None):
    """执行凭证红字冲销并严格按当前账套与权限校验落库，完成后关闭弹窗并刷新。"""
    lid = state.selected_ledger_id
    if not AuthService.check_permission(_get_actor(), "reverse_voucher", ledger_id=lid):
        show_toast("当前角色无权冲销凭证", "error")
        return False
    lock_key = ("reverse", lid, str(voucher_no))
    if lock_key in _IN_FLIGHT_ACTIONS:
        return False
    _IN_FLIGHT_ACTIONS.add(lock_key)
    try:
        res = _call_with_actor(
            VoucherService.reverse,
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
        if callable(on_done):
            on_done()
        refresh_main()
        return True
    except Exception as e:
        show_toast(friendly_error(e, "冲销凭证"), "error")
        return False
    finally:
        _IN_FLIGHT_ACTIONS.discard(lock_key)
