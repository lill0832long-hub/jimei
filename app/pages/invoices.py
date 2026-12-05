"""发票管理：数电票解析、离线 PaddleOCR 发票/回单识别、台账核验、风险分析与凭证联动。"""
import asyncio
import os
import re

from nicegui import ui

from app.components.ui_components import EmptyState, SectionHeader
from app.components.state import state
from app.components.ui_helpers import refresh_main, show_toast
from app.services import AccountService, AuthService, CounterpartyService, InvoiceService
from app.services.einvoice_parser import (
    batch_import_and_generate_vouchers,
    create_voucher_from_receipt,
    parse_einvoice_bytes,
    parse_receipt_bytes,
)
from app.utils.error_messages import friendly_error

_OCR_LOW_CONF_THRESHOLD = 0.80
_OCR_HIGH_CONF_THRESHOLD = 0.85
_OCR_IMAGE_OR_PDF_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".pdf")
_RECEIPT_NAME_RE = re.compile(
    r"(?:回单|小票|收据|水单|车票|机票|酒店|行程单|报销|bank|slip|receipt|travel|expense)",
    re.IGNORECASE,
)


def _format_ocr_source_badge(item: dict) -> tuple[str, str]:
    """根据解析来源与置信度生成界面展示徽章文案及配色。"""
    src = str(item.get("parse_source") or "").strip()
    conf = float(item.get("ocr_confidence") or 0.0)
    pct = int(round(conf * 100))
    conf_color = "positive" if conf >= _OCR_HIGH_CONF_THRESHOLD else "warning"

    if src in ("xml_parser", "pdf_parser", "ofd_parser"):
        return "数电票原文件直解析", "positive"
    if src == "paddleocr_offline":
        return f"PaddleOCR 离线识别 · {pct}%", conf_color
    if src == "paddleocr_pdf_scan":
        return f"扫描 PDF 自动 OCR · {pct}%", conf_color
    if src == "paddleocr_receipt":
        return f"PaddleOCR 回单识别 · {pct}%", conf_color
    if src in ("paddleocr_plus_vision", "openai_vision"):
        return f"多模态视觉识别 · {pct}%", conf_color
    if src in ("image_template", "pdf_scan_template"):
        return "需人工核对补录", "warning"
    return "解析完成", "primary"


def _format_elapsed_badge(elapsed_ms: float) -> str:
    """将 OCR 耗时毫秒数格式化为简洁可读的耗时徽章文本。"""
    ms = float(elapsed_ms or 0.0)
    if ms <= 0:
        return ""
    if ms >= 1000.0:
        return f"{ms / 1000.0:.1f}s"
    return f"{int(round(ms))}ms"


def _format_seal_badge(item: dict) -> tuple[str, str, str] | None:
    """根据红章核验状态返回徽章文案、样式修饰类与 Material 图标名。"""
    seal_st = str(item.get("seal_status") or "").strip().lower()
    if seal_st == "verified":
        return ("印章已核验", "seal-badge--ok", "verified")
    if seal_st == "mismatch":
        return ("印章销方不符", "seal-badge--err", "gpp_bad")
    if seal_st == "missing":
        return ("未检测到发票章", "seal-badge--warn", "report_problem")
    if seal_st == "unreadable":
        return ("印章模糊待核验", "seal-badge--warn", "help_outline")
    if item.get("has_seal") and item.get("seal_verified") is True:
        return ("印章已核验", "seal-badge--ok", "verified")
    return None


def _format_fusion_badge(item: dict) -> tuple[str, str] | None:
    """根据置信度门控来源返回离线 PP-OCR 或 VLM 融合徽章文案与图标。"""
    src = str(item.get("ocr_fusion_source") or "").strip().lower()
    if src == "ppocr_vlm_fusion" or item.get("vlm_fusion_triggered"):
        return ("PP-OCR + VLM 融合", "hub")
    if src == "offline_ppocr":
        return ("离线 PP-OCR", "memory")
    if src == "vlm_only":
        return ("VLM 视觉识别", "visibility")
    if src == "native_structured":
        return ("数电原件直解析", "code")
    return None


def _format_fewshot_recommendation(item: dict) -> str:
    """将账套 Few-Shot 历史习惯或规则科目推荐摘要格式化为界面标签文案。"""
    rec = item.get("account_recommendation") or {}
    if not isinstance(rec, dict) or not rec:
        return ""
    src = str(rec.get("match_source") or "").strip().lower()
    cnt = int(rec.get("match_count") or 0)
    reason = str(rec.get("reason") or "").strip()
    if src == "history_few_shot":
        base = f"历史凭证学习 {cnt} 次" if cnt > 0 else "历史凭证习惯推荐"
        return f"{base} · {reason}" if reason and base not in reason else base
    if src == "rule":
        base = f"账套规则匹配 {cnt} 次" if cnt > 0 else "账套规则智能匹配"
        return f"{base} · {reason}" if reason and base not in reason else base
    return ""


def _is_low_conf_field(item: dict, field_key: str, *, required: bool = False) -> bool:
    """判定指定字段在 OCR 识别结果中是否属于低置信度或缺失待复核字段。"""
    src = str(item.get("parse_source") or "").strip()
    if src in ("xml_parser", "pdf_parser", "ofd_parser"):
        if not required:
            return False
        val = item.get(field_key)
        if isinstance(val, (int, float)):
            return float(val) <= 0
        return not str(val or "").strip()

    fc = item.get("field_confidences") or {}
    if field_key in fc:
        try:
            return float(fc[field_key]) < _OCR_LOW_CONF_THRESHOLD
        except (TypeError, ValueError):
            return False
    if required:
        val = item.get(field_key)
        if isinstance(val, (int, float)):
            return float(val) <= 0
        return not str(val or "").strip()
    return False


def _field_label_with_conf(base_label: str, item: dict, field_key: str, *, required: bool = False) -> str:
    """当字段置信度低于阈值时在标签末尾追加复核提示文案。"""
    if _is_low_conf_field(item, field_key, required=required):
        return f"{base_label}（请复核）"
    return base_label


def _style_confidence_control(ctrl, item: dict, field_key: str, *, required: bool = False):
    """为低置信度字段附加柔和琥珀色边框与背景提示，便于会计快速人工复核。"""
    if _is_low_conf_field(item, field_key, required=required):
        ctrl.props("color=amber-9 bg-color=amber-1").classes("ocr-low-conf-field")
    return ctrl


def _parse_uploaded_document(
    fname: str,
    raw_bytes: bytes,
    *,
    ledger_id: int,
    doc_mode: str = "auto",
) -> dict:
    """按文档模式在后台线程执行数电票或银行回单/报销小票的离线识别与结构化解析。"""
    ext = os.path.splitext(str(fname or ""))[1].lower()
    mode = str(doc_mode or "auto").strip().lower()

    if mode == "receipt":
        rec = parse_receipt_bytes(fname, raw_bytes, ledger_id=ledger_id)
        rec["_kind"] = "receipt"
        return rec

    if mode == "invoice":
        inv = parse_einvoice_bytes(fname, raw_bytes, ledger_id=ledger_id)
        inv["_kind"] = "invoice"
        return inv

    # 智能识别模式：文件名明确命中回单/小票关键词且为图片或 PDF 时优先走回单识别
    if ext in _OCR_IMAGE_OR_PDF_EXTS and _RECEIPT_NAME_RE.search(fname or ""):
        try:
            rec = parse_receipt_bytes(fname, raw_bytes, ledger_id=ledger_id)
            rec["_kind"] = "receipt"
            return rec
        except RuntimeError:
            pass

    inv = parse_einvoice_bytes(fname, raw_bytes, ledger_id=ledger_id)
    # 通用相机文件名上传银行回单/报销小票时：若未提取到任何发票号与购销方税号则自动尝试回单识别
    if (
        ext in _OCR_IMAGE_OR_PDF_EXTS
        and inv.get("parse_source") in ("paddleocr_offline", "paddleocr_pdf_scan")
        and not inv.get("invoice_no")
        and not inv.get("seller_tax_no")
        and not inv.get("buyer_tax_no")
    ):
        try:
            rec = parse_receipt_bytes(fname, raw_bytes, ledger_id=ledger_id)
            if rec.get("receipt_type") in ("bank_slip", "travel_receipt") or (
                float(rec.get("amount") or 0) > 0 and not inv.get("seller_name")
            ):
                rec["_kind"] = "receipt"
                return rec
        except Exception:
            pass

    inv["_kind"] = "invoice"
    return inv


_STATUS_META = {
    "unverified": ("待核验", "orange"),
    "verified": ("已核验", "green"),
    "cancelled": ("已作废", "red"),
}
_RISK_META = {
    "none": ("未发现异常", "green"),
    "low": ("低风险", "blue"),
    "medium": ("中风险", "orange"),
    "high": ("高风险", "red"),
}


def render_invoices():
    """发票管理主页面。"""
    from app.components.ui_helpers import resolve_active_ledger_id
    ledger_id = resolve_active_ledger_id()
    if not ledger_id:
        return

    summary = InvoiceService.get_summary(ledger_id)
    can_manage_inv = AuthService.check_permission(state.current_user, "manage_invoice", ledger_id=ledger_id)

    # 顶置核心数电票与回单拍照识别入口（按 RBAC 权限控制写操作按钮显示）
    with ui.card().classes("w-full mb-2 report-card"):
        with ui.card_section().classes("py-2.5 px-3"):
            with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                SectionHeader("发票管理", icon="receipt")
                if can_manage_inv:
                    with ui.row().classes("gap-2 flex-wrap"):
                        ui.button(
                            "拍照 / 批量上传数电票",
                            icon="photo_camera",
                            color="primary",
                            on_click=lambda: _show_einvoice_batch_dialog(ledger_id, initial_mode="auto"),
                        ).props("dense unelevated no-caps")
                        ui.button(
                            "回单 / 小票识别",
                            icon="document_scanner",
                            color="secondary",
                            on_click=lambda: _show_einvoice_batch_dialog(ledger_id, initial_mode="receipt"),
                        ).props("dense outline no-caps")
                        ui.button(
                            "手动录入",
                            icon="add",
                            color="secondary",
                            on_click=lambda: _show_add_invoice_dialog(ledger_id),
                        ).props("dense outline no-caps")
                else:
                    ui.badge("只读查阅模式", color="blue-grey-7").props("outline")

    with ui.element("div").classes("kpi-grid-3"):
        _summary_card("进项发票", summary.get("input_count", 0), summary.get("input_total", 0), "var(--c-primary)")
        _summary_card("销项发票", summary.get("output_count", 0), summary.get("output_total", 0), "var(--c-success)")
        _summary_card("未核验", summary.get("unverified_count", 0), None, "var(--c-warning)", subtitle="待处理")

    with ui.card().classes("w-full mt-2 report-card"):
        with ui.card_section().classes("py-2 px-3 border-b").style("border-color:var(--c-border-light)"):
            SectionHeader("发票台账", icon="receipt_long")

        from app.pages.hubs import bind_lazy_tab_panels

        with ui.tabs(value="全部").props("inline-label outside-arrows mobile-arrows align=left").classes("w-full reports-tabs") as tabs:
            ui.tab("全部")
            ui.tab("进项发票")
            ui.tab("销项发票")
            ui.tab("未核验")

        filters = [
            ("全部", None),
            ("进项发票", "input"),
            ("销项发票", "output"),
            ("未核验", "unverified"),
        ]
        bind_lazy_tab_panels(
            tabs,
            "全部",
            {
                tab_label: (
                    lambda ft=filter_type: _render_invoice_table(
                        ledger_id,
                        invoice_type=ft if ft in {"input", "output"} else None,
                        status=ft if ft == "unverified" else None,
                    )
                )
                for tab_label, filter_type in filters
            },
            panels_classes="w-full",
            panel_classes="",
        )


def _summary_card(title, count, amount, color, subtitle=None):
    """渲染发票管理页顶部单个指标统计卡片。"""
    with ui.card():
        with ui.card_section().classes("py-3 px-4"):
            with ui.column().classes("items-center gap-1"):
                ui.label(title).classes("text-xs").style("color:var(--c-text-muted)")
                ui.label(f"{int(count or 0)} 张").classes("text-xl font-bold").style(f"color:{color}")
                detail = subtitle if amount is None else f"¥{float(amount or 0):,.2f}"
                ui.label(detail or "").classes("text-xs").style("color:var(--c-text-muted)")


def _render_invoice_table(ledger_id: int, invoice_type: str = None, status: str = None):
    """按类型与状态加载并渲染发票台账表格及按 RBAC 裁剪的行操作按钮。"""
    can_manage_inv = AuthService.check_permission(state.current_user, "manage_invoice", ledger_id=ledger_id)
    invoices = InvoiceService.get_all(ledger_id, invoice_type=invoice_type, status=status)
    if not invoices:
        with ui.card_section():
            EmptyState(
                icon="receipt",
                message="暂无发票数据",
                hint="点击上方按钮录入发票" if can_manage_inv else "当前账套暂无发票记录",
            )
        return

    columns = [
        {"name": "invoice_no", "label": "发票号码", "field": "invoice_no", "align": "left", "style": "width:140px"},
        {"name": "invoice_date", "label": "开票日期", "field": "invoice_date", "align": "center", "style": "width:100px"},
        {"name": "invoice_type", "label": "类型", "field": "invoice_type", "align": "center", "style": "width:70px"},
        {"name": "counterparty", "label": "交易对方", "field": "counterparty", "align": "left"},
        {"name": "total_amount", "label": "金额", "field": "total_amount", "align": "right", "style": "width:110px"},
        {"name": "tax_amount", "label": "税额", "field": "tax_amount", "align": "right", "style": "width:100px"},
        {"name": "total_with_tax", "label": "价税合计", "field": "total_with_tax", "align": "right", "style": "width:120px"},
        {"name": "status", "label": "状态", "field": "status", "align": "center", "style": "width:80px"},
        {"name": "actions", "label": "操作", "field": "actions", "align": "center", "style": "width:250px"},
    ]
    rows = []
    for invoice in invoices:
        status_label, status_color = _STATUS_META.get(invoice.get("status"), ("未知", "grey"))
        counterparty = invoice.get("seller_name") if invoice.get("invoice_type") == "input" else invoice.get("buyer_name")
        rows.append({
            "id": invoice["id"],
            "invoice_no": invoice.get("invoice_no") or "—",
            "invoice_date": invoice.get("invoice_date") or "—",
            "invoice_type": "进项" if invoice.get("invoice_type") == "input" else "销项",
            "counterparty": counterparty or "—",
            "total_amount": f"¥{float(invoice.get('total_amount') or 0):,.2f}",
            "tax_amount": f"¥{float(invoice.get('tax_amount') or 0):,.2f}",
            "total_with_tax": f"¥{float(invoice.get('total_with_tax') or 0):,.2f}",
            "status": status_label,
            "status_color": status_color,
        })

    table = ui.table(
        columns=columns,
        rows=rows,
        row_key="id",
        pagination={"rowsPerPage": 10},
    ).classes("w-full text-sm mobile-scroll-table")
    table.add_slot("body-cell-status", r"""
        <q-td key="status" :props="props">
            <q-badge :color="props.row.status_color" :label="props.row.status" />
        </q-td>
    """)
    if can_manage_inv:
        table.add_slot("body-cell-actions", r"""
            <q-td key="actions" :props="props">
                <div class="row items-center justify-center gap-1">
                    <q-btn flat dense no-caps color="green" icon="fact_check" label="核验"
                           @click="$parent.$emit('verify', props.row.id)" size="sm" />
                    <q-btn flat dense no-caps color="orange" icon="policy" label="风险"
                           @click="$parent.$emit('risk', props.row.id)" size="sm" />
                    <q-btn flat dense no-caps color="primary" icon="receipt_long" label="生成凭证"
                           @click="$parent.$emit('voucher', props.row.id)" size="sm" />
                </div>
            </q-td>
        """)
        table.on("verify", lambda event: _verify_invoice(ledger_id, _event_arg(event)))
        table.on("voucher", lambda event: _show_generate_voucher_dialog(ledger_id, _event_arg(event)))
    else:
        table.add_slot("body-cell-actions", r"""
            <q-td key="actions" :props="props">
                <div class="row items-center justify-center gap-1">
                    <q-btn flat dense no-caps color="orange" icon="policy" label="风险"
                           @click="$parent.$emit('risk', props.row.id)" size="sm" />
                </div>
            </q-td>
        """)
    table.on("risk", lambda event: _show_risk_dialog(ledger_id, _event_arg(event)))


def _event_arg(event):
    """提取发票表格自定义行事件传递的发票 ID 参数。"""
    args = event.args
    if isinstance(args, (list, tuple)) and len(args) == 1:
        return args[0]
    return args


def _verify_invoice(ledger_id: int, invoice_id: int):
    """调用发票核验服务校验指定发票合规性并提示核验结果。"""
    if not AuthService.check_permission(state.current_user, "manage_invoice", ledger_id=ledger_id):
        show_toast("当前角色无权核验发票", "warning")
        return
    try:
        result = InvoiceService.verify(ledger_id, int(invoice_id))
        if result["verified"]:
            warning_count = len([item for item in result["issues"] if item["severity"] != "low"])
            suffix = f"，另有 {warning_count} 项提示" if warning_count else ""
            show_toast(f"本地核验通过{suffix}", "success")
            refresh_main()
        else:
            high_risk = [item["message"] for item in result["issues"] if item["severity"] == "high"]
            show_toast("；".join(high_risk) or "核验未通过", "warning")
    except Exception as exc:
        show_toast(friendly_error(exc, "发票核验"), "error")


def _show_risk_dialog(ledger_id: int, invoice_id: int):
    """弹出指定发票的税务风险分析结果对话框。"""
    try:
        result = InvoiceService.analyze(ledger_id, int(invoice_id))
    except Exception as exc:
        show_toast(friendly_error(exc, "发票风险分析"), "error")
        return

    level_label, level_color = _RISK_META[result["risk_level"]]
    dialog = ui.dialog()
    with dialog, ui.card().classes("w-[580px] max-w-[95vw] max-h-[90vh] overflow-y-auto"):
        with ui.card_section().classes("row items-center justify-between"):
            ui.label("发票风险分析").classes("text-lg font-bold")
            ui.badge(f"{level_label} · {result['risk_score']} 分", color=level_color)
        with ui.card_section().classes("gap-2"):
            ui.label(result["summary"]).classes("text-sm text-grey-7")
            if result["issues"]:
                for item in result["issues"]:
                    _, color = _RISK_META.get(item["severity"], ("", "grey"))
                    with ui.row().classes("w-full items-start gap-2 no-wrap"):
                        ui.icon("error_outline", color=color).classes("mt-1")
                        with ui.column().classes("gap-0"):
                            ui.label(item["message"]).classes("text-sm")
                            ui.label(item["code"]).classes("text-xs text-grey-5")
            else:
                ui.label("号码、日期、金额、税额和重复入账规则均通过检查。")
        with ui.card_section().classes("row justify-end"):
            ui.button("关闭", on_click=dialog.close).props("flat")
    dialog.open()


def _show_generate_voucher_dialog(ledger_id: int, invoice_id: int):
    """弹出由发票一键生成记账凭证的科目配置对话框。"""
    if not AuthService.check_permission(state.current_user, "manage_invoice", ledger_id=ledger_id):
        show_toast("当前角色无权由发票生成记账凭证", "warning")
        return
    invoice = InvoiceService.get(ledger_id, int(invoice_id))
    if not invoice:
        show_toast("发票不存在", "error")
        return

    accounts = AccountService.get_all(ledger_id) or []
    account_names = {
        str(account.get("code")): account.get("name") or str(account.get("code"))
        for account in accounts
        if account.get("code")
    }
    defaults = (
        ("6602", "管理费用", "2202", "应付账款")
        if invoice.get("invoice_type") == "input"
        else ("6001", "主营业务收入", "1122", "应收账款")
    )
    primary_code, primary_name, settlement_code, settlement_name = defaults
    account_names.setdefault(primary_code, primary_name)
    account_names.setdefault(settlement_code, settlement_name)
    account_options = {code: f"{code} {name}" for code, name in sorted(account_names.items())}

    dialog = ui.dialog()
    with dialog, ui.card().classes("w-[560px] max-w-[95vw] max-h-[90vh] overflow-y-auto"):
        with ui.card_section():
            ui.label("由发票生成凭证").classes("text-lg font-bold")
            ui.label(f"发票号码：{invoice.get('invoice_no')}").classes("text-sm text-grey-7")
        with ui.card_section().classes("gap-3"):
            primary = ui.select(
                options=account_options,
                value=primary_code,
                label="费用/收入科目",
            ).props("outlined dense use-input input-debounce=0").classes("w-full")
            settlement = ui.select(
                options=account_options,
                value=settlement_code,
                label="结算科目",
            ).props("outlined dense use-input input-debounce=0").classes("w-full")
            deductible = ui.checkbox(
                "进项税可抵扣",
                value=invoice.get("invoice_type") == "input",
            )
            if invoice.get("invoice_type") != "input":
                deductible.set_visibility(False)
            ui.label("系统将按进销项方向自动拆分不含税金额、进项/销项税额和价税合计，并生成草稿凭证。") \
                .classes("text-xs text-grey-6")
        gen_busy = {"active": False}
        with ui.card_section().classes("row justify-end gap-2"):
            ui.button("取消", on_click=dialog.close).props("flat no-caps")
            gen_btn = ui.button("生成草稿凭证", color="primary").props("no-caps")

            def _on_gen():
                """以防连点锁执行单张发票生成草稿凭证。"""
                if gen_busy["active"]:
                    return
                gen_busy["active"] = True
                gen_btn.disable()
                ok = False
                try:
                    ok = _do_generate_voucher(
                        dialog,
                        ledger_id,
                        int(invoice_id),
                        primary.value,
                        settlement.value,
                        account_names,
                        bool(deductible.value),
                    )
                finally:
                    if not ok:
                        gen_busy["active"] = False
                        if not getattr(gen_btn, "is_deleted", False):
                            gen_btn.enable()

            gen_btn.on_click(_on_gen)
    dialog.open()


def _do_generate_voucher(
    dialog,
    ledger_id,
    invoice_id,
    primary_code,
    settlement_code,
    account_names,
    deductible_tax,
):
    """按所选科目参数由发票生成记账凭证并刷新页面，返回是否成功。"""
    try:
        result = InvoiceService.generate_voucher(
            ledger_id,
            invoice_id,
            primary_account_code=primary_code,
            primary_account_name=account_names.get(primary_code, primary_code),
            settlement_account_code=settlement_code,
            settlement_account_name=account_names.get(settlement_code, settlement_code),
            deductible_tax=deductible_tax,
        )
        state._dashboard_cache = None
        show_toast(f"草稿凭证 {result['voucher_no']} 已生成并关联", "success")
        dialog.close()
        refresh_main()
        return True
    except Exception as exc:
        show_toast(friendly_error(exc, "发票生成凭证"), "error")
        return False


def _show_add_invoice_dialog(ledger_id: int):
    """弹出手工录入进项或销项发票对话框。"""
    if not AuthService.check_permission(state.current_user, "manage_invoice", ledger_id=ledger_id):
        show_toast("当前角色无权录入发票", "warning")
        return
    from datetime import date as _date
    cps = CounterpartyService.list(ledger_id, active_only=True) or []
    cp_map = {c["id"]: c for c in cps}
    cp_options = {c["id"]: f"{c['code']} · {c['name']}" for c in cps}

    dialog = ui.dialog()
    with dialog, ui.card().classes("w-[640px] max-w-[95vw] max-h-[90vh] overflow-y-auto"):
        with ui.card_section():
            ui.label("录入发票").classes("text-lg font-bold")
        with ui.card_section().classes("gap-2"):
            with ui.row().classes("w-full gap-2 flex-wrap"):
                invoice_type = ui.select(
                    options={"input": "进项发票", "output": "销项发票"},
                    value="input",
                    label="发票类型",
                ).props("outlined dense").classes("w-40 flex-1 min-w-[130px]")
                invoice_code = ui.input("发票代码", placeholder="选填").props("outlined dense").classes("flex-1 min-w-[140px]")
                invoice_no = ui.input("发票号码 *").props("outlined dense").classes("flex-1 min-w-[140px]")
            with ui.row().classes("w-full gap-2 flex-wrap"):
                invoice_date = ui.input("开票日期", value=_date.today().isoformat()).props("type=date outlined dense").classes("w-44 flex-1 min-w-[140px]")
                cp_select = ui.select(
                    options=cp_options,
                    value=None,
                    label="关联往来单位（选填 · 自动填充抬头与税号）",
                ).props("outlined dense clearable use-input input-debounce=0").classes("flex-1 min-w-[180px]")
            with ui.row().classes("w-full gap-2 flex-wrap"):
                seller = ui.input("销售方名称").props("outlined dense").classes("flex-1 min-w-[160px]")
                seller_tax_no = ui.input("销售方税号").props("outlined dense").classes("flex-1 min-w-[160px]")
            with ui.row().classes("w-full gap-2 flex-wrap"):
                buyer = ui.input("购买方名称").props("outlined dense").classes("flex-1 min-w-[160px]")
                buyer_tax_no = ui.input("购买方税号").props("outlined dense").classes("flex-1 min-w-[160px]")

            def _apply_counterparty(_e=None):
                """选中往来单位后自动回填发票购销方名称与税号。"""
                cid = cp_select.value
                if not cid:
                    return
                cp = cp_map.get(int(cid))
                if not cp:
                    return
                title = (cp.get("invoice_title") or cp.get("name") or "").strip()
                tax_no = (cp.get("tax_no") or "").strip()
                if invoice_type.value == "input":
                    seller.value = title
                    seller_tax_no.value = tax_no
                else:
                    buyer.value = title
                    buyer_tax_no.value = tax_no

            cp_select.on_value_change(_apply_counterparty)
            invoice_type.on_value_change(_apply_counterparty)

            with ui.row().classes("w-full gap-2 flex-wrap"):
                def _sync_total(_e=None):
                    """根据金额与税额实时计算并回填价税合计。"""
                    a = float(amount.value or 0)
                    t = float(tax_amount.value or 0)
                    total.value = round(a + t, 2)

                amount = ui.number(label="不含税金额 *", value=0, min=0, format="%.2f", on_change=_sync_total).props("outlined dense").classes("flex-1 min-w-[140px]")
                tax_amount = ui.number(label="税额", value=0, min=0, format="%.2f", on_change=_sync_total).props("outlined dense").classes("flex-1 min-w-[130px]")
                total = ui.number(label="价税合计（自动计算）", value=0, min=0, format="%.2f").props("outlined dense").classes("flex-1 min-w-[140px]")
            remark = ui.input("备注", placeholder="选填").props("outlined dense").classes("w-full")
        add_busy = {"active": False}
        with ui.card_section().classes("row justify-end gap-2"):
            ui.button("取消", on_click=dialog.close).props("flat no-caps")
            save_inv_btn = ui.button("保存", color="primary").props("no-caps")

            def _on_save_inv():
                """以防连点锁提交手工录入发票。"""
                if add_busy["active"]:
                    return
                add_busy["active"] = True
                save_inv_btn.disable()
                ok = False
                try:
                    ok = _do_add_invoice(
                        dialog,
                        ledger_id,
                        invoice_type.value,
                        invoice_code.value,
                        invoice_no.value,
                        invoice_date.value,
                        seller.value,
                        seller_tax_no.value,
                        buyer.value,
                        buyer_tax_no.value,
                        amount.value,
                        tax_amount.value,
                        total.value,
                        remark.value,
                        cp_select.value,
                    )
                finally:
                    if not ok:
                        add_busy["active"] = False
                        if not getattr(save_inv_btn, "is_deleted", False):
                            save_inv_btn.enable()

            save_inv_btn.on_click(_on_save_inv)
    dialog.open()


def _do_add_invoice(
    dialog,
    ledger_id,
    invoice_type,
    invoice_code,
    invoice_no,
    invoice_date,
    seller,
    seller_tax_no,
    buyer,
    buyer_tax_no,
    amount,
    tax,
    total,
    remark,
    counterparty_id=None,
):
    """校验发票表单字段并保存新增发票记录，返回是否成功。"""
    clean_no = (invoice_no or "").strip()
    if not clean_no:
        show_toast("请填写发票号码", "warning")
        return False
    amt_val = float(amount if amount is not None else 0)
    tax_val = float(tax if tax is not None else 0)
    tot_val = float(total if total is not None else round(amt_val + tax_val, 2))
    if amt_val <= 0:
        show_toast("不含税金额必须大于 0", "warning")
        return False
    if tax_val < 0:
        show_toast("税额不能为负数", "warning")
        return False
    if abs(tot_val - (amt_val + tax_val)) > 0.02:
        show_toast(f"价税合计（¥{tot_val:,.2f}）与 不含税金额+税额（¥{amt_val + tax_val:,.2f}）不一致", "warning")
        return False
    try:
        InvoiceService.create(
            ledger_id,
            invoice_type=invoice_type,
            invoice_no=clean_no,
            invoice_code=(invoice_code or "").strip(),
            invoice_date=(invoice_date or "").strip(),
            seller_name=(seller or "").strip(),
            seller_tax_no=(seller_tax_no or "").strip(),
            buyer_name=(buyer or "").strip(),
            buyer_tax_no=(buyer_tax_no or "").strip(),
            total_amount=amt_val,
            tax_amount=tax_val,
            total_with_tax=tot_val,
            remark=(remark or "").strip(),
            counterparty_id=int(counterparty_id) if counterparty_id else None,
        )
        show_toast(f"发票 {clean_no} 录入成功", "success")
        dialog.close()
        refresh_main()
        return True
    except Exception as exc:
        show_toast(friendly_error(exc, "录入发票"), "error")
        return False


def _show_einvoice_batch_dialog(ledger_id: int, initial_mode: str = "auto"):
    """弹出数电票、拍照/扫描发票及银行回单/报销小票的离线 OCR 识别、复核编辑与一键生凭证对话框。"""
    if not AuthService.check_permission(state.current_user, "manage_invoice", ledger_id=ledger_id):
        show_toast("当前角色无权上传或识别票据", "warning")
        return
    can_post_voucher = AuthService.check_permission(state.current_user, "post_voucher", ledger_id=ledger_id)
    accounts = AccountService.get_all(ledger_id) or []
    acct_name_map = {
        str(a["code"]): str(a.get("name") or "").strip()
        for a in accounts
        if a.get("code")
    }
    acct_opts = {
        str(a["code"]): f"{a['code']} {a.get('name', '')}".strip()
        for a in sorted(accounts, key=lambda x: str(x.get("code", "")))
        if a.get("code")
    }
    parsed_items: list[dict] = []
    seq_counter = {"n": 0}
    mode_state = {"mode": initial_mode if initial_mode in ("auto", "invoice", "receipt") else "auto"}
    in_flight = {"count": 0}
    dirty_state = {"changed": False}
    snap_gen = getattr(state, "nav_generation", 0)

    dialog = ui.dialog()
    with dialog, ui.card().classes("w-[880px] max-w-[96vw] ocr-dialog-card").style(
        "display:flex;flex-direction:column;flex-wrap:nowrap;max-height:90vh;overflow:hidden;padding:0;gap:0;"
    ):
        with ui.card_section().classes("ocr-dialog-header shrink-0").style(
            "flex:0 0 auto;padding:14px 16px 10px;border-bottom:1px solid var(--c-border-light);"
        ):
            with ui.row().classes("w-full items-center justify-between gap-2"):
                with ui.row().classes("items-center gap-2"):
                    ui.icon("document_scanner", color="primary", size="22px")
                    ui.label("票据与回单离线识别 · 一键批量生凭证").classes("text-lg font-bold")
                ui.button(icon="close", on_click=dialog.close).props("flat round dense")
            ui.label(
                "支持数电票 XML / PDF / OFD、无文字层扫描版 PDF、手机拍发票照片、银行回单与差旅/报销小票；本地 PaddleOCR 离线推理零外部密钥，低置信度字段自动标黄提示复核。"
            ).classes("text-xs mt-1").style("color:var(--c-text-secondary)")

        with ui.card_section().classes("ocr-dialog-body flex-1 min-h-0 overflow-y-auto").style(
            "flex:1 1 auto;min-height:0;overflow-y:auto;-webkit-overflow-scrolling:touch;padding:12px 16px;display:flex;flex-direction:column;gap:10px;"
        ):
            with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                ui.label("识别模式").classes("text-xs font-semibold").style("color:var(--c-text-secondary)")
                ui.toggle(
                    {
                        "auto": "智能识别",
                        "invoice": "发票",
                        "receipt": "回单 / 小票",
                    },
                    value=mode_state["mode"],
                    on_change=lambda e: mode_state.__setitem__("mode", e.value or "auto"),
                ).props("no-caps dense toggle-color=primary unelevated")

            upload_slot = ui.column().classes("w-full")

            ocr_loading_row = ui.element("div").classes("ocr-loading-bar")
            with ocr_loading_row:
                ui.spinner("dots", size="sm", color="primary")
                ocr_loading_lbl = ui.label("正在本地离线识别票据，请稍候...").classes("text-xs font-medium")
            ocr_loading_row.set_visibility(False)

            summary_row = ui.row().classes("w-full items-center justify-between flex-wrap gap-2")
            preview_col = ui.column().classes("w-full gap-3")
            result_box = ui.column().classes("w-full gap-1")

            def _render_card_header(it: dict, uid: int):
                """渲染单张票据/回单卡片顶部复选框、来源与置信度徽章、耗时、纠偏及移除按钮。"""
                is_receipt = it.get("_kind") == "receipt"
                fmt_lbl = (
                    str(it.get("receipt_type_label") or "回单/小票")
                    if is_receipt
                    else str(it.get("format") or "FILE").upper()
                )
                src_text, src_color = _format_ocr_source_badge(it)
                elapsed_txt = _format_elapsed_badge(it.get("ocr_elapsed_ms") or 0.0)
                rot_angle = int(it.get("rotated_angle") or 0)
                seal_meta = _format_seal_badge(it)
                fusion_meta = _format_fusion_badge(it)

                with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                    with ui.row().classes("items-center gap-1.5 flex-wrap ai-badge-row"):
                        ui.checkbox(
                            value=bool(it.get("_selected")),
                            on_change=lambda e, row=it: (
                                row.__setitem__("_selected", bool(e.value)),
                                _refresh_preview(),
                            ),
                        ).props("dense")
                        ui.badge(fmt_lbl, color="teal-7" if is_receipt else "primary")
                        ui.label(it.get("filename") or "未命名文件").classes("text-sm font-bold")
                        ui.badge(src_text, color=src_color)
                        if fusion_meta:
                            f_lbl, f_icon = fusion_meta
                            with ui.element("span").classes("fusion-badge"):
                                ui.icon(f_icon, size="13px")
                                ui.label(f_lbl)
                        if seal_meta:
                            s_lbl, s_cls, s_icon = seal_meta
                            with ui.element("span").classes(f"seal-badge {s_cls}"):
                                ui.icon(s_icon, size="13px")
                                ui.label(s_lbl)
                        if elapsed_txt:
                            ui.badge(elapsed_txt, color="grey-7").props("outline")
                        if rot_angle:
                            ui.badge(f"已自动扶正 {rot_angle}°", color="indigo-7")
                        if it.get("_created_voucher_no"):
                            ui.badge(f"已生成 {it['_created_voucher_no']}", color="positive")
                        elif it.get("is_duplicate"):
                            ui.badge("疑似重复", color="negative")
                        elif it.get("needs_manual_fill"):
                            ui.badge("需核对补录", color="warning")

                    def _remove_item(target_uid=uid):
                        """从批量预览队列中移除单张已上传票据或回单。"""
                        parsed_items[:] = [x for x in parsed_items if x["_uid"] != target_uid]
                        _refresh_preview()

                    ui.button(icon="delete_outline", color="grey-7", on_click=_remove_item).props("flat round dense")

                if it.get("duplicate_message"):
                    with ui.row().classes("items-center gap-1.5 w-full"):
                        ui.icon("warning", color="negative", size="16px")
                        ui.label(str(it["duplicate_message"])).classes("text-xs text-negative")

                seal_warn = str(it.get("seal_warning") or "").strip()
                seal_txt = str(it.get("seal_text") or "").strip()
                if seal_warn:
                    is_mismatch = str(it.get("seal_status") or "").lower() == "mismatch"
                    with ui.row().classes("items-center gap-1.5 w-full"):
                        ui.icon("gpp_bad" if is_mismatch else "report_problem", color="negative" if is_mismatch else "amber-9", size="15px")
                        ui.label(seal_warn).classes("text-xs text-negative" if is_mismatch else "text-xs text-amber-10")
                elif seal_txt and seal_meta and seal_meta[1] == "seal-badge--ok":
                    with ui.row().classes("items-center gap-1.5 w-full"):
                        ui.icon("verified", color="teal-8", size="14px")
                        ui.label(f"印章识读：{seal_txt[:48]}").classes("text-xs").style("color:var(--c-seal-ok,#0F766E)")

                warnings_list = [str(w).strip() for w in (it.get("ocr_warnings") or []) if str(w).strip()]
                if warnings_list:
                    with ui.element("div").classes("ocr-warn-box"):
                        for w_txt in warnings_list:
                            with ui.row().classes("items-center gap-1.5 no-wrap"):
                                ui.icon("info", color="amber-9", size="15px")
                                ui.label(w_txt).classes("text-xs")

                if it.get("guide_message"):
                    with ui.row().classes("items-center gap-1.5 w-full"):
                        ui.icon("auto_awesome", color="primary", size="15px")
                        ui.label(str(it["guide_message"])).classes("text-xs").style("color:var(--c-text-secondary)")

            def _render_invoice_card(it: dict, uid: int):
                """渲染数电票/拍照发票的可编辑预览卡片及低置信度标黄提示。"""
                sug = it.get("suggested_accounts") or {}
                with ui.card().classes("w-full").style("border:1px solid var(--c-border);background:#FAFBFC;"):
                    with ui.card_section().classes("p-3 gap-2"):
                        _render_card_header(it, uid)

                        with ui.row().classes("w-full gap-2 flex-wrap"):
                            ui.select(
                                options={"input": "进项发票", "output": "销项发票"},
                                value=it.get("invoice_type") or "input",
                                label="进/销项",
                                on_change=lambda e, row=it: row.__setitem__("invoice_type", e.value),
                            ).props("outlined dense").classes("w-28 min-w-[110px]")
                            inv_no_ctrl = ui.input(
                                label=_field_label_with_conf("发票号码 *", it, "invoice_no", required=True),
                                value=str(it.get("invoice_no") or ""),
                                on_change=lambda e, row=it: row.__setitem__("invoice_no", (e.value or "").strip()),
                            ).props("outlined dense").classes("flex-1 min-w-[235px] tabular-nums")
                            _style_confidence_control(inv_no_ctrl, it, "invoice_no", required=True)
                            inv_date_ctrl = ui.input(
                                label=_field_label_with_conf("开票日期", it, "invoice_date", required=True),
                                value=str(it.get("invoice_date") or ""),
                                on_change=lambda e, row=it: row.__setitem__("invoice_date", (e.value or "").strip()),
                            ).props("type=date outlined dense").classes("w-40 min-w-[155px]")
                            _style_confidence_control(inv_date_ctrl, it, "invoice_date", required=True)

                        with ui.row().classes("w-full gap-2 flex-wrap"):
                            seller_ctrl = ui.input(
                                label=_field_label_with_conf("销售方名称", it, "seller_name", required=True),
                                value=str(it.get("seller_name") or ""),
                                on_change=lambda e, row=it: row.__setitem__("seller_name", (e.value or "").strip()),
                            ).props("outlined dense").classes("flex-1 min-w-[180px]")
                            _style_confidence_control(seller_ctrl, it, "seller_name", required=True)
                            buyer_ctrl = ui.input(
                                label=_field_label_with_conf("购买方名称", it, "buyer_name"),
                                value=str(it.get("buyer_name") or ""),
                                on_change=lambda e, row=it: row.__setitem__("buyer_name", (e.value or "").strip()),
                            ).props("outlined dense").classes("flex-1 min-w-[180px]")
                            _style_confidence_control(buyer_ctrl, it, "buyer_name")

                        with ui.row().classes("w-full gap-2 flex-wrap items-center"):
                            tot_in_ref = {"el": None}

                            def _update_amt(row=it, field="total_amount", val=0, ref=tot_in_ref):
                                """同步修订不含税金额或税额并自动重算价税合计。"""
                                row[field] = round(float(val or 0), 2)
                                new_tot = round(float(row.get("total_amount") or 0) + float(row.get("tax_amount") or 0), 2)
                                row["total_with_tax"] = new_tot
                                if ref["el"] is not None:
                                    ref["el"].value = new_tot

                            net_ctrl = ui.number(
                                label=_field_label_with_conf("不含税金额", it, "total_amount", required=True),
                                value=float(it.get("total_amount") or 0),
                                min=0,
                                format="%.2f",
                                on_change=lambda e, row=it, ref=tot_in_ref: _update_amt(row, "total_amount", e.value, ref),
                            ).props("outlined dense").classes("flex-1 min-w-[125px]")
                            _style_confidence_control(net_ctrl, it, "total_amount", required=True)
                            tax_ctrl = ui.number(
                                label=_field_label_with_conf("税额", it, "tax_amount"),
                                value=float(it.get("tax_amount") or 0),
                                min=0,
                                format="%.2f",
                                on_change=lambda e, row=it, ref=tot_in_ref: _update_amt(row, "tax_amount", e.value, ref),
                            ).props("outlined dense").classes("flex-1 min-w-[110px]")
                            _style_confidence_control(tax_ctrl, it, "tax_amount")
                            gross_ctrl = ui.number(
                                label=_field_label_with_conf("价税合计", it, "total_with_tax", required=True),
                                value=float(it.get("total_with_tax") or 0),
                                min=0,
                                format="%.2f",
                                on_change=lambda e, row=it: row.__setitem__("total_with_tax", round(float(e.value or 0), 2)),
                            ).props("outlined dense").classes("flex-1 min-w-[125px]")
                            _style_confidence_control(gross_ctrl, it, "total_with_tax", required=True)
                            tot_in_ref["el"] = gross_ctrl
                            ui.switch(
                                "进项税可抵扣",
                                value=bool(it.get("deductible_tax", True)),
                                on_change=lambda e, row=it: row.__setitem__("deductible_tax", bool(e.value)),
                            )

                        fewshot_txt = _format_fewshot_recommendation(it)
                        if fewshot_txt:
                            with ui.row().classes("w-full items-center gap-1.5 flex-wrap"):
                                with ui.element("span").classes("fewshot-badge"):
                                    ui.icon("auto_fix_high", size="13px")
                                    ui.label(fewshot_txt)

                        with ui.row().classes("w-full gap-2 flex-wrap"):
                            p_code = str(it.get("primary_account_code") or sug.get("primary_account_code") or "")
                            s_code = str(it.get("settlement_account_code") or sug.get("settlement_account_code") or "")
                            local_opts = dict(acct_opts)
                            if p_code and p_code not in local_opts:
                                local_opts[p_code] = f"{p_code} {sug.get('primary_account_name', '')}".strip()
                            if s_code and s_code not in local_opts:
                                local_opts[s_code] = f"{s_code} {sug.get('settlement_account_name', '')}".strip()

                            def _set_inv_acct(row, code_key, name_key, code_val):
                                """同步更新发票卡片所选科目编码与名称。"""
                                code_str = str(code_val or "").strip()
                                row[code_key] = code_str
                                row[name_key] = acct_name_map.get(code_str, "")

                            ui.select(
                                options=local_opts,
                                value=p_code or None,
                                label="费用 / 收入科目",
                                on_change=lambda e, row=it: _set_inv_acct(row, "primary_account_code", "primary_account_name", e.value),
                            ).props("outlined dense").classes("flex-1 min-w-[180px]")
                            ui.select(
                                options=local_opts,
                                value=s_code or None,
                                label="往来 / 结算科目",
                                on_change=lambda e, row=it: _set_inv_acct(row, "settlement_account_code", "settlement_account_name", e.value),
                            ).props("outlined dense").classes("flex-1 min-w-[180px]")

            def _render_receipt_card(it: dict, uid: int):
                """渲染银行回单与差旅/报销小票的可编辑预览卡片及快捷生凭证操作。"""
                sug = it.get("suggested_accounts") or {}
                dir_map = {"inflow": ("收款流入", "positive"), "outflow": ("付款流出", "orange-9"), "expense": ("费用报销", "blue-8")}
                dir_lbl, dir_col = dir_map.get(str(it.get("direction") or "expense"), ("费用报销", "blue-8"))

                with ui.card().classes("w-full ocr-receipt-card"):
                    with ui.card_section().classes("p-3 gap-2"):
                        _render_card_header(it, uid)

                        with ui.row().classes("items-center gap-2 flex-wrap"):
                            ui.badge(dir_lbl, color=dir_col).props("outline")
                            if it.get("bank_name"):
                                ui.label(f"银行：{it['bank_name']}").classes("text-xs").style("color:var(--c-text-secondary)")
                            if it.get("reference_no"):
                                ui.label(f"回单/流水号：{it['reference_no']}").classes("text-xs").style("color:var(--c-text-secondary)")

                        with ui.row().classes("w-full gap-2 flex-wrap"):
                            date_ctrl = ui.input(
                                label=_field_label_with_conf("交易日期", it, "transaction_date", required=True),
                                value=str(it.get("transaction_date") or ""),
                                on_change=lambda e, row=it: row.__setitem__("transaction_date", (e.value or "").strip()),
                            ).props("type=date outlined dense").classes("w-40 flex-1 min-w-[140px]")
                            _style_confidence_control(date_ctrl, it, "transaction_date", required=True)
                            cp_ctrl = ui.input(
                                label=_field_label_with_conf("对方户名 / 商户", it, "counterparty_name", required=True),
                                value=str(it.get("counterparty_name") or ""),
                                on_change=lambda e, row=it: row.__setitem__("counterparty_name", (e.value or "").strip()),
                            ).props("outlined dense").classes("flex-1 min-w-[180px]")
                            _style_confidence_control(cp_ctrl, it, "counterparty_name", required=True)
                            amt_ctrl = ui.number(
                                label=_field_label_with_conf("交易金额 *", it, "amount", required=True),
                                value=float(it.get("amount") or 0),
                                min=0,
                                format="%.2f",
                                on_change=lambda e, row=it: row.__setitem__("amount", round(float(e.value or 0), 2)),
                            ).props("outlined dense").classes("w-36 flex-1 min-w-[130px]")
                            _style_confidence_control(amt_ctrl, it, "amount", required=True)

                        sum_ctrl = ui.input(
                            label=_field_label_with_conf("凭证摘要 / 用途", it, "summary"),
                            value=str(it.get("summary") or ""),
                            on_change=lambda e, row=it: row.__setitem__("summary", (e.value or "").strip()),
                        ).props("outlined dense").classes("w-full")
                        _style_confidence_control(sum_ctrl, it, "summary")

                        with ui.row().classes("w-full gap-2 flex-wrap"):
                            d_code = str(it.get("debit_account_code") or sug.get("debit_account_code") or "")
                            c_code = str(it.get("credit_account_code") or sug.get("credit_account_code") or "")
                            local_opts = dict(acct_opts)
                            if d_code and d_code not in local_opts:
                                local_opts[d_code] = f"{d_code} {sug.get('debit_account_name', '')}".strip()
                            if c_code and c_code not in local_opts:
                                local_opts[c_code] = f"{c_code} {sug.get('credit_account_name', '')}".strip()

                            def _set_rec_acct(row, code_key, name_key, code_val):
                                """同步更新回单卡片所选借/贷方科目编码与名称。"""
                                code_str = str(code_val or "").strip()
                                row[code_key] = code_str
                                row[name_key] = acct_name_map.get(code_str, "")

                            ui.select(
                                options=local_opts,
                                value=d_code or None,
                                label="借方科目",
                                on_change=lambda e, row=it: _set_rec_acct(row, "debit_account_code", "debit_account_name", e.value),
                            ).props("outlined dense").classes("flex-1 min-w-[180px]")
                            ui.select(
                                options=local_opts,
                                value=c_code or None,
                                label="贷方科目",
                                on_change=lambda e, row=it: _set_rec_acct(row, "credit_account_code", "credit_account_name", e.value),
                            ).props("outlined dense").classes("flex-1 min-w-[180px]")

                        with ui.row().classes("w-full justify-end gap-2 flex-wrap pt-1"):
                            rec_busy = {"active": False}
                            def _create_single_receipt(auto_post: bool, row=it):
                                """将单张已核对的银行回单或报销小票直接生成平衡记账凭证（防连点且延迟刷新主列表）。"""
                                if rec_busy["active"] or row.get("_created_voucher_no"):
                                    return
                                if state.selected_ledger_id != ledger_id:
                                    show_toast("账套已切换，已取消回单生凭证", "warning")
                                    return
                                rec_busy["active"] = True
                                try:
                                    op_uid = (state.current_user or {}).get("id")
                                    res = create_voucher_from_receipt(
                                        ledger_id,
                                        dict(row),
                                        auto_post=auto_post,
                                        user_id=op_uid,
                                    )
                                    state._dashboard_cache = None
                                    row["_created_voucher_no"] = res.get("voucher_no") or ""
                                    row["_selected"] = False
                                    dirty_state["changed"] = True
                                    status_txt = "已过账" if auto_post else "草稿"
                                    show_toast(
                                        f"已为「{row.get('filename') or '回单'}」生成{status_txt}凭证 {res.get('voucher_no')}",
                                        "success",
                                    )
                                    _refresh_preview()
                                except Exception as exc:
                                    rec_busy["active"] = False
                                    show_toast(friendly_error(exc, "回单生成凭证"), "error")

                            ui.button(
                                "生成草稿凭证",
                                icon="flash_on",
                                color="primary" if not can_post_voucher else "secondary",
                                on_click=lambda r=it: _create_single_receipt(False, r),
                            ).props("dense unelevated no-caps" if not can_post_voucher else "dense outline no-caps")
                            if can_post_voucher:
                                ui.button(
                                    "生成并过账",
                                    icon="check_circle",
                                    color="primary",
                                    on_click=lambda r=it: _create_single_receipt(True, r),
                                ).props("dense unelevated no-caps")

            def _refresh_preview():
                """重绘已上传票据/回单的汇总统计条与可编辑解析预览卡片。"""
                summary_row.clear()
                preview_col.clear()
                total_cnt = len(parsed_items)
                inv_cnt = sum(1 for it in parsed_items if it.get("_kind") != "receipt")
                rec_cnt = total_cnt - inv_cnt
                sel_cnt = sum(1 for it in parsed_items if it.get("_selected"))
                dup_cnt = sum(1 for it in parsed_items if it.get("is_duplicate"))

                with summary_row:
                    if total_cnt:
                        parts = [f"已识别 {total_cnt} 份"]
                        if inv_cnt and rec_cnt:
                            parts.append(f"发票 {inv_cnt} / 回单小票 {rec_cnt}")
                        parts.append(f"已勾选 {sel_cnt} 份")
                        if dup_cnt:
                            parts.append(f"疑似重复 {dup_cnt} 份")
                        ui.label(" · ".join(parts)).classes("text-sm font-semibold")
                        with ui.row().classes("gap-1.5 flex-wrap"):
                            def _select_all(flag: bool):
                                """全选或取消全选当前预览列表中的票据与回单。"""
                                for it in parsed_items:
                                    it["_selected"] = flag
                                _refresh_preview()

                            def _clear_all():
                                """清空当前待导入票据与回单预览列表。"""
                                parsed_items.clear()
                                result_box.clear()
                                _refresh_preview()

                            ui.button("全选", on_click=lambda: _select_all(True)).props("flat dense no-caps size=sm")
                            ui.button("全不选", on_click=lambda: _select_all(False)).props("flat dense no-caps size=sm")
                            ui.button("清空", color="red", on_click=_clear_all).props("flat dense no-caps size=sm")

                with preview_col:
                    if not parsed_items:
                        ui.label(
                            "请点击上方区域选择数电票（XML / PDF / OFD）、扫描件 PDF、拍照发票或银行回单 / 报销小票（支持一次多选）。"
                        ).classes("text-xs text-center py-4 w-full").style("color:var(--c-text-muted)")
                        return

                    for it in parsed_items:
                        uid = it["_uid"]
                        if it.get("_kind") == "receipt":
                            _render_receipt_card(it, uid)
                        else:
                            _render_invoice_card(it, uid)

            async def _on_upload_einvoice(event):
                """异步读取上传文件并在后台线程执行离线 PaddleOCR / 数电票解析后刷新预览。"""
                in_flight["count"] += 1
                fname = "invoice"
                try:
                    fobj = getattr(event, "file", None)
                    if fobj is not None:
                        fname = fobj.name
                        raw_bytes = await fobj.read()
                    else:
                        fname = getattr(event, "name", "invoice.xml")
                        raw_bytes = event.content.read()

                    if not getattr(dialog, "is_deleted", False):
                        ocr_loading_lbl.text = f"正在离线识别「{fname}」（本地推理，不阻塞页面操作）..."
                        ocr_loading_row.set_visibility(True)

                    parsed = await asyncio.to_thread(
                        _parse_uploaded_document,
                        fname,
                        raw_bytes,
                        ledger_id=ledger_id,
                        doc_mode=mode_state["mode"],
                    )
                    if (
                        getattr(dialog, "is_deleted", False)
                        or state.selected_ledger_id != ledger_id
                        or getattr(state, "nav_generation", 0) != snap_gen
                    ):
                        return

                    seq_counter["n"] += 1
                    sug = parsed.get("suggested_accounts") or {}
                    parsed["_uid"] = seq_counter["n"]
                    if parsed.get("_kind") == "receipt":
                        parsed["_selected"] = not bool(parsed.get("needs_manual_fill"))
                        parsed["debit_account_code"] = sug.get("debit_account_code") or ""
                        parsed["debit_account_name"] = sug.get("debit_account_name") or acct_name_map.get(parsed["debit_account_code"], "")
                        parsed["credit_account_code"] = sug.get("credit_account_code") or ""
                        parsed["credit_account_name"] = sug.get("credit_account_name") or acct_name_map.get(parsed["credit_account_code"], "")
                    else:
                        parsed["_selected"] = not bool(parsed.get("is_duplicate"))
                        parsed["primary_account_code"] = sug.get("primary_account_code") or ""
                        parsed["primary_account_name"] = sug.get("primary_account_name") or acct_name_map.get(parsed["primary_account_code"], "")
                        parsed["settlement_account_code"] = sug.get("settlement_account_code") or ""
                        parsed["settlement_account_name"] = sug.get("settlement_account_name") or acct_name_map.get(parsed["settlement_account_code"], "")

                    parsed_items.append(parsed)
                    _refresh_preview()

                    src_lbl, _ = _format_ocr_source_badge(parsed)
                    if parsed.get("_kind") == "receipt":
                        amt_val = float(parsed.get("amount") or 0.0)
                        if parsed.get("needs_manual_fill"):
                            show_toast(f"「{fname}」已识别（{src_lbl}），请补充标黄字段后生成凭证", "info")
                        else:
                            show_toast(f"「{fname}」识别成功（{src_lbl} · ¥{amt_val:,.2f}）", "success")
                    elif parsed.get("is_duplicate"):
                        show_toast(f"「{fname}」已识别，但检测到疑似重复发票，默认未勾选", "warning")
                    elif parsed.get("needs_manual_fill"):
                        show_toast(f"「{fname}」已识别（{src_lbl}），请核对标黄字段后生成凭证", "info")
                    else:
                        show_toast(
                            f"「{fname}」识别成功（{src_lbl} · 价税合计 ¥{float(parsed.get('total_with_tax') or 0):,.2f}）",
                            "success",
                        )
                except Exception as exc:
                    if not getattr(dialog, "is_deleted", False):
                        show_toast(friendly_error(exc, "识别票据文件"), "error")
                finally:
                    in_flight["count"] = max(0, in_flight["count"] - 1)
                    if in_flight["count"] == 0 and not getattr(dialog, "is_deleted", False):
                        ocr_loading_row.set_visibility(False)

            with upload_slot:
                ui.upload(
                    label="点击拍照 / 拖拽批量上传（数电票 XML / PDF / OFD · 扫描 PDF · 发票照片 · 银行回单 / 报销小票）",
                    auto_upload=True,
                    multiple=True,
                    on_upload=_on_upload_einvoice,
                ).props('accept=".xml,.pdf,.ofd,image/*" flat bordered no-thumbnails').classes("w-full ocr-compact-uploader")

            _refresh_preview()

        batch_busy = {"active": False}
        dialog.on("hide", lambda _e: (dirty_state.__setitem__("changed", False), refresh_main()) if dirty_state["changed"] else None)

        with ui.card_section().classes("ocr-dialog-footer shrink-0 row justify-end gap-2 flex-wrap").style(
            "flex:0 0 auto;padding:10px 16px;border-top:1px solid var(--c-border);background:#FFFFFF;"
        ):
            ui.button("关闭", on_click=dialog.close).props("flat no-caps")

            def _run_batch(auto_post: bool):
                """对已勾选的所有数电票与回单/小票执行带防连点锁的一键批量入账并生成平衡会计凭证。"""
                if batch_busy["active"]:
                    return
                if state.selected_ledger_id != ledger_id:
                    show_toast("账套已切换，已取消批量生凭证", "warning")
                    return
                if auto_post and not can_post_voucher:
                    show_toast("当前角色无权直接过账，请先一键生成草稿凭证并提交财务主管审核", "warning")
                    return
                chosen_inv = [dict(it) for it in parsed_items if it.get("_selected") and it.get("_kind") != "receipt"]
                chosen_rec = [it for it in parsed_items if it.get("_selected") and it.get("_kind") == "receipt"]
                if not chosen_inv and not chosen_rec:
                    show_toast("请先上传并勾选至少一张发票或回单/小票", "warning")
                    return
                batch_busy["active"] = True
                btn_batch_draft.disable()
                if btn_batch_post is not None:
                    btn_batch_post.disable()
                closed_ok = False
                try:
                    op_uid = (state.current_user or {}).get("id")
                    created_inv = 0
                    created_vch = 0
                    skipped_dup = 0
                    all_errs: list[str] = []

                    if chosen_inv:
                        res = batch_import_and_generate_vouchers(
                            ledger_id,
                            chosen_inv,
                            auto_post=auto_post,
                            user_id=op_uid,
                        )
                        created_inv += int(res.get("created_invoices") or 0)
                        created_vch += int(res.get("created_vouchers") or 0)
                        skipped_dup += int(res.get("skipped_duplicates") or 0)
                        for er in (res.get("errors") or []):
                            if isinstance(er, str):
                                all_errs.append(er)
                            else:
                                all_errs.append(
                                    f"{er.get('invoice_no') or er.get('filename') or '发票'}：{er.get('error') or er.get('message') or '生成失败'}"
                                )

                    for rec_row in chosen_rec:
                        try:
                            rec_res = create_voucher_from_receipt(
                                ledger_id,
                                dict(rec_row),
                                auto_post=auto_post,
                                user_id=op_uid,
                            )
                            rec_row["_created_voucher_no"] = rec_res.get("voucher_no") or ""
                            rec_row["_selected"] = False
                            created_vch += 1
                        except Exception as rec_exc:
                            all_errs.append(
                                f"{rec_row.get('filename') or '回单/小票'}：{friendly_error(rec_exc, '回单生凭证')}"
                            )

                    state._dashboard_cache = None
                    result_box.clear()
                    total_selected = len(chosen_inv) + len(chosen_rec)
                    msg = f"已处理 {total_selected} 份：生成凭证 {created_vch} 张"
                    if created_inv:
                        msg = f"已处理 {total_selected} 份：登记发票 {created_inv} 张，生成凭证 {created_vch} 张"
                    if skipped_dup:
                        msg += f"，跳过重复 {skipped_dup} 张"
                    if all_errs:
                        if created_inv or created_vch:
                            dirty_state["changed"] = True
                        msg += f"，{len(all_errs)} 份需人工核对"
                        with result_box:
                            for er_txt in all_errs:
                                with ui.row().classes("items-center gap-1.5"):
                                    ui.icon("warning", color="negative", size="15px")
                                    ui.label(er_txt).classes("text-xs text-negative")
                        show_toast(msg, "warning")
                        _refresh_preview()
                    else:
                        dirty_state["changed"] = False
                        show_toast(msg, "success")
                        dialog.close()
                        refresh_main()
                        closed_ok = True
                except Exception as exc:
                    show_toast(friendly_error(exc, "批量生成凭证"), "error")
                finally:
                    if not closed_ok:
                        batch_busy["active"] = False
                        for b in (btn_batch_draft, btn_batch_post):
                            if b is not None and not getattr(b, "is_deleted", False):
                                b.enable()

            btn_batch_draft = ui.button(
                "一键批量生成草稿凭证",
                icon="flash_on",
                color="primary" if not can_post_voucher else "secondary",
                on_click=lambda: _run_batch(False),
            ).props("unelevated no-caps" if not can_post_voucher else "outline no-caps")
            btn_batch_post = (
                ui.button("一键批量生成并过账", icon="check_circle", color="primary", on_click=lambda: _run_batch(True)).props("unelevated no-caps")
                if can_post_voucher
                else None
            )
    dialog.open()
