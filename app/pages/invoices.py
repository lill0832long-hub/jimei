"""发票管理：台账、本地核验、风险分析和凭证联动。"""
from nicegui import ui

from app.components.ui_components import EmptyState, SectionHeader
from app.components.state import state
from app.components.ui_helpers import refresh_main, show_toast
from app.services import AccountService, CounterpartyService, InvoiceService, LedgerService, ReportService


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
    if not state.selected_ledger_id:
        ledgers = LedgerService.get_all()
        if ledgers:
            state.selected_ledger_id = ledgers[0]["id"]
    ledger_id = state.selected_ledger_id
    if not ledger_id:
        return

    summary = InvoiceService.get_summary(ledger_id)

    with ui.element("div").classes("kpi-grid-3"):
        _summary_card("进项发票", summary.get("input_count", 0), summary.get("input_total", 0), "var(--c-primary)")
        _summary_card("销项发票", summary.get("output_count", 0), summary.get("output_total", 0), "var(--c-success)")
        _summary_card("未核验", summary.get("unverified_count", 0), None, "var(--c-warning)", subtitle="待处理")

    with ui.card().classes("w-full mt-2 report-card"):
        with ui.card_section().classes("py-2 px-3 border-b").style("border-color:var(--c-border-light)"):
            with ui.row().classes("items-center justify-between flex-wrap gap-2"):
                SectionHeader("发票台账", icon="receipt")
                with ui.row().classes("gap-2 flex-wrap"):
                    ui.button("OCR识别", color="blue", on_click=lambda: _show_ocr_dialog(ledger_id)).props("dense outline no-caps icon=camera_alt")
                    ui.button("手动录入", color="primary", on_click=lambda: _show_add_invoice_dialog(ledger_id)).props("dense no-caps icon=add")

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
    """按类型与状态加载并渲染发票台账表格及行操作按钮。"""
    invoices = InvoiceService.get_all(ledger_id, invoice_type=invoice_type, status=status)
    if not invoices:
        with ui.card_section():
            EmptyState(icon="receipt", message="暂无发票数据", hint="点击上方按钮录入发票")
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
    table.on("risk", lambda event: _show_risk_dialog(ledger_id, _event_arg(event)))
    table.on("voucher", lambda event: _show_generate_voucher_dialog(ledger_id, _event_arg(event)))


def _event_arg(event):
    """提取发票表格自定义行事件传递的发票 ID 参数。"""
    args = event.args
    if isinstance(args, (list, tuple)) and len(args) == 1:
        return args[0]
    return args


def _verify_invoice(ledger_id: int, invoice_id: int):
    """调用发票核验服务校验指定发票合规性并提示核验结果。"""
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
        show_toast(str(exc), "error")


def _show_risk_dialog(ledger_id: int, invoice_id: int):
    """弹出指定发票的税务风险分析结果对话框。"""
    try:
        result = InvoiceService.analyze(ledger_id, int(invoice_id))
    except Exception as exc:
        show_toast(str(exc), "error")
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
        with ui.card_section().classes("row justify-end gap-2"):
            ui.button("取消", on_click=dialog.close).props("flat")
            ui.button(
                "生成草稿凭证",
                color="primary",
                on_click=lambda: _do_generate_voucher(
                    dialog,
                    ledger_id,
                    int(invoice_id),
                    primary.value,
                    settlement.value,
                    account_names,
                    bool(deductible.value),
                ),
            )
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
    """按所选科目参数由发票生成记账凭证并刷新页面。"""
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
    except Exception as exc:
        show_toast(str(exc), "error")


def _show_add_invoice_dialog(ledger_id: int):
    """弹出手工录入进项或销项发票对话框。"""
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
        with ui.card_section().classes("row justify-end gap-2"):
            ui.button("取消", on_click=dialog.close).props("flat")
            ui.button(
                "保存",
                color="primary",
                on_click=lambda: _do_add_invoice(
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
                ),
            )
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
    """校验发票表单字段并保存新增发票记录。"""
    clean_no = (invoice_no or "").strip()
    if not clean_no:
        show_toast("请填写发票号码", "warning")
        return
    amt_val = float(amount if amount is not None else 0)
    tax_val = float(tax if tax is not None else 0)
    tot_val = float(total if total is not None else round(amt_val + tax_val, 2))
    if amt_val <= 0:
        show_toast("不含税金额必须大于 0", "warning")
        return
    if tax_val < 0:
        show_toast("税额不能为负数", "warning")
        return
    if abs(tot_val - (amt_val + tax_val)) > 0.02:
        show_toast(f"价税合计（¥{tot_val:,.2f}）与 不含税金额+税额（¥{amt_val + tax_val:,.2f}）不一致", "warning")
        return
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
    except Exception as exc:
        show_toast(str(exc), "error")


def _show_ocr_dialog(ledger_id: int):
    """弹出发票图片 OCR 智能识别上传对话框。"""
    dialog = ui.dialog()
    with dialog, ui.card().classes("w-[480px] max-w-[95vw] max-h-[90vh] overflow-y-auto"):
        with ui.card_section():
            ui.label("OCR识别发票").classes("text-lg font-bold")
        with ui.card_section().classes("gap-3"):
            ui.label("上传发票图片或 PDF，系统读取后进入本地核验流程。") \
                .classes("text-sm").style("color:var(--c-text-secondary)")
            ui.upload(
                label="选择文件",
                on_upload=lambda event: _do_ocr_upload(dialog, ledger_id, event),
            ).props("accept=.jpg,.jpeg,.png,.pdf").classes("w-full")
            ui.separator()
            ui.label("支持增值税专票、普票、电子发票和机动车销售统一发票。") \
                .classes("text-xs").style("color:var(--c-text-muted)")
        with ui.card_section().classes("row justify-end"):
            ui.button("关闭", on_click=dialog.close).props("flat")
    dialog.open()


def _do_ocr_upload(dialog, ledger_id, upload_event):
    """处理上传的发票图片并调用 OCR 识别服务解析票面信息。"""
    result = ReportService.ocr_recognize_invoice(upload_event.file.name)
    if result.get("status") == "mock":
        show_toast(result["message"], "info")
    else:
        show_toast("OCR识别成功", "success")
    dialog.close()
    refresh_main()
