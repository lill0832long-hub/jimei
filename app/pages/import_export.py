"""导入导出"""
import os, tempfile
from datetime import datetime
from nicegui import ui
from app.components.ui_components import EmptyState, SectionHeader
from app.components.state import state
from app.components.ui_helpers import show_toast, refresh_main, resolve_active_ledger_id, navigate
from app.services import AuthService, VoucherService, ReportService
from app.services.entitlement_service import EntitlementService
from app.utils.error_messages import friendly_error

def render_import():
    """渲染凭证批量导入页面，按 RBAC 与套餐有效期校验导入权限并支持模板下载与 Excel 上传导入。"""
    lid = resolve_active_ledger_id()
    if not lid:
        return
    if not AuthService.check_permission(state.current_user, "import_data", ledger_id=lid):
        with ui.card().classes("w-full"):
            EmptyState(
                icon="lock",
                message="当前角色无权批量导入凭证",
                hint="仅具备制单权限的会计、财务主管或全能企业主可使用批量导入功能，您可在「数据导出」页签导出财务数据",
            )
        return
    ent_summary = EntitlementService.get_entitlement_summary(state.current_user, ledger_id=lid)
    if ent_summary.get("is_readonly") and (state.current_user or {}).get("role") != "admin":
        def _go_billing_renew():
            """跳转至系统设置的套餐与卡密页签办理续费或卡密激活。"""
            hub_tabs = getattr(state, "_hub_tabs", None)
            if hub_tabs is None:
                state._hub_tabs = {}
                hub_tabs = state._hub_tabs
            hub_tabs["settings"] = "billing"
            navigate("settings")

        with ui.card().classes("w-full"):
            EmptyState(
                icon="lock_clock",
                message="当前企业套餐已到期（只读可导出模式）",
                hint="套餐到期后已暂停凭证批量导入与写入操作，您的全部历史账簿完整保留且随时可在「数据导出」页签导出；续费或输入激活卡密后立即恢复导入。",
                action=_go_billing_renew,
                action_label="前往套餐与卡密续费",
            )
        return
    with ui.element("div").classes("panel-grid-2"):
        # 左侧：上传 + 模板下载
        with ui.column().classes("gap-3"):
            with ui.card().classes("w-full"):
                with ui.card_section().classes("py-2 px-3"):
                    SectionHeader("上传 Excel 凭证文件", icon="file_upload")
                with ui.card_section().classes("py-1 px-3"):
                    ui.label("Excel 格式：日期 | 摘要 | 科目代码 | 科目名称 | 借方 | 贷方").classes("text-sm").style("color:var(--c-text-muted)")
                    ui.label("同一凭证的行保持相同日期+摘要，程序自动合并").classes("text-sm").style("color:var(--c-text-muted)")
                    ui.label("支持格式：.xlsx, .xls, .csv").classes("text-xs").style("color:var(--c-text-muted)")

                    upload = ui.upload(
                        on_upload=do_import,
                        auto_upload=True,
                        label="点击或拖拽上传 .xlsx / .xls / .csv 文件",
                        max_file_size=10*1024*1024,
                    ).props("accept=.xlsx,.xls,.csv").classes("w-full mt-2")

            with ui.card().classes("w-full"):
                with ui.card_section().classes("py-2 px-3"):
                    SectionHeader("Excel 模板", icon="table_chart")
                with ui.card_section().classes("py-1 px-3"):
                    ui.button("下载模板文件", icon="download", color="blue",
                              on_click=lambda: ui.download(_generate_template())).props("dense no-caps")

        # 右侧：导入结果
        with ui.column().classes("gap-3"):
            with ui.card().classes("w-full"):
                with ui.card_section().classes("py-2 px-3"):
                    SectionHeader("导入说明", icon="info")
                with ui.card_section().classes("py-1 px-3"):
                    with ui.column().classes("gap-1 text-sm").style("color:var(--c-text-secondary)"):
                        tips = [
                            "Excel 第一行为表头，从第二行开始填数据",
                            "同一凭证的多行分录保持相同「日期」和「摘要」",
                            "系统自动按日期+摘要合并生成分录",
                            "借贷不平的凭证会被跳过并提示",
                            "导入的凭证默认为草稿状态，请手动过账",
                        ]
                        for i, tip in enumerate(tips, 1):
                            with ui.row().classes("items-start gap-2"):
                                ui.label(f"{i}.").classes("font-mono text-xs w-4 text-right").style("color:var(--c-text-muted)")
                                ui.label(tip).classes("flex-grow text-sm")


_IMPORT_IN_FLIGHT: set = set()


def _get_export_dir() -> str:
    """获取位于系统临时目录的导出工作目录路径（严禁污染项目源码树）。"""
    return os.path.join(tempfile.gettempdir(), "nivo_exports")


async def do_import(upload_event):
    """异步读取上传的 Excel 文件并批量导入记账凭证数据（含权限校验、防连点与账套代数守卫）。"""
    lid = state.selected_ledger_id
    if not lid:
        show_toast("请先选择账套", "warning")
        return
    if not AuthService.check_permission(state.current_user, "import_data", ledger_id=lid):
        show_toast("当前角色无权批量导入凭证", "warning")
        return
    try:
        EntitlementService.assert_write_allowed(state.current_user, lid)
    except Exception as exc:
        show_toast(friendly_error(exc, "批量导入凭证"), "error")
        return
    snap_gen = getattr(state, "nav_generation", 0)
    if lid in _IMPORT_IN_FLIGHT:
        return
    _IMPORT_IN_FLIGHT.add(lid)
    tmp_path = None
    try:
        if hasattr(upload_event, "file") and upload_event.file is not None:
            raw_bytes = await upload_event.file.read()
            orig_name = getattr(upload_event.file, "name", "") or "import.xlsx"
        else:
            raw_bytes = upload_event.content.read()
            orig_name = getattr(upload_event.name, "") or "import.xlsx"
        if state.selected_ledger_id != lid or getattr(state, "nav_generation", 0) != snap_gen:
            return
        ext = os.path.splitext(orig_name)[1].lower()
        if ext not in (".xlsx", ".xls", ".csv"):
            show_toast("仅支持 .xlsx、.xls 或 .csv 文件", "warning")
            return
        tmp = tempfile.NamedTemporaryFile(suffix=ext, delete=False)
        tmp.write(raw_bytes)
        tmp.close()
        tmp_path = tmp.name
        result = VoucherService.import_from_excel(lid, tmp_path, actor=state.current_user)
        os.unlink(tmp_path)
        tmp_path = None

        # 增强结果展示：部分成功 + 错误详情弹窗
        imported = result.get("imported", 0)
        errors = result.get("errors", [])

        if imported > 0:
            state._dashboard_cache = None
            msg = f"成功导入 {imported} 张凭证"
            if errors:
                msg += f"（{len(errors)} 行有误）"
            show_toast(msg, "success" if not errors else "warning")
            if errors:
                with ui.dialog() as err_dlg, ui.card().classes("w-[500px] max-w-[95vw] max-h-[90vh] overflow-y-auto"):
                    with ui.row().classes("items-center gap-1.5 mb-2"):
                        ui.icon("warning_amber", color="warning", size="20px")
                        ui.label("导入错误详情").classes("text-base font-bold")
                    with ui.card_section().classes("max-h-[300px] overflow-y-auto"):
                        for err in errors[:20]:
                            ui.label(str(err)).classes("text-sm").style("color:var(--c-danger)")
                    ui.button("关闭", on_click=err_dlg.close).classes("mt-2")
                err_dlg.open()
            refresh_main()
        elif errors:
            show_toast(f"导入失败：{errors[0]}", "error")
        else:
            show_toast("没有可导入的数据", "warning")
    except Exception as e:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        show_toast(friendly_error(e, "批量导入凭证"), "error")
    finally:
        _IMPORT_IN_FLIGHT.discard(lid)


def _generate_template():
    """生成 Excel 模板文件"""
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment
    from app.pages.reports_export import _apply_default_workbook_font

    wb = openpyxl.Workbook()
    _apply_default_workbook_font(wb)
    ws = wb.active
    ws.title = "凭证导入模板"

    headers = ["日期", "摘要", "科目代码", "科目名称", "借方金额", "贷方金额"]
    ws.append(headers)
    header_font = Font(name="LXGW Neo XiHei Plus", bold=True, color="FFFFFF")
    body_font = Font(name="LXGW Neo XiHei Plus", size=10)
    for cell in ws[1]:
        cell.font = header_font
        cell.fill = PatternFill(start_color="2196F3", end_color="2196F3", fill_type="solid")
        cell.alignment = Alignment(horizontal="center")

    # 示例数据
    examples = [
        ["2026-04-01", "收到投资款", "1002", "银行存款", 1000000, 0],
        ["2026-04-01", "收到投资款", "4001", "实收资本", 0, 1000000],
        ["2026-04-05", "购买办公用品", "6602", "管理费用", 5000, 0],
        ["2026-04-05", "购买办公用品", "1002", "银行存款", 0, 5000],
    ]
    for row in examples:
        ws.append(row)
        for cell in ws[ws.max_row]:
            cell.font = body_font

    ws.column_dimensions["A"].width = 12
    ws.column_dimensions["B"].width = 20
    ws.column_dimensions["C"].width = 12
    ws.column_dimensions["D"].width = 16
    ws.column_dimensions["E"].width = 12
    ws.column_dimensions["F"].width = 12

    tmp = tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False)
    wb.save(tmp.name)
    return tmp.name


_FORMULA_PREFIX_CHARS = ("=", "+", "-", "@", "\t", "\r")


def sanitize_spreadsheet_cell(value):
    """防范电子表格公式注入（DDE / CSV-XLSX Injection）：对以 =/+/-/@/Tab/CR 开头的文本单元格加前置单引号。"""
    if not isinstance(value, str):
        return value
    if not value:
        return value
    stripped = value.lstrip(" \t\r\n")
    if value[0] in _FORMULA_PREFIX_CHARS or (stripped and stripped[0] in ("=", "+", "-", "@")):
        return "'" + value
    return value


def render_export():
    """渲染数据导出工作台及最近导出文件列表。"""
    lid = resolve_active_ledger_id()
    if not lid:
        return
    export_dir = _get_export_dir()

    with ui.card().classes("w-full"):
        with ui.card_section().classes("py-2.5 px-4 border-b border-grey-2"):
            SectionHeader("数据导出", icon="file_download")

        with ui.card_section().classes("py-3 px-4"):
            with ui.element("div").classes("panel-grid-4"):
                for etype, title, desc, color in [
                    ("vouchers","📋 凭证列表","导出当月所有凭证","blue"),
                    ("balances","📊 科目余额表","导出科目余额表","green"),
                    ("balance_sheet","📗 资产负债表","导出资产负债表","purple"),
                    ("income_statement","📈 利润表","导出利润表","orange"),
                ]:
                    with ui.card():
                        with ui.card_section().classes("py-2 px-3"):
                            ui.label(title).classes("text-sm font-semibold")
                            ui.label(desc).classes("text-xs mt-0.5").style("color:var(--c-text-muted)")
                        with ui.card_section().classes("py-1.5 px-3"):
                            def _make_export_handler(t, btn_ref):
                                """为指定导出类型构造带按钮加载态保护的点击回调。"""
                                def _handler():
                                    """触发对应数据导出并在执行完毕后恢复按钮加载态。"""
                                    btn_ref.props("loading")
                                    try:
                                        _do_export_by_type(t)
                                    finally:
                                        btn_ref.props(remove="loading")
                                return _handler
                            btn = ui.button("导出 CSV", color=color, on_click=None).props("dense").classes("w-full")
                            btn.on_click(_make_export_handler(etype, btn))

        export_files = sorted(os.listdir(export_dir), reverse=True)[:10] if os.path.exists(export_dir) else []
        if export_files:
            with ui.card_section().classes("py-2 px-4 border-t border-grey-1"):
                ui.label("最近导出").classes("text-xs font-semibold uppercase tracking-wide mb-1").style("color:var(--c-text-muted)")
                for fname in export_files:
                    fpath = os.path.join(export_dir, fname)
                    size = os.path.getsize(fpath)
                    sz = f"{size/1024:.1f} KB" if size > 1024 else f"{size} B"
                    with ui.card_section().classes("py-1 px-4"):
                        with ui.row().classes("items-center gap-2 w-full"):
                            ui.icon("description", size="sm").style("color:var(--c-text-muted)")
                            ui.label(fname).classes("flex-grow text-sm truncate")
                            ui.label(sz).classes("text-xs tabular-nums").style("color:var(--c-text-muted)")
                            ui.button("下载", color="blue", on_click=lambda fp=fpath: ui.download(fp)).props("dense flat text-xs")
        else:
            with ui.card_section().classes("py-6 px-4"):
                ui.label("暂无导出文件").classes("text-sm text-center").style("color:var(--c-text-muted)")


def _do_export_by_type(export_type):
    """执行导出（文件落盘至系统临时目录，严禁污染项目源码树）。"""
    export_dir = _get_export_dir()
    os.makedirs(export_dir, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    lid = state.selected_ledger_id
    if export_type == "vouchers":
        fname = f"凭证列表_{state.selected_year}{state.selected_month:02d}_{ts}.csv"
        fpath = os.path.join(export_dir, fname)
        count = ReportService.export_vouchers_csv(lid, state.selected_year, state.selected_month, fpath)
        show_toast(f"✅ 已导出 {count} 条凭证 → {fname}", "success")
    elif export_type == "balances":
        fname = f"科目余额表_{state.selected_year}{state.selected_month:02d}_{ts}.csv"
        fpath = os.path.join(export_dir, fname)
        count = ReportService.export_account_balances_csv(lid, state.selected_year, state.selected_month, fpath)
        show_toast(f"✅ 已导出 {count} 个科目 → {fname}", "success")
    elif export_type == "balance_sheet":
        fname = f"资产负债表_{state.selected_year}{state.selected_month:02d}_{ts}.csv"
        fpath = os.path.join(export_dir, fname)
        ReportService.export_balance_sheet_csv(lid, state.selected_year, state.selected_month, fpath)
        show_toast(f"✅ 资产负债表已导出 → {fname}", "success")
    elif export_type == "income_statement":
        fname = f"利润表_{state.selected_year}{state.selected_month:02d}_{ts}.csv"
        fpath = os.path.join(export_dir, fname)
        ReportService.export_income_statement_csv(lid, state.selected_year, state.selected_month, fpath)
        show_toast(f"✅ 利润表已导出 → {fname}", "success")
    refresh_main()


# ===== 7. AI 助手 =====

