"""现金流量表 — 直接法与间接法编制、经营/投资/筹资三类现金流明细展示与 Excel/PDF 导出。"""
import os
import tempfile
from datetime import datetime
from nicegui import ui
from app.components.state import state
from app.components.ui_helpers import show_toast, navigate, refresh_main, resolve_active_ledger_id
from app.utils.pdf import build_pdf
from app.services import ReportService
from app.utils.error_messages import friendly_error


def _resolve_cash_flow_export_path(fname: str, filepath=None) -> tuple[str, str]:
    """解析现金流量表导出目标路径，默认写入系统临时目录避免污染代码仓库。"""
    if filepath:
        fpath = filepath
        os.makedirs(os.path.dirname(os.path.abspath(fpath)), exist_ok=True)
        return fpath, os.path.basename(fpath)
    export_dir = os.path.join(tempfile.gettempdir(), "nivo_exports")
    os.makedirs(export_dir, exist_ok=True)
    return os.path.join(export_dir, fname), fname


def _build_cash_flow_export_items(data, method: str = "direct") -> list[dict]:
    """将现金流量表接口返回数据标准化为可供 Excel/PDF 导出的完整明细行列表。"""
    if isinstance(data, list):
        return data
    if not isinstance(data, dict):
        return []
    existing = data.get("items") or data.get("rows")
    if existing:
        return list(existing)

    is_indirect = (data.get("method") or method) == "indirect"
    detail_rows = [d for d in (data.get("detail") or []) if isinstance(d, dict)]
    sections = [
        ("operating", "一、经营活动产生的现金流量", "经营活动"),
        ("investing", "二、投资活动产生的现金流量", "投资活动"),
        ("financing", "三、筹资活动产生的现金流量", "筹资活动"),
    ]
    items: list[dict] = []
    for sec_key, sec_title, sec_short in sections:
        sec_data = data.get(sec_key) or {}
        inflow = round(float(sec_data.get("inflow", 0) or 0), 2)
        outflow = round(float(sec_data.get("outflow", 0) or 0), 2)
        net = round(float(sec_data.get("net", 0) or 0), 2)
        sec_details = [d for d in detail_rows if d.get("section") == sec_key]
        indirect_details = [d for d in sec_details if str(d.get("type") or "").startswith("indirect_")]

        if sec_key == "operating" and (is_indirect or indirect_details):
            items.append({"item": sec_title, "amount": "", "note": "间接法"})
            for d in indirect_details:
                items.append({
                    "item": f"    {d.get('name') or d.get('type', '')}",
                    "amount": round(float(d.get("net", 0) or 0), 2),
                    "note": "间接法调整项",
                })
            items.append({"item": f"    {sec_short}现金流量净额", "amount": net, "note": "净额"})
        else:
            items.append({"item": sec_title, "amount": "", "note": "直接法" if not is_indirect else sec_short})
            inflow_details = [d for d in sec_details if "inflow" in str(d.get("type") or "")]
            outflow_details = [d for d in sec_details if "outflow" in str(d.get("type") or "")]
            for d in inflow_details:
                items.append({
                    "item": f"    {d.get('name') or d.get('type', '')}",
                    "amount": round(float(d.get("net", 0) or 0), 2),
                    "note": "流入明细",
                })
            items.append({"item": f"    {sec_short}现金流入小计", "amount": inflow, "note": "流入小计"})
            for d in outflow_details:
                items.append({
                    "item": f"    {d.get('name') or d.get('type', '')}",
                    "amount": round(abs(float(d.get("net", 0) or 0)), 2),
                    "note": "流出明细",
                })
            items.append({"item": f"    {sec_short}现金流出小计", "amount": outflow, "note": "流出小计"})
            items.append({"item": f"    {sec_short}现金流量净额", "amount": net, "note": "净额"})

    net_change = data.get("net_cash_change")
    if net_change is None:
        net_change = data.get("net_cash_flow", 0)
    items.append({
        "item": "四、现金及现金等价物净增加额",
        "amount": round(float(net_change or 0), 2),
        "note": "合计",
    })
    return items


_XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_PDF_MIME = "application/pdf"


def _trigger_browser_download(fpath: str, fname: str, media_type: str = "") -> None:
    """触发浏览器单次安全文件下载（兼容 WebKit/iOS Safari），无活跃前端会话时静默跳过。"""
    try:
        ui.download(fpath, filename=fname, media_type=media_type)
    except RuntimeError:
        pass


def _export_cash_flow_excel(method="direct", filepath=None):
    """导出现金流量表为 Excel（防公式注入 + 商用合规开源字体 + 自动触发浏览器下载）。"""
    try:
        lid = state.selected_ledger_id
        method_tag = "间接法" if method == "indirect" else "直接法"
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        default_fname = f"现金流量表_{method_tag}_{state.selected_year}{state.selected_month:02d}_{ts}.xlsx"
        fpath, fname = _resolve_cash_flow_export_path(default_fname, filepath=filepath)

        data = ReportService.get_cash_flow_statement(lid, state.selected_year, state.selected_month, method)
        if not data:
            show_toast("无现金流量表数据", "warning")
            return None

        items = _build_cash_flow_export_items(data, method=method)
        if not items:
            show_toast("无现金流量表导出明细", "warning")
            return None

        import openpyxl
        from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
        from app.pages.reports_export import _apply_default_workbook_font, _sanitize_excel_cell

        wb = openpyxl.Workbook()
        _apply_default_workbook_font(wb)
        ws = wb.active
        ws.title = "现金流量表"
        headers = ["项目", "金额", "备注"]
        ws.append(headers)
        header_font = Font(name="LXGW Neo XiHei Plus", bold=True, color="FFFFFF", size=11)
        body_font = Font(name="LXGW Neo XiHei Plus", size=10)
        for cell in ws[1]:
            cell.font = header_font
            cell.fill = PatternFill(start_color="16A34A", end_color="16A34A", fill_type="solid")
            cell.alignment = Alignment(horizontal="center")
        thin = Side(style="thin", color="E5E7EB")
        border = Border(left=thin, right=thin, top=thin, bottom=thin)

        for row in items:
            if isinstance(row, dict):
                raw_item = str(row.get("item", row.get("name", "")) or "")
                raw_amt = row.get("amount", "")
                raw_note = str(row.get("note", "") or "")
                amt_val = round(float(raw_amt), 2) if isinstance(raw_amt, (int, float)) else ""
                ws.append([_sanitize_excel_cell(raw_item), amt_val, _sanitize_excel_cell(raw_note)])
            else:
                ws.append([_sanitize_excel_cell(str(row)), "", ""])
            for idx, cell in enumerate(ws[ws.max_row], 1):
                cell.font = body_font
                cell.border = border
                if idx == 2 and isinstance(cell.value, (int, float)):
                    cell.alignment = Alignment(horizontal="right")
                    cell.number_format = "#,##0.00"
        ws.column_dimensions["A"].width = 36
        ws.column_dimensions["B"].width = 18
        ws.column_dimensions["C"].width = 18
        wb.save(fpath)
        _trigger_browser_download(fpath, fname, media_type=_XLSX_MIME)
        show_toast(f"✅ 现金流量表已导出 → {fname}", "success")
        return fpath
    except Exception as e:
        show_toast(friendly_error(e, "导出现金流量表 Excel"), "error")
        return None


def _export_cash_flow_pdf(method="direct", filepath=None):
    """导出现金流量表为 PDF（内置商用合规中文字体 + 自动触发浏览器下载）。"""
    try:
        lid = state.selected_ledger_id
        method_tag = "间接法" if method == "indirect" else "直接法"
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        default_fname = f"现金流量表_{method_tag}_{state.selected_year}{state.selected_month:02d}_{ts}.pdf"
        fpath, fname = _resolve_cash_flow_export_path(default_fname, filepath=filepath)

        data = ReportService.get_cash_flow_statement(lid, state.selected_year, state.selected_month, method)
        if not data:
            show_toast("无现金流量表数据", "warning")
            return None

        items = _build_cash_flow_export_items(data, method=method)
        if not items:
            show_toast("无现金流量表导出明细", "warning")
            return None

        def _fmt_pdf_row(r):
            """将单条现金流量表导出项格式化为 PDF 表格三列文本。"""
            if not isinstance(r, dict):
                return [str(r), "", ""]
            raw_amt = r.get("amount", "")
            amt_txt = f"¥{float(raw_amt):,.2f}" if isinstance(raw_amt, (int, float)) else ""
            return [
                str(r.get("item", r.get("name", "")) or ""),
                amt_txt,
                str(r.get("note", "") or ""),
            ]

        build_pdf(
            fpath,
            f"现金流量表（{state.selected_year}年{state.selected_month:02d}月 · {method_tag}）",
            items,
            ["项目", "金额", "备注"],
            _fmt_pdf_row,
        )
        _trigger_browser_download(fpath, fname, media_type=_PDF_MIME)
        show_toast(f"✅ 现金流量表PDF已导出 → {fname}", "success")
        return fpath
    except Exception as e:
        show_toast(friendly_error(e, "导出现金流量表 PDF"), "error")
        return None


def _build_cash_flow_table_rows(cf: dict, method: str = "direct") -> list[dict]:
    """按直接法或间接法构造现金流量表前端表格行列表，并赋予全局唯一 row_id。"""
    sections = [
        ("operating", "一、经营活动产生的现金流量", "经营活动现金流量净额", "green"),
        ("investing", "二、投资活动产生的现金流量", "投资活动现金流量净额", "blue"),
        ("financing", "三、筹资活动产生的现金流量", "筹资活动现金流量净额", "orange"),
    ]
    is_indirect = (cf.get("method") or method) == "indirect"
    detail_rows = [d for d in (cf.get("detail") or []) if isinstance(d, dict)]

    rows: list[dict] = []
    for sec_key, sec_label, net_label, sec_color in sections:
        sec_data = cf.get(sec_key) or {}
        rows.append({
            "row_id": f"sec:{sec_key}",
            "name": sec_label,
            "type": "section_header",
            "inflow": None,
            "outflow": None,
            "net": None,
            "color": sec_color,
            "level": 0,
            "drillable": False,
        })
        inflow = round(float(sec_data.get("inflow", 0) or 0), 2)
        outflow = round(float(sec_data.get("outflow", 0) or 0), 2)
        net = round(float(sec_data.get("net", 0) or 0), 2)

        sec_details = [d for d in detail_rows if d.get("section") == sec_key]
        indirect_items = [d for d in sec_details if str(d.get("type") or "").startswith("indirect_")]
        inflow_items = [d for d in sec_details if "inflow" in str(d.get("type") or "")]
        outflow_items = [d for d in sec_details if "outflow" in str(d.get("type") or "")]

        if sec_key == "operating" and (is_indirect or indirect_items):
            for idx, d in enumerate(indirect_items):
                dtype = str(d.get("type") or f"indirect_{idx}")
                rows.append({
                    "row_id": f"detail:{sec_key}:{dtype}:{idx}",
                    "name": f"  {d.get('name') or dtype}",
                    "type": "detail",
                    "inflow": None,
                    "outflow": None,
                    "net": round(float(d.get("net", 0) or 0), 2),
                    "color": sec_color,
                    "level": 1,
                    "drillable": False,
                    "cf_type": dtype,
                })
        else:
            for idx, d in enumerate(inflow_items):
                dtype = str(d.get("type") or f"inflow_{idx}")
                rows.append({
                    "row_id": f"detail:{sec_key}:{dtype}:{idx}",
                    "name": f"  {d.get('name') or dtype}",
                    "type": "detail",
                    "inflow": round(float(d.get("net", 0) or 0), 2),
                    "outflow": None,
                    "net": None,
                    "color": sec_color,
                    "level": 1,
                    "drillable": True,
                    "cf_type": dtype,
                })
            if not inflow_items:
                rows.append({
                    "row_id": f"sub_in:{sec_key}",
                    "name": "  现金流入小计",
                    "type": "subtotal_row",
                    "inflow": inflow,
                    "outflow": None,
                    "net": None,
                    "color": sec_color,
                    "level": 1,
                    "drillable": False,
                })
            for idx, d in enumerate(outflow_items):
                dtype = str(d.get("type") or f"outflow_{idx}")
                rows.append({
                    "row_id": f"detail:{sec_key}:{dtype}:{idx}",
                    "name": f"  {d.get('name') or dtype}",
                    "type": "detail",
                    "inflow": None,
                    "outflow": round(abs(float(d.get("net", 0) or 0)), 2),
                    "net": None,
                    "color": sec_color,
                    "level": 1,
                    "drillable": True,
                    "cf_type": dtype,
                })
            if not outflow_items:
                rows.append({
                    "row_id": f"sub_out:{sec_key}",
                    "name": "  现金流出小计",
                    "type": "subtotal_row",
                    "inflow": None,
                    "outflow": outflow,
                    "net": None,
                    "color": sec_color,
                    "level": 1,
                    "drillable": False,
                })

        rows.append({
            "row_id": f"net:{sec_key}",
            "name": f"  {net_label}",
            "type": "section_net",
            "inflow": None,
            "outflow": None,
            "net": net,
            "color": sec_color,
            "level": 1,
            "drillable": False,
        })

    net_change = cf.get("net_cash_change")
    if net_change is None:
        net_change = cf.get("net_cash_flow", 0)
    rows.append({
        "row_id": "total:net_cash_change",
        "name": "四、现金及现金等价物净增加额",
        "type": "total",
        "inflow": None,
        "outflow": None,
        "net": round(float(net_change or 0), 2),
        "color": "grey",
        "level": 0,
        "drillable": False,
    })
    return rows


def render_cash_flow_statement():
    """现金流量表 — 经营活动/投资活动/筹资活动三大类，支持直接法与间接法"""
    lid = resolve_active_ledger_id()
    if not lid:
        return

    with ui.card().classes("w-full report-card"):
        with ui.card_section().classes("py-2 px-4").style("border-bottom: 1px solid var(--c-border-light);"):
            with ui.row().classes("items-center gap-3 report-toolbar-row"):
                ui.label("💧 现金流量表").classes("section-title text-base font-bold")
                ui.separator().props("vertical").classes("report-toolbar-sep")
                def _on_cf_period():
                    """切换现金流量表会计期间并同步顶栏与手机端期间选择器。"""
                    from app.components import ui_helpers as _ui_helpers
                    state.selected_year = int(cf_year_sel.value)
                    state.selected_month = int(cf_month_sel.value)
                    state._dashboard_cache = None
                    sync_fn = getattr(_ui_helpers, "sync_shell_selectors", None)
                    if callable(sync_fn):
                        sync_fn()
                    refresh_main()

                cf_year_sel = ui.select(
                    options=list(range(2020, 2031)), value=state.selected_year, label="年度",
                    on_change=lambda e: _on_cf_period()
                ).props("dense outlined").style("min-width: 106px;")
                cf_month_sel = ui.select(
                    options=list(range(1, 13)), value=state.selected_month, label="月份",
                    on_change=lambda e: _on_cf_period()
                ).props("dense outlined").style("min-width: 88px;")
                ui.separator().props("vertical").classes("report-toolbar-sep")
                cur_method = getattr(state, "_cf_method", "direct")
                def _on_cf_method(e):
                    """切换现金流量表编制方法（直接法或间接法）并刷新页面。"""
                    state._cf_method = e.value
                    refresh_main()
                cf_method = ui.toggle(
                    options={"direct": "直接法", "indirect": "间接法"},
                    value=cur_method,
                    on_change=_on_cf_method
                ).props("dense").classes("text-xs")
                ui.separator().props("vertical").classes("report-toolbar-sep")
                ui.button("📥 导出Excel", color="green",
                          on_click=lambda: _export_cash_flow_excel(cf_method.value)).props("dense no-caps").classes("text-xs")
                ui.button("📄 导出PDF", color="blue",
                          on_click=lambda: _export_cash_flow_pdf(cf_method.value)).props("dense no-caps").classes("text-xs")

    # 获取现金流数据
    try:
        cf = ReportService.get_cash_flow_statement(lid, state.selected_year, state.selected_month, method=cf_method.value)
    except Exception:
        cf = None

    HC = "text-xs font-semibold uppercase tracking-wide text-grey-6"

    with ui.card().classes("w-full report-card"):
        with ui.card_section().classes("py-2.5 px-4 border-b border-grey-2"):
            ui.label(f"💧 现金流量表 — {state.selected_year}年{state.selected_month}月（{'直接法' if cf_method.value == 'direct' else '间接法'}）").classes("text-base font-bold")

        if not cf:
            with ui.card_section().classes("py-12 text-center"):
                ui.icon("waterfall_chart").style("font-size: 48px; color: var(--gray-300)")
                ui.label("暂无现金流量数据").classes("text-lg font-semibold text-grey-4 mt-4")
            return

        rows = _build_cash_flow_table_rows(cf, method=cf_method.value)

        cols = [
            {"name": "name", "label": "项 目", "field": "name", "align": "left",
             "headerClasses": HC, "classes": "text-sm text-grey-7", "style": "min-width:220px"},
            {"name": "inflow", "label": "现金流入", "field": "inflow", "align": "right",
             "headerClasses": HC, "classes": "tabular-nums text-sm", "style": "width:140px"},
            {"name": "outflow", "label": "现金流出", "field": "outflow", "align": "right",
             "headerClasses": HC, "classes": "tabular-nums text-sm", "style": "width:140px"},
            {"name": "net", "label": "净 额", "field": "net", "align": "right",
             "headerClasses": HC, "classes": "tabular-nums text-sm", "style": "width:140px"},
        ]

        tbl = ui.table(columns=cols, rows=rows, row_key="row_id", pagination=False).classes("w-full")

        tbl.add_slot("body-cell-name", r"""
            <q-td key="name" :props="props">
                <span :class="{
                    'font-bold text-base': props.row.type === 'section_header',
                    'font-bold': props.row.type === 'total',
                    'text-green-7': props.row.color === 'green' && props.row.type !== 'detail',
                    'text-blue-7': props.row.color === 'blue' && props.row.type !== 'detail',
                    'text-orange-7': props.row.color === 'orange' && props.row.type !== 'detail',
                    'pl-4': props.row.level === 1,
                    'text-sm text-grey-6': props.row.type === 'detail',
                    'text-sm font-semibold': props.row.type === 'section_net' || props.row.type === 'subtotal_row',
                }"
                :style="props.row.type === 'total' ? 'background:var(--gray-100);' : ''">
                    <span v-if="props.row.drillable" class="cursor-pointer text-blue-7 underline-hover"
                          @click="$parent.$emit('drill', props.row.cf_type)">
                        {{ props.row.name }}
                    </span>
                    <span v-else>{{ props.row.name }}</span>
                </span>
            </q-td>
        """)

        tbl.add_slot("body-cell-inflow", r"""
            <q-td key="inflow" :props="props" class="tabular-nums"
                  :style="['total','section_header'].includes(props.row.type) ? 'background:var(--gray-100);' : ''">
                <span :class="{
                    'font-bold': ['section_header','total','section_net','subtotal_row'].includes(props.row.type),
                    'text-green-7': props.row.inflow > 0,
                }">
                    {{ props.row.inflow !== null && props.row.inflow !== undefined ? '¥' + props.row.inflow.toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2}) : '—' }}
                </span>
            </q-td>
        """)

        tbl.add_slot("body-cell-outflow", r"""
            <q-td key="outflow" :props="props" class="tabular-nums"
                  :style="['total','section_header'].includes(props.row.type) ? 'background:var(--gray-100);' : ''">
                <span :class="{
                    'font-bold': ['section_header','total','section_net','subtotal_row'].includes(props.row.type),
                    'text-red-7': props.row.outflow > 0,
                }">
                    {{ props.row.outflow !== null && props.row.outflow !== undefined ? '¥' + props.row.outflow.toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2}) : '—' }}
                </span>
            </q-td>
        """)

        tbl.add_slot("body-cell-net", r"""
            <q-td key="net" :props="props" class="tabular-nums"
                  :style="['total','section_header'].includes(props.row.type) ? 'background:var(--gray-100);' : ''">
                <span :class="{
                    'font-bold': ['section_header','total','section_net'].includes(props.row.type),
                    'text-green-7': props.row.net > 0,
                    'text-red-7': props.row.net < 0,
                }">
                    {{ props.row.net !== null && props.row.net !== undefined ? '¥' + props.row.net.toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2}) : '—' }}
                </span>
            </q-td>
        """)

        def _on_drill(e):
            """处理现金流量项目钻取事件，展示对应分类的明细流水。"""
            cf_type = e.args
            if not cf_type:
                return
            lid = state.selected_ledger_id
            if not lid:
                return
            # 查询该现金流类型下的明细凭证
            rows = ReportService.get_cash_flow_detail(
                lid, cf_type, state.selected_year, state.selected_month)
            if not rows:
                show_toast(f"该现金流类型下无明细凭证", "info")
                return
            # 显示明细弹窗
            with ui.dialog() as dlg, ui.card().classes("w-[600px] max-w-[95vw] max-h-[90vh] overflow-y-auto"):
                ui.label(f"📋 现金流量明细 — {cf_type}").classes("text-base font-bold mb-2")
                with ui.card_section().classes("max-h-[400px] overflow-y-auto"):
                    cols = [
                        {"name":"voucher_no","label":"凭证号","field":"voucher_no","align":"left"},
                        {"name":"date","label":"日期","field":"date","align":"center"},
                        {"name":"summary","label":"摘要","field":"summary","align":"left"},
                        {"name":"debit","label":"借方","field":"debit","align":"right","classes":"tabular-nums"},
                        {"name":"credit","label":"贷方","field":"credit","align":"right","classes":"tabular-nums"},
                    ]
                    drill_rows = [
                        {**r, "_row_id": f"{r.get('voucher_no', '')}_{idx}"}
                        for idx, r in enumerate(rows)
                    ]
                    ui.table(columns=cols, rows=drill_rows, row_key="_row_id",
                             pagination={"rowsPerPage": 10}).classes("w-full text-sm")
                ui.button("关闭", on_click=dlg.close).classes("mt-2")
            dlg.open()

        tbl.on("drill", _on_drill)

    # ── 追溯按钮 ──
    with ui.row().classes("w-full gap-2 mt-3 justify-end"):
        ui.button("查看科目余额表", icon="grid_on",
                  on_click=lambda: navigate("trial_balance")).props("flat dense")
