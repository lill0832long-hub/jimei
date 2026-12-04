"""底层数据库模块：财务报表核算与 PDF/CSV 导出域。"""

from datetime import datetime
from .connection import get_conn, transaction, DB_PATH

def get_balance_sheet(ledger_id, year, month) -> dict:
    """资产负债表 — 与 ReportRepository 完全对齐口径（支持子科目子树汇总、往来重分类、双准则权益与未结转损益）。"""
    from app.repository.cash_flow_repository import IS_CLOSING_VNO_SQL_COND
    from app.repository.report_repository import _AccountRec, _compute_balance_sheet_from_snapshot

    lid = int(ledger_id)
    yr = int(year)
    m_target = int(month)
    conn = get_conn()
    try:
        acc_rows = conn.execute(
            "SELECT code, name, category, sub_category, parent_code FROM accounts WHERE is_active = 1 ORDER BY code"
        ).fetchall()
        accounts = [
            _AccountRec(r["code"], r["name"], r["category"], r["sub_category"], r["parent_code"])
            for r in acc_rows
        ]
        acct_map = {a.code: a for a in accounts}
        children_by_parent = {}
        children_info_by_parent = {}
        for a in accounts:
            if a.parent_code:
                children_by_parent.setdefault(a.parent_code, []).append(a.code)
                children_info_by_parent.setdefault(a.parent_code, []).append({"code": a.code, "name": a.name})

        if not accounts:
            return {
                "date": f"{yr}-{m_target:02d}",
                "assets": [], "liabilities": [], "equity": [],
                "total_assets": 0, "total_liab": 0, "total_equity": 0,
            }

        ob_rows = conn.execute(
            "SELECT account_code, month, balance FROM opening_balances WHERE ledger_id = ? AND year = ?",
            (lid, yr),
        ).fetchall()
        ob_by_code = {}
        for r in ob_rows:
            ob_by_code.setdefault(r["account_code"], []).append((int(r["month"] or 0), float(r["balance"] or 0)))
        for entries in ob_by_code.values():
            entries.sort(key=lambda item: item[0], reverse=True)

        ystart = f"{yr:04d}-01-01"
        yend = f"{yr:04d}-12-31"
        agg_rows = conn.execute(
            f"""
            SELECT
                CAST(substr(v.date, 6, 2) AS INTEGER) AS m,
                je.account_code,
                CASE WHEN v.description IS NULL OR v.description NOT LIKE '%结转%' THEN 0 ELSE 1 END AS is_closing,
                CASE WHEN {IS_CLOSING_VNO_SQL_COND} THEN 1 ELSE 0 END AS is_close_vno,
                COALESCE(SUM(je.debit), 0) AS dr,
                COALESCE(SUM(je.credit), 0) AS cr
            FROM vouchers v
            JOIN journal_entries je ON je.voucher_id = v.id AND je.ledger_id = ?
            WHERE v.ledger_id = ?
              AND v.status = 'posted'
              AND v.date >= ?
              AND v.date <= ?
            GROUP BY m, je.account_code, is_closing, is_close_vno
            """,
            (lid, lid, ystart, yend),
        ).fetchall()
        monthly_rows = [
            (int(r[0] or 0), str(r[1]), int(r[2] or 0), int(r[3] or 0), float(r[4] or 0), float(r[5] or 0))
            for r in agg_rows
        ]
    finally:
        conn.close()

    snapshot = {
        "accounts": accounts,
        "acct_map": acct_map,
        "children_by_parent": children_by_parent,
        "children_info_by_parent": children_info_by_parent,
        "ob_by_code": ob_by_code,
        "monthly_rows": monthly_rows,
    }
    return _compute_balance_sheet_from_snapshot(snapshot, yr, m_target)

def get_income_statement(ledger_id, year, month) -> dict:
    """利润表 — 支持子项明细 + 本年累计/本月金额
    列：项目 | 行次 | 本年累计金额 | 本月金额
    """
    conn = get_conn()
    try:

        def _period_clause(table="v"):
            """构造利润表当月筛选 SQL 条件片段（排除期末结转凭证）。"""
            # 只排除结转类凭证，不过滤含"年月"的摘要（避免误杀正常凭证）
            return f"strftime('%Y', {table}.date) = ? AND CAST(strftime('%m', {table}.date) AS INTEGER) = ? AND ({table}.description IS NULL OR {table}.description NOT LIKE '%结转%')"

        def _ytd_clause(table="v"):
            """构造利润表本年累计筛选 SQL 条件片段（排除期末结转凭证）。"""
            return f"strftime('%Y', {table}.date) = ? AND CAST(strftime('%m', {table}.date) AS INTEGER) <= ? AND ({table}.description IS NULL OR {table}.description NOT LIKE '%结转%')"

        def _expense_month(code=None, sub=None):
            """统计指定费用科目或费用子类在当月的净发生额（借方减贷方）。"""
            where = "a.category = '费用' AND a.is_active = 1"
            params = []
            if code:
                where += " AND a.code = ?"
                params.append(code)
            if sub:
                where += " AND a.sub_category = ?"
                params.append(sub)
            p = [ledger_id, str(year), month] + params
            row = conn.execute(f"""
                SELECT COALESCE(SUM(je.debit) - SUM(je.credit), 0) AS amt
                FROM accounts a
                LEFT JOIN journal_entries je ON je.account_code = a.code AND je.ledger_id = ?
                INNER JOIN vouchers v ON je.voucher_id = v.id AND v.status = 'posted' AND {_period_clause()}
                WHERE {where}
            """, p).fetchone()
            return round(row["amt"], 2) if row else 0

        def _expense_ytd(code=None, sub=None):
            """统计指定费用科目或费用子类截至当期的本年累计净发生额。"""
            where = "a.category = '费用' AND a.is_active = 1"
            params = []
            if code:
                where += " AND a.code = ?"
                params.append(code)
            if sub:
                where += " AND a.sub_category = ?"
                params.append(sub)
            p = [ledger_id, str(year), month] + params
            row = conn.execute(f"""
                SELECT COALESCE(SUM(je.debit) - SUM(je.credit), 0) AS amt
                FROM accounts a
                LEFT JOIN journal_entries je ON je.account_code = a.code AND je.ledger_id = ?
                INNER JOIN vouchers v ON je.voucher_id = v.id AND v.status = 'posted' AND {_ytd_clause()}
                WHERE {where}
            """, p).fetchone()
            return round(row["amt"], 2) if row else 0

        def _revenue_month(code=None, sub=None):
            """统计指定收入科目或收入子类在当月的净发生额（贷方减借方）。"""
            where = "a.category = '收入' AND a.is_active = 1"
            params = []
            if code:
                where += " AND a.code = ?"
                params.append(code)
            if sub:
                where += " AND a.sub_category = ?"
                params.append(sub)
            p = [ledger_id, str(year), month] + params
            row = conn.execute(f"""
                SELECT COALESCE(SUM(je.credit) - SUM(je.debit), 0) AS amt
                FROM accounts a
                LEFT JOIN journal_entries je ON je.account_code = a.code AND je.ledger_id = ?
                INNER JOIN vouchers v ON je.voucher_id = v.id AND v.status = 'posted' AND {_period_clause()}
                WHERE {where}
            """, p).fetchone()
            return round(row["amt"], 2) if row else 0

        def _revenue_ytd(code=None, sub=None):
            """统计指定收入科目或收入子类截至当期的本年累计净发生额。"""
            where = "a.category = '收入' AND a.is_active = 1"
            params = []
            if code:
                where += " AND a.code = ?"
                params.append(code)
            if sub:
                where += " AND a.sub_category = ?"
                params.append(sub)
            p = [ledger_id, str(year), month] + params
            row = conn.execute(f"""
                SELECT COALESCE(SUM(je.credit) - SUM(je.debit), 0) AS amt
                FROM accounts a
                LEFT JOIN journal_entries je ON je.account_code = a.code AND je.ledger_id = ?
                INNER JOIN vouchers v ON je.voucher_id = v.id AND v.status = 'posted' AND {_ytd_clause()}
                WHERE {where}
            """, p).fetchone()
            return round(row["amt"], 2) if row else 0

        def _child_accounts(parent_code):
            """查询指定父级科目编码下的全部启用明细子科目列表。"""
            if not parent_code:
                return []
            rows = conn.execute(
                "SELECT code, name FROM accounts WHERE parent_code = ? AND is_active = 1 ORDER BY code",
                (parent_code,)
            ).fetchall()
            return [dict(r) for r in rows]

        rows = []

        # 一、营业收入
        rows.append({"name": "一、营业收入", "code": "", "level": 0, "month": None, "ytd": None, "type": "header"})
        rev_codes = conn.execute(
            "SELECT code, name FROM accounts WHERE category='收入' AND sub_category='营业收入' AND parent_code IS NULL AND is_active=1 ORDER BY code"
        ).fetchall()
        total_rev_month = 0
        total_rev_ytd = 0
        for r in rev_codes:
            children = _child_accounts(r["code"])
            # 先查父科目本身的数据（即使有子科目，父科目也可能有直接凭证）
            m_parent = _revenue_month(code=r["code"])
            y_parent = _revenue_ytd(code=r["code"])
            if m_parent or y_parent:
                rows.append({"name": r["name"], "code": r["code"], "level": 1, "month": m_parent, "ytd": y_parent, "type": "revenue_item"})
                total_rev_month += m_parent
                total_rev_ytd += y_parent
            # 再查子科目
            if children:
                for ch in children:
                    m = _revenue_month(code=ch["code"])
                    y = _revenue_ytd(code=ch["code"])
                    if m or y:
                        rows.append({"name": ch["name"], "code": ch["code"], "level": 2, "month": m, "ytd": y, "type": "revenue_item"})
                        total_rev_month += m
                        total_rev_ytd += y
        rows.append({"name": "营业收入合计", "code": "", "level": 0, "month": total_rev_month, "ytd": total_rev_ytd, "type": "rev_total"})

        # 减：营业成本
        cogs_month = _expense_month(code="6401")
        cogs_ytd = _expense_ytd(code="6401")
        cogs_children = _child_accounts("6401")
        for ch in cogs_children:
            m = _expense_month(code=ch["code"])
            y = _expense_ytd(code=ch["code"])
            if m or y:
                rows.append({"name": ch["name"], "code": ch["code"], "level": 2, "month": m, "ytd": y, "type": "expense_item"})
        rows.append({"name": "减：营业成本", "code": "", "level": 0, "month": cogs_month, "ytd": cogs_ytd, "type": "expense_header"})

        # 税金及附加（含子项）
        tax_month = _expense_month(code="6403")
        tax_ytd = _expense_ytd(code="6403")
        rows.append({"name": "税金及附加", "code": "6403", "level": 0, "month": tax_month, "ytd": tax_ytd, "type": "expense_header"})
        for ch in _child_accounts("6403"):
            m = _expense_month(code=ch["code"])
            y = _expense_ytd(code=ch["code"])
            if m or y:
                rows.append({"name": ch["name"], "code": ch["code"], "level": 2, "month": m, "ytd": y, "type": "expense_item"})

        # 销售费用（含子项）
        sfa_month = _expense_month(code="6601")
        sfa_ytd = _expense_ytd(code="6601")
        rows.append({"name": "销售费用", "code": "6601", "level": 0, "month": sfa_month, "ytd": sfa_ytd, "type": "expense_header"})
        for ch in _child_accounts("6601"):
            m = _expense_month(code=ch["code"])
            y = _expense_ytd(code=ch["code"])
            if m or y:
                rows.append({"name": ch["name"], "code": ch["code"], "level": 2, "month": m, "ytd": y, "type": "expense_item"})

        # 管理费用（含子项）
        ma_month = _expense_month(code="6602")
        ma_ytd = _expense_ytd(code="6602")
        rows.append({"name": "管理费用", "code": "6602", "level": 0, "month": ma_month, "ytd": ma_ytd, "type": "expense_header"})
        for ch in _child_accounts("6602"):
            m = _expense_month(code=ch["code"])
            y = _expense_ytd(code=ch["code"])
            if m or y:
                rows.append({"name": ch["name"], "code": ch["code"], "level": 2, "month": m, "ytd": y, "type": "expense_item"})

        # 研发费用（5001研发支出转入）
        rd_month = _expense_month(code="5001")
        rd_ytd = _expense_ytd(code="5001")
        rows.append({"name": "研发费用", "code": "5001", "level": 0, "month": rd_month, "ytd": rd_ytd, "type": "expense_header"})

        # 财务费用（含子项）
        fa_month = _expense_month(code="6603")
        fa_ytd = _expense_ytd(code="6603")
        rows.append({"name": "财务费用", "code": "6603", "level": 0, "month": fa_month, "ytd": fa_ytd, "type": "expense_header"})
        for ch in _child_accounts("6603"):
            m = _expense_month(code=ch["code"])
            y = _expense_ytd(code=ch["code"])
            if m or y:
                rows.append({"name": ch["name"], "code": ch["code"], "level": 2, "month": m, "ytd": y, "type": "expense_item"})

        # 加：投资收益
        inv_month = _revenue_month(code="6111")
        inv_ytd = _revenue_ytd(code="6111")
        rows.append({"name": "加：投资收益", "code": "6111", "level": 1, "month": inv_month, "ytd": inv_ytd, "type": "revenue_item"})

        # 加：公允价值变动收益
        fv_month = _revenue_month(code="6101")
        fv_ytd = _revenue_ytd(code="6101")
        rows.append({"name": "加：公允价值变动收益", "code": "6101", "level": 1, "month": fv_month, "ytd": fv_ytd, "type": "revenue_item"})

        # 加：其他收益（营业外收入中的政府补助等）
        # 暂从6301营业外收入中拆分
        oth_rev_month = 0  # 暂缺独立科目，后续可增设6311
        oth_rev_ytd = 0
        rows.append({"name": "加：其他收益", "code": "", "level": 1, "month": oth_rev_month, "ytd": oth_rev_ytd, "type": "revenue_item"})

        # 减：信用减值损失
        cl_month = _expense_month(code="6702")
        cl_ytd = _expense_ytd(code="6702")
        rows.append({"name": "减：信用减值损失", "code": "6702", "level": 0, "month": cl_month, "ytd": cl_ytd, "type": "expense_header"})

        # 减：资产减值损失
        imp_month = _expense_month(code="6701")
        imp_ytd = _expense_ytd(code="6701")
        rows.append({"name": "减：资产减值损失", "code": "6701", "level": 0, "month": imp_month, "ytd": imp_ytd, "type": "expense_header"})

        # 加：资产处置收益（暂缺独立科目6001）
        dp_month = 0
        dp_ytd = 0
        rows.append({"name": "加：资产处置收益", "code": "", "level": 1, "month": dp_month, "ytd": dp_ytd, "type": "revenue_item"})

        # 二、营业利润
        total_expense_month = cogs_month + tax_month + sfa_month + ma_month + rd_month + fa_month + cl_month + imp_month
        total_expense_ytd = cogs_ytd + tax_ytd + sfa_ytd + ma_ytd + rd_ytd + fa_ytd + cl_ytd + imp_ytd
        op_month = total_rev_month - total_expense_month + inv_month + fv_month + oth_rev_month + dp_month
        op_ytd = total_rev_ytd - total_expense_ytd + inv_ytd + fv_ytd + oth_rev_ytd + dp_ytd
        rows.append({"name": "二、营业利润", "code": "", "level": 0, "month": op_month, "ytd": op_ytd, "type": "subtotal"})

        # 加：营业外收入（含子项：政府补助）
        oi_month = _revenue_month(code="6301")
        oi_ytd = _revenue_ytd(code="6301")
        rows.append({"name": "加：营业外收入", "code": "6301", "level": 0, "month": oi_month, "ytd": oi_ytd, "type": "revenue_header"})
        for ch in _child_accounts("6301"):
            m = _revenue_month(code=ch["code"])
            y = _revenue_ytd(code=ch["code"])
            if m or y:
                rows.append({"name": ch["name"], "code": ch["code"], "level": 2, "month": m, "ytd": y, "type": "revenue_item"})

        # 减：营业外支出（含子项）
        oe_month = _expense_month(code="6711")
        oe_ytd = _expense_ytd(code="6711")
        rows.append({"name": "减：营业外支出", "code": "6711", "level": 0, "month": oe_month, "ytd": oe_ytd, "type": "expense_header"})
        for ch in _child_accounts("6711"):
            m = _expense_month(code=ch["code"])
            y = _expense_ytd(code=ch["code"])
            if m or y:
                rows.append({"name": ch["name"], "code": ch["code"], "level": 2, "month": m, "ytd": y, "type": "expense_item"})

        # 三、利润总额
        bt_month = op_month + oi_month - oe_month
        bt_ytd = op_ytd + oi_ytd - oe_ytd
        rows.append({"name": "三、利润总额", "code": "", "level": 0, "month": bt_month, "ytd": bt_ytd, "type": "subtotal"})

        # 减：所得税费用
        tax_exp_month = _expense_month(code="6801")
        tax_exp_ytd = _expense_ytd(code="6801")
        rows.append({"name": "减：所得税费用", "code": "6801", "level": 1, "month": tax_exp_month, "ytd": tax_exp_ytd, "type": "expense_item"})

        # 四、净利润
        np_month = bt_month - tax_exp_month
        np_ytd = bt_ytd - tax_exp_ytd
        rows.append({"name": "四、净利润", "code": "", "level": 0, "month": np_month, "ytd": np_ytd, "type": "total"})

    finally:
        conn.close()

    return {
        "date": f"{year}-{month:02d}",
        "rows": rows,
        "total_revenue": total_rev_month,
        "total_revenue_ytd": total_rev_ytd,
        "total_expense": total_expense_month,
        "total_expense_ytd": total_expense_ytd,
        "cogs": cogs_month,
        "cogs_ytd": cogs_ytd,
        "summary": {
            "total_revenue": total_rev_month,
            "total_revenue_ytd": total_rev_ytd,
            "total_expense": total_expense_month,
            "total_expense_ytd": total_expense_ytd,
            "net_profit": np_month,
            "net_profit_ytd": np_ytd,
        },
        "net_profit": np_month,
        "net_profit_ytd": np_ytd,
    }

def export_balance_sheet_csv(ledger_id, year, month, filepath):
    """导出资产负债表为 CSV"""
    import csv
    bs = get_balance_sheet(ledger_id, year, month)
    with open(filepath, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.writer(f)
        writer.writerow([f'资产负债表', f'编制日期: {bs["date"]}'])
        writer.writerow([])
        # 表头：资产 | 负债和所有者权益（两栏式）
        writer.writerow(['资产', '期末数', '年初数', '', '负债和所有者权益', '期末数', '年初数'])
        # 收集资产行
        asset_rows = []
        for item in bs['assets']:
            asset_rows.append((item['name'], item['end'], item['open']))
        # 收集负债+权益行
        liab_eq_rows = []
        for item in bs['liabilities']:
            liab_eq_rows.append((item['name'], item['end'], item['open']))
        for item in bs['equity']:
            liab_eq_rows.append((item['name'], item['end'], item['open']))
        # 对齐输出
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

def export_income_statement_csv(ledger_id, year, month, filepath):
    """导出利润表为 CSV"""
    import csv
    inc = get_income_statement(ledger_id, year, month)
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

def export_balance_sheet_pdf(ledger_id: int, year: int, month: int, filepath: str):
    """导出资产负债表为PDF"""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from .ledger import get_ledger

    bs = get_balance_sheet(ledger_id, year, month)
    ledger = get_ledger(ledger_id) or {"company": ""}
    cjk_font = _get_cjk_font()

    doc = SimpleDocTemplate(filepath, pagesize=A4,
                            leftMargin=15*mm, rightMargin=15*mm,
                            topMargin=15*mm, bottomMargin=15*mm)
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle('Title', parent=styles['Title'], fontName=cjk_font, fontSize=16)
    normal_style = ParagraphStyle('Normal', parent=styles['Normal'], fontName=cjk_font, fontSize=9)
    bold_style = ParagraphStyle('Bold', parent=styles['Normal'], fontName=cjk_font, fontSize=9, bold=True)

    elements = []

    # 标题
    elements.append(Paragraph(f"资产负债表", title_style))
    elements.append(Paragraph(f"{ledger['company']}  {bs['date']}", normal_style))
    elements.append(Spacer(1, 5*mm))

    # 表头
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

        row.append("")  # 分隔列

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

    # 合计行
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

    # 平衡校验
    diff = abs(bs['total_assets'] - (bs['total_liab'] + bs['total_equity']))
    balance_text = f"平衡校验：{'✅ 平衡' if diff < 0.01 else f'❌ 差额 {diff:,.2f}'}"
    elements.append(Spacer(1, 5*mm))
    elements.append(Paragraph(balance_text, normal_style))

    # 页脚
    elements.append(Spacer(1, 10*mm))
    elements.append(Paragraph(f"打印时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}    第 1 页", normal_style))

    doc.build(elements)

def export_income_statement_pdf(ledger_id: int, year: int, month: int, filepath: str):
    """导出利润表为PDF"""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from .ledger import get_ledger

    inc = get_income_statement(ledger_id, year, month)
    ledger = get_ledger(ledger_id) or {"company": ""}
    cjk_font = _get_cjk_font()

    doc = SimpleDocTemplate(filepath, pagesize=A4,
                            leftMargin=15*mm, rightMargin=15*mm,
                            topMargin=15*mm, bottomMargin=15*mm)
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle('Title', parent=styles['Title'], fontName=cjk_font, fontSize=16)
    normal_style = ParagraphStyle('Normal', parent=styles['Normal'], fontName=cjk_font, fontSize=9)
    bold_style = ParagraphStyle('Bold', parent=styles['Normal'], fontName=cjk_font, fontSize=9, bold=True)

    elements = []
    elements.append(Paragraph("利润表", title_style))
    elements.append(Paragraph(f"{ledger['company']}  {inc['date']}", normal_style))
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

def export_account_balances_csv(ledger_id, year, month, filepath):
    """导出科目余额表为 CSV"""
    import csv
    from .account import get_account_balances
    balances = get_account_balances(ledger_id, year, month)
    with open(filepath, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.writer(f)
        writer.writerow(['科目余额表', f'{year}-{month:02d}'])
        writer.writerow([])
        writer.writerow(['科目编码', '科目名称', '期初借方', '期初贷方', '本期借方', '本期贷方', '累计借方', '累计贷方', '期末借方', '期末贷方'])
        for b in balances:
            def fmt(v):
                """将非零金额四舍五入保留两位小数，零值输出为空串。"""
                return round(v, 2) if v else ''
            writer.writerow([b['code'], b['name'],
                             fmt(b['opening_dr']), fmt(b['opening_cr']),
                             fmt(b['curr_dr']), fmt(b['curr_cr']),
                             fmt(b['ytd_dr']), fmt(b['ytd_cr']),
                             fmt(b['closing_dr']), fmt(b['closing_cr'])])
    return len(balances)

def export_account_balances_pdf(ledger_id: int, year: int, month: int, filepath: str):
    """导出科目余额表为PDF"""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from .account import get_account_balances
    from .ledger import get_ledger

    balances = get_account_balances(ledger_id, year, month)
    ledger = get_ledger(ledger_id) or {"company": ""}
    cjk_font = _get_cjk_font()

    doc = SimpleDocTemplate(filepath, pagesize=A4,
                            leftMargin=15*mm, rightMargin=15*mm,
                            topMargin=15*mm, bottomMargin=15*mm)
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle('Title', parent=styles['Title'], fontName=cjk_font, fontSize=16)
    normal_style = ParagraphStyle('Normal', parent=styles['Normal'], fontName=cjk_font, fontSize=8)
    bold_style = ParagraphStyle('Bold', parent=styles['Normal'], fontName=cjk_font, fontSize=8, bold=True)

    elements = []
    elements.append(Paragraph("科目余额表", title_style))
    elements.append(Paragraph(f"{ledger['company']}  {year}年{month}月", normal_style))
    elements.append(Spacer(1, 5*mm))

    header = ["科目代码", "科目名称", "期初借方", "期初贷方", "本期借方", "本期贷方", "期末借方", "期末贷方"]
    data = [[Paragraph(h, bold_style) for h in header]]

    for b in balances:
        indent = "&nbsp;&nbsp;" if b.get("level", 0) > 0 else ""
        name_style = bold_style if b.get("level", 0) == 0 else normal_style
        data.append([
            Paragraph(b["code"], normal_style),
            Paragraph(f"{indent}{b['name']}", name_style),
            Paragraph(f"{b.get('opening_dr', 0):,.2f}" if b.get('opening_dr') else "", normal_style),
            Paragraph(f"{b.get('opening_cr', 0):,.2f}" if b.get('opening_cr') else "", normal_style),
            Paragraph(f"{b.get('curr_dr', 0):,.2f}" if b.get('curr_dr') else "", normal_style),
            Paragraph(f"{b.get('curr_cr', 0):,.2f}" if b.get('curr_cr') else "", normal_style),
            Paragraph(f"{b.get('closing_dr', 0):,.2f}" if b.get('closing_dr') else "", normal_style),
            Paragraph(f"{b.get('closing_cr', 0):,.2f}" if b.get('closing_cr') else "", normal_style),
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

def export_vouchers_csv(ledger_id, year, month, filepath):
    """导出凭证为 CSV"""
    import csv
    from .voucher import get_vouchers, get_voucher_detail
    vouchers = get_vouchers(ledger_id, year, month, limit=10000)
    with open(filepath, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.writer(f)
        writer.writerow(['凭证号', '日期', '摘要', '科目代码', '科目名称', '借方', '贷方', '状态'])
        for v in vouchers:
            detail = get_voucher_detail(ledger_id, v['voucher_no'])
            for e in detail.get('entries', []):
                status_label = {'draft':'草稿','posted':'已过账','reversed':'已冲销'}.get(v['status'], v['status'])
                writer.writerow([v['voucher_no'], v['date'], v['description'],
                                 e['account_code'], e['account_name'],
                                 e['debit'] or '', e['credit'] or '', status_label])
    return len(vouchers)

def export_vouchers_pdf(ledger_id: int, year: int, month: int, filepath: str):
    """导出凭证列表为PDF"""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from .voucher import get_vouchers, get_voucher_detail

    cjk_font = _get_cjk_font()

    doc = SimpleDocTemplate(filepath, pagesize=A4,
                            leftMargin=15*mm, rightMargin=15*mm,
                            topMargin=15*mm, bottomMargin=15*mm)
    styles = getSampleStyleSheet()
    cn_style = ParagraphStyle('Chinese', parent=styles['Normal'], fontName=cjk_font, fontSize=9)
    cn_bold = ParagraphStyle('ChineseBold', parent=styles['Normal'], fontName=cjk_font, fontSize=10, leading=14)

    elements = []
    elements.append(Paragraph("凭证列表 - {}年{}月".format(year, month), cn_bold))
    elements.append(Spacer(1, 5*mm))

    vouchers = get_vouchers(ledger_id, year, month, limit=1000)
    for v in vouchers:
        elements.append(Paragraph("凭证号：{}  日期：{}  {}".format(v["voucher_no"], v["date"], v["description"]), cn_style))
        detail = get_voucher_detail(ledger_id, v["voucher_no"])
        table_data = [["科目代码", "科目名称", "借方金额", "贷方金额"]]
        for row in detail["entries"]:
            table_data.append([
                row["account_code"], row["account_name"],
                "{:,.2f}".format(row["debit"]) if row["debit"] else "",
                "{:,.2f}".format(row["credit"]) if row["credit"] else "",
            ])
        table_data.append(["", "合计", "{:,.2f}".format(v["total_debit"]), "{:,.2f}".format(v["total_credit"])])
        t = Table(table_data, colWidths=[30*mm, 50*mm, 30*mm, 30*mm])
        t.setStyle(TableStyle([
            ('FONTNAME', (0,0), (-1,-1), cjk_font),
            ('FONTSIZE', (0,0), (-1,-1), 8),
            ('BACKGROUND', (0,0), (-1,0), colors.HexColor('#1a3a5c')),
            ('TEXTCOLOR', (0,0), (-1,0), colors.white),
            ('GRID', (0,0), (-1,-1), 0.5, colors.grey),
            ('FONTNAME', (0,-1), (-1,-1), cjk_font),
        ]))
        elements.append(t)
        elements.append(Spacer(1, 3*mm))

    elements.append(Spacer(1, 10*mm))
    elements.append(Paragraph("打印时间：{}    第 1 页".format(datetime.now().strftime('%Y-%m-%d %H:%M')), cn_style))
    doc.build(elements)

def _flatten_bs(section):
    """将资产负债结构扁平化为条目列表"""
    result = []
    for sub_cat, items in section.items():
        if sub_cat == "total" or not items:
            continue
        result.extend(items)
    return result

def _get_cjk_font():
    """获取商用合规的开源中文字体名称（优先使用仓库内嵌 IPA Font License v1.0 开源中文字体）。"""
    from app.utils.pdf import resolve_commercial_safe_cjk_font
    return resolve_commercial_safe_cjk_font()
