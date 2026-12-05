"""凭证列表"""
import os
from nicegui import ui
from app.components.state import state
from app.components.ui_helpers import refresh_main, format_amount, navigate, show_toast
from app.components.ui_components import SectionHeader, EmptyState
from app.services import LedgerService, VoucherService
from app.services.print_service import export_a4_vouchers_pdf
from app.utils.error_messages import friendly_error
from app.pages.journal_actions import (
    do_submit_review, do_approve_voucher, do_post_voucher,
    do_direct_post_voucher, show_reverse_dialog, show_reject_dialog,
)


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


def _render_mobile_voucher_cards(rows: list, role: str, ledger_id: int):
    """在手机端（≤767px）渲染原生凭证卡片流与大热区一键审批操作栏。"""
    if not rows:
        return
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
                            "click", lambda _e, n=vno: show_voucher_detail(n)
                        )
                        ui.badge(st_lbl, color=st_col)
                    ui.label(r.get("date", "")).classes("vc-list-card__date")
                ui.label(desc).classes("vc-list-card__desc")
                with ui.element("div").classes("vc-list-card__amounts"):
                    ui.label(f"借 {dr_txt}").style("color:var(--c-danger);font-weight:700")
                    ui.label(f"贷 {cr_txt}").style("color:var(--c-primary);font-weight:700")
                with ui.element("div").classes("vc-list-card__actions"):
                    if st in ("draft", "rejected") and role in ("admin", "accountant"):
                        ui.button("提交审核", color="blue", on_click=lambda n=vno: do_submit_review(n)).props("dense outline no-caps")
                        ui.button("直接过账", color="green", on_click=lambda n=vno: do_direct_post_voucher(n)).props("dense unelevated no-caps")
                    elif st == "pending_review" and role in ("admin", "reviewer"):
                        ui.button("审核通过", color="green", on_click=lambda n=vno: do_approve_voucher(n)).props("dense unelevated no-caps")
                        ui.button("驳回", color="red", on_click=lambda n=vno: show_reject_dialog(n)).props("dense outline no-caps")
                    elif st == "approved" and role in ("admin", "poster", "accountant"):
                        ui.button("过账", color="green", on_click=lambda n=vno: do_post_voucher(n)).props("dense unelevated no-caps")
                    elif st == "posted" and role in ("admin", "poster"):
                        ui.button("冲销", color="orange", on_click=lambda n=vno: show_reverse_dialog(n)).props("dense outline no-caps")
                    ui.button("A4套打", icon="print", on_click=lambda n=vno: _download_a4_vouchers(ledger_id, voucher_nos=[n])).props("dense outline no-caps color=blue")
                    ui.button("详情", icon="chevron_right", on_click=lambda n=vno: show_voucher_detail(n)).props("dense flat no-caps color=primary")


def render_journal():
    """渲染凭证列表主页面，支持状态筛选、关键词检索与凭证流转。"""
    if not state.selected_ledger_id:
        ledgers = LedgerService.get_all()
        if ledgers:
            state.selected_ledger_id = ledgers[0]["id"]
    lid = state.selected_ledger_id
    if not lid:
        return

    # 清除已消费的钻取状态
    state.drill_down_voucher_no = None
    state.drill_down_account_code = None

    # 权限检查
    user = state.current_user
    role = user.get("role", "viewer") if user else "viewer"
    can_create = user and role in ("admin", "accountant")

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
                filter_status = state.voucher_status_filter if state.voucher_status_filter != "all" else None
                all_vouchers = VoucherService.get_all(lid, state.selected_year, state.selected_month, limit=500)
                status_counts = {"all": len(all_vouchers)}
                for v in all_vouchers:
                    s = v.get("status", "draft")
                    status_counts[s] = status_counts.get(s, 0) + 1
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
                    EmptyState(message="本月暂无凭证", hint="点击右上角「新增凭证」创建第一张凭证",
                              action=(lambda: navigate("journal_form")) if can_create else None,
                              action_label="新增凭证")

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
                    {"name": "voucher_no", "label": "凭证号", "field": "voucher_no", "align": "left"},
                    {"name": "date", "label": "日期", "field": "date"},
                    {"name": "description", "label": "摘要", "field": "description", "align": "left"},
                    {"name": "total", "label": "金额", "field": "total", "align": "right"},
                    {"name": "status", "label": "状态", "field": "status_label", "align": "center"},
                    {"name": "print", "label": "套打", "field": "voucher_no", "align": "center"},
                ]
                tbl = ui.table(columns=cols, rows=rows, row_key="voucher_no",
                              pagination={"rowsPerPage": 12}).classes("w-full text-sm journal-desktop-table")
                tbl.add_slot("body-cell-voucher_no", r"""
                    <q-td key="voucher_no" :props="props">
                        <q-btn flat dense no-caps color="primary" :label="props.row.voucher_no"
                               @click="$parent.$emit('show', props.row.voucher_no)" />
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
                tbl.on("show", lambda e: show_voucher_detail(e.args))
                tbl.on("print_a4", lambda e: _download_a4_vouchers(lid, voucher_nos=[e.args]))

                # 手机端原生凭证卡片流（≤767px 显示，带大热区一键审核/过账/冲销/A4套打/详情）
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
