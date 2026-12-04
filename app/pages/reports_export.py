"""报表导出 — 资产负债表与利润表 Excel/PDF 导出功能（商用合规字体 + 防公式注入）"""
import os
from datetime import datetime

from app.components.state import state
from app.components.ui_helpers import refresh_main, show_toast
from app.services import ReportService
from app.utils.pdf import build_pdf


def _sanitize_excel_cell(value):
    """转义以 =/+/-/@ 开头的字符串单元格，防止电子表格公式注入。"""
    if not isinstance(value, str):
        return value
    stripped = value.lstrip(" \t\r\n")
    if stripped and stripped[0] in ("=", "+", "-", "@"):
        return "'" + value
    return value


def _extract_balance_sheet_row(row: dict) -> tuple[str, str, float, float, float, str]:
    """标准化提取资产负债表行数据（兼容 `open` 与历史 `opening_balance` 字段名）。

    确保非零期初余额完整导出，并自动补算变动金额与变动比例。
    """
    code = str(row.get("code", "") or "")
    name = str(row.get("name", "") or "")
    raw_open = row.get("open")
    if raw_open is None:
        raw_open = row.get("opening_balance", 0)
    open_val = float(raw_open or 0)
    end_val = float(row.get("end", 0) or 0)

    raw_change = row.get("change")
    change_val = float(raw_change) if raw_change is not None else round(end_val - open_val, 2)

    raw_pct = row.get("change_pct")
    if raw_pct not in (None, ""):
        change_pct = str(raw_pct)
    elif abs(open_val) >= 0.005:
        change_pct = f"{(change_val / abs(open_val)) * 100:+.1f}%"
    elif abs(change_val) < 0.005:
        change_pct = "0.0%"
    else:
        change_pct = "新增"

    return code, name, open_val, end_val, change_val, change_pct


def _apply_default_workbook_font(wb, font_name: str = "LXGW Neo XiHei Plus", size: int = 10) -> None:
    """将工作簿默认 Normal 样式与基础字体索引统一切换为商用合规开源字体，清除默认 Calibri。"""
    from openpyxl.styles import Font

    if getattr(wb, "_fonts", None):
        wb._fonts[0] = Font(name=font_name, size=size)
    normal_style = getattr(wb, "_named_styles", None)
    if normal_style and "Normal" in normal_style:
        normal_style["Normal"].font = Font(name=font_name, size=size)


def _income_row_match_key(row: dict) -> tuple[str, str, str]:
    """构造利润表行唯一同比匹配键（有科目代码时按代码精准匹配，避免同名科目串值）。"""
    code = str(row.get("code", "") or "").strip()
    name = str(row.get("name", "") or "").strip()
    row_type = str(row.get("type", "") or row.get("category", "") or "").strip()
    if code:
        return ("code", code, "")
    return ("summary", row_type, name)


def _build_pdf(filepath, title, data, headers, row_fn):
    """委托公共商用合规 PDF 导出工具生成报表 PDF。"""
    build_pdf(filepath, title, data, headers, row_fn)


def _export_balance_sheet(filepath=None):
    """导出资产负债表为 Excel（.xlsx），支持外部测试传入目标文件路径。"""
    try:
        lid = state.selected_ledger_id
        if filepath:
            fpath = filepath
            os.makedirs(os.path.dirname(os.path.abspath(fpath)), exist_ok=True)
            fname = os.path.basename(fpath)
        else:
            export_dir = os.path.join(os.path.dirname(__file__), "exports")
            os.makedirs(export_dir, exist_ok=True)
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            fname = f"资产负债表_{state.selected_year}{state.selected_month:02d}_{ts}.xlsx"
            fpath = os.path.join(export_dir, fname)

        report = ReportService.get_balance_sheet(lid, state.selected_year, state.selected_month)
        if not report:
            show_toast("无资产负债表数据", "warning")
            return None

        import openpyxl
        from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

        wb = openpyxl.Workbook()
        _apply_default_workbook_font(wb)
        ws = wb.active
        ws.title = "资产负债表"
        headers = ["科目代码", "科目名称", "期初余额", "期末余额", "变动金额", "变动比例"]
        ws.append(headers)
        header_font = Font(name="LXGW Neo XiHei Plus", bold=True, color="FFFFFF", size=11)
        body_font = Font(name="LXGW Neo XiHei Plus", size=10)
        header_fill = PatternFill(start_color="C8102E", end_color="C8102E", fill_type="solid")
        thin = Side(style="thin", color="E5E7EB")
        border = Border(left=thin, right=thin, top=thin, bottom=thin)

        for cell in ws[1]:
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = Alignment(horizontal="center")

        # report 是字典，包含 assets / liabilities / equity 三个列表
        for section_key in ("assets", "liabilities", "equity"):
            for row in report.get(section_key, []):
                code, name, open_val, end_val, change_val, change_pct = _extract_balance_sheet_row(row)
                data_row = [
                    _sanitize_excel_cell(code),
                    _sanitize_excel_cell(name),
                    round(open_val, 2),
                    round(end_val, 2),
                    round(change_val, 2),
                    _sanitize_excel_cell(change_pct),
                ]
                ws.append(data_row)
                for idx, cell in enumerate(ws[ws.max_row], 1):
                    cell.font = body_font
                    cell.border = border
                    cell.alignment = Alignment(horizontal="right" if idx in (3, 4, 5) else "center")
                    if idx in (3, 4, 5):
                        cell.number_format = "#,##0.00"

        for col, width in zip("ABCDEF", [14, 24, 16, 16, 16, 12]):
            ws.column_dimensions[col].width = width
        wb.save(fpath)
        show_toast(f"✅ 资产负债表已导出 → {fname}", "success")
        refresh_main()
        return fpath
    except Exception as e:
        show_toast(f"❌ Excel导出失败: {e}", "error")
        return None


def _export_balance_sheet_pdf(filepath=None):
    """导出资产负债表为 PDF（使用内置商用合规开源中文字体）。"""
    try:
        lid = state.selected_ledger_id
        if filepath:
            fpath = filepath
            os.makedirs(os.path.dirname(os.path.abspath(fpath)), exist_ok=True)
            fname = os.path.basename(fpath)
        else:
            export_dir = os.path.join(os.path.dirname(__file__), "exports")
            os.makedirs(export_dir, exist_ok=True)
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            fname = f"资产负债表_{state.selected_year}{state.selected_month:02d}_{ts}.pdf"
            fpath = os.path.join(export_dir, fname)

        report = ReportService.get_balance_sheet(lid, state.selected_year, state.selected_month)
        if not report:
            show_toast("无资产负债表数据", "warning")
            return None

        pdf_data = []
        for section_key in ("assets", "liabilities", "equity"):
            pdf_data.extend(report.get(section_key, []))

        def _row_formatter(r):
            """将资产负债表单行数据格式化为 PDF 表格导出列数组。"""
            code, name, open_val, end_val, change_val, change_pct = _extract_balance_sheet_row(r)
            return [
                code,
                name,
                f"¥{open_val:,.2f}",
                f"¥{end_val:,.2f}",
                f"¥{change_val:,.2f}",
                change_pct,
            ]

        _build_pdf(
            fpath,
            f"资产负债表（{state.selected_year}年{state.selected_month:02d}月）",
            pdf_data,
            ["科目代码", "科目名称", "期初余额", "期末余额", "变动金额", "变动比例"],
            _row_formatter,
        )
        show_toast(f"✅ 资产负债表PDF已导出 → {fname}", "success")
        refresh_main()
        return fpath
    except Exception as e:
        show_toast(f"❌ PDF导出失败: {e}", "error")
        return None


def _export_income_statement(filepath=None):
    """导出利润表为 Excel（.xlsx），完整导出本年累计、本月金额及去年同期同比。"""
    try:
        lid = state.selected_ledger_id
        if filepath:
            fpath = filepath
            os.makedirs(os.path.dirname(os.path.abspath(fpath)), exist_ok=True)
            fname = os.path.basename(fpath)
        else:
            export_dir = os.path.join(os.path.dirname(__file__), "exports")
            os.makedirs(export_dir, exist_ok=True)
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            fname = f"利润表_{state.selected_year}{state.selected_month:02d}_{ts}.xlsx"
            fpath = os.path.join(export_dir, fname)

        report = ReportService.get_income_statement(lid, state.selected_year, state.selected_month)
        if not report:
            show_toast("无利润表数据", "warning")
            return None

        prev_report = ReportService.get_income_statement(lid, state.selected_year - 1, state.selected_month) or {}
        yoy_map = {_income_row_match_key(r): r.get("ytd") for r in prev_report.get("rows", [])}

        import openpyxl
        from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

        wb = openpyxl.Workbook()
        _apply_default_workbook_font(wb)
        ws = wb.active
        ws.title = "利润表"
        headers = ["科目代码", "项目名称", "类别", "本年累计", "本月金额", "去年同期", "同比变动"]
        ws.append(headers)
        header_font = Font(name="LXGW Neo XiHei Plus", bold=True, color="FFFFFF", size=11)
        body_font = Font(name="LXGW Neo XiHei Plus", size=10)
        header_fill = PatternFill(start_color="C8102E", end_color="C8102E", fill_type="solid")
        thin = Side(style="thin", color="E5E7EB")
        border = Border(left=thin, right=thin, top=thin, bottom=thin)

        for cell in ws[1]:
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = Alignment(horizontal="center")

        type_labels = {
            "header": "大类",
            "rev_item": "收入明细",
            "revenue_item": "收入明细",
            "revenue_header": "收入大类",
            "rev_total": "收入合计",
            "exp_item": "成本费用",
            "expense_item": "成本费用",
            "expense_header": "费用大类",
            "subtotal": "小计",
            "total": "合计",
        }
        for row in report.get("rows", []):
            name = str(row.get("name", "") or "")
            code = str(row.get("code", "") or "")
            row_type = row.get("type", "") or row.get("category", "")
            ytd_val = row.get("ytd")
            month_val = row.get("month")
            yoy_val = yoy_map.get(_income_row_match_key(row))
            if ytd_val is not None and yoy_val not in (None, 0):
                yoy_pct = f"{((float(ytd_val) - float(yoy_val)) / abs(float(yoy_val))) * 100:+.1f}%"
            else:
                yoy_pct = "—"

            data_row = [
                _sanitize_excel_cell(code),
                _sanitize_excel_cell(name),
                _sanitize_excel_cell(type_labels.get(row_type, str(row_type))),
                round(float(ytd_val), 2) if ytd_val is not None else "",
                round(float(month_val), 2) if month_val is not None else "",
                round(float(yoy_val), 2) if yoy_val is not None else "",
                _sanitize_excel_cell(yoy_pct),
            ]
            ws.append(data_row)
            for idx, cell in enumerate(ws[ws.max_row], 1):
                cell.font = body_font
                cell.border = border
                cell.alignment = Alignment(horizontal="right" if idx in (4, 5, 6) else "center")
                if idx in (4, 5, 6) and isinstance(cell.value, (int, float)):
                    cell.number_format = "#,##0.00"

        for col, width in zip("ABCDEFG", [12, 26, 12, 16, 16, 16, 12]):
            ws.column_dimensions[col].width = width
        wb.save(fpath)
        show_toast(f"✅ 利润表已导出 → {fname}", "success")
        refresh_main()
        return fpath
    except Exception as e:
        show_toast(f"❌ Excel导出失败: {e}", "error")
        return None
