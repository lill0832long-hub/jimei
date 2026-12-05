"""审计日志 — 独立页面"""
from nicegui import ui
from app.components.ui_components import SectionHeader
from app.components.state import state
from app.components.ui_helpers import show_toast
from app.services import AuthService
from app.utils.error_messages import friendly_error


def _resolve_audit_ledger_id(requested_lid=None):
    """按当前用户多账套授权列表与审计日志权限解析可查询的安全账套 ID。"""
    actor = state.current_user if isinstance(state.current_user, dict) else None
    if not actor:
        return None, False
    if actor.get("role") == "admin":
        target = requested_lid if requested_lid is not None else state.selected_ledger_id
        if not AuthService.check_permission(actor, "view_audit_log", ledger_id=target):
            return None, False
        return target, True

    auth_ids = AuthService.get_authorized_ledger_ids(actor)
    if requested_lid is not None:
        try:
            req_int = int(requested_lid)
        except (TypeError, ValueError):
            return None, False
        if req_int not in auth_ids or not AuthService.can_access_ledger(actor, req_int):
            return None, False
        if not AuthService.check_permission(actor, "view_audit_log", ledger_id=req_int):
            return None, False
        return req_int, True

    sel = state.selected_ledger_id
    candidate = int(sel) if (sel is not None and int(sel) in auth_ids) else (auth_ids[0] if auth_ids else None)
    if candidate is None:
        return None, AuthService.check_permission(actor, "view_audit_log")
    if not AuthService.check_permission(actor, "view_audit_log", ledger_id=candidate):
        return None, False
    return candidate, True


def render_audit_log():
    """渲染操作审计日志页面，支持按模块、动作与日期区间筛选查询（支持多账套授权角色）。"""
    lid, allowed = _resolve_audit_ledger_id(state.selected_ledger_id)
    if not allowed:
        with ui.card().classes("w-full"):
            with ui.card_section().classes("py-6 px-4"):
                ui.label("无权查看审计日志").classes("text-base font-bold text-negative")
                ui.label("仅老板、财务主管、全能企业主或超级管理员可查看已授权账套的审计日志。").classes("text-sm mt-1").style("color:var(--c-text-muted)")
        return
    if not lid:
        with ui.card().classes("w-full"):
            with ui.card_section():
                ui.label("⚠️ 请先选择账套").classes("text-warning")
        return

    table_ref = [None]

    with ui.card().classes("w-full"):
        SectionHeader("审计日志", icon="list_alt")

        # ── 筛选区 ──
        with ui.card_section().classes("py-2 px-4 border-b border-grey-1"):
            with ui.row().classes("gap-2 items-end flex-wrap"):
                module_sel = ui.select(
                    options={
                        "": "全部模块",
                        "voucher": "凭证管理",
                        "account": "科目管理",
                        "period": "期末处理",
                        "system": "系统管理",
                        "settings": "系统设置",
                        "tax": "税务管理",
                        "cash": "出纳管理",
                        "asset": "固定资产",
                        "budget": "预算管理",
                    },
                    label="模块筛选", value=""
                ).props("outlined dense").classes("w-44")
                action_in = ui.input("操作类型", placeholder="create/post/delete/...").props("outlined dense").classes("w-48")
                date_start = ui.input("开始日期").props("type=date outlined dense").classes("w-40")
                date_end = ui.input("结束日期").props("type=date outlined dense").classes("w-40")
                ui.button("查询", icon="search", color="primary",
                          on_click=_make_query_handler(lid, table_ref, module_sel, action_in, date_start, date_end)
                          ).props("dense no-caps")
                ui.button("重置", icon="refresh",
                          on_click=_make_reset_handler(lid, table_ref, module_sel, action_in, date_start, date_end)
                          ).props("dense outline no-caps")

        # ── 表格区 ──
        with ui.card_section().classes("p-0"):
            cols = [
                {"name": "id", "label": "ID", "field": "id", "align": "right",
                 "headerClasses": "table-header-cell"},
                {"name": "created_at", "label": "时间", "field": "created_at", "align": "center",
                 "headerClasses": "table-header-cell"},
                {"name": "operator_name", "label": "操作人", "field": "operator_name", "align": "center",
                 "headerClasses": "table-header-cell"},
                {"name": "user_id", "label": "用户ID", "field": "user_id", "align": "right",
                 "headerClasses": "table-header-cell"},
                {"name": "module", "label": "模块", "field": "module", "align": "center",
                 "headerClasses": "table-header-cell"},
                {"name": "action", "label": "操作", "field": "action", "align": "center",
                 "headerClasses": "table-header-cell"},
                {"name": "detail", "label": "详情", "field": "detail", "align": "left",
                 "headerClasses": "table-header-cell"},
                {"name": "target_table", "label": "目标表", "field": "target_table", "align": "center",
                 "headerClasses": "table-header-cell"},
                {"name": "target_id", "label": "目标ID", "field": "target_id", "align": "right",
                 "headerClasses": "table-header-cell"},
                {"name": "ip_address", "label": "IP地址", "field": "ip_address", "align": "center",
                 "headerClasses": "table-header-cell"},
                {"name": "remark", "label": "备注", "field": "remark", "align": "left",
                 "headerClasses": "table-header-cell"},
            ]
            rows = _do_query(lid, "", "", "", "")
            table_ref[0] = ui.table(columns=cols, rows=rows, row_key="id",
                                    pagination={"rowsPerPage": 20}).classes("w-full text-sm")


def _do_query(ledger_id, module, action, start_date, end_date):
    """执行查询，返回行数据（强制执行角色与账套边界校验）"""
    safe_lid, allowed = _resolve_audit_ledger_id(ledger_id)
    if not allowed or not safe_lid:
        return []
    s_date = (start_date or "").strip()
    e_date = (end_date or "").strip()
    if s_date and e_date and s_date > e_date:
        show_toast("开始日期不能晚于结束日期", "warning")
        return []
    try:
        return AuthService.get_audit_logs(
            safe_lid, limit=500,
            module=module or None,
            action=(action or "").strip() or None,
            start_date=s_date or None,
            end_date=e_date or None,
        )
    except Exception as e:
        show_toast(friendly_error(e, "查询审计日志"), "error")
        return []


def _make_query_handler(lid, table_ref, module_sel, action_in, date_start, date_end):
    """生成查询按钮的 handler（通过当前会话局部闭包持有表格引用，彻底杜绝跨客户端覆盖）。"""
    def handler():
        """响应查询按钮点击，按当前筛选条件重新加载审计日志表格。"""
        table = table_ref[0] if table_ref else None
        if table is None or getattr(table, "is_deleted", False):
            return
        new_rows = _do_query(
            lid,
            module_sel.value,
            action_in.value,
            date_start.value,
            date_end.value,
        )
        if getattr(table, "is_deleted", False):
            return
        table.rows = new_rows
        table.update()
        show_toast(f"查询完成，共 {len(new_rows)} 条", "success")
    return handler


def _make_reset_handler(lid, table_ref, module_sel, action_in, date_start, date_end):
    """生成重置按钮的 handler（严格绑定当前客户端表格实例）。"""
    def handler():
        """重置审计日志筛选条件并重新加载默认列表。"""
        table = table_ref[0] if table_ref else None
        if table is None or getattr(table, "is_deleted", False):
            return
        module_sel.value = ""
        action_in.value = ""
        date_start.value = ""
        date_end.value = ""
        new_rows = _do_query(lid, "", "", "", "")
        if getattr(table, "is_deleted", False):
            return
        table.rows = new_rows
        table.update()
        show_toast(f"已重置，共 {len(new_rows)} 条", "success")
    return handler
