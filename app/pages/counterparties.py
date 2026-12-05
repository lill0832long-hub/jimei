"""客户与往来一体化工作台 — 往来主档 | 应收应付 | 账龄分析 | 往来对账单"""
import csv
import io
import uuid
from datetime import date, datetime, timedelta

from nicegui import ui

from app.components.state import state
from app.components.ui_components import EmptyState, SectionHeader
from app.components.ui_helpers import (
    apply_table_style,
    drill_down_to_voucher,
    format_amount,
    refresh_main,
    render_kpi_cards,
    show_toast,
)
from app.services import (
    AccountService,
    ArApService,
    AuthService,
    CounterpartyService,
    LedgerService,
    PortalService,
    RegistrationService,
)
from app.utils.error_messages import friendly_error

_ROLE_META = {
    "customer": ("客户", "teal"),
    "supplier": ("供应商", "orange"),
    "both": ("双角色", "indigo"),
}

_BILL_STATUS_META = {
    "draft": ("草稿", "grey"),
    "open": ("待核销", "blue"),
    "partial": ("部分核销", "orange"),
    "settled": ("已结清", "positive"),
    "void": ("已作废", "negative"),
}

_PAY_METHOD_LABELS = {
    "bank": "银行转账",
    "cash": "库存现金",
    "other": "其他方式",
}


def _fen_to_yuan(fen) -> float:
    """将以分为单位的整型金额转换为保留两位小数的元。"""
    return round(int(fen or 0) / 100.0, 2)


def _fmt_fen(fen) -> str:
    """将以分为单位的金额格式化为千分位人民币显示文本。"""
    return format_amount(_fen_to_yuan(fen))


def _event_arg(event):
    """提取表格自定义事件回调中的单值参数。"""
    args = event.args
    if isinstance(args, (list, tuple)) and len(args) == 1:
        return args[0]
    return args


def _ensure_ledger():
    """确保当前会话已按角色安全选中有效账套并返回账套 ID。"""
    from app.components.ui_helpers import resolve_active_ledger_id
    return resolve_active_ledger_id()


def _get_hub_tab(default_tab: str = "master") -> str:
    """读取往来管理中心当前激活的子页签键值。"""
    hub_tabs = getattr(state, "_hub_tabs", None)
    if hub_tabs is None:
        state._hub_tabs = {}
        hub_tabs = state._hub_tabs
    val = hub_tabs.get("counterparties", default_tab)
    return val if val in {"master", "bills", "aging", "statement", "portal"} else default_tab


def _set_hub_tab(tab_key: str):
    """保存往来管理中心当前选中的子页签键值并同步浏览器 URL subtab 参数。"""
    from app.components.ui_helpers import sync_url_subtab
    if getattr(state, "_hub_tabs", None) is None:
        state._hub_tabs = {}
    state._hub_tabs["counterparties"] = tab_key
    sync_url_subtab("counterparties", tab_key, replace=True)


def render_counterparties_hub():
    """客户与往来 4-Tab 一体化工作台（瑞士私行统一风格）。"""
    ledger_id = _ensure_ledger()
    if not ledger_id:
        with ui.card().classes("w-full max-w-md mx-auto mt-16"):
            with ui.column().classes("items-center gap-4 p-8"):
                ui.icon("business", size="48px").classes("text-grey-5")
                ui.label("请先创建账套").classes("text-h6 text-grey-7")
        return

    active_key = _get_hub_tab("master")

    with ui.row().classes("items-center justify-between flex-wrap gap-2 w-full reports-toolbar mb-1"):
        with ui.row().classes("items-center gap-2.5 flex-wrap"):
            ui.icon("business", size="24px").classes("text-primary")
            ui.label("客户与往来").classes("text-h6 text-weight-bold")
            ui.badge("业财闭环 · AR/AP", color="primary").props("outline")
        ui.label("往来主档自动同步辅助核算 · 确认与核销自动生单").classes("text-xs").style("color:var(--c-text-muted)")

    tabs_spec = [
        ("master", "往来主档", "business"),
        ("bills", "应收应付", "request_quote"),
        ("aging", "账龄分析", "hourglass_top"),
        ("statement", "往来对账单", "fact_check"),
        ("portal", "客户自助协同", "support_agent"),
    ]

    from app.pages.hubs import bind_lazy_tab_panels

    with ui.tabs(
        value=active_key,
    ).props("inline-label outside-arrows mobile-arrows align=left").classes("w-full reports-tabs") as tabs:
        for tkey, tlabel, ticon in tabs_spec:
            ui.tab(tkey, label=tlabel, icon=ticon).props("no-caps")

    bind_lazy_tab_panels(
        tabs,
        active_key,
        {
            "master": lambda: _render_master_tab(ledger_id),
            "bills": lambda: _render_bills_tab(ledger_id),
            "aging": lambda: _render_aging_tab(ledger_id),
            "statement": lambda: _render_statement_tab(ledger_id),
            "portal": lambda: _render_portal_collab_tab(ledger_id),
        },
        panels_classes="w-full reports-tab-panels",
        panel_classes="reports-tab-panel",
        on_switch=_set_hub_tab,
    )


# ═══════════════════════════════════════════════════════
#  Tab 1: 往来主档（客户 / 供应商 / 双角色，双向同步辅助核算）
# ═══════════════════════════════════════════════════════

def _render_master_tab(ledger_id: int):
    """渲染往来单位主档页签，包含统计卡片、筛选栏与按 RBAC 权限裁剪的主档列表。"""
    can_cp = AuthService.check_permission(state.current_user, "manage_counterparty", ledger_id=ledger_id)
    all_cps = CounterpartyService.list(ledger_id, active_only=False) or []
    active_cps = [c for c in all_cps if c.get("is_active", 1)]
    cust_cnt = sum(1 for c in active_cps if c.get("role_type") in ("customer", "both"))
    supp_cnt = sum(1 for c in active_cps if c.get("role_type") in ("supplier", "both"))
    total_credit_yuan = sum(_fen_to_yuan(c.get("credit_limit_fen", 0)) for c in active_cps)

    render_kpi_cards([
        ("启用往来单位", f"{len(active_cps)} 家", "business", "blue", f"含已停用共 {len(all_cps)} 家"),
        ("客户单位", f"{cust_cnt} 家", "groups", "green", "自动同步「客户」辅助核算"),
        ("供应商单位", f"{supp_cnt} 家", "local_shipping", "orange", "自动同步「供应商」辅助核算"),
        ("授信额度合计", total_credit_yuan, "verified_user", "purple", "用于账龄超授信预警"),
    ])

    filter_state = {"role": "all", "kw": "", "show_inactive": False}

    with ui.card().classes("w-full"):
        with ui.card_section().classes("py-2.5 px-4 border-b").style("border-color:var(--c-border-light)"):
            with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                SectionHeader("往来单位名录", icon="contacts")
                with ui.row().classes("items-center gap-2 flex-wrap"):
                    role_sel = ui.select(
                        options={"all": "全部角色", "customer": "客户", "supplier": "供应商", "both": "客户兼供应商"},
                        value="all",
                        label="角色筛选",
                    ).props("outlined dense").classes("w-36")
                    kw_inp = ui.input(placeholder="搜索编码 / 名称 / 税号 / 联系人").props("outlined dense clearable").classes("w-60 max-w-full")
                    show_inact = ui.checkbox("含已停用", value=False).props("dense")
                    if can_cp:
                        ui.button(
                            "新增往来",
                            color="primary",
                            icon="add",
                            on_click=lambda: _show_counterparty_dialog(ledger_id, None),
                        ).props("dense no-caps")

        table_container = ui.column().classes("w-full")

        def _render_list():
            """按当前筛选条件重新渲染往来单位列表表格。"""
            table_container.clear()
            rows_src = CounterpartyService.list(
                ledger_id,
                role_type=None if filter_state["role"] == "all" else filter_state["role"],
                keyword=filter_state["kw"] or None,
                active_only=not filter_state["show_inactive"],
            ) or []
            cp_by_id = {c["id"]: c for c in rows_src}
            with table_container:
                if not rows_src:
                    with ui.card_section().classes("w-full"):
                        EmptyState(
                            icon="business",
                            message="暂无往来单位记录",
                            hint="点击右上角「新增往来」建立客户或供应商主档，系统将自动同步至辅助核算",
                        )
                    return

                columns = [
                    {"name": "code", "label": "编码", "field": "code", "align": "left", "style": "width:105px"},
                    {"name": "name", "label": "往来单位名称", "field": "name", "align": "left"},
                    {"name": "role", "label": "角色", "field": "role", "align": "center", "style": "width:86px"},
                    {"name": "tax_no", "label": "纳税人识别号", "field": "tax_no", "align": "left", "style": "width:165px"},
                    {"name": "contact", "label": "联系人 / 电话", "field": "contact", "align": "left", "style": "width:155px"},
                    {"name": "term", "label": "默认账期", "field": "term", "align": "center", "style": "width:84px"},
                    {"name": "credit", "label": "授信额度", "field": "credit", "align": "right", "style": "width:118px"},
                    {"name": "aux_sync", "label": "辅助同步", "field": "aux_sync", "align": "center", "style": "width:95px"},
                    {"name": "status", "label": "状态", "field": "status", "align": "center", "style": "width:76px"},
                ]
                if can_cp:
                    columns.append({"name": "actions", "label": "操作", "field": "actions", "align": "center", "style": "width:140px"})
                rows = []
                for cp in rows_src:
                    rlabel, rcolor = _ROLE_META.get(cp.get("role_type"), ("其他", "grey"))
                    c_parts = [p for p in (cp.get("contact_name"), cp.get("contact_phone")) if p]
                    aux_tags = []
                    if cp.get("aux_customer_id"):
                        aux_tags.append("客")
                    if cp.get("aux_supplier_id"):
                        aux_tags.append("供")
                    is_act = bool(cp.get("is_active", 1))
                    credit_fen = int(cp.get("credit_limit_fen") or 0)
                    rows.append({
                        "id": cp["id"],
                        "code": cp.get("code") or "—",
                        "name": cp.get("name") or "—",
                        "role": rlabel,
                        "role_color": rcolor,
                        "tax_no": cp.get("tax_no") or "—",
                        "contact": " · ".join(c_parts) if c_parts else "—",
                        "term": f"{int(cp.get('payment_term_days') or 0)} 天",
                        "credit": _fmt_fen(credit_fen) if credit_fen > 0 else "不限",
                        "aux_sync": "已同步(" + "/".join(aux_tags) + ")" if aux_tags else "未同步",
                        "status": "启用" if is_act else "已停用",
                        "status_color": "positive" if is_act else "grey",
                        "is_active": is_act,
                    })

                tbl = ui.table(
                    columns=columns,
                    rows=rows,
                    row_key="id",
                    pagination={"rowsPerPage": 12},
                ).classes("w-full text-sm")
                apply_table_style(tbl)
                tbl.add_slot("body-cell-role", r"""
                    <q-td key="role" :props="props">
                        <q-badge :color="props.row.role_color" :label="props.row.role" outline />
                    </q-td>
                """)
                tbl.add_slot("body-cell-status", r"""
                    <q-td key="status" :props="props">
                        <q-badge :color="props.row.status_color" :label="props.row.status" />
                    </q-td>
                """)
                if can_cp:
                    tbl.add_slot("body-cell-actions", r"""
                        <q-td key="actions" :props="props">
                            <div class="row items-center justify-center gap-1 no-wrap">
                                <q-btn flat dense no-caps size="sm" color="primary" icon="edit" label="编辑"
                                       @click="$parent.$emit('edit', props.row.id)" />
                                <q-btn v-if="props.row.is_active" flat dense no-caps size="sm" color="negative" icon="block" label="停用"
                                       @click="$parent.$emit('delete', props.row.id)" />
                            </div>
                        </q-td>
                    """)
                    tbl.on("edit", lambda e: _show_counterparty_dialog(ledger_id, cp_by_id.get(int(_event_arg(e)))))
                    tbl.on("delete", lambda e: _confirm_delete_counterparty(ledger_id, cp_by_id.get(int(_event_arg(e)))))

        def _on_filter(_e=None):
            """更新往来单位筛选状态并触发列表刷新。"""
            filter_state["role"] = role_sel.value or "all"
            filter_state["kw"] = (kw_inp.value or "").strip()
            filter_state["show_inactive"] = bool(show_inact.value)
            _render_list()

        role_sel.on_value_change(_on_filter)
        kw_inp.on_value_change(_on_filter)
        show_inact.on_value_change(_on_filter)
        _render_list()


def _show_counterparty_dialog(ledger_id: int, cp: dict = None):
    """弹出新增或编辑往来单位资料对话框。"""
    is_edit = cp is not None
    dialog = ui.dialog()
    with dialog, ui.card().classes("w-[660px] max-w-[95vw] max-h-[90vh] overflow-y-auto"):
        with ui.card_section().classes("pb-2"):
            ui.label("编辑往来单位" if is_edit else "新增往来单位").classes("text-lg font-bold")
            ui.label("保存后将自动同步至当前账套的「客户 / 供应商」辅助核算档案。").classes("text-xs").style("color:var(--c-text-muted)")
        with ui.card_section().classes("gap-2.5 pt-1"):
            with ui.row().classes("w-full gap-2 flex-wrap"):
                code_inp = ui.input("往来编码 *", value=(cp.get("code") if is_edit else "")).props("outlined dense").classes("w-40")
                name_inp = ui.input("单位全称 *", value=(cp.get("name") if is_edit else "")).props("outlined dense").classes("flex-1")
                role_sel = ui.select(
                    options={"customer": "客户", "supplier": "供应商", "both": "客户兼供应商"},
                    value=(cp.get("role_type") if is_edit else "customer"),
                    label="往来角色 *",
                ).props("outlined dense").classes("w-40")

            with ui.row().classes("w-full gap-2 flex-wrap"):
                short_inp = ui.input("单位简称", value=(cp.get("short_name") if is_edit else "")).props("outlined dense").classes("w-44")
                tax_inp = ui.input("纳税人识别号（税号）", value=(cp.get("tax_no") if is_edit else "")).props("outlined dense").classes("flex-1")
                title_inp = ui.input("开票抬头（留空同全称）", value=(cp.get("invoice_title") if is_edit else "")).props("outlined dense").classes("flex-1")

            with ui.row().classes("w-full gap-2 flex-wrap"):
                bank_name_inp = ui.input("开户银行", value=(cp.get("bank_name") if is_edit else "")).props("outlined dense").classes("flex-1")
                bank_acc_inp = ui.input("银行账号", value=(cp.get("bank_account") if is_edit else "")).props("outlined dense").classes("flex-1")

            with ui.row().classes("w-full gap-2 flex-wrap"):
                contact_inp = ui.input("联系人", value=(cp.get("contact_name") if is_edit else "")).props("outlined dense").classes("w-36")
                phone_inp = ui.input("联系电话", value=(cp.get("contact_phone") if is_edit else "")).props("outlined dense").classes("w-44")
                email_inp = ui.input("电子邮箱", value=(cp.get("contact_email") if is_edit else "")).props("outlined dense").classes("flex-1")

            with ui.row().classes("w-full gap-2 flex-wrap"):
                credit_inp = ui.number(
                    "授信额度（元，0 为不限）",
                    value=_fen_to_yuan(cp.get("credit_limit_fen", 0)) if is_edit else 0,
                    min=0,
                    format="%.2f",
                ).props("outlined dense").classes("flex-1")
                term_inp = ui.number(
                    "默认账期（天）",
                    value=int(cp.get("payment_term_days", 30)) if is_edit else 30,
                    min=0,
                    max=3650,
                    precision=0,
                ).props("outlined dense").classes("w-44")

            addr_inp = ui.input("地址", value=(cp.get("address") if is_edit else "")).props("outlined dense").classes("w-full")
            remark_inp = ui.input("备注", value=(cp.get("remark") if is_edit else "")).props("outlined dense").classes("w-full")

        def _save():
            """校验并保存往来单位主档表单数据。"""
            code_v = (code_inp.value or "").strip()
            name_v = (name_inp.value or "").strip()
            if not code_v or not name_v:
                show_toast("请填写往来编码和单位全称", "warning")
                return
            credit_yuan = float(credit_inp.value if credit_inp.value is not None else 0)
            term_days = int(term_inp.value if term_inp.value is not None else 30)
            if credit_yuan < 0:
                show_toast("授信额度不能为负数", "warning")
                return
            if term_days < 0:
                show_toast("账期天数不能为负数", "warning")
                return
            payload = dict(
                code=code_v,
                name=name_v,
                short_name=(short_inp.value or "").strip(),
                role_type=role_sel.value or "customer",
                tax_no=(tax_inp.value or "").strip(),
                invoice_title=(title_inp.value or name_v).strip(),
                bank_name=(bank_name_inp.value or "").strip(),
                bank_account=(bank_acc_inp.value or "").strip(),
                contact_name=(contact_inp.value or "").strip(),
                contact_phone=(phone_inp.value or "").strip(),
                contact_email=(email_inp.value or "").strip(),
                address=(addr_inp.value or "").strip(),
                credit_limit_fen=int(round(credit_yuan * 100)),
                payment_term_days=term_days,
                remark=(remark_inp.value or "").strip(),
            )
            try:
                if is_edit:
                    CounterpartyService.update(ledger_id, int(cp["id"]), **payload)
                    show_toast(f"往来单位「{name_v}」已更新并同步辅助核算", "success")
                else:
                    CounterpartyService.create(ledger_id, **payload)
                    show_toast(f"往来单位「{name_v}」已创建并同步辅助核算", "success")
                dialog.close()
                refresh_main()
            except Exception as exc:
                show_toast(friendly_error(exc, "保存往来单位"), "error")

        with ui.card_section().classes("row justify-end gap-2 pt-0"):
            ui.button("取消", on_click=dialog.close).props("flat no-caps")
            ui.button("保存", color="primary", on_click=_save).props("no-caps")
    dialog.open()


def _confirm_delete_counterparty(ledger_id: int, cp: dict):
    """弹出停用往来单位的二次确认对话框。"""
    if not cp:
        return
    dialog = ui.dialog()
    with dialog, ui.card().classes("w-[420px] max-w-[95vw] max-h-[90vh] overflow-y-auto"):
        with ui.card_section():
            ui.label("确认停用往来单位").classes("text-lg font-bold")
            ui.label(
                f"确定要停用「{cp.get('name')} ({cp.get('code')})」吗？若存在未结清的应收或应付单据，系统将自动阻止停用。"
            ).classes("text-sm mt-2").style("color:var(--c-text-secondary)")
        def _do_del():
            """执行往来单位停用操作并刷新主档列表。"""
            try:
                CounterpartyService.delete(ledger_id, int(cp["id"]))
                show_toast(f"已停用往来单位「{cp.get('name')}」", "success")
                dialog.close()
                refresh_main()
            except Exception as exc:
                show_toast(friendly_error(exc, "停用往来单位"), "error")
        with ui.card_section().classes("row justify-end gap-2"):
            ui.button("取消", on_click=dialog.close).props("flat no-caps")
            ui.button("确认停用", color="negative", on_click=_do_del).props("no-caps")
    dialog.open()


# ═══════════════════════════════════════════════════════
#  Tab 2: 应收应付（单据台账 + 确认生单 + 收付款核销）
# ═══════════════════════════════════════════════════════

def _render_bills_tab(ledger_id: int):
    """渲染应收应付单据页签，包含汇总指标与按 RBAC 权限裁剪的单据台账。"""
    can_arap = AuthService.check_permission(state.current_user, "manage_arap", ledger_id=ledger_id)
    all_bills = ArApService.list_bills(ledger_id, limit=500) or []
    today_str = date.today().isoformat()

    ar_open_fen = sum(
        int(b.get("remaining_amount_fen") or 0)
        for b in all_bills
        if b.get("bill_type") == "receivable" and b.get("status") in ("open", "partial")
    )
    ap_open_fen = sum(
        int(b.get("remaining_amount_fen") or 0)
        for b in all_bills
        if b.get("bill_type") == "payable" and b.get("status") in ("open", "partial")
    )
    overdue_cnt = sum(
        1 for b in all_bills
        if b.get("status") in ("open", "partial") and (b.get("due_date") or "") < today_str
    )
    settled_cnt = sum(1 for b in all_bills if b.get("status") == "settled")

    render_kpi_cards([
        ("应收未收余额", _fen_to_yuan(ar_open_fen), "south_west", "green", "已确认待收/部分收款"),
        ("应付未付余额", _fen_to_yuan(ap_open_fen), "north_east", "red", "已确认待付/部分付款"),
        ("当前逾期单据", f"{overdue_cnt} 笔", "warning_amber", "orange", f"截至 {today_str}"),
        ("已结清单据", f"{settled_cnt} 笔", "task_alt", "blue", f"台账共 {len(all_bills)} 笔"),
    ])

    f_state = {"bill_type": "all", "status": "all"}

    with ui.card().classes("w-full"):
        with ui.card_section().classes("py-2.5 px-4 border-b").style("border-color:var(--c-border-light)"):
            with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                SectionHeader("应收应付单据台账", icon="request_quote")
                with ui.row().classes("items-center gap-2 flex-wrap"):
                    btype_sel = ui.select(
                        options={"all": "全部单据", "receivable": "应收单 (AR)", "payable": "应付单 (AP)"},
                        value="all",
                        label="单据类型",
                    ).props("outlined dense").classes("w-36")
                    status_sel = ui.select(
                        options={
                            "all": "全部状态",
                            "draft": "草稿",
                            "open": "待核销",
                            "partial": "部分核销",
                            "settled": "已结清",
                            "void": "已作废",
                        },
                        value="all",
                        label="状态",
                    ).props("outlined dense").classes("w-32")
                    if can_arap:
                        ui.button(
                            "新增应收单",
                            color="primary",
                            icon="add",
                            on_click=lambda: _show_create_bill_dialog(ledger_id, "receivable"),
                        ).props("dense no-caps")
                        ui.button(
                            "新增应付单",
                            color="secondary",
                            icon="add",
                            on_click=lambda: _show_create_bill_dialog(ledger_id, "payable"),
                        ).props("dense outline no-caps")

        bill_container = ui.column().classes("w-full")

        def _render_bill_table():
            """按单据类型与状态筛选并渲染应收应付单据表格。"""
            bill_container.clear()
            items = ArApService.list_bills(
                ledger_id,
                bill_type=None if f_state["bill_type"] == "all" else f_state["bill_type"],
                status=None if f_state["status"] == "all" else f_state["status"],
                limit=500,
            ) or []
            by_id = {b["id"]: b for b in items}
            with bill_container:
                if not items:
                    with ui.card_section().classes("w-full"):
                        EmptyState(
                            icon="request_quote",
                            message="暂无应收/应付单据",
                            hint="点击右上角「新增应收单」或「新增应付单」开始业务单据闭环",
                        )
                    return

                columns = [
                    {"name": "bill_no", "label": "单据号", "field": "bill_no", "align": "left", "style": "width:130px"},
                    {"name": "btype", "label": "方向", "field": "btype", "align": "center", "style": "width:70px"},
                    {"name": "cp_name", "label": "往来单位", "field": "cp_name", "align": "left"},
                    {"name": "bill_date", "label": "业务日期", "field": "bill_date", "align": "center", "style": "width:100px"},
                    {"name": "due_date", "label": "到期日", "field": "due_date", "align": "center", "style": "width:100px"},
                    {"name": "total", "label": "单据金额", "field": "total", "align": "right", "style": "width:112px"},
                    {"name": "settled", "label": "已核销", "field": "settled", "align": "right", "style": "width:106px"},
                    {"name": "remaining", "label": "未结余额", "field": "remaining", "align": "right", "style": "width:112px"},
                    {"name": "status", "label": "状态", "field": "status", "align": "center", "style": "width:84px"},
                    {"name": "voucher_no", "label": "关联凭证", "field": "voucher_no", "align": "center", "style": "width:115px"},
                    {"name": "actions", "label": "操作", "field": "actions", "align": "center", "style": "width:210px"},
                ]
                rows = []
                for b in items:
                    st_label, st_color = _BILL_STATUS_META.get(b.get("status"), ("未知", "grey"))
                    is_ar = b.get("bill_type") == "receivable"
                    is_overdue = b.get("status") in ("open", "partial") and (b.get("due_date") or "") < today_str
                    rows.append({
                        "id": b["id"],
                        "bill_no": b.get("bill_no") or "—",
                        "btype": "应收" if is_ar else "应付",
                        "btype_color": "teal" if is_ar else "deep-orange",
                        "cp_name": b.get("counterparty_name") or "—",
                        "bill_date": b.get("bill_date") or "—",
                        "due_date": b.get("due_date") or "—",
                        "is_overdue": is_overdue,
                        "total": _fmt_fen(b.get("total_amount_fen")),
                        "settled": _fmt_fen(b.get("settled_amount_fen")),
                        "remaining": _fmt_fen(b.get("remaining_amount_fen")),
                        "status": st_label,
                        "status_color": st_color,
                        "raw_status": b.get("status"),
                        "settled_fen": int(b.get("settled_amount_fen") or 0),
                        "voucher_no": b.get("voucher_no") or "",
                        "portal_visible": bool(b.get("portal_visible", True)),
                    })

                tbl = ui.table(
                    columns=columns,
                    rows=rows,
                    row_key="id",
                    pagination={"rowsPerPage": 12},
                ).classes("w-full text-sm")
                apply_table_style(tbl)
                tbl.add_slot("body-cell-btype", r"""
                    <q-td key="btype" :props="props">
                        <q-badge :color="props.row.btype_color" :label="props.row.btype" outline />
                    </q-td>
                """)
                tbl.add_slot("body-cell-due_date", r"""
                    <q-td key="due_date" :props="props">
                        <span :class="props.row.is_overdue ? 'text-negative text-weight-bold' : ''">
                            {{ props.row.due_date }}
                        </span>
                    </q-td>
                """)
                tbl.add_slot("body-cell-status", r"""
                    <q-td key="status" :props="props">
                        <q-badge :color="props.row.status_color" :label="props.row.status" />
                    </q-td>
                """)
                tbl.add_slot("body-cell-voucher_no", r"""
                    <q-td key="voucher_no" :props="props">
                        <q-btn v-if="props.row.voucher_no" flat dense no-caps size="sm" color="primary"
                               :label="props.row.voucher_no"
                               @click="$parent.$emit('drill_voucher', props.row.voucher_no)" />
                        <span v-else class="text-grey-5">—</span>
                    </q-td>
                """)
                if can_arap:
                    tbl.add_slot("body-cell-actions", r"""
                        <q-td key="actions" :props="props">
                            <div class="row items-center justify-center gap-1 no-wrap">
                                <q-btn v-if="props.row.raw_status === 'draft'" flat dense no-caps size="sm" color="primary"
                                       icon="check_circle" label="确认生单"
                                       @click="$parent.$emit('confirm', props.row.id)" />
                                <q-btn v-if="props.row.raw_status === 'open' || props.row.raw_status === 'partial'" flat dense no-caps size="sm" color="positive"
                                       icon="payments" label="核销"
                                       @click="$parent.$emit('settle', props.row.id)" />
                                <q-btn flat dense no-caps size="sm" color="grey-8" icon="visibility" label="详情"
                                       @click="$parent.$emit('detail', props.row.id)" />
                                <q-btn flat dense round size="sm"
                                       :color="props.row.portal_visible ? 'teal' : 'grey-5'"
                                       :icon="props.row.portal_visible ? 'public' : 'visibility_off'"
                                       @click="$parent.$emit('toggle_vis', props.row.id)">
                                    <q-tooltip>{{ props.row.portal_visible ? '门户可见（点击隐藏）' : '已对门户隐藏（点击公开）' }}</q-tooltip>
                                </q-btn>
                                <q-btn v-if="(props.row.raw_status === 'draft' || props.row.raw_status === 'open') && props.row.settled_fen === 0"
                                       flat dense no-caps size="sm" color="negative" icon="cancel" label="作废"
                                       @click="$parent.$emit('void', props.row.id)" />
                            </div>
                        </q-td>
                    """)
                    tbl.on("confirm", lambda e: _show_confirm_bill_dialog(ledger_id, by_id.get(int(_event_arg(e)))))
                    tbl.on("settle", lambda e: _show_settle_bill_dialog(ledger_id, by_id.get(int(_event_arg(e)))))
                    tbl.on("void", lambda e: _confirm_void_bill(ledger_id, by_id.get(int(_event_arg(e)))))
                    def _on_toggle_vis(e):
                        """切换单据对客户门户的可见性并刷新单据列表。"""
                        bid = int(_event_arg(e))
                        bobj = by_id.get(bid)
                        if not bobj:
                            return
                        try:
                            new_v = not bool(bobj.get("portal_visible", True))
                            ArApService.set_portal_visibility(ledger_id, bid, new_v)
                            show_toast(f"单据 {bobj['bill_no']} 已设为{'门户可见' if new_v else '仅内部可见（门户隐藏）'}", "success")
                            refresh_main()
                        except Exception as exc:
                            show_toast(friendly_error(exc, "切换单据门户可见性"), "error")
                    tbl.on("toggle_vis", _on_toggle_vis)
                else:
                    tbl.add_slot("body-cell-actions", r"""
                        <q-td key="actions" :props="props">
                            <div class="row items-center justify-center gap-1 no-wrap">
                                <q-btn flat dense no-caps size="sm" color="grey-8" icon="visibility" label="详情"
                                       @click="$parent.$emit('detail', props.row.id)" />
                            </div>
                        </q-td>
                    """)
                tbl.on("detail", lambda e: _show_bill_detail_dialog(ledger_id, int(_event_arg(e))))
                tbl.on("drill_voucher", lambda e: drill_down_to_voucher(str(_event_arg(e))))

        def _on_change(_e=None):
            """响应单据筛选下拉变更并刷新单据表格。"""
            f_state["bill_type"] = btype_sel.value or "all"
            f_state["status"] = status_sel.value or "all"
            _render_bill_table()

        btype_sel.on_value_change(_on_change)
        status_sel.on_value_change(_on_change)
        _render_bill_table()


def _show_create_bill_dialog(ledger_id: int, default_type: str = "receivable"):
    """弹出新增应收或应付单据对话框。"""
    cps = CounterpartyService.list(ledger_id, active_only=True) or []
    if not cps:
        show_toast("请先在「往来主档」中新增至少一家往来单位", "warning")
        return

    cp_map = {c["id"]: c for c in cps}
    accounts = AccountService.get_all(ledger_id) or []
    acc_options = {
        str(a["code"]): f"{a['code']} {a.get('name', '')}"
        for a in sorted(accounts, key=lambda x: str(x.get("code", "")))
        if a.get("code")
    }

    today = date.today()
    first_cp = cps[0]
    default_due = (today + timedelta(days=int(first_cp.get("payment_term_days") or 30))).isoformat()

    def _cp_options_for(btype: str):
        """根据应收或应付单据类型筛选匹配的往来单位下拉选项。"""
        preferred_role = "customer" if btype == "receivable" else "supplier"
        matched = [c for c in cps if c.get("role_type") in (preferred_role, "both")]
        source = matched or cps
        return {c["id"]: f"{c['code']} · {c['name']}" for c in source}

    init_cp_opts = _cp_options_for(default_type)
    init_cp_id = next(iter(init_cp_opts.keys()))
    init_due = (today + timedelta(days=int(cp_map[init_cp_id].get("payment_term_days") or 30))).isoformat()

    dialog = ui.dialog()
    with dialog, ui.card().classes("w-[620px] max-w-[95vw] max-h-[90vh] overflow-y-auto"):
        with ui.card_section().classes("pb-2"):
            ui.label("新增应收单" if default_type == "receivable" else "新增应付单").classes("text-lg font-bold")
        with ui.card_section().classes("gap-2.5 pt-1"):
            with ui.row().classes("w-full gap-2 flex-wrap"):
                btype_sel = ui.select(
                    options={"receivable": "应收单 (AR)", "payable": "应付单 (AP)"},
                    value=default_type,
                    label="单据类型 *",
                ).props("outlined dense").classes("w-40")
                cp_sel = ui.select(
                    options=init_cp_opts,
                    value=init_cp_id,
                    label="往来单位 *",
                ).props("outlined dense use-input input-debounce=0").classes("flex-1")

            with ui.row().classes("w-full gap-2 flex-wrap"):
                bdate_inp = ui.input("业务日期 *", value=today.isoformat()).props("type=date outlined dense").classes("flex-1")
                due_inp = ui.input("到期日（按账期自动推算）*", value=init_due).props("type=date outlined dense").classes("flex-1")
                amt_inp = ui.number("单据金额（元）*", value=0, min=0, format="%.2f").props("outlined dense").classes("flex-1")

            with ui.row().classes("w-full gap-2 flex-wrap"):
                contract_inp = ui.input("合同号 / 订单号", placeholder="选填").props("outlined dense").classes("flex-1")
                ar_ap_default = "1122" if default_type == "receivable" else "2202"
                subj_default = (
                    "5001" if "5001" in acc_options else ("6001" if "6001" in acc_options else "")
                ) if default_type == "receivable" else (
                    "5602" if "5602" in acc_options else ("6602" if "6602" in acc_options else "")
                )
                ar_ap_sel = ui.select(
                    options=acc_options or {"1122": "1122 应收账款", "2202": "2202 应付账款"},
                    value=ar_ap_default if ar_ap_default in acc_options else None,
                    label="往来科目 (AR/AP)",
                ).props("outlined dense use-input input-debounce=0").classes("flex-1")

            counter_sel = ui.select(
                options=acc_options,
                value=subj_default if subj_default in acc_options else None,
                label="对应收入 / 费用科目（确认生单时使用，留空自动匹配）",
            ).props("outlined dense clearable use-input input-debounce=0").classes("w-full")

            summary_inp = ui.input("单据摘要", placeholder="例如：2026年Q4技术服务费").props("outlined dense").classes("w-full")
            with ui.row().classes("w-full gap-4 flex-wrap"):
                auto_confirm_cb = ui.checkbox("保存后立即确认并生成草稿凭证（含往来辅助核算）", value=False).props("dense")
                portal_vis_cb = ui.checkbox("对客户自助工作台可见（客户登录后可查看并对账）", value=True).props("dense")

        def _recalc_due(_e=None):
            """根据所选往来单位账期天数自动重算单据到期日。"""
            try:
                cp_obj = cp_map.get(int(cp_sel.value))
                days = int(cp_obj.get("payment_term_days") or 30) if cp_obj else 30
                bd = datetime.strptime((bdate_inp.value or today.isoformat()).strip(), "%Y-%m-%d").date()
                due_inp.value = (bd + timedelta(days=days)).isoformat()
            except Exception:
                pass

        def _on_btype_change(_e=None):
            """切换单据类型时同步刷新往来单位选项与默认到期日。"""
            bt = btype_sel.value or "receivable"
            opts = _cp_options_for(bt)
            cp_sel.options = opts
            if cp_sel.value not in opts:
                cp_sel.value = next(iter(opts.keys()))
            cp_sel.update()
            target_ar = "1122" if bt == "receivable" else "2202"
            if target_ar in acc_options:
                ar_ap_sel.value = target_ar
            _recalc_due()

        btype_sel.on_value_change(_on_btype_change)
        cp_sel.on_value_change(_recalc_due)
        bdate_inp.on_value_change(_recalc_due)

        def _save():
            """校验表单字段并提交创建新的应收应付单据。"""
            if not cp_sel.value:
                show_toast("请选择往来单位", "warning")
                return
            amt_yuan = float(amt_inp.value or 0)
            if amt_yuan <= 0:
                show_toast("单据金额必须大于 0", "warning")
                return
            bd_str = (bdate_inp.value or "").strip()
            dd_str = (due_inp.value or "").strip()
            if not bd_str or not dd_str:
                show_toast("请填写业务日期和到期日", "warning")
                return
            if dd_str < bd_str:
                show_toast("到期日不能早于业务日期", "warning")
                return
            try:
                user_id = (state.current_user or {}).get("id")
                bill = ArApService.create_bill(
                    ledger_id,
                    bill_type=btype_sel.value or default_type,
                    counterparty_id=int(cp_sel.value),
                    bill_date=bd_str,
                    due_date=dd_str,
                    total_amount_fen=int(round(amt_yuan * 100)),
                    contract_no=(contract_inp.value or "").strip(),
                    ar_ap_subject_code=(ar_ap_sel.value or "").strip(),
                    subject_code=(counter_sel.value or "").strip(),
                    summary=(summary_inp.value or "").strip(),
                    created_by=user_id,
                    portal_visible=bool(portal_vis_cb.value),
                )
                if auto_confirm_cb.value:
                    confirmed = ArApService.confirm_bill(
                        ledger_id,
                        int(bill["id"]),
                        auto_voucher=True,
                        direct_post=False,
                        user_id=user_id,
                    )
                    vno = confirmed.get("voucher_no") or ""
                    state._dashboard_cache = None
                    show_toast(f"单据 {bill['bill_no']} 已确认并生成草稿凭证 {vno}", "success")
                else:
                    show_toast(f"单据 {bill['bill_no']} 已保存为草稿", "success")
                dialog.close()
                refresh_main()
            except Exception as exc:
                show_toast(friendly_error(exc, "创建应收应付单据"), "error")

        with ui.card_section().classes("row justify-end gap-2 pt-0"):
            ui.button("取消", on_click=dialog.close).props("flat no-caps")
            ui.button("保存单据", color="primary", on_click=_save).props("no-caps")
    dialog.open()


def _show_confirm_bill_dialog(ledger_id: int, bill: dict):
    """弹出确认应收应付单据并可选生成凭证的对话框。"""
    if not bill:
        return
    can_post = AuthService.check_permission(state.current_user, "post_voucher", ledger_id=ledger_id)
    dialog = ui.dialog()
    with dialog, ui.card().classes("w-[500px] max-w-[95vw] max-h-[90vh] overflow-y-auto"):
        with ui.card_section():
            ui.label(f"确认单据 · {bill.get('bill_no')}").classes("text-lg font-bold")
            ui.label(
                f"往来单位：{bill.get('counterparty_name')} ｜ 金额：{_fmt_fen(bill.get('total_amount_fen'))}"
            ).classes("text-sm mt-1").style("color:var(--c-text-secondary)")
        with ui.card_section().classes("gap-2 pt-0"):
            auto_v_cb = ui.checkbox("自动生成借贷平衡凭证（并挂载往来辅助核算）", value=True).props("dense")
            direct_p_cb = ui.checkbox("直接过账（跳过草稿复核流程）", value=False).props("dense")
            if not can_post:
                direct_p_cb.set_visibility(False)
            ui.label("提示：默认生成草稿凭证，便于会计复核后再正式过账；开启直接过账将立即计入总账与报表。").classes("text-xs").style("color:var(--c-text-muted)")

        cfm_busy = {"active": False}

        def _do_confirm():
            """提交单据确认操作并在勾选时自动联动生成记账凭证（内置防连点锁）。"""
            if cfm_busy["active"]:
                return
            cfm_busy["active"] = True
            cfm_btn.disable()
            ok = False
            try:
                user_id = (state.current_user or {}).get("id")
                res = ArApService.confirm_bill(
                    ledger_id,
                    int(bill["id"]),
                    auto_voucher=bool(auto_v_cb.value),
                    direct_post=bool(direct_p_cb.value) if (can_post and auto_v_cb.value) else False,
                    user_id=user_id,
                )
                vno = res.get("voucher_no")
                state._dashboard_cache = None
                msg = f"单据 {res['bill_no']} 已确认" + (f"，关联凭证：{vno}" if vno else "")
                show_toast(msg, "success")
                dialog.close()
                refresh_main()
                ok = True
            except Exception as exc:
                show_toast(friendly_error(exc, "确认单据"), "error")
            finally:
                if not ok:
                    cfm_busy["active"] = False
                    if not getattr(cfm_btn, "is_deleted", False):
                        cfm_btn.enable()

        with ui.card_section().classes("row justify-end gap-2"):
            ui.button("取消", on_click=dialog.close).props("flat no-caps")
            cfm_btn = ui.button("确认生单", color="primary", on_click=_do_confirm).props("no-caps")
    dialog.open()


def _show_settle_bill_dialog(ledger_id: int, bill: dict):
    """弹出应收应付单据核销收付款对话框。"""
    if not bill:
        return
    is_ar = bill.get("bill_type") == "receivable"
    rem_yuan = _fen_to_yuan(bill.get("remaining_amount_fen"))
    can_post = AuthService.check_permission(state.current_user, "post_voucher", ledger_id=ledger_id)
    submit_idem = f"ui-stl-{bill['id']}-{uuid.uuid4().hex[:12]}"

    dialog = ui.dialog()
    with dialog, ui.card().classes("w-[520px] max-w-[95vw] max-h-[90vh] overflow-y-auto"):
        with ui.card_section():
            ui.label(f"{'收款核销' if is_ar else '付款核销'} · {bill.get('bill_no')}").classes("text-lg font-bold")
            ui.label(
                f"往来单位：{bill.get('counterparty_name')} ｜ 当前未结余额：{format_amount(rem_yuan)}"
            ).classes("text-sm mt-1").style("color:var(--c-text-secondary)")
        with ui.card_section().classes("gap-2.5 pt-0"):
            with ui.row().classes("w-full gap-2 flex-wrap"):
                amt_inp = ui.number(
                    f"本次{'收款' if is_ar else '付款'}金额（元）*",
                    value=rem_yuan,
                    min=0.01,
                    max=rem_yuan,
                    format="%.2f",
                ).props("outlined dense").classes("flex-1")
                sdate_inp = ui.input("核销日期 *", value=date.today().isoformat()).props("type=date outlined dense").classes("flex-1")
            method_sel = ui.select(
                options=_PAY_METHOD_LABELS,
                value="bank",
                label="结算方式",
            ).props("outlined dense").classes("w-full")
            remark_inp = ui.input("核销备注", placeholder="例如：招商银行回单号 20261130...").props("outlined dense").classes("w-full")
            auto_v_cb = ui.checkbox("自动生成收付款核销凭证（含往来辅助核算）", value=True).props("dense")
            direct_p_cb = ui.checkbox("直接过账", value=False).props("dense")
            if not can_post:
                direct_p_cb.set_visibility(False)

        stl_busy = {"active": False}

        def _do_settle():
            """校验核销金额并以防连点锁执行单据核销及凭证联动生成。"""
            if stl_busy["active"]:
                return
            val = float(amt_inp.value or 0)
            if val <= 0:
                show_toast("核销金额必须大于 0", "warning")
                return
            amt_fen = int(round(val * 100))
            if amt_fen > int(bill.get("remaining_amount_fen") or 0):
                show_toast(f"核销金额不能超过未结余额 {format_amount(rem_yuan)}", "warning")
                return
            stl_busy["active"] = True
            stl_btn.disable()
            ok = False
            try:
                user_id = (state.current_user or {}).get("id")
                res = ArApService.settle_bill(
                    ledger_id,
                    int(bill["id"]),
                    amount_fen=amt_fen,
                    settlement_date=(sdate_inp.value or date.today().isoformat()).strip(),
                    payment_method=method_sel.value or "bank",
                    auto_voucher=bool(auto_v_cb.value),
                    direct_post=bool(direct_p_cb.value) if (can_post and auto_v_cb.value) else False,
                    idempotency_key=submit_idem,
                    remark=(remark_inp.value or "").strip(),
                    user_id=user_id,
                )
                stl = res.get("settlement") or {}
                vno = stl.get("voucher_no")
                state._dashboard_cache = None
                msg = f"核销成功（{stl.get('settlement_no', '')}）" + (f"，关联凭证：{vno}" if vno else "")
                show_toast(msg, "success")
                dialog.close()
                refresh_main()
                ok = True
            except Exception as exc:
                show_toast(friendly_error(exc, "核销单据"), "error")
            finally:
                if not ok:
                    stl_busy["active"] = False
                    if not getattr(stl_btn, "is_deleted", False):
                        stl_btn.enable()

        with ui.card_section().classes("row justify-end gap-2"):
            ui.button("取消", on_click=dialog.close).props("flat no-caps")
            stl_btn = ui.button("确认核销", color="positive", on_click=_do_settle).props("no-caps")
    dialog.open()


def _show_bill_detail_dialog(ledger_id: int, bill_id: int):
    """弹出应收应付单据详情与核销记录弹窗。"""
    detail = ArApService.get_bill(ledger_id, bill_id)
    if not detail:
        show_toast("单据不存在", "error")
        return
    st_label, st_color = _BILL_STATUS_META.get(detail.get("status"), ("未知", "grey"))
    dialog = ui.dialog()
    with dialog, ui.card().classes("w-[680px] max-w-[95vw] max-h-[90vh] overflow-y-auto"):
        with ui.card_section().classes("row items-center justify-between"):
            ui.label(f"单据详情 · {detail.get('bill_no')}").classes("text-lg font-bold")
            ui.badge(st_label, color=st_color)
        with ui.card_section().classes("gap-1.5 pt-0 text-sm"):
            ui.label(f"往来单位：{detail.get('counterparty_name')}（{detail.get('counterparty_code')}）")
            ui.label(f"业务日期：{detail.get('bill_date')} ｜ 到期日：{detail.get('due_date')} ｜ 合同号：{detail.get('contract_no') or '—'}")
            ui.label(
                f"原币金额：{_fmt_fen(detail.get('total_amount_fen'))} ｜ "
                f"已核销：{_fmt_fen(detail.get('settled_amount_fen'))} ｜ "
                f"未结余额：{_fmt_fen(detail.get('remaining_amount_fen'))}"
            ).classes("font-semibold")
            ui.label(f"摘要：{detail.get('summary') or '—'}")
            if detail.get("voucher_no"):
                with ui.row().classes("items-center gap-2"):
                    ui.label("关联确认凭证：")
                    ui.button(
                        detail["voucher_no"],
                        on_click=lambda v=detail["voucher_no"]: (dialog.close(), drill_down_to_voucher(v)),
                    ).props("flat dense no-caps color=primary")

            ui.separator().classes("my-2")
            ui.label("收付款核销流水").classes("text-sm font-bold")
            stls = detail.get("settlements") or []
            if not stls:
                ui.label("暂无核销记录").classes("text-xs").style("color:var(--c-text-muted)")
            else:
                cols = [
                    {"name": "settlement_no", "label": "流水号", "field": "settlement_no", "align": "left"},
                    {"name": "settlement_date", "label": "日期", "field": "settlement_date", "align": "center"},
                    {"name": "amount", "label": "核销金额", "field": "amount", "align": "right"},
                    {"name": "method", "label": "方式", "field": "method", "align": "center"},
                    {"name": "voucher_no", "label": "核销凭证", "field": "voucher_no", "align": "center"},
                    {"name": "remark", "label": "备注", "field": "remark", "align": "left"},
                ]
                srows = [
                    {
                        "id": s["id"],
                        "settlement_no": s["settlement_no"],
                        "settlement_date": s["settlement_date"],
                        "amount": _fmt_fen(s["amount_fen"]),
                        "method": _PAY_METHOD_LABELS.get(s.get("payment_method"), s.get("payment_method", "")),
                        "voucher_no": s.get("voucher_no") or "—",
                        "remark": s.get("remark") or "—",
                    }
                    for s in stls
                ]
                t = ui.table(columns=cols, rows=srows, row_key="id").classes("w-full text-xs")
                apply_table_style(t)
        with ui.card_section().classes("row justify-end"):
            ui.button("关闭", on_click=dialog.close).props("flat no-caps")
    dialog.open()


def _confirm_void_bill(ledger_id: int, bill: dict):
    """弹出作废应收应付单据确认对话框。"""
    if not bill:
        return
    dialog = ui.dialog()
    with dialog, ui.card().classes("w-[420px] max-w-[95vw] max-h-[90vh] overflow-y-auto"):
        with ui.card_section():
            ui.label("确认作废单据").classes("text-lg font-bold")
            ui.label(f"确定要作废单据 {bill.get('bill_no')}（{bill.get('counterparty_name')}）吗？作废后不可恢复。").classes("text-sm mt-2")
        void_busy = {"active": False}
        def _do_void():
            """执行作废往来单据并清空仪表盘快照缓存（内置防连点锁）。"""
            if void_busy["active"]:
                return
            void_busy["active"] = True
            void_btn.disable()
            ok = False
            try:
                ArApService.void_bill(ledger_id, int(bill["id"]))
                state._dashboard_cache = None
                show_toast(f"单据 {bill.get('bill_no')} 已作废", "success")
                dialog.close()
                refresh_main()
                ok = True
            except Exception as exc:
                show_toast(friendly_error(exc, "作废单据"), "error")
            finally:
                if not ok:
                    void_busy["active"] = False
                    if not getattr(void_btn, "is_deleted", False):
                        void_btn.enable()
        with ui.card_section().classes("row justify-end gap-2"):
            ui.button("取消", on_click=dialog.close).props("flat no-caps")
            void_btn = ui.button("确认作废", color="negative", on_click=_do_void).props("no-caps")
    dialog.open()


# ═══════════════════════════════════════════════════════
#  Tab 3: 账龄分析（6 档账龄 + 逾期占比 + 超授信预警）
# ═══════════════════════════════════════════════════════

def _render_aging_tab(ledger_id: int):
    """渲染应收应付账龄分析页签与区间汇总视图。"""
    with ui.card().classes("w-full mb-3"):
        with ui.card_section().classes("py-2.5 px-4"):
            with ui.row().classes("w-full items-center justify-between gap-3 flex-wrap"):
                SectionHeader("6 档账龄与授信风险分析", icon="hourglass_top")
                with ui.row().classes("items-center gap-2 flex-wrap"):
                    atype_sel = ui.select(
                        options={"receivable": "应收账龄 (AR)", "payable": "应付账龄 (AP)"},
                        value="receivable",
                        label="账龄口径",
                    ).props("outlined dense").classes("w-40")
                    as_of_inp = ui.input("基准日期", value=date.today().isoformat()).props("type=date outlined dense").classes("w-40")
                    query_btn = ui.button("刷新账龄", color="primary", icon="refresh").props("dense no-caps")

    body = ui.column().classes("w-full gap-3")

    def _load_aging():
        """按截止日期与往来类型加载并渲染账龄分析报表。"""
        body.clear()
        try:
            rep = ArApService.get_aging_report(
                ledger_id,
                bill_type=atype_sel.value or "receivable",
                as_of_date=(as_of_inp.value or date.today().isoformat()).strip(),
            )
        except Exception as exc:
            show_toast(friendly_error(exc, "加载账龄分析"), "error")
            return

        sm = rep.get("summary") or {}
        rows_data = rep.get("rows") or []

        with body:
            render_kpi_cards([
                ("未结总余额", _fen_to_yuan(sm.get("total_remaining_fen")), "account_balance_wallet", "blue", f"涉及 {sm.get('counterparty_count', 0)} 家单位"),
                ("未到期金额", _fen_to_yuan(sm.get("not_due_fen")), "schedule", "green", f"基准日 {rep.get('as_of_date')}"),
                ("逾期合计", _fen_to_yuan(sm.get("overdue_fen")), "warning", "red", f"逾期占比 {sm.get('overdue_ratio', 0):.1f}%"),
                ("超授信预警", f"{sm.get('over_credit_count', 0)} 家", "gpp_maybe", "orange", "未结余额超出信用额度"),
            ])

            with ui.card().classes("w-full"):
                if not rows_data:
                    with ui.card_section().classes("w-full"):
                        EmptyState(
                            icon="hourglass_empty",
                            message="当前口径下无未结应收/应付余额",
                            hint="请先确认应收/应付单据后再查看账龄分布",
                        )
                    return

                columns = [
                    {"name": "cp_name", "label": "往来单位", "field": "cp_name", "align": "left"},
                    {"name": "not_due", "label": "未到期", "field": "not_due", "align": "right"},
                    {"name": "d1_30", "label": "1-30天", "field": "d1_30", "align": "right"},
                    {"name": "d31_60", "label": "31-60天", "field": "d31_60", "align": "right"},
                    {"name": "d61_90", "label": "61-90天", "field": "d61_90", "align": "right"},
                    {"name": "d91_180", "label": "91-180天", "field": "d91_180", "align": "right"},
                    {"name": "d180_plus", "label": "180天+", "field": "d180_plus", "align": "right"},
                    {"name": "overdue", "label": "逾期合计", "field": "overdue", "align": "right"},
                    {"name": "total", "label": "未结合计", "field": "total", "align": "right"},
                    {"name": "credit_state", "label": "授信状态", "field": "credit_state", "align": "center"},
                    {"name": "actions", "label": "催收协同", "field": "actions", "align": "center", "style": "width:110px"},
                ]
                is_ar_mode = (atype_sel.value or "receivable") == "receivable"
                can_dun_perm = AuthService.check_permission(state.current_user, "manage_arap", ledger_id=ledger_id)
                row_by_cp = {str(r["counterparty_id"]): r for r in rows_data}
                trows = []
                for r in rows_data:
                    if r.get("over_credit"):
                        c_lbl, c_col = "超授信", "negative"
                    elif int(r.get("credit_limit_fen") or 0) > 0:
                        c_lbl, c_col = "正常", "positive"
                    else:
                        c_lbl, c_col = "未设限", "grey"
                    trows.append({
                        "id": str(r["counterparty_id"]),
                        "cp_name": f"{r.get('counterparty_name')} ({r.get('counterparty_code')})",
                        "not_due": _fmt_fen(r["not_due_fen"]),
                        "d1_30": _fmt_fen(r["d1_30_fen"]),
                        "d31_60": _fmt_fen(r["d31_60_fen"]),
                        "d61_90": _fmt_fen(r["d61_90_fen"]),
                        "d91_180": _fmt_fen(r["d91_180_fen"]),
                        "d180_plus": _fmt_fen(r["d180_plus_fen"]),
                        "overdue": _fmt_fen(r["overdue_fen"]),
                        "total": _fmt_fen(r["total_remaining_fen"]),
                        "credit_state": c_lbl,
                        "credit_color": c_col,
                        "can_dun": bool(can_dun_perm and is_ar_mode and int(r.get("overdue_fen") or 0) > 0),
                    })

                trows.append({
                    "id": "__total__",
                    "cp_name": "合计",
                    "not_due": _fmt_fen(sum(r["not_due_fen"] for r in rows_data)),
                    "d1_30": _fmt_fen(sum(r["d1_30_fen"] for r in rows_data)),
                    "d31_60": _fmt_fen(sum(r["d31_60_fen"] for r in rows_data)),
                    "d61_90": _fmt_fen(sum(r["d61_90_fen"] for r in rows_data)),
                    "d91_180": _fmt_fen(sum(r["d91_180_fen"] for r in rows_data)),
                    "d180_plus": _fmt_fen(sum(r["d180_plus_fen"] for r in rows_data)),
                    "overdue": _fmt_fen(sm.get("overdue_fen")),
                    "total": _fmt_fen(sm.get("total_remaining_fen")),
                    "credit_state": "—",
                    "credit_color": "grey",
                    "can_dun": False,
                })

                tbl = ui.table(columns=columns, rows=trows, row_key="id").classes("w-full text-sm")
                apply_table_style(tbl)
                tbl.add_slot("body-cell-credit_state", r"""
                    <q-td key="credit_state" :props="props">
                        <q-badge v-if="props.row.credit_state !== '—'" :color="props.row.credit_color" :label="props.row.credit_state" />
                        <span v-else>—</span>
                    </q-td>
                """)
                tbl.add_slot("body-cell-actions", r"""
                    <q-td key="actions" :props="props">
                        <q-btn v-if="props.row.can_dun" flat dense no-caps size="sm" color="negative" icon="campaign" label="发送催收"
                               @click="$parent.$emit('dun', props.row.id)" />
                        <span v-else class="text-grey-5">—</span>
                    </q-td>
                """)
                tbl.on("dun", lambda e: _show_dunning_dialog(ledger_id, row_by_cp.get(str(_event_arg(e)))))

    query_btn.on_click(_load_aging)
    atype_sel.on_value_change(lambda _e: _load_aging())
    _load_aging()


# ═══════════════════════════════════════════════════════
#  Tab 4: 往来对账单（逐笔滚动余额 + CSV 导出）
# ═══════════════════════════════════════════════════════

def _render_statement_tab(ledger_id: int):
    """渲染往来对账单页签，支持选择单位、期间查询与导出。"""
    cps = CounterpartyService.list(ledger_id, active_only=False) or []
    if not cps:
        with ui.card().classes("w-full"):
            with ui.card_section():
                EmptyState(icon="fact_check", message="暂无往来单位", hint="请先在「往来主档」新增客户或供应商后再生成对账单")
        return

    cp_opts = {c["id"]: f"{c['code']} · {c['name']}" for c in cps}
    today = date.today()
    last_stmt = {"data": None}

    with ui.card().classes("w-full mb-3"):
        with ui.card_section().classes("py-2.5 px-4"):
            with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                SectionHeader("往来对账单", icon="fact_check")
                with ui.row().classes("items-center gap-2 flex-wrap"):
                    cp_sel = ui.select(options=cp_opts, value=cps[0]["id"], label="往来单位").props("outlined dense use-input input-debounce=0").classes("w-56")
                    stype_sel = ui.select(
                        options={"receivable": "应收对账 (AR)", "payable": "应付对账 (AP)"},
                        value="receivable",
                        label="对账方向",
                    ).props("outlined dense").classes("w-36")
                    start_inp = ui.input("开始日期", value=date(today.year, 1, 1).isoformat()).props("type=date outlined dense").classes("w-36")
                    end_inp = ui.input("结束日期", value=today.isoformat()).props("type=date outlined dense").classes("w-36")
                    gen_btn = ui.button("生成对账单", color="primary", icon="search").props("dense no-caps")
                    export_btn = ui.button("导出 CSV", color="secondary", icon="download").props("dense outline no-caps")

    stmt_body = ui.column().classes("w-full gap-3")

    def _load_statement():
        """校验起止日期并加载渲染指定往来单位的对账单明细。"""
        stmt_body.clear()
        s_str = (start_inp.value or "").strip()
        e_str = (end_inp.value or "").strip()
        if s_str and e_str and s_str > e_str:
            show_toast("开始日期不能晚于结束日期", "warning")
            return
        try:
            stmt = ArApService.get_statement(
                ledger_id,
                int(cp_sel.value),
                bill_type=stype_sel.value or "receivable",
                start_date=s_str or None,
                end_date=e_str or None,
            )
            last_stmt["data"] = stmt
        except Exception as exc:
            show_toast(friendly_error(exc, "加载往来对账单"), "error")
            return

        with stmt_body:
            render_kpi_cards([
                ("期初余额", _fen_to_yuan(stmt.get("opening_balance_fen")), "start", "blue", f"{stmt['start_date']} 期初"),
                ("本期新增", _fen_to_yuan(stmt.get("period_billed_fen")), "add_circle_outline", "orange", "本期已确认单据"),
                ("本期核销", _fen_to_yuan(stmt.get("period_settled_fen")), "check_circle_outline", "green", "本期收付款核销"),
                ("期末余额", _fen_to_yuan(stmt.get("closing_balance_fen")), "account_balance", "purple", f"截至 {stmt['end_date']}"),
            ])

            with ui.card().classes("w-full"):
                lines = stmt.get("lines") or []
                if not lines:
                    with ui.card_section().classes("w-full"):
                        EmptyState(
                            icon="fact_check",
                            message="该期间暂无往来明细",
                            hint="可调整日期区间或核对往来方向（应收/应付）",
                        )
                    return

                columns = [
                    {"name": "date", "label": "日期", "field": "date", "align": "center", "style": "width:105px"},
                    {"name": "doc_type", "label": "业务类型", "field": "doc_type", "align": "center", "style": "width:96px"},
                    {"name": "doc_no", "label": "单据/流水号", "field": "doc_no", "align": "left", "style": "width:135px"},
                    {"name": "summary", "label": "摘要", "field": "summary", "align": "left"},
                    {"name": "billed", "label": "本期增加", "field": "billed", "align": "right", "style": "width:118px"},
                    {"name": "settled", "label": "本期核销", "field": "settled", "align": "right", "style": "width:118px"},
                    {"name": "balance", "label": "结存余额", "field": "balance", "align": "right", "style": "width:124px"},
                    {"name": "voucher_no", "label": "关联凭证", "field": "voucher_no", "align": "center", "style": "width:115px"},
                ]
                rows = [
                    {
                        "id": f"open",
                        "date": stmt["start_date"],
                        "doc_type": "期初结转",
                        "doc_no": "—",
                        "summary": "期初余额",
                        "billed": "—",
                        "settled": "—",
                        "balance": _fmt_fen(stmt.get("opening_balance_fen")),
                        "voucher_no": "",
                    }
                ]
                for idx, ln in enumerate(lines, 1):
                    rows.append({
                        "id": f"ln-{idx}",
                        "date": ln["date"],
                        "doc_type": ln["doc_type"],
                        "doc_no": ln["doc_no"],
                        "summary": ln.get("summary") or "—",
                        "billed": _fmt_fen(ln["billed_fen"]) if ln.get("billed_fen") else "—",
                        "settled": _fmt_fen(ln["settled_fen"]) if ln.get("settled_fen") else "—",
                        "balance": _fmt_fen(ln["balance_fen"]),
                        "voucher_no": ln.get("voucher_no") or "",
                    })

                tbl = ui.table(columns=columns, rows=rows, row_key="id", pagination={"rowsPerPage": 20}).classes("w-full text-sm")
                apply_table_style(tbl)
                tbl.add_slot("body-cell-voucher_no", r"""
                    <q-td key="voucher_no" :props="props">
                        <q-btn v-if="props.row.voucher_no" flat dense no-caps size="sm" color="primary"
                               :label="props.row.voucher_no"
                               @click="$parent.$emit('drill_voucher', props.row.voucher_no)" />
                        <span v-else class="text-grey-5">—</span>
                    </q-td>
                """)
                tbl.on("drill_voucher", lambda e: drill_down_to_voucher(str(_event_arg(e))))

    def _export_csv():
        """将当前已生成的往来对账单数据导出下载为 CSV 文件。"""
        stmt = last_stmt.get("data")
        if not stmt:
            show_toast("请先生成对账单", "warning")
            return
        buf = io.StringIO()
        writer = csv.writer(buf)
        cp = stmt["counterparty"]
        writer.writerow(["往来单位", f"{cp['name']} ({cp['code']})", "期间", f"{stmt['start_date']} ~ {stmt['end_date']}"])
        writer.writerow(["日期", "业务类型", "单据/流水号", "合同号", "摘要", "本期增加(元)", "本期核销(元)", "结存余额(元)", "关联凭证"])
        writer.writerow([stmt["start_date"], "期初结转", "", "", "期初余额", "", "", f"{_fen_to_yuan(stmt['opening_balance_fen']):.2f}", ""])
        for ln in stmt.get("lines") or []:
            writer.writerow([
                ln["date"],
                ln["doc_type"],
                ln["doc_no"],
                ln.get("contract_no") or "",
                ln.get("summary") or "",
                f"{_fen_to_yuan(ln['billed_fen']):.2f}" if ln.get("billed_fen") else "",
                f"{_fen_to_yuan(ln['settled_fen']):.2f}" if ln.get("settled_fen") else "",
                f"{_fen_to_yuan(ln['balance_fen']):.2f}",
                ln.get("voucher_no") or "",
            ])
        writer.writerow([
            stmt["end_date"], "本期合计", "", "", "期末结存",
            f"{_fen_to_yuan(stmt['period_billed_fen']):.2f}",
            f"{_fen_to_yuan(stmt['period_settled_fen']):.2f}",
            f"{_fen_to_yuan(stmt['closing_balance_fen']):.2f}",
            "",
        ])
        csv_bytes = ("\ufeff" + buf.getvalue()).encode("utf-8")
        fname = f"statement_{cp['code']}_{stmt['start_date']}_{stmt['end_date']}.csv"
        ui.download(csv_bytes, filename=fname)

    gen_btn.on_click(_load_statement)
    export_btn.on_click(_export_csv)
    cp_sel.on_value_change(lambda _e: _load_statement())
    stype_sel.on_value_change(lambda _e: _load_statement())
    _load_statement()


# ═══════════════════════════════════════════════════════
#  Tab 5: 客户门户协同（二期 — 传票审核 | 工单回复 | 对账签认 | 门户账号）
# ═══════════════════════════════════════════════════════

_PORTAL_DOC_CAT = {"invoice": "发票", "bank_slip": "银行回单", "contract": "合同协议", "other": "其他资料"}
_PORTAL_DOC_ST = {"pending": ("待审核", "orange"), "booked": ("已入账", "positive"), "rejected": ("已退回", "negative")}
_PORTAL_TK_ST = {"open": ("待受理", "orange"), "in_progress": ("处理中", "blue"), "resolved": ("已解决", "positive"), "closed": ("已关闭", "grey")}


def _render_portal_collab_tab(ledger_id: int):
    """渲染客户门户协同页签，按 RBAC `review_portal` 权限控制审批、账号管理与只读查阅。"""
    can_portal_review = AuthService.check_permission(state.current_user, "review_portal", ledger_id=ledger_id)
    accounts = PortalService.list_accounts(ledger_id) or []
    docs = PortalService.list_documents(ledger_id, limit=200) or []
    tickets = PortalService.list_tickets(ledger_id, limit=100) or []
    confirmations = PortalService.list_confirmations(ledger_id, limit=50) or []
    invites = RegistrationService.list_portal_invites(ledger_id) or []
    reg_reqs = RegistrationService.list_portal_applications(ledger_id) or []

    pending_docs = sum(1 for d in docs if (d.get("review_status") or "pending") == "pending")
    open_tks = sum(1 for t in tickets if t.get("status") in ("open", "in_progress"))
    disputed_cnt = sum(1 for c in confirmations if c.get("status") == "disputed")
    pending_regs = sum(1 for r in reg_reqs if r.get("status") == "pending")
    active_invites = sum(1 for i in invites if i.get("status") == "active")

    render_kpi_cards([
        ("门户账号 / 邀请码", f"{len(accounts)} / {active_invites}", "badge", "blue", f"有效邀请码 {active_invites} 个 · 待审申请 {pending_regs}"),
        ("待审客户票据", f"{pending_docs} 份", "fact_check", "orange", f"累计收到 {len(docs)} 份票据"),
        ("待处理客户工单", f"{open_tks} 单", "support_agent", "purple", f"工单总数 {len(tickets)} 单"),
        ("对账异议提醒", f"{disputed_cnt} 笔", "report_problem", "red", f"电子签认共 {len(confirmations)} 条"),
    ])

    # 统一入口横幅（已与 Nivo V2.1 主登录页合一，按账号角色自动切换视角）
    from app.version import APP_TITLE
    with ui.card().classes("w-full mb-3"):
        with ui.card_section().classes("py-2.5 px-4"):
            with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                with ui.row().classes("items-center gap-2"):
                    ui.icon("hub", size="20px").classes("text-primary")
                    ui.label("统一登录与注册入口：").classes("text-sm font-semibold")
                    ui.badge("/", color="primary").props("outline")
                    ui.label(f"（客户与会计共用 {APP_TITLE} 登录页，登录后按角色自动进入客户自助工作台，支持邀请码 /?invite=... 一键激活）").classes("text-xs").style("color:var(--c-text-muted)")
                with ui.row().classes("items-center gap-2"):
                    if can_portal_review:
                        ui.button(
                            "生成邀请码",
                            color="primary",
                            icon="qr_code_2",
                            on_click=lambda: _show_create_invite_dialog(ledger_id),
                        ).props("dense no-caps")
                        ui.button(
                            "直接开通客户账号",
                            color="secondary",
                            icon="person_add",
                            on_click=lambda: _show_create_portal_account_dialog(ledger_id),
                        ).props("dense outline no-caps")
                    ui.button(
                        "预览客户视图",
                        color="secondary",
                        icon="preview",
                        on_click=lambda: _show_client_preview_dialog(ledger_id),
                    ).props("dense outline no-caps")

    # 子功能切换区（按需单面板懒渲染，避免 6 张管理表同屏挂载导致平板 DOM 膨胀）
    from app.pages.hubs import bind_lazy_tab_panels

    def _render_portal_docs_sub():
        """按需渲染客户票据审核队列面板。"""
        if not docs:
            EmptyState(icon="cloud_upload", message="暂无客户上传票据", hint="客户登录 Nivo 自助工作台上传发票或银行回单后将实时出现在此队列")
            return
        doc_by_id = {d["id"]: d for d in docs}
        cols = [
            {"name": "file_name", "label": "票据文件", "field": "file_name", "align": "left"},
            {"name": "cat", "label": "分类", "field": "cat", "align": "center", "style": "width:88px"},
            {"name": "cp", "label": "来源客户", "field": "cp", "align": "left"},
            {"name": "note", "label": "客户说明", "field": "note", "align": "left"},
            {"name": "status", "label": "审核状态", "field": "status", "align": "center", "style": "width:92px"},
            {"name": "voucher", "label": "关联凭证", "field": "voucher", "align": "center", "style": "width:110px"},
            {"name": "created_at", "label": "上传时间", "field": "created_at", "align": "center", "style": "width:140px"},
            {"name": "actions", "label": "操作", "field": "actions", "align": "center", "style": "width:190px"},
        ]
        rows = []
        for d in docs:
            st_lbl, st_col = _PORTAL_DOC_ST.get(d.get("review_status"), ("待审核", "orange"))
            rows.append({
                "id": d["id"],
                "file_name": d["file_name"],
                "cat": _PORTAL_DOC_CAT.get(d.get("doc_category"), "其他"),
                "cp": d.get("counterparty_name") or d.get("uploader_name") or "—",
                "note": d.get("client_note") or "—",
                "status": st_lbl,
                "status_color": st_col,
                "voucher": d.get("linked_voucher_no") or "—",
                "created_at": str(d.get("created_at") or "")[:16],
                "has_file": bool(d.get("file_path")),
            })
        tbl = ui.table(columns=cols, rows=rows, row_key="id", pagination={"rowsPerPage": 10}).classes("w-full text-sm")
        apply_table_style(tbl)
        tbl.add_slot("body-cell-status", r"""
            <q-td key="status" :props="props">
                <q-badge :color="props.row.status_color" :label="props.row.status" />
            </q-td>
        """)
        if can_portal_review:
            tbl.add_slot("body-cell-actions", r"""
                <q-td key="actions" :props="props">
                    <div class="row items-center justify-center gap-1 no-wrap">
                        <q-btn flat dense no-caps size="sm" color="primary" icon="bolt" label="一键转单"
                               @click="$parent.$emit('convert', props.row.id)" />
                        <q-btn flat dense no-caps size="sm" color="positive" icon="check" label="入账"
                               @click="$parent.$emit('book', props.row.id)" />
                        <q-btn flat dense no-caps size="sm" color="negative" icon="undo" label="退回"
                               @click="$parent.$emit('reject', props.row.id)" />
                        <q-btn v-if="props.row.has_file" flat dense no-caps size="sm" color="grey-8" icon="download"
                               @click="$parent.$emit('dl', props.row.id)" />
                    </div>
                </q-td>
            """)
            tbl.on("convert", lambda e: _show_convert_doc_dialog(ledger_id, doc_by_id.get(int(_event_arg(e)))))
            tbl.on("book", lambda e: _show_review_doc_dialog(ledger_id, doc_by_id.get(int(_event_arg(e))), "booked"))
            tbl.on("reject", lambda e: _show_review_doc_dialog(ledger_id, doc_by_id.get(int(_event_arg(e))), "rejected"))
        else:
            tbl.add_slot("body-cell-actions", r"""
                <q-td key="actions" :props="props">
                    <div class="row items-center justify-center gap-1 no-wrap">
                        <q-btn v-if="props.row.has_file" flat dense no-caps size="sm" color="grey-8" icon="download" label="下载"
                               @click="$parent.$emit('dl', props.row.id)" />
                        <span v-else class="text-grey-5 text-xs">只读</span>
                    </div>
                </q-td>
            """)
        tbl.on("dl", lambda e: ui.navigate.to(f"/api/v1/portal/documents/{int(_event_arg(e))}/download?ledger_id={ledger_id}", new_tab=True))

    def _render_portal_tickets_sub():
        """按需渲染客户咨询工单箱面板。"""
        if not tickets:
            EmptyState(icon="support_agent", message="暂无客户咨询工单", hint="客户在 Nivo 自助工作台发起咨询或提交对账异议时将显示在此处")
            return
        cols = [
            {"name": "ticket_no", "label": "工单号", "field": "ticket_no", "align": "left", "style": "width:125px"},
            {"name": "title", "label": "工单主题", "field": "title", "align": "left"},
            {"name": "cp", "label": "客户", "field": "cp", "align": "left", "style": "width:140px"},
            {"name": "priority", "label": "优先级", "field": "priority", "align": "center", "style": "width:76px"},
            {"name": "status", "label": "状态", "field": "status", "align": "center", "style": "width:84px"},
            {"name": "msg_cnt", "label": "消息数", "field": "msg_cnt", "align": "center", "style": "width:70px"},
            {"name": "created_at", "label": "发起时间", "field": "created_at", "align": "center", "style": "width:140px"},
            {"name": "actions", "label": "操作", "field": "actions", "align": "center", "style": "width:110px"},
        ]
        rows = []
        for t in tickets:
            st_lbl, st_col = _PORTAL_TK_ST.get(t.get("status"), ("待受理", "orange"))
            rows.append({
                "id": t["id"],
                "ticket_no": t["ticket_no"],
                "title": t["title"],
                "cp": t.get("counterparty_name") or t.get("created_by_name") or "—",
                "priority": "加急" if t.get("priority") == "urgent" else "普通",
                "prio_color": "negative" if t.get("priority") == "urgent" else "grey-7",
                "status": st_lbl,
                "status_color": st_col,
                "msg_cnt": t.get("message_count", 0),
                "created_at": str(t.get("created_at") or "")[:16],
            })
        tbl = ui.table(columns=cols, rows=rows, row_key="id", pagination={"rowsPerPage": 10}).classes("w-full text-sm")
        apply_table_style(tbl)
        tbl.add_slot("body-cell-priority", r"""
            <q-td key="priority" :props="props">
                <q-badge :color="props.row.prio_color" :label="props.row.priority" outline />
            </q-td>
        """)
        tbl.add_slot("body-cell-status", r"""
            <q-td key="status" :props="props">
                <q-badge :color="props.row.status_color" :label="props.row.status" />
            </q-td>
        """)
        tbl.add_slot("body-cell-actions", r"""
            <q-td key="actions" :props="props">
                <q-btn flat dense no-caps size="sm" color="primary" icon="chat" label="回复处理"
                       @click="$parent.$emit('open_tk', props.row.id)" />
            </q-td>
        """)
        tbl.on("open_tk", lambda e: _show_accountant_ticket_dialog(ledger_id, int(_event_arg(e))))

    def _render_portal_confirms_sub():
        """按需渲染客户电子对账签认记录面板。"""
        if not confirmations:
            EmptyState(icon="verified", message="暂无客户电子对账签认记录", hint="客户在 Nivo 自助工作台确认或质疑往来对账单后自动留痕")
            return
        cols = [
            {"name": "cp", "label": "往来单位", "field": "cp", "align": "left"},
            {"name": "period", "label": "对账期间", "field": "period", "align": "center", "style": "width:190px"},
            {"name": "balance", "label": "签认期末余额", "field": "balance", "align": "right", "style": "width:125px"},
            {"name": "status", "label": "签认结果", "field": "status", "align": "center", "style": "width:90px"},
            {"name": "comment", "label": "客户备注 / 异议说明", "field": "comment", "align": "left"},
            {"name": "signer", "label": "签认人 / 时间", "field": "signer", "align": "center", "style": "width:180px"},
        ]
        rows = [
            {
                "id": c["id"],
                "cp": c.get("counterparty_name") or "—",
                "period": f"{c['start_date']} ~ {c['end_date']}",
                "balance": _fmt_fen(c.get("closing_balance_fen")),
                "status": "已确认" if c["status"] == "confirmed" else "存在异议",
                "status_color": "positive" if c["status"] == "confirmed" else "negative",
                "comment": c.get("client_comment") or "—",
                "signer": f"{c.get('confirmed_by_name') or '—'} · {str(c.get('confirmed_at') or '')[:16]}",
            }
            for c in confirmations
        ]
        tbl = ui.table(columns=cols, rows=rows, row_key="id", pagination={"rowsPerPage": 10}).classes("w-full text-sm")
        apply_table_style(tbl)
        tbl.add_slot("body-cell-status", r"""
            <q-td key="status" :props="props">
                <q-badge :color="props.row.status_color" :label="props.row.status" />
            </q-td>
        """)

    def _render_portal_accounts_sub():
        """按需渲染门户账号管理面板。"""
        if not accounts:
            EmptyState(icon="manage_accounts", message="尚未开通外部客户门户账号", hint="点击上方「开通客户门户账号」为客户或企业老板分配独立登录账号")
            return
        acc_map = {a["id"]: a for a in accounts}
        cols = [
            {"name": "username", "label": "登录账号", "field": "username", "align": "left", "style": "width:140px"},
            {"name": "display_name", "label": "显示名称", "field": "display_name", "align": "left"},
            {"name": "bound", "label": "绑定视角", "field": "bound", "align": "left"},
            {"name": "phone", "label": "联系电话", "field": "phone", "align": "center", "style": "width:130px"},
            {"name": "status", "label": "状态", "field": "status", "align": "center", "style": "width:84px"},
            {"name": "actions", "label": "操作", "field": "actions", "align": "center", "style": "width:175px"},
        ]
        rows = [
            {
                "id": a["id"],
                "username": a["username"],
                "display_name": a.get("display_name") or a["username"],
                "bound": a.get("counterparty_name") or "企业老板（全账套简报视角）",
                "phone": a.get("phone") or "—",
                "status": "启用" if a.get("is_active") else "已停用",
                "status_color": "positive" if a.get("is_active") else "grey",
                "is_active": bool(a.get("is_active")),
            }
            for a in accounts
        ]
        tbl = ui.table(columns=cols, rows=rows, row_key="id", pagination={"rowsPerPage": 10}).classes("w-full text-sm")
        apply_table_style(tbl)
        tbl.add_slot("body-cell-status", r"""
            <q-td key="status" :props="props">
                <q-badge :color="props.row.status_color" :label="props.row.status" />
            </q-td>
        """)
        if can_portal_review:
            tbl.add_slot("body-cell-actions", r"""
                <q-td key="actions" :props="props">
                    <div class="row items-center justify-center gap-1 no-wrap">
                        <q-btn flat dense no-caps size="sm" color="primary" icon="vpn_key" label="重置密码"
                               @click="$parent.$emit('reset_pwd', props.row.id)" />
                        <q-btn flat dense no-caps size="sm"
                               :color="props.row.is_active ? 'negative' : 'positive'"
                               :label="props.row.is_active ? '停用' : '启用'"
                               @click="$parent.$emit('toggle', props.row.id)" />
                    </div>
                </q-td>
            """)
            def _on_toggle(e):
                """切换外部客户门户账号的启用或停用状态。"""
                uid = int(_event_arg(e))
                acc = acc_map.get(uid)
                if not acc:
                    return
                try:
                    PortalService.toggle_account(ledger_id, uid, not acc["is_active"])
                    show_toast(f"账号 {acc['username']} 状态已更新", "success")
                    refresh_main()
                except Exception as exc:
                    show_toast(friendly_error(exc, "更新门户账号状态"), "error")
            tbl.on("toggle", _on_toggle)
            tbl.on("reset_pwd", lambda e: _show_reset_portal_pwd_dialog(ledger_id, acc_map.get(int(_event_arg(e)))))
        else:
            tbl.add_slot("body-cell-actions", r"""
                <q-td key="actions" :props="props">
                    <span class="text-grey-5 text-xs">只读</span>
                </q-td>
            """)

    def _render_portal_invites_sub():
        """按需渲染限时邀请码管理面板。"""
        if not invites:
            EmptyState(icon="qr_code_2", message="暂无门户注册邀请码", hint="点击上方「生成邀请码」，发给客户后由客户自行设密注册并自动绑定所属往来")
            return
        inv_map = {i["id"]: i for i in invites}
        inv_st_meta = {
            "active": ("有效", "positive"),
            "used": ("已用完", "grey"),
            "expired": ("已过期", "orange"),
            "revoked": ("已撤销", "negative"),
        }
        cols = [
            {"name": "invite_code", "label": "邀请码", "field": "invite_code", "align": "left", "style": "width:140px"},
            {"name": "bound", "label": "预绑定视角", "field": "bound", "align": "left"},
            {"name": "usage", "label": "已用/上限", "field": "usage", "align": "center", "style": "width:92px"},
            {"name": "expires_at", "label": "有效期至", "field": "expires_at", "align": "center", "style": "width:145px"},
            {"name": "status", "label": "状态", "field": "status", "align": "center", "style": "width:84px"},
            {"name": "note", "label": "备注", "field": "note", "align": "left"},
            {"name": "actions", "label": "操作", "field": "actions", "align": "center", "style": "width:185px"},
        ]
        rows = []
        for inv in invites:
            sl, sc = inv_st_meta.get(inv["status"], (inv["status"], "grey"))
            rows.append({
                "id": inv["id"],
                "invite_code": inv["invite_code"],
                "invite_url": inv["invite_url"],
                "bound": inv.get("counterparty_name") or "企业老板",
                "usage": f"{inv['used_count']} / {inv['max_uses']}",
                "expires_at": str(inv.get("expires_at") or "")[:16],
                "status": sl,
                "status_color": sc,
                "is_active": inv["status"] == "active",
                "note": inv.get("note") or "—",
            })
        tbl = ui.table(columns=cols, rows=rows, row_key="id", pagination={"rowsPerPage": 10}).classes("w-full text-sm")
        apply_table_style(tbl)
        tbl.add_slot("body-cell-status", r"""
            <q-td key="status" :props="props">
                <q-badge :color="props.row.status_color" :label="props.row.status" />
            </q-td>
        """)
        if can_portal_review:
            tbl.add_slot("body-cell-actions", r"""
                <q-td key="actions" :props="props">
                    <div class="row items-center justify-center gap-1 no-wrap">
                        <q-btn v-if="props.row.is_active" flat dense no-caps size="sm" color="primary" icon="content_copy" label="复制链接"
                               @click="$parent.$emit('copy_inv', props.row.id)" />
                        <q-btn v-if="props.row.is_active" flat dense no-caps size="sm" color="negative" icon="block" label="撤销"
                               @click="$parent.$emit('rev_inv', props.row.id)" />
                    </div>
                </q-td>
            """)
            def _on_copy_inv(e):
                """复制客户门户限时邀请注册链接至剪贴板。"""
                inv = inv_map.get(int(_event_arg(e)))
                if not inv:
                    return
                url_suffix = inv["invite_url"]
                ui.run_javascript(f"navigator.clipboard&&navigator.clipboard.writeText(location.origin+'{url_suffix}').catch(()=>{{}})")
                show_toast(f"邀请注册链接已复制：{url_suffix}", "success")
            def _on_rev_inv(e):
                """撤销指定的客户门户限时邀请码并刷新列表。"""
                try:
                    RegistrationService.revoke_portal_invite(ledger_id, int(_event_arg(e)))
                    show_toast("邀请码已撤销", "success")
                    refresh_main()
                except Exception as exc:
                    show_toast(friendly_error(exc, "撤销门户邀请码"), "error")
            tbl.on("copy_inv", _on_copy_inv)
            tbl.on("rev_inv", _on_rev_inv)
        else:
            tbl.add_slot("body-cell-actions", r"""
                <q-td key="actions" :props="props">
                    <span class="text-grey-5 text-xs">只读</span>
                </q-td>
            """)

    def _render_portal_regs_sub():
        """按需渲染外部客户自主注册审批队列面板。"""
        if not reg_reqs:
            EmptyState(icon="how_to_reg", message="暂无客户自主申请记录", hint="外部客户在 Nivo 登录页点击「注册新账号 / 邀请码激活 → 申请客户账号」提交后将实时出现在此队列等待审批")
            return
        req_map = {r["id"]: r for r in reg_reqs}
        reg_st_meta = {"pending": ("待审批", "orange"), "approved": ("已通过", "positive"), "rejected": ("已拒绝", "negative")}
        cols = [
            {"name": "company_name", "label": "申请企业", "field": "company_name", "align": "left"},
            {"name": "tax_no", "label": "纳税人识别号", "field": "tax_no", "align": "left", "style": "width:155px"},
            {"name": "contact", "label": "联系人 / 手机", "field": "contact", "align": "left", "style": "width:150px"},
            {"name": "username", "label": "期望账号", "field": "username", "align": "left", "style": "width:115px"},
            {"name": "status", "label": "状态", "field": "status", "align": "center", "style": "width:84px"},
            {"name": "created_at", "label": "申请时间", "field": "created_at", "align": "center", "style": "width:135px"},
            {"name": "actions", "label": "操作", "field": "actions", "align": "center", "style": "width:170px"},
        ]
        rows = []
        for r in reg_reqs:
            sl, sc = reg_st_meta.get(r["status"], (r["status"], "grey"))
            rows.append({
                "id": r["id"],
                "company_name": r["company_name"],
                "tax_no": r.get("tax_no") or "—",
                "contact": f"{r.get('contact_name') or '—'} · {r.get('phone') or ''}",
                "username": r["desired_username"],
                "status": sl,
                "status_color": sc,
                "is_pending": r["status"] == "pending",
                "created_at": str(r.get("created_at") or "")[:16],
            })
        tbl = ui.table(columns=cols, rows=rows, row_key="id", pagination={"rowsPerPage": 10}).classes("w-full text-sm")
        apply_table_style(tbl)
        tbl.add_slot("body-cell-status", r"""
            <q-td key="status" :props="props">
                <q-badge :color="props.row.status_color" :label="props.row.status" />
            </q-td>
        """)
        if can_portal_review:
            tbl.add_slot("body-cell-actions", r"""
                <q-td key="actions" :props="props">
                    <div v-if="props.row.is_pending" class="row items-center justify-center gap-1 no-wrap">
                        <q-btn flat dense no-caps size="sm" color="positive" icon="check_circle" label="审批通过"
                               @click="$parent.$emit('approve_reg', props.row.id)" />
                        <q-btn flat dense no-caps size="sm" color="negative" icon="cancel" label="拒绝"
                               @click="$parent.$emit('reject_reg', props.row.id)" />
                    </div>
                    <span v-else class="text-grey-5 text-xs">已处理</span>
                </q-td>
            """)
            tbl.on("approve_reg", lambda e: _show_review_reg_dialog(ledger_id, req_map.get(int(_event_arg(e))), "approve"))
            tbl.on("reject_reg", lambda e: _show_review_reg_dialog(ledger_id, req_map.get(int(_event_arg(e))), "reject"))
        else:
            tbl.add_slot("body-cell-actions", r"""
                <q-td key="actions" :props="props">
                    <span class="text-grey-5 text-xs">{{ props.row.is_pending ? '待主管审批' : '已处理' }}</span>
                </q-td>
            """)

    with ui.card().classes("w-full"):
        with ui.tabs(value="docs").props("inline-label outside-arrows mobile-arrows align=left").classes("w-full border-b reports-tabs").style("border-color:var(--c-border-light)") as sub_tabs:
            ui.tab("docs", label=f"票据审核队列 ({pending_docs})", icon="receipt_long").props("no-caps")
            ui.tab("tickets", label=f"客户工单箱 ({open_tks})", icon="forum").props("no-caps")
            ui.tab("confirms", label=f"对账签认 ({len(confirmations)})", icon="verified").props("no-caps")
            ui.tab("invites", label=f"邀请码管理 ({active_invites})", icon="vpn_key").props("no-caps")
            ui.tab("regs", label=f"注册审批 ({pending_regs})", icon="how_to_reg").props("no-caps")
            ui.tab("accounts", label=f"门户账号 ({len(accounts)})", icon="manage_accounts").props("no-caps")

        bind_lazy_tab_panels(
            sub_tabs,
            "docs",
            {
                "docs": _render_portal_docs_sub,
                "tickets": _render_portal_tickets_sub,
                "confirms": _render_portal_confirms_sub,
                "invites": _render_portal_invites_sub,
                "regs": _render_portal_regs_sub,
                "accounts": _render_portal_accounts_sub,
            },
            panels_classes="w-full",
            panel_classes="p-3",
        )


def _show_create_invite_dialog(ledger_id: int):
    """弹出生成客户门户注册邀请码对话框。"""
    cps = CounterpartyService.list(ledger_id, active_only=True) or []
    cp_opts = {0: "企业老板视角（全账套经营与纳税简报）"}
    for c in cps:
        cp_opts[c["id"]] = f"往来客户：{c['code']} · {c['name']}"

    dlg = ui.dialog()
    with dlg, ui.card().classes("w-[500px] max-w-[95vw] max-h-[90vh] overflow-y-auto"):
        with ui.card_section():
            ui.label("生成客户注册邀请码").classes("text-lg font-bold")
            ui.label("发给客户后，客户直接访问 /?invite=邀请码（统一 Nivo 登录页）凭手机验证码自行设密即可激活账号。").classes("text-xs").style("color:var(--c-text-muted)")
        with ui.card_section().classes("gap-2.5 pt-0"):
            scope_sel = ui.select(options=cp_opts, value=0, label="预绑定数据视角 *").props("outlined dense").classes("w-full")
            with ui.row().classes("w-full gap-2 flex-wrap"):
                days_inp = ui.number("有效天数", value=7, min=1, max=90, precision=0).props("outlined dense").classes("flex-1")
                uses_inp = ui.number("可用次数", value=1, min=1, max=50, precision=0).props("outlined dense").classes("flex-1")
            note_inp = ui.input("备注（选填）", placeholder="例如：发给张总财务同事").props("outlined dense").classes("w-full")

        def _gen():
            """提交参数生成客户门户邀请码并展示复制信息。"""
            try:
                cid = int(scope_sel.value or 0)
                inv = RegistrationService.create_portal_invite(
                    ledger_id=ledger_id,
                    counterparty_id=(cid if cid > 0 else None),
                    expire_days=int(days_inp.value or 7),
                    max_uses=int(uses_inp.value or 1),
                    note=(note_inp.value or "").strip(),
                    created_by=(state.current_user or {}).get("id"),
                )
                ui.run_javascript(f"navigator.clipboard&&navigator.clipboard.writeText(location.origin+'{inv['invite_url']}').catch(()=>{{}})")
                show_toast(f"邀请码 {inv['invite_code']} 已生成并复制链接：{inv['invite_url']}", "success", duration=6000)
                dlg.close()
                refresh_main()
            except Exception as exc:
                show_toast(friendly_error(exc, "生成门户邀请码"), "error")

        with ui.card_section().classes("row justify-end gap-2 pt-0"):
            ui.button("取消", on_click=dlg.close).props("flat no-caps")
            ui.button("生成并复制链接", color="primary", on_click=_gen).props("no-caps")
    dlg.open()


def _show_review_reg_dialog(ledger_id: int, req: dict, action: str):
    """弹出审核客户门户开通申请的审批或驳回对话框。"""
    if not req:
        return
    is_approve = action == "approve"
    cps = CounterpartyService.list(ledger_id, active_only=True) or []
    cp_opts = {-1: "自动按申请企业名与税号新建往来单位（推荐）", 0: "企业老板视角（不绑定单个往来）"}
    for c in cps:
        cp_opts[c["id"]] = f"绑定已有往来：{c['code']} · {c['name']}"

    dlg = ui.dialog()
    with dlg, ui.card().classes("w-[520px] max-w-[95vw] max-h-[90vh] overflow-y-auto"):
        with ui.card_section():
            ui.label("审批通过并激活客户账号" if is_approve else "拒绝客户门户申请").classes("text-lg font-bold")
            ui.label(f"企业：{req['company_name']} ｜ 税号：{req.get('tax_no') or '未填'} ｜ 申请账号：{req['desired_username']}").classes("text-xs mt-1").style("color:var(--c-text-muted)")
        with ui.card_section().classes("gap-2.5 pt-0"):
            bind_sel = ui.select(options=cp_opts, value=-1, label="绑定数据视角 *").props("outlined dense").classes("w-full")
            if not is_approve:
                bind_sel.set_visibility(False)
            note_inp = ui.textarea(
                label="审批备注（选填）" if is_approve else "拒绝原因（必填）*",
                placeholder="例如：核对税号无误，已开通" if is_approve else "例如：非本司签约客户，请核实后重新申请",
            ).props("outlined dense rows=3").classes("w-full")

        def _do():
            """提交客户门户注册申请的通过或驳回审核结果。"""
            try:
                bv = int(bind_sel.value if bind_sel.value is not None else -1)
                res = RegistrationService.review_portal_application(
                    ledger_id=ledger_id,
                    request_id=int(req["id"]),
                    action=action,
                    reviewer_id=(state.current_user or {}).get("id"),
                    counterparty_id=(bv if bv > 0 else None),
                    auto_create_counterparty=(bv == -1),
                    review_note=(note_inp.value or "").strip(),
                )
                msg = f"已审批通过，账号「{res.get('username')}」现可直接从 Nivo 统一登录页（/）登录" if is_approve else "已拒绝该客户账号开通申请"
                show_toast(msg, "success")
                dlg.close()
                refresh_main()
            except Exception as exc:
                show_toast(friendly_error(exc, "审核客户开通申请"), "error")

        with ui.card_section().classes("row justify-end gap-2 pt-0"):
            ui.button("取消", on_click=dlg.close).props("flat no-caps")
            ui.button("确认通过" if is_approve else "确认拒绝", color="positive" if is_approve else "negative", on_click=_do).props("no-caps")
    dlg.open()


def _show_create_portal_account_dialog(ledger_id: int):
    """弹出会计侧直接创建客户门户账号对话框。"""
    cps = CounterpartyService.list(ledger_id, active_only=True) or []
    cp_opts = {0: "企业老板视角（查看本账套月度经营与纳税简报）"}
    for c in cps:
        cp_opts[c["id"]] = f"往来客户：{c['code']} · {c['name']}"

    dlg = ui.dialog()
    with dlg, ui.card().classes("w-[520px] max-w-[95vw] max-h-[90vh] overflow-y-auto"):
        with ui.card_section():
            ui.label("开通客户自助账号").classes("text-lg font-bold")
            ui.label("客户使用该账号在 Nivo 统一入口（/）直接登录，系统按角色自动进入客户自助工作台，权限严格隔离在指定账套或往来单位范围内。").classes("text-xs").style("color:var(--c-text-muted)")
        with ui.card_section().classes("gap-2.5 pt-0"):
            scope_sel = ui.select(options=cp_opts, value=0, label="绑定数据视角 *").props("outlined dense").classes("w-full")
            with ui.row().classes("w-full gap-2 flex-wrap"):
                u_inp = ui.input("登录账号（至少3位）*").props("outlined dense").classes("flex-1")
                p_inp = ui.input("初始密码（至少6位）*", password=True, password_toggle_button=True).props("outlined dense").classes("flex-1")
            with ui.row().classes("w-full gap-2 flex-wrap"):
                dn_inp = ui.input("显示名称", placeholder="选填，默认取客户名").props("outlined dense").classes("flex-1")
                ph_inp = ui.input("联系电话", placeholder="选填").props("outlined dense").classes("flex-1")

        def _create():
            """校验并创建新的客户门户登录账号。"""
            try:
                cid = int(scope_sel.value or 0)
                acc = PortalService.create_account(
                    ledger_id=ledger_id,
                    username=(u_inp.value or "").strip(),
                    password=p_inp.value or "",
                    display_name=(dn_inp.value or "").strip(),
                    phone=(ph_inp.value or "").strip(),
                    counterparty_id=(cid if cid > 0 else None),
                )
                show_toast(f"客户账号「{acc['username']}」已开通，可直接在 Nivo 统一入口（/）登录", "success")
                dlg.close()
                refresh_main()
            except Exception as exc:
                show_toast(friendly_error(exc, "开通客户门户账号"), "error")

        with ui.card_section().classes("row justify-end gap-2 pt-0"):
            ui.button("取消", on_click=dlg.close).props("flat no-caps")
            ui.button("立即开通", color="primary", on_click=_create).props("no-caps")
    dlg.open()


def _show_review_doc_dialog(ledger_id: int, doc: dict, action: str):
    """弹出客户上传票据的入账确认或退回重传审核对话框。"""
    if not doc:
        return
    is_book = action == "booked"
    dlg = ui.dialog()
    with dlg, ui.card().classes("w-[480px] max-w-[95vw] max-h-[90vh] overflow-y-auto"):
        with ui.card_section():
            ui.label("审核通过并标记已入账" if is_book else "退回客户票据").classes("text-lg font-bold")
            ui.label(f"文件：{doc['file_name']} ｜ 来源：{doc.get('counterparty_name') or '—'}").classes("text-xs mt-1").style("color:var(--c-text-muted)")
        with ui.card_section().classes("gap-2.5 pt-0"):
            vno_inp = ui.input("关联凭证号（选填）", value=doc.get("linked_voucher_no") or "", placeholder="例如：PZ01000012").props("outlined dense").classes("w-full")
            if not is_book:
                vno_inp.set_visibility(False)
            note_inp = ui.textarea(
                label="会计备注（选填）" if is_book else "退回原因（必填，将实时展示给客户）*",
                placeholder="例如：影像模糊或缺少税号，请重新清晰拍照上传" if not is_book else "例如：已核对入账",
            ).props("outlined dense rows=3").classes("w-full")

        def _submit():
            """提交客户上传票据的审核状态与备注意见。"""
            try:
                PortalService.review_document(
                    ledger_id=ledger_id,
                    doc_id=int(doc["id"]),
                    action=action,
                    reviewer_id=(state.current_user or {}).get("id"),
                    review_note=(note_inp.value or "").strip(),
                    linked_voucher_no=(vno_inp.value or "").strip() if is_book else None,
                )
                show_toast("票据审核状态已更新并同步至客户门户", "success")
                dlg.close()
                refresh_main()
            except Exception as exc:
                show_toast(friendly_error(exc, "审核客户票据"), "error")

        with ui.card_section().classes("row justify-end gap-2 pt-0"):
            ui.button("取消", on_click=dlg.close).props("flat no-caps")
            ui.button("确认入账" if is_book else "确认退回", color="positive" if is_book else "negative", on_click=_submit).props("no-caps")
    dlg.open()


def _show_accountant_ticket_dialog(ledger_id: int, ticket_id: int):
    """弹出会计侧协同工单详情与回复沟通对话框（按 RBAC 控制写操作）。"""
    can_reply_tk = AuthService.check_permission(state.current_user, "review_portal", ledger_id=ledger_id)
    dlg = ui.dialog()
    with dlg, ui.card().classes("w-[660px] max-w-[95vw] max-h-[90vh] overflow-y-auto"):
        body_col = ui.column().classes("w-full gap-2")

        def _render():
            """加载并重新渲染当前工单的消息记录与附件列表。"""
            body_col.clear()
            detail = PortalService.get_ticket_detail(
                ledger_id, ticket_id, counterparty_id=None, viewer_role=(state.current_user or {}).get("role", "accountant")
            )
            if not detail:
                with body_col:
                    ui.label("工单不存在").classes("text-sm text-negative")
                return
            st_lbl, st_col = _PORTAL_TK_ST.get(detail["status"], ("处理中", "blue"))
            with body_col:
                with ui.row().classes("w-full items-center justify-between"):
                    ui.label(f"{detail['ticket_no']} · {detail['title']}").classes("text-base font-bold")
                    with ui.row().classes("items-center gap-2"):
                        ui.badge(st_lbl, color=st_col)
                        if can_reply_tk and detail["status"] not in ("resolved", "closed"):
                            ui.button(
                                "标记已解决",
                                on_click=lambda: (PortalService.update_ticket_status(ledger_id, ticket_id, "resolved"), _render(), refresh_main()),
                            ).props("flat dense no-caps size=sm color=positive")
                        if can_reply_tk and detail["status"] != "closed":
                            ui.button(
                                "关闭工单",
                                on_click=lambda: (PortalService.update_ticket_status(ledger_id, ticket_id, "closed"), _render(), refresh_main()),
                            ).props("flat dense no-caps size=sm color=grey-7")

                ui.label(f"客户：{detail.get('counterparty_name')} ｜ 发起人：{detail.get('created_by_name')} ｜ {detail.get('created_at')}").classes("text-xs").style("color:var(--c-text-muted)")
                ui.separator()
                with ui.column().classes("w-full gap-2 max-h-[320px] overflow-y-auto py-1"):
                    for m in detail.get("messages") or []:
                        is_client = m.get("sender_role") == "client_portal"
                        bg = "background:#F8FAFC; border:1px solid #E2E8F0;" if is_client else "background:#FDF2F4; border:1px solid #F5C2CB;"
                        with ui.element("div").classes("w-full p-2.5 rounded-lg").style(bg):
                            role_tag = "客户" if is_client else "我方会计"
                            ui.label(f"{m.get('sender_name') or role_tag}（{role_tag}） · {str(m.get('created_at') or '')[:16]}").classes("text-[11px] font-medium mb-0.5").style("color:var(--c-text-muted)")
                            ui.label(m["body"]).classes("text-sm whitespace-pre-wrap")
                            if m.get("attachment_path"):
                                att_lbl = m.get("attachment_name") or "查看附件"
                                ui.link(
                                    f"📎 {att_lbl}",
                                    f"/api/v1/portal/messages/{m['id']}/attachment?ledger_id={ledger_id}",
                                    new_tab=True,
                                ).classes("text-xs text-primary font-medium mt-1 inline-block")

                if can_reply_tk and detail["status"] != "closed":
                    with ui.column().classes("w-full gap-2 pt-2"):
                        with ui.row().classes("w-full items-center gap-2"):
                            rep_inp = ui.input(placeholder="输入回复给客户的专业答复...").props("outlined dense").classes("flex-1")
                            def _send():
                                """发送会计侧对当前工单的文字回复消息。"""
                                txt = (rep_inp.value or "").strip()
                                if not txt:
                                    return
                                try:
                                    u = state.current_user or {}
                                    PortalService.post_message(
                                        ledger_id=ledger_id,
                                        ticket_id=ticket_id,
                                        body=txt,
                                        sender_id=u.get("id"),
                                        sender_name=u.get("username") or "会计",
                                        sender_role=u.get("role") or "accountant",
                                    )
                                    _render()
                                    refresh_main()
                                except Exception as exc:
                                    show_toast(friendly_error(exc, "发送工单回复"), "error")
                            rep_inp.on("keydown.enter", _send)
                            ui.button("发送回复", color="primary", icon="send", on_click=_send).props("dense no-caps")

                        att_busy = {"active": False}
                        snap_gen = getattr(state, "nav_generation", 0)

                        async def _upload_staff_att(event):
                            """异步上传会计侧工单附件并追加到沟通记录（含防连点、销毁与账套守卫）。"""
                            if att_busy["active"]:
                                return
                            att_busy["active"] = True
                            try:
                                fobj = getattr(event, "file", None)
                                if fobj is not None:
                                    fname = fobj.name
                                    raw = await fobj.read()
                                else:
                                    fname = getattr(event, "name", "attachment.pdf")
                                    raw = event.content.read()
                                if (
                                    getattr(dlg, "is_deleted", False)
                                    or state.selected_ledger_id != ledger_id
                                    or getattr(state, "nav_generation", 0) != snap_gen
                                ):
                                    return
                                u = state.current_user or {}
                                PortalService.post_message_with_attachment(
                                    ledger_id=ledger_id,
                                    ticket_id=ticket_id,
                                    body=(rep_inp.value or "").strip(),
                                    sender_id=u.get("id"),
                                    sender_name=u.get("username") or "会计",
                                    sender_role=u.get("role") or "accountant",
                                    file_name=fname,
                                    file_bytes=raw,
                                )
                                if getattr(dlg, "is_deleted", False):
                                    return
                                show_toast(f"附件「{fname}」已发送给客户", "success")
                                _render()
                                refresh_main()
                            except Exception as exc:
                                if not getattr(dlg, "is_deleted", False):
                                    show_toast(friendly_error(exc, "上传工单附件"), "error")
                            finally:
                                att_busy["active"] = False

                        ui.upload(
                            label="附回单 / 凭证截图 / PDF 给客户（≤10MB）",
                            auto_upload=True,
                            on_upload=_upload_staff_att,
                        ).props("accept=.jpg,.jpeg,.png,.webp,.pdf,.xlsx,.xls,.csv flat bordered dense").classes("w-full")

        _render()
        with ui.row().classes("w-full justify-end mt-2"):
            ui.button("关闭窗口", on_click=dlg.close).props("flat no-caps")
    dlg.open()


def _show_reset_portal_pwd_dialog(ledger_id: int, acc: dict):
    """弹出重置客户门户账号登录密码对话框。"""
    if not acc:
        return
    dlg = ui.dialog()
    with dlg, ui.card().classes("w-[420px] max-w-[95vw] max-h-[90vh] overflow-y-auto"):
        with ui.card_section():
            ui.label(f"重置客户门户密码 · {acc['username']}").classes("text-base font-bold")
            ui.label(f"绑定视角：{acc.get('counterparty_name') or '企业老板'}").classes("text-xs mt-1").style("color:var(--c-text-muted)")
        with ui.card_section().classes("gap-2 pt-0"):
            pwd_inp = ui.input("新密码（至少 6 位）*", password=True, password_toggle_button=True).props("outlined dense").classes("w-full")
        def _do_reset():
            """提交新密码并重置指定客户门户账号的登录凭证。"""
            try:
                PortalService.reset_account_password(ledger_id, int(acc["id"]), pwd_inp.value or "")
                show_toast(f"账号「{acc['username']}」密码已重置", "success")
                dlg.close()
            except Exception as exc:
                show_toast(friendly_error(exc, "重置门户密码"), "error")
        with ui.card_section().classes("row justify-end gap-2 pt-0"):
            ui.button("取消", on_click=dlg.close).props("flat no-caps")
            ui.button("确认重置", color="primary", on_click=_do_reset).props("no-caps")
    dlg.open()


def _show_convert_doc_dialog(ledger_id: int, doc: dict):
    """弹出客户上传票据一键转凭证或转单据的映射对话框。"""
    if not doc:
        return
    accounts = AccountService.get_all(ledger_id) or []
    acc_opts = {str(a["code"]): f"{a['code']} {a.get('name', '')}" for a in sorted(accounts, key=lambda x: str(x.get("code", ""))) if a.get("code")}
    can_post = AuthService.check_permission(state.current_user, "post_voucher", ledger_id=ledger_id)
    today_str = date.today().isoformat()

    dlg = ui.dialog()
    with dlg, ui.card().classes("w-[580px] max-w-[95vw] max-h-[90vh] overflow-y-auto"):
        with ui.card_section().classes("pb-2"):
            ui.label("客户传票一键转单入账").classes("text-lg font-bold")
            ui.label(f"源文件：{doc['file_name']} ｜ 来源：{doc.get('counterparty_name') or '—'}（完成后自动回填已入账状态与凭证号）").classes("text-xs").style("color:var(--c-text-muted)")

        with ui.tabs(value="voucher").props("inline-label outside-arrows mobile-arrows align=left").classes("w-full border-b").style("border-color:var(--c-border-light)") as ctabs:
            ui.tab("voucher", label="一键生成记账凭证", icon="receipt_long").props("no-caps")
            ui.tab("invoice", label="一键转入发票台账", icon="receipt").props("no-caps")

        with ui.tab_panels(ctabs, value="voucher").classes("w-full"):
            with ui.tab_panel("voucher").classes("gap-2.5"):
                with ui.row().classes("w-full gap-2 flex-wrap"):
                    vdate = ui.input("凭证日期 *", value=today_str).props("type=date outlined dense").classes("flex-1")
                    vamt = ui.number("金额（元）*", value=0, min=0.01, format="%.2f").props("outlined dense").classes("flex-1")
                dr_default = "5602" if "5602" in acc_opts else ("6602" if "6602" in acc_opts else next(iter(acc_opts.keys()), ""))
                cr_default = "1002" if "1002" in acc_opts else next(iter(acc_opts.keys()), "")
                dr_sel = ui.select(options=acc_opts, value=dr_default, label="借方科目 *").props("outlined dense use-input input-debounce=0").classes("w-full")
                cr_sel = ui.select(options=acc_opts, value=cr_default, label="贷方科目 *").props("outlined dense use-input input-debounce=0").classes("w-full")
                vsum = ui.input("凭证摘要", value=doc.get("client_note") or f"客户传票入账：{doc['file_name']}").props("outlined dense").classes("w-full")
                vpost = ui.checkbox("直接过账", value=False).props("dense")
                if not can_post:
                    vpost.set_visibility(False)

                conv_busy = {"active": False}

                def _do_v():
                    """将客户上传票据转换为草稿记账凭证（内置防连点锁）。"""
                    if conv_busy["active"]:
                        return
                    conv_busy["active"] = True
                    conv_v_btn.disable()
                    ok = False
                    try:
                        res = PortalService.convert_document_to_voucher(
                            ledger_id=ledger_id,
                            doc_id=int(doc["id"]),
                            voucher_date=(vdate.value or today_str).strip(),
                            amount_yuan=float(vamt.value or 0),
                            debit_code=dr_sel.value or "",
                            credit_code=cr_sel.value or "",
                            summary=(vsum.value or "").strip(),
                            direct_post=bool(vpost.value) if can_post else False,
                            reviewer_id=(state.current_user or {}).get("id"),
                        )
                        state._dashboard_cache = None
                        show_toast(f"已生成凭证 {res['voucher_no']} 并同步标记客户票据已入账", "success")
                        dlg.close()
                        refresh_main()
                        ok = True
                    except Exception as exc:
                        show_toast(friendly_error(exc, "客户票据转凭证"), "error")
                    finally:
                        if not ok:
                            conv_busy["active"] = False
                            if not getattr(conv_v_btn, "is_deleted", False):
                                conv_v_btn.enable()

                with ui.row().classes("w-full justify-end gap-2 mt-2"):
                    ui.button("取消", on_click=dlg.close).props("flat no-caps")
                    conv_v_btn = ui.button("生成凭证并入账", color="primary", on_click=_do_v).props("no-caps")

            with ui.tab_panel("invoice").classes("gap-2.5"):
                with ui.row().classes("w-full gap-2 flex-wrap"):
                    itype = ui.select(options={"input": "进项发票", "output": "销项发票"}, value="input", label="发票类型 *").props("outlined dense").classes("w-36")
                    ino = ui.input("发票号码 *").props("outlined dense").classes("flex-1")
                    idate = ui.input("开票日期 *", value=today_str).props("type=date outlined dense").classes("w-36")
                with ui.row().classes("w-full gap-2 flex-wrap"):
                    iamt = ui.number("不含税金额（元）*", value=0, min=0.01, format="%.2f").props("outlined dense").classes("flex-1")
                    itax = ui.number("税额（元）", value=0, min=0, format="%.2f").props("outlined dense").classes("flex-1")
                iauto = ui.checkbox("转入发票后同步自动生成草稿凭证", value=True).props("dense")

                conv_inv_busy = {"active": False}

                def _do_inv():
                    """将客户上传票据转换为发票台账记录（内置防连点锁）。"""
                    if conv_inv_busy["active"]:
                        return
                    conv_inv_busy["active"] = True
                    conv_inv_btn.disable()
                    ok = False
                    try:
                        res = PortalService.convert_document_to_invoice(
                            ledger_id=ledger_id,
                            doc_id=int(doc["id"]),
                            invoice_type=itype.value or "input",
                            invoice_no=(ino.value or "").strip(),
                            invoice_date=(idate.value or today_str).strip(),
                            total_amount=float(iamt.value or 0),
                            tax_amount=float(itax.value or 0),
                            auto_voucher=bool(iauto.value),
                            reviewer_id=(state.current_user or {}).get("id"),
                        )
                        vno = res.get("voucher_no")
                        state._dashboard_cache = None
                        show_toast("已转入发票台账" + (f"并生成草稿凭证 {vno}" if vno else "") + "，客户票据已自动入账", "success")
                        dlg.close()
                        refresh_main()
                        ok = True
                    except Exception as exc:
                        show_toast(friendly_error(exc, "客户票据转发票"), "error")
                    finally:
                        if not ok:
                            conv_inv_busy["active"] = False
                            if not getattr(conv_inv_btn, "is_deleted", False):
                                conv_inv_btn.enable()

                with ui.row().classes("w-full justify-end gap-2 mt-2"):
                    ui.button("取消", on_click=dlg.close).props("flat no-caps")
                    conv_inv_btn = ui.button("转入发票台账并入账", color="primary", on_click=_do_inv).props("no-caps")
    dlg.open()


def _show_dunning_dialog(ledger_id: int, aging_row: dict):
    """弹出面向逾期往来单位的催款提醒发送对话框。"""
    if not aging_row:
        return
    dlg = ui.dialog()
    with dlg, ui.card().classes("w-[480px] max-w-[95vw] max-h-[90vh] overflow-y-auto"):
        with ui.card_section():
            ui.label(f"发送逾期催收提醒 · {aging_row.get('counterparty_name')}").classes("text-base font-bold")
            ui.label(
                f"逾期未结总额：{_fmt_fen(aging_row.get('overdue_fen'))} ｜ 系统将自动生成加急催收工单直达该客户的自助工作台。"
            ).classes("text-xs mt-1").style("color:var(--c-text-muted)")
        with ui.card_section().classes("pt-0"):
            note_inp = ui.textarea("补充催收说明（选填）", placeholder="例如：请于本周五前安排对公打款并回传水单").props("outlined dense rows=3").classes("w-full")
        def _do_dun():
            """提交并发送逾期应收账款催款提醒工单。"""
            try:
                u = state.current_user or {}
                res = PortalService.send_dunning_reminder(
                    ledger_id=ledger_id,
                    counterparty_id=int(aging_row["counterparty_id"]),
                    sender_id=u.get("id"),
                    sender_name=u.get("username") or "专属会计",
                    custom_note=(note_inp.value or "").strip(),
                )
                show_toast(f"催收提醒已发送（工单号 {res['ticket']['ticket_no']}）", "success")
                dlg.close()
                refresh_main()
            except Exception as exc:
                show_toast(friendly_error(exc, "发送逾期催款提醒"), "error")
        with ui.card_section().classes("row justify-end gap-2 pt-0"):
            ui.button("取消", on_click=dlg.close).props("flat no-caps")
            ui.button("立即发送催收提醒", color="negative", icon="campaign", on_click=_do_dun).props("no-caps")
    dlg.open()


def _show_client_preview_dialog(ledger_id: int):
    """在当前会计端页面内直接预览客户自助工作台视图（无需跳转第二个门户或退出当前会计账号）。"""
    from app.pages.portal import render_client_workspace

    cps = CounterpartyService.list(ledger_id, active_only=True) or []
    cp_opts = {0: "企业老板视角（月度经营与纳税预估简报）"}
    for c in cps:
        cp_opts[c["id"]] = f"往来客户：{c['code']} · {c['name']}"

    dlg = ui.dialog()
    with dlg, ui.card().classes("w-[960px] max-w-[95vw]"):
        with ui.card_section().classes("row items-center justify-between py-2.5 border-b").style("border-color:var(--c-border-light)"):
            with ui.row().classes("items-center gap-2"):
                ui.icon("preview", color="primary", size="22px")
                ui.label("客户自助工作台 · 实时视角预览").classes("text-base font-bold")
            with ui.row().classes("items-center gap-2"):
                scope_sel = ui.select(options=cp_opts, value=0, label="切换预览视角").props("outlined dense").classes("w-64")
                ui.button("关闭", on_click=dlg.close).props("flat dense no-caps")

        preview_box = ui.column().classes("w-full max-h-[75vh] overflow-y-auto p-3")

        def _render_preview(_e=None):
            """按选定往来视角实时渲染客户门户沙箱预览界面。"""
            preview_box.clear()
            cid = int(scope_sel.value or 0)
            u = state.current_user or {"id": 0, "username": "preview"}
            mock_user = {
                "id": u.get("id", 0),
                "username": u.get("username", "preview"),
                "role": "client_portal",
                "ledger_id": ledger_id,
                "counterparty_id": (cid if cid > 0 else None),
            }
            with preview_box:
                render_client_workspace(mock_user, embedded_preview=True)

        scope_sel.on_value_change(_render_preview)
        _render_preview()
    dlg.open()

