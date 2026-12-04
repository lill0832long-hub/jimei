"""报表服务层 — 使用 Repository 模式"""
from app.services._utils import run_async, to_dict
from app.services._cache import (
    begin_cache_read,
    can_use_cache,
    get_ledger_cached,
    run_async_write,
    set_ledger_cached,
)
from app.repository import (
    cash_flow_repository as _cf_repo_mod,
    dashboard_repository as _dash_repo_mod,
    report_repository as _report_repo_mod,
)
from app.repository.report_repository import ReportRepository
from app.repository.cash_flow_repository import CashFlowRepository
from app.repository.dashboard_repository import DashboardRepository
from .budget_service import BudgetService
from .invoice_service import InvoiceService

_report_repo = ReportRepository()
_cash_flow_repo = CashFlowRepository()
_dashboard_repo = DashboardRepository()
_REPORT_MODS = (_report_repo_mod,)
_CF_MODS = (_cf_repo_mod,)
_CHART_MODS = (_report_repo_mod, _cf_repo_mod)
_DASH_MODS = (_dash_repo_mod, _report_repo_mod)


class ReportService:
    """报表生成"""

    # ── 科目余额表 ──
    @staticmethod
    def get_account_balances(ledger_id, year, month):
        """查询指定账套与会计期间的科目余额表（试算平衡）明细（按账套严格隔离缓存）。"""
        key = (int(year), int(month))
        hit, val = get_ledger_cached(ledger_id, "account_balances", key, repo_modules=_REPORT_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        res = to_dict(run_async(_report_repo.get_account_balances(ledger_id, year, month)))
        set_ledger_cached(ledger_id, "account_balances", key, res, repo_modules=_REPORT_MODS, read_token=read_token)
        return res

    # ── 资产负债表 ──
    @staticmethod
    def get_balance_sheet(ledger_id, year, month):
        """计算并返回指定账套与会计期间的资产负债表结构化数据（按账套严格隔离缓存）。"""
        key = (int(year), int(month))
        hit, val = get_ledger_cached(ledger_id, "balance_sheet", key, repo_modules=_REPORT_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        res = run_async(_report_repo.get_balance_sheet_data(ledger_id, year, month))
        set_ledger_cached(ledger_id, "balance_sheet", key, res, repo_modules=_REPORT_MODS, read_token=read_token)
        return res

    # ── 利润表 ──
    @staticmethod
    def get_income_statement(ledger_id, year, month):
        """计算并返回指定账套与会计期间的利润表（本月及本年累计）数据（按账套严格隔离缓存）。"""
        key = (int(year), int(month))
        hit, val = get_ledger_cached(ledger_id, "income_statement", key, repo_modules=_REPORT_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        res = run_async(_report_repo.get_income_statement_data(ledger_id, year, month))
        set_ledger_cached(ledger_id, "income_statement", key, res, repo_modules=_REPORT_MODS, read_token=read_token)
        return res

    # ── 现金流 ──
    @staticmethod
    def get_cash_flow_statement(ledger_id, year, month, method="direct"):
        """按直接法或间接法生成指定账套与期间的现金流量表数据（按账套严格隔离缓存）。"""
        key = (int(year), int(month), str(method or "direct"))
        hit, val = get_ledger_cached(ledger_id, "cash_flow_stmt", key, repo_modules=_CF_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        res = run_async(_cash_flow_repo.get_cash_flow_statement(ledger_id, year, month, method=method))
        set_ledger_cached(ledger_id, "cash_flow_stmt", key, res, repo_modules=_CF_MODS, read_token=read_token)
        return res

    @staticmethod
    def get_cash_flow_categories(ledger_id):
        """获取指定账套配置的现金流量分类目录。"""
        hit, val = get_ledger_cached(ledger_id, "cash_flow_cats", (), repo_modules=_CF_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        res = run_async(_cash_flow_repo.get_cash_flow_categories(ledger_id))
        set_ledger_cached(ledger_id, "cash_flow_cats", (), res, repo_modules=_CF_MODS, read_token=read_token)
        return res

    @staticmethod
    def add_cash_flow_category(ledger_id, code, name, flow_type):
        """为指定账套新增自定义现金流量表分类项目并精准失效该账套缓存。"""
        return run_async_write(
            _cash_flow_repo.add_cash_flow_category(ledger_id, code, name, flow_type),
            ledger_id=ledger_id,
        )

    @staticmethod
    def init_cash_flow_categories(ledger_id):
        """为指定账套初始化标准经营/投资/筹资三类现金流量分类并精准失效该账套缓存。"""
        return run_async_write(
            _cash_flow_repo.init_cash_flow_categories(ledger_id),
            ledger_id=ledger_id,
        )

    @staticmethod
    def get_cash_flow_detail(ledger_id, cf_type, year, month):
        """查询指定现金流大类在当期的逐笔资金流入流出明细。"""
        return run_async(_cash_flow_repo.get_cash_flow_detail(ledger_id, cf_type, year, month))

    # ── 期间对比 ──
    @staticmethod
    def get_period_compare_income(ledger_id, year, month, months=3):
        """生成最近多期的利润表横向期间对比分析数据（单会话批量计算 + 按账套隔离缓存）。"""
        from app.utils.period import generate_periods
        count = max(2, min(24, int(months or 3)))
        key = (int(year), int(month), count)
        hit, val = get_ledger_cached(ledger_id, "compare_income", key, repo_modules=_DASH_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        periods = generate_periods(year, month, count)
        res = run_async(_dashboard_repo.get_period_compare_income(ledger_id, periods))
        set_ledger_cached(ledger_id, "compare_income", key, res, repo_modules=_DASH_MODS, read_token=read_token)
        return res

    @staticmethod
    def get_period_compare_balance(ledger_id, year, month, months=3):
        """生成最近多期的资产负债表横向期间对比分析数据（单会话批量计算 + 按账套隔离缓存）。"""
        from app.utils.period import generate_periods
        count = max(2, min(24, int(months or 3)))
        key = (int(year), int(month), count)
        hit, val = get_ledger_cached(ledger_id, "compare_balance", key, repo_modules=_DASH_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        periods = generate_periods(year, month, count)
        res = run_async(_dashboard_repo.get_period_compare_balance(ledger_id, periods))
        set_ledger_cached(ledger_id, "compare_balance", key, res, repo_modules=_DASH_MODS, read_token=read_token)
        return res

    # ── Dashboard 指标 ──
    @staticmethod
    def get_dashboard_kpi(ledger_id, year, month):
        """计算仪表盘核心财务 KPI（复用年度账务快照并按账套严格隔离缓存）。"""
        key = (int(year), int(month))
        hit, val = get_ledger_cached(ledger_id, "dashboard_kpi", key, repo_modules=_DASH_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        if can_use_cache(_dash_repo_mod, _report_repo_mod):
            res = run_async(_report_repo.get_dashboard_kpi_fast(ledger_id, year, month))
        else:
            res = run_async(_dashboard_repo.get_dashboard_kpi(ledger_id, year, month))
        set_ledger_cached(ledger_id, "dashboard_kpi", key, res, repo_modules=_DASH_MODS, read_token=read_token)
        return res

    @staticmethod
    def get_monthly_trend(ledger_id, months=6):
        """查询最近 N 个月的月度营收、费用与净利润趋势序列（按账套严格隔离缓存）。"""
        key = (int(months or 6),)
        hit, val = get_ledger_cached(ledger_id, "monthly_trend", key, repo_modules=_REPORT_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        res = to_dict(run_async(_report_repo.get_monthly_trend(ledger_id, months=months)))
        set_ledger_cached(ledger_id, "monthly_trend", key, res, repo_modules=_REPORT_MODS, read_token=read_token)
        return res

    @staticmethod
    def get_chart_series(ledger_id, periods):
        """按指定会计期间列表批量生成经营分析图表数据序列（按账套严格隔离缓存）。"""
        norm_periods = tuple((int(y), int(m)) for y, m in (periods or ()))
        hit, val = get_ledger_cached(ledger_id, "chart_series", norm_periods, repo_modules=_CHART_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        res = run_async(_report_repo.get_chart_series(ledger_id, list(norm_periods)))
        set_ledger_cached(ledger_id, "chart_series", norm_periods, res, repo_modules=_CHART_MODS, read_token=read_token)
        return res

    @staticmethod
    def get_income_structure(ledger_id, year, month):
        """计算指定期间各收入与费用科目的构成分布（按账套严格隔离缓存）。"""
        key = (int(year), int(month))
        hit, val = get_ledger_cached(ledger_id, "income_structure", key, repo_modules=_REPORT_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        res = run_async(_report_repo.get_income_structure(ledger_id, year, month))
        set_ledger_cached(ledger_id, "income_structure", key, res, repo_modules=_REPORT_MODS, read_token=read_token)
        return res

    @staticmethod
    def get_expense_breakdown(ledger_id, year, month):
        """计算指定期间各项费用科目的支出构成明细（按账套严格隔离缓存）。"""
        key = (int(year), int(month))
        hit, val = get_ledger_cached(ledger_id, "expense_breakdown", key, repo_modules=(_dash_repo_mod,))
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        res = run_async(_dashboard_repo.get_expense_breakdown(ledger_id, year, month))
        set_ledger_cached(ledger_id, "expense_breakdown", key, res, repo_modules=(_dash_repo_mod,), read_token=read_token)
        return res

    # ── 预算汇总（委托给 BudgetService） ──
    @staticmethod
    def get_budgets(ledger_id, year=None):
        """代理查询指定账套的预算编制记录列表。"""
        return BudgetService.get_all(ledger_id, year)

    @staticmethod
    def set_budget(ledger_id, account_code, year, month, amount):
        """代理设置指定科目与会计期间的预算控制额度。"""
        return BudgetService.set(ledger_id, account_code, None, year, month, amount)

    @staticmethod
    def get_budget_execution(ledger_id, year, month):
        """代理查询指定期间的预算执行对比数据。"""
        return BudgetService.get_execution(ledger_id, year, month)

    @staticmethod
    def get_budget_summary(ledger_id, year):
        """代理查询指定年度的预算汇总概览。"""
        return BudgetService.get_summary(ledger_id, year)

    # ── 发票（兼容旧调用，业务逻辑统一收敛到 InvoiceService）──
    @staticmethod
    def get_invoices(ledger_id, **kwargs):
        """代理查询指定账套的发票台账记录。"""
        return InvoiceService.get_all(ledger_id, **kwargs)

    @staticmethod
    def add_invoice(ledger_id, invoice_type=None, invoice_no=None, **kwargs):
        """代理登记新的进项或销项发票记录。"""
        return InvoiceService.create(
            ledger_id,
            invoice_type=invoice_type,
            invoice_no=invoice_no,
            **kwargs,
        )

    @staticmethod
    def link_invoice_voucher(ledger_id, invoice_id, voucher_no):
        """代理建立发票与记账凭证的关联关系。"""
        return InvoiceService.link_voucher(ledger_id, invoice_id, voucher_no)

    @staticmethod
    def get_invoice_vouchers(ledger_id, invoice_id):
        """代理查询单张发票已关联的凭证列表。"""
        return InvoiceService.get_vouchers(ledger_id, invoice_id)

    @staticmethod
    def get_invoice_summary(ledger_id, year=None, month=None):
        """代理汇总指定期间的进销项发票金额与税额。"""
        return InvoiceService.get_summary(ledger_id, year=year, month=month)

    @staticmethod
    def ocr_recognize_invoice(file_path):
        # NOTE: involves file processing + OCR, keep old implementation for now
        """调用底层发票识别模块解析发票图片或 PDF 关键字段。"""
        from database.invoice import ocr_recognize_invoice
        return ocr_recognize_invoice(file_path)

    # ── CSV/PDF 导出 ──
    # Data fetching uses async repository; file generation (reportlab/openpyxl/csv) stays sync.
    @staticmethod
    def export_balance_sheet_csv(ledger_id, year, month, filepath):
        """将指定期间资产负债表导出为 UTF-8 编码 CSV 文件。"""
        import csv
        bs = run_async(_report_repo.get_balance_sheet_data(ledger_id, year, month))
        with open(filepath, 'w', newline='', encoding='utf-8-sig') as f:
            writer = csv.writer(f)
            writer.writerow([f'资产负债表', f'编制日期: {bs["date"]}'])
            writer.writerow([])
            writer.writerow(['资产', '期末数', '年初数', '', '负债和所有者权益', '期末数', '年初数'])
            asset_rows = [(item['name'], item['end'], item['open']) for item in bs['assets']]
            liab_eq_rows = [(item['name'], item['end'], item['open']) for item in bs['liabilities']]
            liab_eq_rows += [(item['name'], item['end'], item['open']) for item in bs['equity']]
            max_rows = max(len(asset_rows), len(liab_eq_rows))
            for i in range(max_rows):
                row = [''] * 7
                if i < len(asset_rows):
                    row[0] = asset_rows[i][0]
                    row[1] = asset_rows[i][1] if asset_rows[i][1] != 0 else ''
                    row[2] = asset_rows[i][2] if asset_rows[i][2] != 0 else ''
                if i < len(liab_eq_rows):
                    row[4] = liab_eq_rows[i][0]
                    row[5] = liab_eq_rows[i][1] if liab_eq_rows[i][1] != 0 else ''
                    row[6] = liab_eq_rows[i][2] if liab_eq_rows[i][2] != 0 else ''
                writer.writerow(row)
        return True

    @staticmethod
    def export_income_statement_csv(ledger_id, year, month, filepath):
        """将指定期间利润表导出为 UTF-8 编码 CSV 文件。"""
        import csv
        inc = run_async(_report_repo.get_income_statement_data(ledger_id, year, month))
        with open(filepath, 'w', newline='', encoding='utf-8-sig') as f:
            writer = csv.writer(f)
            writer.writerow([f'利润表', f'期间: {inc["date"]}'])
            writer.writerow([])
            writer.writerow(['项目', '行次', '本年累计', '本月金额'])
            line_no = 0
            for r in inc['rows']:
                t = r['type']
                if t in ('revenue_header', 'expense_header'):
                    line_no += 1
                    ytd_val = round(r['ytd'], 2) if r['ytd'] is not None and r['ytd'] != 0 else ''
                    month_val = round(r['month'], 2) if r['month'] is not None and r['month'] != 0 else ''
                    writer.writerow([r['name'], line_no, ytd_val, month_val])
                elif t in ('revenue_item', 'expense_item'):
                    ytd_val = round(r['ytd'], 2) if r['ytd'] is not None and r['ytd'] != 0 else ''
                    month_val = round(r['month'], 2) if r['month'] is not None and r['month'] != 0 else ''
                    indent = '  ' if r.get('level', 1) > 1 else ''
                    writer.writerow([indent + r['name'], '', ytd_val, month_val])
                elif t in ('subtotal', 'total'):
                    line_no += 1
                    ytd_val = round(r['ytd'], 2) if r['ytd'] is not None and r['ytd'] != 0 else ''
                    month_val = round(r['month'], 2) if r['month'] is not None and r['month'] != 0 else ''
                    writer.writerow([r['name'], line_no, ytd_val, month_val])
        return True

    @staticmethod
    def export_account_balances_csv(ledger_id, year, month, filepath):
        """将指定期间科目余额表导出为 UTF-8 编码 CSV 文件。"""
        import csv
        balances = run_async(_report_repo.get_account_balances(ledger_id, year, month))
        with open(filepath, 'w', newline='', encoding='utf-8-sig') as f:
            writer = csv.writer(f)
            writer.writerow(['科目余额表', f'{year}-{month:02d}'])
            writer.writerow([])
            writer.writerow(['科目编码', '科目名称', '期初借方', '期初贷方', '本期借方', '本期贷方', '累计借方', '累计贷方', '期末借方', '期末贷方'])
            for b in balances:
                def fmt(v):
                    """将非零金额保留两位小数，零值格式化为空字符串以保持报表整洁。"""
                    return round(v, 2) if v else ''
                opening_dr = max(b['opening_balance'], 0) if b['opening_balance'] else 0
                opening_cr = max(-(b['opening_balance'] or 0), 0)
                closing_dr = max(b['closing_balance'], 0) if b['closing_balance'] else 0
                closing_cr = max(-(b['closing_balance'] or 0), 0)
                writer.writerow([b['account_code'], b['account_name'],
                                 fmt(opening_dr), fmt(opening_cr),
                                 fmt(b['period_debit']), fmt(b['period_credit']),
                                 fmt(b['ytd_debit']), fmt(b['ytd_credit']),
                                 fmt(closing_dr), fmt(closing_cr)])
        return len(balances)

    @staticmethod
    def export_vouchers_csv(ledger_id, year, month, filepath):
        """将指定期间记账凭证明细导出为 UTF-8 编码 CSV 文件。"""
        import csv
        vouchers = run_async(_report_repo.get_vouchers_for_export(ledger_id, year, month, limit=10000))
        with open(filepath, 'w', newline='', encoding='utf-8-sig') as f:
            writer = csv.writer(f)
            writer.writerow(['凭证号', '日期', '摘要', '科目代码', '科目名称', '借方', '贷方', '状态'])
            for v in vouchers:
                status_label = {'draft': '草稿', 'posted': '已过账', 'reversed': '已冲销'}.get(v['status'], v['status'])
                for e in v.get('entries', []):
                    writer.writerow([v['voucher_no'], v['date'], v['description'],
                                     e['account_code'], e['account_name'],
                                     e['debit'] or '', e['credit'] or '', status_label])
        return len(vouchers)

    @staticmethod
    def export_balance_sheet_pdf(ledger_id, year, month, filepath):
        """使用仓库内嵌商用合规开源中文字体（LXGWNeoXiHeiPlus.ttf，子集嵌入）将资产负债表导出为 PDF 文件。"""
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.units import mm
        from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
        from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
        from datetime import datetime
        from app.utils.pdf import resolve_commercial_safe_cjk_font

        bs = run_async(_report_repo.get_balance_sheet_data(ledger_id, year, month))
        ledger_info = run_async(_report_repo.get_ledger_info(ledger_id))
        company = ledger_info.get("company", "")

        cjk_font = resolve_commercial_safe_cjk_font()

        doc = SimpleDocTemplate(filepath, pagesize=A4,
                                leftMargin=15*mm, rightMargin=15*mm,
                                topMargin=15*mm, bottomMargin=15*mm)
        styles = getSampleStyleSheet()
        title_style = ParagraphStyle('Title', parent=styles['Title'], fontName=cjk_font, fontSize=16)
        normal_style = ParagraphStyle('Normal', parent=styles['Normal'], fontName=cjk_font, fontSize=9)
        bold_style = ParagraphStyle('Bold', parent=styles['Normal'], fontName=cjk_font, fontSize=9, bold=True)

        elements = []
        elements.append(Paragraph("资产负债表", title_style))
        elements.append(Paragraph(f"{company}  {bs['date']}", normal_style))
        elements.append(Spacer(1, 5*mm))

        header = ["资产", "期末数", "年初数", "", "负债和所有者权益", "期末数", "年初数"]
        data = [[Paragraph(h, bold_style) for h in header]]

        max_rows = max(len(bs["assets"]), len(bs["liabilities"]) + len(bs["equity"]))
        for i in range(max_rows):
            row = []
            if i < len(bs["assets"]):
                a = bs["assets"][i]
                indent = "&nbsp;&nbsp;" if a.get("level", 0) > 1 else ""
                name_style = bold_style if a.get("level", 0) == 0 else normal_style
                row.append(Paragraph(f"{indent}{a['name']}", name_style))
                end_v = f"{a.get('end', 0):,.2f}" if a.get('end') is not None else "-"
                open_v = f"{a.get('open', 0):,.2f}" if a.get('open') is not None else "-"
                row.append(Paragraph(end_v, normal_style))
                row.append(Paragraph(open_v, normal_style))
            else:
                row.extend(["", "", ""])
            row.append("")
            eq_items = bs["liabilities"] + bs["equity"]
            if i < len(eq_items):
                e = eq_items[i]
                indent = "&nbsp;&nbsp;" if e.get("level", 0) > 1 else ""
                name_style = bold_style if e.get("level", 0) == 0 else normal_style
                row.append(Paragraph(f"{indent}{e['name']}", name_style))
                end_v = f"{e.get('end', 0):,.2f}" if e.get('end') is not None else "-"
                open_v = f"{e.get('open', 0):,.2f}" if e.get('open') is not None else "-"
                row.append(Paragraph(end_v, normal_style))
                row.append(Paragraph(open_v, normal_style))
            else:
                row.extend(["", "", ""])
            data.append(row)

        total_row = [
            Paragraph("<b>资产总计</b>", bold_style),
            Paragraph(f"<b>{bs['total_assets']:,.2f}</b>", bold_style),
            "", "",
            Paragraph("<b>负债和所有者权益总计</b>", bold_style),
            Paragraph(f"<b>{bs['total_liab'] + bs['total_equity']:,.2f}</b>", bold_style),
            "",
        ]
        data.append(total_row)

        col_widths = [45*mm, 25*mm, 25*mm, 10*mm, 45*mm, 25*mm, 25*mm]
        table = Table(data, colWidths=col_widths, repeatRows=1)
        table.setStyle(TableStyle([
            ('FONTNAME', (0, 0), (-1, -1), cjk_font),
            ('FONTSIZE', (0, 0), (-1, -1), 8),
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1a3a5c')),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
            ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
            ('ALIGN', (0, 1), (0, -1), 'LEFT'),
            ('ALIGN', (4, 1), (4, -1), 'LEFT'),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('GRID', (0, 0), (-1, -1), 0.5, colors.grey),
            ('LINEABOVE', (0, -1), (-1, -1), 1.5, colors.black),
            ('LINEBEFORE', (3, 0), (3, -1), 1.5, colors.black),
            ('FONTNAME', (0, -1), (-1, -1), cjk_font),
        ]))
        elements.append(table)

        diff = abs(bs['total_assets'] - (bs['total_liab'] + bs['total_equity']))
        balance_text = f"平衡校验：{'平衡' if diff < 0.01 else f'差额 {diff:,.2f}'}"
        elements.append(Spacer(1, 5*mm))
        elements.append(Paragraph(balance_text, normal_style))
        elements.append(Spacer(1, 10*mm))
        elements.append(Paragraph(f"打印时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}    第 1 页", normal_style))
        doc.build(elements)

    @staticmethod
    def export_income_statement_pdf(ledger_id, year, month, filepath):
        """使用仓库内嵌商用合规开源中文字体（LXGWNeoXiHeiPlus.ttf，子集嵌入）将利润表导出为 PDF 文件。"""
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.units import mm
        from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
        from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
        from datetime import datetime
        from app.utils.pdf import resolve_commercial_safe_cjk_font

        inc = run_async(_report_repo.get_income_statement_data(ledger_id, year, month))
        ledger_info = run_async(_report_repo.get_ledger_info(ledger_id))
        company = ledger_info.get("company", "")

        cjk_font = resolve_commercial_safe_cjk_font()

        doc = SimpleDocTemplate(filepath, pagesize=A4,
                                leftMargin=15*mm, rightMargin=15*mm,
                                topMargin=15*mm, bottomMargin=15*mm)
        styles = getSampleStyleSheet()
        title_style = ParagraphStyle('Title', parent=styles['Title'], fontName=cjk_font, fontSize=16)
        normal_style = ParagraphStyle('Normal', parent=styles['Normal'], fontName=cjk_font, fontSize=9)
        bold_style = ParagraphStyle('Bold', parent=styles['Normal'], fontName=cjk_font, fontSize=9, bold=True)

        elements = []
        elements.append(Paragraph("利润表", title_style))
        elements.append(Paragraph(f"{company}  {inc['date']}", normal_style))
        elements.append(Spacer(1, 5*mm))

        header = ["项目", "行次", "本年累计金额", "本月金额"]
        data = [[Paragraph(h, bold_style) for h in header]]

        for r in inc["rows"]:
            indent = "&nbsp;&nbsp;" if r.get("level", 1) > 0 else ""
            name_style = bold_style if r.get("type") in ("header", "subtotal", "total") else normal_style
            name = f"{indent}{r['name']}"
            ytd_v = f"{r['ytd']:,.2f}" if r.get('ytd') is not None else ""
            month_v = f"{r['month']:,.2f}" if r.get('month') is not None else ""
            data.append([
                Paragraph(name, name_style),
                Paragraph(r.get("code", "") or "", normal_style),
                Paragraph(ytd_v, normal_style),
                Paragraph(month_v, normal_style),
            ])

        col_widths = [70*mm, 20*mm, 40*mm, 40*mm]
        table = Table(data, colWidths=col_widths, repeatRows=1)
        table.setStyle(TableStyle([
            ('FONTNAME', (0, 0), (-1, -1), cjk_font),
            ('FONTSIZE', (0, 0), (-1, -1), 8),
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1a3a5c')),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
            ('ALIGN', (0, 0), (0, -1), 'LEFT'),
            ('ALIGN', (1, 0), (-1, -1), 'RIGHT'),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('GRID', (0, 0), (-1, -1), 0.5, colors.grey),
            ('FONTNAME', (0, -1), (-1, -1), cjk_font),
        ]))
        elements.append(table)

        elements.append(Spacer(1, 10*mm))
        elements.append(Paragraph(f"打印时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}    第 1 页", normal_style))
        doc.build(elements)

    @staticmethod
    def export_account_balances_pdf(ledger_id, year, month, filepath):
        """使用仓库内嵌商用合规开源中文字体（LXGWNeoXiHeiPlus.ttf，子集嵌入）将科目余额表导出为 PDF 文件。"""
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.units import mm
        from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
        from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
        from datetime import datetime
        from app.utils.pdf import resolve_commercial_safe_cjk_font

        balances = run_async(_report_repo.get_account_balances(ledger_id, year, month))
        ledger_info = run_async(_report_repo.get_ledger_info(ledger_id))
        company = ledger_info.get("company", "")

        cjk_font = resolve_commercial_safe_cjk_font()

        doc = SimpleDocTemplate(filepath, pagesize=A4,
                                leftMargin=15*mm, rightMargin=15*mm,
                                topMargin=15*mm, bottomMargin=15*mm)
        styles = getSampleStyleSheet()
        title_style = ParagraphStyle('Title', parent=styles['Title'], fontName=cjk_font, fontSize=16)
        normal_style = ParagraphStyle('Normal', parent=styles['Normal'], fontName=cjk_font, fontSize=8)
        bold_style = ParagraphStyle('Bold', parent=styles['Normal'], fontName=cjk_font, fontSize=8, bold=True)

        elements = []
        elements.append(Paragraph("科目余额表", title_style))
        elements.append(Paragraph(f"{company}  {year}年{month}月", normal_style))
        elements.append(Spacer(1, 5*mm))

        header = ["科目代码", "科目名称", "期初借方", "期初贷方", "本期借方", "本期贷方", "期末借方", "期末贷方"]
        data = [[Paragraph(h, bold_style) for h in header]]

        for b in balances:
            indent = "&nbsp;&nbsp;" if b.get("level", 0) > 0 else ""
            name_style = bold_style if b.get("level", 0) == 0 else normal_style
            opening_dr = max(b.get('opening_balance', 0), 0) if b.get('opening_balance') else 0
            opening_cr = max(-(b.get('opening_balance') or 0), 0)
            closing_dr = max(b.get('closing_balance', 0), 0) if b.get('closing_balance') else 0
            closing_cr = max(-(b.get('closing_balance') or 0), 0)
            data.append([
                Paragraph(b["account_code"], normal_style),
                Paragraph(f"{indent}{b['account_name']}", name_style),
                Paragraph(f"{opening_dr:,.2f}" if opening_dr else "", normal_style),
                Paragraph(f"{opening_cr:,.2f}" if opening_cr else "", normal_style),
                Paragraph(f"{b.get('period_debit', 0):,.2f}" if b.get('period_debit') else "", normal_style),
                Paragraph(f"{b.get('period_credit', 0):,.2f}" if b.get('period_credit') else "", normal_style),
                Paragraph(f"{closing_dr:,.2f}" if closing_dr else "", normal_style),
                Paragraph(f"{closing_cr:,.2f}" if closing_cr else "", normal_style),
            ])

        col_widths = [20*mm, 35*mm, 22*mm, 22*mm, 22*mm, 22*mm, 22*mm, 22*mm]
        table = Table(data, colWidths=col_widths, repeatRows=1)
        table.setStyle(TableStyle([
            ('FONTNAME', (0, 0), (-1, -1), cjk_font),
            ('FONTSIZE', (0, 0), (-1, -1), 7),
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1a3a5c')),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
            ('ALIGN', (0, 0), (1, -1), 'LEFT'),
            ('ALIGN', (2, 0), (-1, -1), 'RIGHT'),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('GRID', (0, 0), (-1, -1), 0.5, colors.grey),
        ]))
        elements.append(table)

        elements.append(Spacer(1, 10*mm))
        elements.append(Paragraph(f"打印时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}    第 1 页", normal_style))
        doc.build(elements)

    @staticmethod
    def export_vouchers_pdf(ledger_id, year, month, filepath):
        """使用仓库内嵌商用合规开源中文字体（LXGWNeoXiHeiPlus.ttf，子集嵌入）将记账凭证汇总表导出为 PDF 文件。"""
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.units import mm
        from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
        from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
        from datetime import datetime
        from app.utils.pdf import resolve_commercial_safe_cjk_font

        cjk_font = resolve_commercial_safe_cjk_font()

        doc = SimpleDocTemplate(filepath, pagesize=A4,
                                leftMargin=15*mm, rightMargin=15*mm,
                                topMargin=15*mm, bottomMargin=15*mm)
        styles = getSampleStyleSheet()
        cn_style = ParagraphStyle('Chinese', parent=styles['Normal'], fontName=cjk_font, fontSize=9)
        cn_bold = ParagraphStyle('ChineseBold', parent=styles['Normal'], fontName=cjk_font, fontSize=10, leading=14)

        elements = []
        elements.append(Paragraph("凭证列表 - {}年{}月".format(year, month), cn_bold))
        elements.append(Spacer(1, 5*mm))

        vouchers = run_async(_report_repo.get_vouchers_for_export(ledger_id, year, month, limit=1000))
        for v in vouchers:
            elements.append(Paragraph(
                "凭证号：{}  日期：{}  {}".format(v["voucher_no"], v["date"], v["description"]),
                cn_style
            ))
            table_data = [["科目代码", "科目名称", "借方金额", "贷方金额"]]
            for row in v.get("entries", []):
                table_data.append([
                    row["account_code"], row["account_name"],
                    "{:,.2f}".format(row["debit"]) if row["debit"] else "",
                    "{:,.2f}".format(row["credit"]) if row["credit"] else "",
                ])
            table_data.append(["", "合计", "{:,.2f}".format(v["total_debit"]), "{:,.2f}".format(v["total_credit"])])
            t = Table(table_data, colWidths=[30*mm, 50*mm, 30*mm, 30*mm])
            t.setStyle(TableStyle([
                ('FONTNAME', (0, 0), (-1, -1), cjk_font),
                ('FONTSIZE', (0, 0), (-1, -1), 8),
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1a3a5c')),
                ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
                ('GRID', (0, 0), (-1, -1), 0.5, colors.grey),
                ('FONTNAME', (0, -1), (-1, -1), cjk_font),
            ]))
            elements.append(t)
            elements.append(Spacer(1, 3*mm))

        elements.append(Spacer(1, 10*mm))
        elements.append(Paragraph("打印时间：{}    第 1 页".format(datetime.now().strftime('%Y-%m-%d %H:%M')), cn_style))
        doc.build(elements)