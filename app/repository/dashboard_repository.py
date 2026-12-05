"""仪表盘数据仓储 — 提供首页 KPI 指标与收支趋势图只读聚合查询。"""
from sqlalchemy import select, func, and_, case, text
from app.models.base import get_db as _default_get_db, get_db, get_read_db
from app.models.voucher import Voucher, JournalEntry
from app.models.account import Account
from app.models.opening_balance import OpeningBalance
from app.repository._dialect import not_closing_sql
from app.repository.cash_flow_repository import not_closing_voucher_expr


def _read_db():
    """优先使用无提交只读会话；若单元测试重写了模块级 get_db 则自动兼容回退。"""
    return get_read_db() if get_db is _default_get_db else get_db()


class DashboardRepository:
    """财务工作台仪表盘只读指标与趋势聚合查询仓储。"""

    async def get_dashboard_kpi(self, ledger_id: int, year: int, month: int) -> dict:
        """双范围 SQL 聚合计算仪表盘应收/应付/银行存款、本月收支与现金净流量 KPI（9 SQL → 2 SQL）。"""
        year_start = f"{year:04d}-01-01"
        month_start = f"{year:04d}-{month:02d}-01"
        month_end = f"{year:04d}-{month:02d}-31"
        lid = int(ledger_id)
        yr = int(year)
        mn = int(month)

        async with _read_db() as session:
            # 1) 单次查询 1122/2202/1002 截止当月的期初余额（命中 idx_ob_ledger_year_code_month）
            ob_rows = (
                await session.execute(
                    text(
                        """
                        SELECT account_code, month, balance
                        FROM opening_balances
                        WHERE ledger_id = :lid
                          AND year = :yr
                          AND month <= :mn
                          AND (
                              account_code LIKE '1122%'
                              OR account_code LIKE '2202%'
                              OR account_code LIKE '1002%'
                          )
                        """
                    ),
                    {"lid": lid, "yr": yr, "mn": mn},
                )
            ).all()

            def _prefix_opening(root_code: str) -> float:
                """按科目编码前缀汇总截至当月的最新期初余额（优先使用一级科目期初）。"""
                latest: dict[str, tuple[int, float]] = {}
                for code, m_val, bal in ob_rows:
                    c_str = str(code or "")
                    if not c_str.startswith(root_code):
                        continue
                    mi = int(m_val or 0)
                    prev = latest.get(c_str)
                    if prev is None or mi > prev[0]:
                        latest[c_str] = (mi, float(bal or 0))
                if root_code in latest and abs(latest[root_code][1]) > 1e-9:
                    return latest[root_code][1]
                return sum(val for k, (_, val) in latest.items() if k != root_code)

            # 2) 单条条件聚合 SQL 一次扫出全部 6 项累计/当月发生额（命中 idx_voucher_ledger_date，统一结转排除口径）
            not_closing_cond = not_closing_sql("v", session=session)
            agg = (
                await session.execute(
                    text(
                        f"""
                        SELECT
                            COALESCE(SUM(CASE
                                WHEN je.account_code LIKE '1122%'
                                THEN COALESCE(je.debit, 0) - COALESCE(je.credit, 0)
                                ELSE 0 END), 0) AS ar_ytd,
                            COALESCE(SUM(CASE
                                WHEN je.account_code LIKE '2202%'
                                THEN COALESCE(je.credit, 0) - COALESCE(je.debit, 0)
                                ELSE 0 END), 0) AS ap_ytd,
                            COALESCE(SUM(CASE
                                WHEN je.account_code LIKE '1002%'
                                THEN COALESCE(je.debit, 0) - COALESCE(je.credit, 0)
                                ELSE 0 END), 0) AS bank_ytd,
                            COALESCE(SUM(CASE
                                WHEN v.date >= :mstart AND a.category = '收入' AND a.is_active = 1
                                     AND {not_closing_cond}
                                THEN COALESCE(je.credit, 0) - COALESCE(je.debit, 0)
                                ELSE 0 END), 0) AS month_revenue,
                            COALESCE(SUM(CASE
                                WHEN v.date >= :mstart AND a.category = '费用' AND a.is_active = 1
                                     AND {not_closing_cond}
                                THEN COALESCE(je.debit, 0) - COALESCE(je.credit, 0)
                                ELSE 0 END), 0) AS month_expense,
                            COALESCE(SUM(CASE
                                WHEN v.date >= :mstart AND (
                                    je.account_code LIKE '1001%' OR je.account_code LIKE '1002%'
                                )
                                THEN COALESCE(je.debit, 0) - COALESCE(je.credit, 0)
                                ELSE 0 END), 0) AS net_cash_flow
                        FROM vouchers v
                        JOIN journal_entries je ON je.voucher_id = v.id AND je.ledger_id = :lid
                        LEFT JOIN accounts a ON a.code = je.account_code
                        WHERE v.ledger_id = :lid
                          AND v.status = 'posted'
                          AND v.date >= :ystart
                          AND v.date <= :mend
                        """
                    ),
                    {"lid": lid, "ystart": year_start, "mstart": month_start, "mend": month_end},
                )
            ).mappings().one()

            ar_bal = round(_prefix_opening("1122") + float(agg["ar_ytd"] or 0), 2)
            ap_bal = round(_prefix_opening("2202") + float(agg["ap_ytd"] or 0), 2)
            bank_bal = round(_prefix_opening("1002") + float(agg["bank_ytd"] or 0), 2)
            month_revenue = float(agg["month_revenue"] or 0)
            month_expense = float(agg["month_expense"] or 0)
            net_cash_flow = float(agg["net_cash_flow"] or 0)

            return {
                "ar_balance": ar_bal,
                "ap_balance": ap_bal,
                "bank_balance": bank_bal,
                "month_revenue": month_revenue,
                "month_expense": month_expense,
                "month_profit": month_revenue - month_expense,
                "net_cash_flow": net_cash_flow,
            }

    async def get_monthly_trend(self, ledger_id: int, months: int = 12) -> list:
        """按月统计最近多期的营业收入、成本费用与净利润趋势。"""
        async with _read_db() as session:
            stmt = (
                select(
                    func.substr(Voucher.date, 1, 4).label("year"),
                    func.cast(func.substr(Voucher.date, 6, 2), db_integer()).label("month"),
                    func.coalesce(
                        func.sum(
                            case(
                                (Account.category == "收入", JournalEntry.credit - JournalEntry.debit),
                                else_=0,
                            )
                        ),
                        0,
                    ).label("revenue"),
                    func.coalesce(
                        func.sum(
                            case(
                                (Account.category == "费用", JournalEntry.debit - JournalEntry.credit),
                                else_=0,
                            )
                        ),
                        0,
                    ).label("expense"),
                )
                .join(
                    JournalEntry,
                    and_(
                        Voucher.id == JournalEntry.voucher_id,
                        JournalEntry.ledger_id == ledger_id,
                    ),
                )
                .join(
                    Account,
                    and_(
                        JournalEntry.account_code == Account.code,
                        Account.is_active == 1,
                    ),
                )
                .where(
                    and_(
                        Voucher.ledger_id == ledger_id,
                        Voucher.status == "posted",
                        Account.category.in_(["收入", "费用"]),
                        not_closing_voucher_expr(session=session),
                    )
                )
                .group_by(func.substr(Voucher.date, 1, 4), func.substr(Voucher.date, 6, 2))
                .order_by(func.substr(Voucher.date, 1, 4).desc(), func.substr(Voucher.date, 6, 2).desc())
                .limit(months)
            )
            result = await session.execute(stmt)
            rows = result.all()
            result_list = [
                {"year": r.year, "month": r.month, "revenue": r.revenue, "expense": r.expense}
                for r in rows
            ]
            result_list.reverse()
            return result_list

    async def get_expense_breakdown(self, ledger_id: int, year: int, month: int) -> list:
        """汇总指定期间各费用科目的金额分布与占比（范围索引扫描）。"""
        month_start = f"{year:04d}-{month:02d}-01"
        month_end = f"{year:04d}-{month:02d}-31"
        async with _read_db() as session:
            stmt = (
                select(
                    Account.sub_category.label("category"),
                    func.sum(JournalEntry.debit - JournalEntry.credit).label("amount"),
                )
                .select_from(Voucher)
                .join(
                    JournalEntry,
                    and_(
                        JournalEntry.voucher_id == Voucher.id,
                        JournalEntry.ledger_id == ledger_id,
                    ),
                )
                .join(
                    Account,
                    and_(
                        JournalEntry.account_code == Account.code,
                        Account.is_active == 1,
                    ),
                )
                .where(
                    and_(
                        Voucher.ledger_id == ledger_id,
                        Account.category == "费用",
                        Voucher.status == "posted",
                        Voucher.date >= month_start,
                        Voucher.date <= month_end,
                        not_closing_voucher_expr(session=session),
                    )
                )
                .group_by(Account.sub_category)
                .having(func.sum(JournalEntry.debit - JournalEntry.credit) > 0)
                .order_by(func.sum(JournalEntry.debit - JournalEntry.credit).desc())
            )
            result = await session.execute(stmt)
            rows = result.all()
            return [{"category": r.category or "其他", "amount": r.amount} for r in rows]

    async def get_period_compare_income(self, ledger_id: int, periods: list) -> dict:
        """按期间列表单会话批量汇总利润表多期对比数据（消除 N 期循环查库）。"""
        from app.repository.report_repository import ReportRepository

        report_repo = ReportRepository()
        inc_list, acct_map = await report_repo.get_income_statement_batch(ledger_id, periods)

        results = []
        for (year, month), inc in zip(periods, inc_list):
            rev_dict = {}
            exp_dict = {}
            for r in inc.get("rows", []):
                if r.get("type") == "revenue_item":
                    rev_dict[r["code"]] = r.get("month", 0)
                elif r.get("type") == "expense_item":
                    exp_dict[r["code"]] = r.get("month", 0)
            results.append({
                "year": year, "month": month,
                "label": f"{year}-{month:02d}",
                "revenues": rev_dict,
                "expenses": exp_dict,
                "total_revenue": inc.get("total_revenue", 0),
                "total_expense": inc.get("total_expense", inc.get("total_revenue", 0) - inc.get("net_profit", 0)),
                "net_profit": inc.get("net_profit", 0),
            })

        all_rev_codes = set()
        all_exp_codes = set()
        for r in results:
            all_rev_codes.update(r["revenues"].keys())
            all_exp_codes.update(r["expenses"].keys())

        code_names = {code: acct.name for code, acct in acct_map.items()}
        missing_codes = (all_rev_codes | all_exp_codes) - set(code_names.keys())
        if missing_codes:
            async with _read_db() as session:
                stmt = select(Account.code, Account.name).where(Account.code.in_(missing_codes))
                for row in (await session.execute(stmt)).all():
                    code_names[row.code] = row.name

        items = []
        for code in sorted(all_rev_codes):
            values = [r["revenues"].get(code, 0) for r in results]
            changes = []
            for i in range(1, len(values)):
                if values[i - 1] != 0:
                    changes.append((values[i] - values[i - 1]) / values[i - 1] * 100)
                else:
                    changes.append(None)
            items.append({
                "code": code, "name": code_names.get(code, code), "type": "revenue",
                "values": values, "changes": changes,
            })
        for code in sorted(all_exp_codes):
            values = [r["expenses"].get(code, 0) for r in results]
            changes = []
            for i in range(1, len(values)):
                if values[i - 1] != 0:
                    changes.append((values[i] - values[i - 1]) / values[i - 1] * 100)
                else:
                    changes.append(None)
            items.append({
                "code": code, "name": code_names.get(code, code), "type": "expense",
                "values": values, "changes": changes,
            })

        return {
            "periods": [r["label"] for r in results],
            "items": items,
            "summary": {
                "total_revenue": [r["total_revenue"] for r in results],
                "total_expense": [r["total_expense"] for r in results],
                "net_profit": [r["net_profit"] for r in results],
            },
        }

    async def get_period_compare_balance(self, ledger_id: int, periods: list) -> dict:
        """按期间列表单会话批量汇总资产负债表多期对比数据（消除 N 期循环查库）。"""
        from app.repository.report_repository import ReportRepository

        report_repo = ReportRepository()
        bs_list, acct_map = await report_repo.get_balance_sheet_batch(ledger_id, periods)

        results = []
        for (year, month), bs in zip(periods, bs_list):
            asset_items = {
                r["code"]: r.get("end", 0)
                for r in bs.get("assets", [])
                if r.get("code") and r["code"] not in ("1003", "1601N")
            }
            liab_items = {r["code"]: r.get("end", 0) for r in bs.get("liabilities", []) if r.get("code")}
            eq_items = {r["code"]: r.get("end", 0) for r in bs.get("equity", []) if r.get("code")}
            results.append({
                "year": year, "month": month,
                "label": f"{year}-{month:02d}",
                "assets": bs.get("total_assets", 0),
                "liabilities": bs.get("total_liab", 0),
                "equity": bs.get("total_equity", 0),
                "asset_items": asset_items,
                "liab_items": liab_items,
                "equity_items": eq_items,
            })

        all_codes = set()
        for r in results:
            all_codes.update(r["asset_items"].keys())
            all_codes.update(r["liab_items"].keys())
            all_codes.update(r["equity_items"].keys())

        code_meta = {
            code: {"name": acct.name, "category": acct.category}
            for code, acct in acct_map.items()
        }
        missing_codes = all_codes - set(code_meta.keys())
        if missing_codes:
            async with _read_db() as session:
                stmt = select(Account.code, Account.name, Account.category).where(Account.code.in_(missing_codes))
                for row in (await session.execute(stmt)).all():
                    code_meta[row.code] = {"name": row.name, "category": row.category}

        items = []
        for code in sorted(all_codes):
            values = [
                r["asset_items"].get(code, 0) + r["liab_items"].get(code, 0) + r["equity_items"].get(code, 0)
                for r in results
            ]
            changes = []
            for i in range(1, len(values)):
                if values[i - 1] != 0:
                    changes.append((values[i] - values[i - 1]) / values[i - 1] * 100)
                else:
                    changes.append(None)
            meta = code_meta.get(code, {"name": code, "category": "unknown"})
            items.append({
                "code": code, "name": meta["name"], "category": meta["category"],
                "values": values, "changes": changes,
            })

        return {
            "periods": [r["label"] for r in results],
            "items": items,
            "summary": {
                "assets": [r["assets"] for r in results],
                "liabilities": [r["liabilities"] for r in results],
                "equity": [r["equity"] for r in results],
            },
        }


def db_integer():
    """将 SQLite/SQLAlchemy 返回的聚合整数安全转换为 Python int。"""
    from sqlalchemy import Integer
    return Integer
