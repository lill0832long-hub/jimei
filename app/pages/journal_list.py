"""凭证列表"""
import os
from nicegui import ui
from app.components.state import state
from app.components import ui_helpers as _ui_helpers
from app.components.ui_helpers import refresh_main, format_amount, navigate, show_toast
from app.components.ui_components import SectionHeader, EmptyState
from app.services import AuthService, LedgerService, VoucherService
from app.services.print_service import export_a4_vouchers_pdf
from app.utils.error_messages import friendly_error
from app.pages.journal_actions import (
    do_submit_review, do_approve_voucher, do_post_voucher,
    do_direct_post_voucher, show_reverse_dialog, show_reject_dialog,
)


def _resolve_ledger_id():
    """安全解析当前角色有权访问的激活账套 ID。"""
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


def _open_mobile_detail_modal(voucher_no: str):
    """在手机或窄屏平板上直接弹出三段式凭证详情弹窗（含编辑/审批/套打与关闭出口）。"""
    from app.pages.journal_detail import show_voucher_detail_dialog
    show_voucher_detail_dialog(voucher_no)


def _open_edit_voucher_by_no(ledger_id: int, voucher_no: str):
    """按凭证号加载最新详情并直接弹出凭证编辑弹窗。"""
    detail = VoucherService.get_detail(ledger_id, voucher_no)
    if not detail or not isinstance(detail, dict):
        show_toast("未找到该凭证，可能已被删除或已切换账套", "warning")
        refresh_main()
        return
    from app.pages.journal_form_v2 import show_edit_voucher_dialog
    show_edit_voucher_dialog(detail)


def _download_a4_vouchers(ledger_id: int, voucher_nos=None, *, year=None, month=None):
    """生成单张或本期批量 A4 双联凭证套打 PDF 并触发浏览器下载。"""
    try:
        fpath = export_a4_vouchers_pdf(ledger_id, voucher_nos=voucher_nos, year=year, month=month)
        fname = os.path.basename(fpath)
        try:
            ui.download(fpath, filename=fname, media_type="application/pdf")
        except RuntimeError:
            pass
        show_toast(f"✅ A4 凭证套打已生成 → {fname}", "success")
    except Exception as exc:
        show_toast(friendly_error(exc, "生成 A4 凭证套打"), "error")


def _has_perm(perm: str, ledger_id: int) -> bool:
    """检查当前用户在指定账套下是否拥有指定凭证操作权限。"""
    return AuthService.check_permission(state.current_user, perm, ledger_id=ledger_id)


def _render_mobile_voucher_cards(rows: list, role: str, ledger_id: int):
    """在手机与竖屏平板渲染原生凭证卡片流与按 RBAC 权限裁剪的快捷审批/编辑/详情操作栏。"""
    if not rows:
        return
    can_edit = _has_perm("edit_voucher", ledger_id)
    can_submit = _has_perm("submit_review", ledger_id)
    can_approve = _has_perm("approve_voucher", ledger_id)
    can_reject = _has_perm("reject_voucher", ledger_id)
    can_post = _has_perm("post_voucher", ledger_id)
    can_reverse = _has_perm("reverse_voucher", ledger_id)
    can_direct_post = can_approve and can_post
    with ui.element("div").classes("w-full journal-mobile-cards"):
        for r in rows:
            vno = r.get("voucher_no", "")
            st = r.get("status", "draft")
            st_lbl = r.get("status_label", "草稿")
            st_col = r.get("status_color", "grey")
            desc = (r.get("description") or "").strip() or "（无摘要）"
            dr_txt = format_amount(r.get("total_debit", 0))
            cr_txt = format_amount(r.get("total_credit", r.get("total_debit", 0)))
            with ui.element("div").classes("vc-list-card"):
                with ui.element("div").classes("vc-list-card__top"):
                    with ui.row().classes("items-center gap-2"):
                        ui.label(vno).classes("vc-list-card__vno cursor-pointer").on(
                            "click", lambda _e, n=vno: _open_mobile_detail_modal(n)
                        )
                        ui.badge(st_lbl, color=st_col)
                    ui.label(r.get("date", "")).classes("vc-list-card__date")
                ui.label(desc).classes("vc-list-card__desc")
                with ui.element("div").classes("vc-list-card__amounts"):
                    ui.label(f"借 {dr_txt}").style("color:var(--c-danger);font-weight:700")
                    ui.label(f"贷 {cr_txt}").style("color:var(--c-primary);font-weight:700")
                with ui.element("div").classes("vc-list-card__actions"):
                    if st in ("draft", "rejected"):
                        if can_edit:
                            ui.button("编辑", icon="edit", color="primary", on_click=lambda n=vno: _open_edit_voucher_by_no(ledger_id, n)).props("dense outline no-caps")
                        if can_submit:
                            ui.button("提交审核", color="blue", on_click=lambda n=vno: do_submit_review(n)).props("dense outline no-caps")
                        if can_direct_post:
                            ui.button("直接过账", color="green", on_click=lambda n=vno: do_direct_post_voucher(n)).props("dense unelevated no-caps")
                    elif st == "pending_review":
                        if can_approve:
                            ui.button("审核通过", color="green", on_click=lambda n=vno: do_approve_voucher(n)).props("dense unelevated no-caps")
                        if can_reject:
                            ui.button("驳回", color="red", on_click=lambda n=vno: show_reject_dialog(n)).props("dense outline no-caps")
                    elif st == "approved" and can_post:
                        ui.button("过账", color="green", on_click=lambda n=vno: do_post_voucher(n)).props("dense unelevated no-caps")
                    elif st == "posted" and can_reverse:
                        ui.button("冲销", color="orange", on_click=lambda n=vno: show_reverse_dialog(n)).props("dense outline no-caps")
                    ui.button("A4套打", icon="print", on_click=lambda n=vno: _download_a4_vouchers(ledger_id, voucher_nos=[n])).props("dense outline no-caps color=blue")
                    ui.button("详情", icon="chevron_right", on_click=lambda n=vno: _open_mobile_detail_modal(n)).props("dense flat no-caps color=primary")


def render_journal():
    """渲染凭证列表主页面，支持状态筛选、关键词检索与凭证流转。"""
    lid = _resolve_ledger_id()
    if not lid:
        return

    # 清除已消费的钻取状态
    state.drill_down_voucher_no = None
    state.drill_down_account_code = None

    # 权限检查（走统一 RBAC 权限矩阵）
    user = state.current_user
    role = AuthService.get_effective_role(user, ledger_id=lid)
    can_create = _has_perm("create_voucher", lid)

    with ui.row().classes("w-full gap-4 items-start journal-split-row"):
        # ── 左侧：凭证列表（约 62% 宽度，平板竖屏/手机自动堆叠，右侧留足空间不裁切分录表）──
        with ui.column().classes("flex-[1.65] min-w-0 gap-2 journal-list-col"):
            with ui.card().classes("w-full"):
                # 标题行 + 批量 A4 凭证套打入口
                with ui.card_section().classes("py-2.5 px-3"):
                    with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                        SectionHeader("凭证列表", icon="receipt_long")
                        with ui.row().classes("items-center gap-2 flex-wrap"):
                            ui.button(
                                "批量 A4 凭证套打",
                                icon="print",
                                color="blue",
                                on_click=lambda: _download_a4_vouchers(
                                    lid, year=state.selected_year, month=state.selected_month
                                ),
                            ).props("dense outline no-caps")
                            if can_create:
                                ui.button(
                                    "新增凭证",
                                    icon="add",
                                    color="primary",
                                    on_click=lambda: navigate("journal_form"),
                                ).props("dense unelevated no-caps")

                # 单次查询当月凭证并在内存中计算状态统计与筛选列表（消除重复 get_all 查库）
                all_vouchers = VoucherService.get_all(lid, state.selected_year, state.selected_month, limit=500)
                status_counts = {"all": len(all_vouchers)}
                v_by_no = {}
                for v in all_vouchers:
                    s = v.get("status", "draft")
                    status_counts[s] = status_counts.get(s, 0) + 1
                    v_by_no[v.get("voucher_no")] = v

                # 钻取凭证若被旧状态筛选隐藏，自动切回「全部」；若凭证已不属于当前账套则安全清零
                sel_vno = state.selected_voucher_no
                if sel_vno:
                    if sel_vno in v_by_no:
                        target_st = v_by_no[sel_vno].get("status", "draft")
                        if state.voucher_status_filter != "all" and state.voucher_status_filter != target_st:
                            state.voucher_status_filter = "all"
                    else:
                        if not VoucherService.get_detail(lid, sel_vno):
                            state.selected_voucher_no = None

                filter_status = state.voucher_status_filter if state.voucher_status_filter != "all" else None
                if filter_status:
                    vouchers = [v for v in all_vouchers if v.get("status", "draft") == filter_status][:50]
                else:
                    vouchers = all_vouchers[:50]

                with ui.card_section().classes("py-1.5 px-3").style("border-top: 1px solid var(--c-border-light);"):
                    with ui.row().classes("items-center gap-1.5 journal-filter-chips"):
                        ALL_STATUS = [
                            ("all", "全部"), ("draft", "草稿"),
                            ("pending_review", "待审核"), ("approved", "已审核"),
                            ("rejected", "已驳回"), ("posted", "已过账"),
                            ("reversed", "已冲销"),
                        ]
                        for skey, slabel in ALL_STATUS:
                            is_active = state.voucher_status_filter == skey
                            count = status_counts.get(skey, 0)
                            chip_label = f"{slabel} ({count})"
                            ui.chip(chip_label, on_click=lambda k=skey: (
                                setattr(state, 'voucher_status_filter', k),
                                refresh_main()
                            )).props("outline dense").style(
                                f"background:{'var(--c-primary-light)' if is_active else 'transparent'};"
                                f"color:{'var(--c-primary)' if is_active else 'var(--c-text-secondary)'};"
                                f"border-color:{'var(--c-primary)' if is_active else 'var(--c-border)'}"
                            )

                if not vouchers:
                    EmptyState(
                        message="本月暂无凭证",
                        hint="点击右上角「新增凭证」创建第一张凭证" if can_create else "当前会计期间暂无记账凭证",
                        action=(lambda: navigate("journal_form")) if can_create else None,
                        action_label="新增凭证",
                    )

                status_labels = {
                    "draft": "草稿", "pending_review": "待审核", "approved": "已审核",
                    "rejected": "已驳回", "posted": "已过账", "reversed": "已冲销",
                }
                status_colors = {
                    "draft": "orange", "pending_review": "blue", "approved": "teal",
                    "rejected": "deep-orange", "posted": "green", "reversed": "red",
                }
                rows = [{**v,
                    "status": v.get("status", "draft"),
                    "status_label": status_labels.get(v.get("status", "draft"), "未知"),
                    "status_color": status_colors.get(v.get("status", "draft"), "grey"),
                    "total": format_amount(v.get("total_debit", 0)),
                } for v in vouchers]

                cols = [
                    {"name": "voucher_no", "label": "凭证号", "field": "voucher_no", "align": "left", "style": "width:108px;white-space:nowrap;", "headerStyle": "width:108px;"},
                    {"name": "date", "label": "日期", "field": "date", "align": "center", "style": "width:84px;white-space:nowrap;", "headerStyle": "width:84px;"},
                    {"name": "description", "label": "摘要", "field": "description", "align": "left", "classes": "journal-desc-cell"},
                    {"name": "total", "label": "金额", "field": "total", "align": "right", "classes": "tabular-nums", "style": "width:88px;white-space:nowrap;", "headerStyle": "width:88px;"},
                    {"name": "status", "label": "状态", "field": "status_label", "align": "center", "style": "width:58px;white-space:nowrap;", "headerStyle": "width:58px;"},
                    {"name": "print", "label": "套打", "field": "voucher_no", "align": "center", "style": "width:56px;white-space:nowrap;", "headerStyle": "width:56px;"},
                ]
                tbl = ui.table(columns=cols, rows=rows, row_key="voucher_no",
                              pagination={"rowsPerPage": 12}).props("dense flat").classes("w-full text-sm journal-desktop-table")
                tbl.add_slot("body-cell-voucher_no", r"""
                    <q-td key="voucher_no" :props="props">
                        <q-btn flat dense no-caps color="primary" size="sm" :label="props.row.voucher_no"
                               @click="$parent.$emit('show', {vno: props.row.voucher_no, narrow: ($q && $q.screen && $q.screen.width ? $q.screen.width : 1280) <= 1024})" />
                    </q-td>
                """)
                tbl.add_slot("body-cell-description", r"""
                    <q-td key="description" :props="props" class="journal-desc-cell" :title="props.row.description">
                        {{ props.row.description }}
                    </q-td>
                """)
                tbl.add_slot("body-cell-status", r"""
                    <q-td key="status" :props="props">
                        <q-badge :color="props.row.status_color" :label="props.row.status_label" size="sm" />
                    </q-td>
                """)
                tbl.add_slot("body-cell-print", r"""
                    <q-td key="print" :props="props">
                        <q-btn flat dense no-caps color="blue" size="sm" icon="print" label="A4"
                               @click="$parent.$emit('print_a4', props.row.voucher_no)" />
                    </q-td>
                """)

                def _on_table_show(ev):
                    """响应桌面/平板表格点击凭证号：窄屏弹窗展示，宽屏更新右侧分栏。"""
                    payload = ev.args
                    if isinstance(payload, dict):
                        vno = payload.get("vno")
                        is_narrow = bool(payload.get("narrow"))
                    else:
                        vno = payload
                        is_narrow = False
                    if not vno:
                        return
                    if is_narrow:
                        _open_mobile_detail_modal(vno)
                    else:
                        show_voucher_detail(vno)

                tbl.on("show", _on_table_show)
                tbl.on("print_a4", lambda e: _download_a4_vouchers(lid, voucher_nos=[e.args]))

                # 手机端原生凭证卡片流（≤767px 显示，带大热区一键编辑/审核/过账/冲销/A4套打/详情弹窗）
                _render_mobile_voucher_cards(rows, role, lid)

        # ── 右侧：凭证详情（1/3，点击凭证平滑原位展开；窄屏堆叠至下方）──
        with ui.column().classes("flex-1 min-w-0 gap-2 voucher-detail-panel journal-detail-col"):
            if state.selected_voucher_no:
                from app.pages.journal_detail import render_voucher_detail
                render_voucher_detail(state.selected_voucher_no)
            else:
                with ui.card().classes("w-full"):
                    with ui.card_section().classes("text-center py-8"):
                        ui.icon("receipt_long").classes("text-4xl").style("color:var(--c-text-muted)")
                        ui.label("点击凭证号查看详情").classes("text-sm mt-2").style("color:var(--c-text-muted)")


def show_voucher_detail(voucher_no):
    """选中指定凭证号并刷新主内容区展示凭证详情。"""
    state.selected_voucher_no = voucher_no
    refresh_main()
