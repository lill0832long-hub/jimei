"""多公司集团总览驾驶舱后端聚合服务（严格按 `AuthService.get_authorized_ledgers` 隔离汇总，零跨租户泄露）。"""
from __future__ import annotations

from datetime import date
import io
import logging
from typing import Optional

from sqlalchemy import text

from app.models.base import get_read_db
from app.repository._dialect import not_closing_sql
from app.services._utils import run_async
from app.services import analysis_service
from app.services.arap_service import ArApService
from app.services.auth_service import AuthService, ROLE_CLIENT_PORTAL
from app.services.entitlement_service import EntitlementService
from app.services.ledger_service import LedgerService

logger = logging.getLogger(__name__)


def _recent_six_periods(year: int, month: int) -> list[tuple[int, int]]:
    """生成以指定 `(year, month)` 为终点的连续 6 个会计月份元组列表（由远及近）。"""
    out: list[tuple[int, int]] = []
    yr, mn = int(year), int(month)
    for offset in range(5, -1, -1):
        total = yr * 12 + (mn - 1) - offset
        y = total // 12
        m = (total % 12) + 1
        out.append((y, m))
    return out


async def _batch_group_ledger_metrics(
    ledger_ids: list[int],
    year: int,
    month: int,
) -> dict:
    """在单次只读会话内批量聚合多公司现金/营收/费用/税费/凭证与 6 个月趋势，消除 N+1 查库。"""
    if not ledger_ids:
        return {"per_ledger": {}, "trend_by_ym": {}}

    lids = [int(x) for x in ledger_ids]
    yr, mn = int(year), int(month)
    year_start = f"{yr:04d}-01-01"
    month_start = f"{yr:04d}-{mn:02d}-01"
    month_end = f"{yr:04d}-{mn:02d}-31"
    periods = _recent_six_periods(yr, mn)
    trend_start = f"{periods[0][0]:04d}-{periods[0][1]:02d}-01"

    # 动态构造安全的整型 IN 占位参数列表（全部绑定参数，零字符串拼接注入风险）
    ph = ", ".join(f":l{i}" for i in range(len(lids)))
    lid_params = {f"l{i}": lid for i, lid in enumerate(lids)}

    async with get_read_db() as session:
        not_closing = not_closing_sql("v", session=session)

        # 1) 批量期初余额（现金 1001、银行存款 1002、应收 1122、应付 2202、应交税费 2221）
        ob_rows = (
            await session.execute(
                text(
                    f"""
                    SELECT ledger_id, account_code, month, balance
                    FROM opening_balances
                    WHERE ledger_id IN ({ph})
                      AND year = :yr
                      AND month <= :mn
                      AND (
                          account_code LIKE '1001%'
                          OR account_code LIKE '1002%'
                          OR account_code LIKE '1122%'
                          OR account_code LIKE '2202%'
                          OR account_code LIKE '2221%'
                      )
                    """
                ),
                {**lid_params, "yr": yr, "mn": mn},
            )
        ).all()

        ob_by_ledger: dict[int, list[tuple[str, int, float]]] = {lid: [] for lid in lids}
        for l_id, code, m_val, bal in ob_rows:
            ob_by_ledger.setdefault(int(l_id), []).append((str(code or ""), int(m_val or 0), float(bal or 0)))

        def _prefix_ob(lid: int, root_code: str) -> float:
            """提取指定账套某一级科目编码前缀截至当月的最新期初余额。"""
            latest: dict[str, tuple[int, float]] = {}
            for c_str, mi, bval in ob_by_ledger.get(lid, ()):
                if not c_str.startswith(root_code):
                    continue
                prev = latest.get(c_str)
                if prev is None or mi > prev[0]:
                    latest[c_str] = (mi, bval)
            if root_code in latest and abs(latest[root_code][1]) > 1e-9:
                return latest[root_code][1]
            return sum(val for k, (_, val) in latest.items() if k != root_code)

        # 2) 批量当年/当月分录条件聚合（现金/银行/应收/应付/税费 + 当月与年累计收入/费用）
        je_rows = (
            await session.execute(
                text(
                    f"""
                    SELECT
                        v.ledger_id AS lid,
                        COALESCE(SUM(CASE
                            WHEN je.account_code LIKE '1001%' OR je.account_code LIKE '1002%'
                            THEN COALESCE(je.debit, 0) - COALESCE(je.credit, 0)
                            ELSE 0 END), 0) AS cash_ytd,
                        COALESCE(SUM(CASE
                            WHEN je.account_code LIKE '1122%'
                            THEN COALESCE(je.debit, 0) - COALESCE(je.credit, 0)
                            ELSE 0 END), 0) AS ar_ytd,
                        COALESCE(SUM(CASE
                            WHEN je.account_code LIKE '2202%'
                            THEN COALESCE(je.credit, 0) - COALESCE(je.debit, 0)
                            ELSE 0 END), 0) AS ap_ytd,
                        COALESCE(SUM(CASE
                            WHEN je.account_code LIKE '2221%'
                            THEN COALESCE(je.credit, 0) - COALESCE(je.debit, 0)
                            ELSE 0 END), 0) AS tax_ytd,
                        COALESCE(SUM(CASE
                            WHEN a.category = '收入' AND a.is_active = 1 AND {not_closing}
                            THEN COALESCE(je.credit, 0) - COALESCE(je.debit, 0)
                            ELSE 0 END), 0) AS ytd_revenue,
                        COALESCE(SUM(CASE
                            WHEN a.category = '费用' AND a.is_active = 1 AND {not_closing}
                            THEN COALESCE(je.debit, 0) - COALESCE(je.credit, 0)
                            ELSE 0 END), 0) AS ytd_expense,
                        COALESCE(SUM(CASE
                            WHEN v.date >= :mstart AND a.category = '收入' AND a.is_active = 1 AND {not_closing}
                            THEN COALESCE(je.credit, 0) - COALESCE(je.debit, 0)
                            ELSE 0 END), 0) AS month_revenue,
                        COALESCE(SUM(CASE
                            WHEN v.date >= :mstart AND a.category = '费用' AND a.is_active = 1 AND {not_closing}
                            THEN COALESCE(je.debit, 0) - COALESCE(je.credit, 0)
                            ELSE 0 END), 0) AS month_expense
                    FROM vouchers v
                    JOIN journal_entries je ON je.voucher_id = v.id AND je.ledger_id = v.ledger_id
                    LEFT JOIN accounts a ON a.code = je.account_code
                    WHERE v.ledger_id IN ({ph})
                      AND v.status = 'posted'
                      AND v.date >= :ystart
                      AND v.date <= :mend
                    GROUP BY v.ledger_id
                    """
                ),
                {**lid_params, "ystart": year_start, "mstart": month_start, "mend": month_end},
            )
        ).mappings().all()
        je_map = {int(r["lid"]): dict(r) for r in je_rows}

        # 3) 批量当月凭证总数与未过账草稿数
        v_rows = (
            await session.execute(
                text(
                    f"""
                    SELECT
                        ledger_id AS lid,
                        COUNT(*) AS total_vouchers,
                        COALESCE(SUM(CASE WHEN status != 'posted' AND status != 'reversed' THEN 1 ELSE 0 END), 0) AS unposted_drafts
                    FROM vouchers
                    WHERE ledger_id IN ({ph})
                      AND date >= :mstart
                      AND date <= :mend
                    GROUP BY ledger_id
                    """
                ),
                {**lid_params, "mstart": month_start, "mend": month_end},
            )
        ).mappings().all()
        v_map = {int(r["lid"]): dict(r) for r in v_rows}

        # 4) 批量近 6 个月合并营收/费用趋势（一次 SQL 按 YYYY-MM 分组汇总）
        trend_rows = (
            await session.execute(
                text(
                    f"""
                    SELECT
                        SUBSTR(v.date, 1, 7) AS ym,
                        COALESCE(SUM(CASE
                            WHEN a.category = '收入' AND a.is_active = 1 AND {not_closing}
                            THEN COALESCE(je.credit, 0) - COALESCE(je.debit, 0)
                            ELSE 0 END), 0) AS rev,
                        COALESCE(SUM(CASE
                            WHEN a.category = '费用' AND a.is_active = 1 AND {not_closing}
                            THEN COALESCE(je.debit, 0) - COALESCE(je.credit, 0)
                            ELSE 0 END), 0) AS exp
                    FROM vouchers v
                    JOIN journal_entries je ON je.voucher_id = v.id AND je.ledger_id = v.ledger_id
                    LEFT JOIN accounts a ON a.code = je.account_code
                    WHERE v.ledger_id IN ({ph})
                      AND v.status = 'posted'
                      AND v.date >= :tstart
                      AND v.date <= :mend
                    GROUP BY SUBSTR(v.date, 1, 7)
                    """
                ),
                {**lid_params, "tstart": trend_start, "mend": month_end},
            )
        ).mappings().all()
        trend_by_ym = {
            str(r["ym"]): (round(float(r["rev"] or 0), 2), round(float(r["exp"] or 0), 2))
            for r in trend_rows
            if r.get("ym")
        }

        per_ledger: dict[int, dict] = {}
        for lid in lids:
            jm = je_map.get(lid, {})
            vm = v_map.get(lid, {})
            cash = round(_prefix_ob(lid, "1001") + _prefix_ob(lid, "1002") + float(jm.get("cash_ytd") or 0), 2)
            ar_bal = round(_prefix_ob(lid, "1122") + float(jm.get("ar_ytd") or 0), 2)
            ap_bal = round(_prefix_ob(lid, "2202") + float(jm.get("ap_ytd") or 0), 2)
            tax_bal = round(_prefix_ob(lid, "2221") + float(jm.get("tax_ytd") or 0), 2)
            m_rev = round(float(jm.get("month_revenue") or 0), 2)
            m_exp = round(float(jm.get("month_expense") or 0), 2)
            ytd_rev = round(float(jm.get("ytd_revenue") or 0), 2)
            ytd_exp = round(float(jm.get("ytd_expense") or 0), 2)
            per_ledger[lid] = {
                "cash": cash,
                "ar_balance": ar_bal,
                "ap_balance": ap_bal,
                "tax_payable": tax_bal,
                "revenue": m_rev,
                "expense": m_exp,
                "profit": round(m_rev - m_exp, 2),
                "ytd_revenue": ytd_rev,
                "ytd_expense": ytd_exp,
                "ytd_profit": round(ytd_rev - ytd_exp, 2),
                "total_vouchers": int(vm.get("total_vouchers") or 0),
                "unposted_drafts": int(vm.get("unposted_drafts") or 0),
            }

        return {"per_ledger": per_ledger, "trend_by_ym": trend_by_ym}


class GroupCockpitService:
    """多公司集团总览驾驶舱后端聚合与导出服务。"""

    @staticmethod
    def get_group_overview(
        actor: dict,
        year: Optional[int] = None,
        month: Optional[int] = None,
    ) -> dict:
        """汇总当前操作者名下全部已授权公司的经营资金、利润、往来逾期、风险体检与 6 月趋势（严禁跨租户泄露）。"""
        if not actor or not isinstance(actor, dict):
            raise PermissionError("请先登录系统")
        if str(actor.get("role") or "").strip() == ROLE_CLIENT_PORTAL:
            raise PermissionError("外部客户门户账号无权访问多公司集团总览驾驶舱")

        today = date.today()
        yr = int(year or today.year)
        mn = int(month or today.month)
        if not (1 <= mn <= 12):
            raise ValueError(f"会计月份须介于 1 至 12 之间，当前为 {mn}")

        auth_ledgers = AuthService.get_authorized_ledgers(actor) or []
        entitlement = EntitlementService.get_entitlement_summary(actor)
        lids = [int(lg["id"]) for lg in auth_ledgers if lg.get("id") is not None]

        batch = run_async(_batch_group_ledger_metrics(lids, yr, mn))
        per_ledger = batch["per_ledger"]
        trend_by_ym = batch["trend_by_ym"]

        companies: list[dict] = []
        alerts: list[dict] = []

        tot_cash = 0.0
        tot_rev = 0.0
        tot_ytd_rev = 0.0
        tot_exp = 0.0
        tot_profit = 0.0
        tot_ytd_profit = 0.0
        tot_ar = 0.0
        tot_overdue_ar = 0.0
        tot_overdue_cnt = 0
        tot_ap = 0.0
        tot_tax = 0.0
        tot_vouchers = 0
        tot_drafts = 0

        as_of_str = f"{yr:04d}-{mn:02d}-{min(28, today.day) if (yr == today.year and mn == today.month) else 28:02d}"

        for lg in auth_ledgers:
            lid = int(lg["id"])
            l_name = str(lg.get("name") or f"账套 #{lid}")
            comp_name = str(lg.get("company") or l_name)
            m = per_ledger.get(lid, {})

            cash = float(m.get("cash", 0.0))
            rev = float(m.get("revenue", 0.0))
            exp = float(m.get("expense", 0.0))
            profit = float(m.get("profit", 0.0))
            ytd_rev = float(m.get("ytd_revenue", 0.0))
            ytd_profit = float(m.get("ytd_profit", 0.0))
            ar_bal = float(m.get("ar_balance", 0.0))
            ap_bal = float(m.get("ap_balance", 0.0))
            tax_bal = float(m.get("tax_payable", 0.0))
            v_cnt = int(m.get("total_vouchers", 0))
            drafts = int(m.get("unposted_drafts", 0))
            margin = round((profit / rev * 100.0), 1) if abs(rev) > 0.01 else 0.0

            # 逾期应收统计（来自 ArApService.get_aging_report）
            overdue_ar = 0.0
            overdue_cnt = 0
            try:
                aging = ArApService.get_aging_report(lid, bill_type="receivable", as_of_date=as_of_str) or {}
                ag_summary = aging.get("summary") or {}
                overdue_ar = round(float(ag_summary.get("overdue_fen") or 0) / 100.0, 2)
                overdue_cnt = sum(
                    1
                    for row_cp in (aging.get("rows") or [])
                    if int(row_cp.get("overdue_fen") or 0) > 0
                )
            except Exception as exc:
                logger.debug("集团总览账龄汇总降级(lid=%s): %s", lid, exc)

            # 12 项风险体检得分与高危项
            risk_score = 100
            high_risk_cnt = 0
            try:
                risk_rep = analysis_service.analyze_period(lid, yr, mn) or {}
                risk_score = int(risk_rep.get("health_score", risk_rep.get("score", 100)) or 0)
                for r_item in (risk_rep.get("risks") or []):
                    sev = str(r_item.get("severity") or r_item.get("level") or "").lower()
                    if sev in ("high", "critical"):
                        high_risk_cnt += 1
                        alerts.append({
                            "ledger_id": lid,
                            "ledger_name": l_name,
                            "company": comp_name,
                            "severity": "high",
                            "category": "财务风险",
                            "title": str(r_item.get("title") or r_item.get("name") or "高危财务预警"),
                            "detail": str(r_item.get("detail") or r_item.get("message") or ""),
                            "target_page": "ai_assistant",
                        })
                    elif sev == "medium":
                        alerts.append({
                            "ledger_id": lid,
                            "ledger_name": l_name,
                            "company": comp_name,
                            "severity": "medium",
                            "category": "经营提示",
                            "title": str(r_item.get("title") or r_item.get("name") or "中危经营提示"),
                            "detail": str(r_item.get("detail") or r_item.get("message") or ""),
                            "target_page": "ai_assistant",
                        })
            except Exception as exc:
                logger.debug("集团总览风险体检降级(lid=%s): %s", lid, exc)

            # 期间结账状态
            period_closed = False
            try:
                ps = LedgerService.get_period_status(lid, yr, mn) or {}
                period_closed = bool(ps.get("closed"))
            except Exception:
                pass

            # 逾期应收专项预警
            if overdue_ar > 0.01:
                alerts.append({
                    "ledger_id": lid,
                    "ledger_name": l_name,
                    "company": comp_name,
                    "severity": "high" if overdue_ar >= 10000.0 else "medium",
                    "category": "应收逾期",
                    "title": f"{comp_name} 存在 ¥{overdue_ar:,.2f} 逾期应收款",
                    "detail": f"涉及 {overdue_cnt} 家往来客户逾期未回款，建议进入往来与应收应付跟进催收。",
                    "target_page": "counterparties",
                })

            # 未过账草稿积压预警
            if drafts >= 3:
                alerts.append({
                    "ledger_id": lid,
                    "ledger_name": l_name,
                    "company": comp_name,
                    "severity": "medium",
                    "category": "凭证待办",
                    "title": f"{comp_name} 有 {drafts} 张未过账凭证待处理",
                    "detail": "存在未过账草稿或待审凭证，可能影响本月报表准确性与期末结账。",
                    "target_page": "journal",
                })

            if cash < 0 or high_risk_cnt > 0:
                status_tag = "预警"
            elif profit < -0.01:
                status_tag = "亏损"
            elif overdue_ar > 0.01 or drafts > 0:
                status_tag = "关注"
            else:
                status_tag = "健康"

            companies.append({
                "ledger_id": lid,
                "ledger_name": l_name,
                "company": comp_name,
                "role_in_ledger": lg.get("role_in_ledger") or actor.get("role"),
                "cash": cash,
                "revenue": rev,
                "ytd_revenue": ytd_rev,
                "expense": exp,
                "profit": profit,
                "ytd_profit": ytd_profit,
                "profit_margin": margin,
                "ar_balance": ar_bal,
                "overdue_ar": overdue_ar,
                "overdue_ar_count": overdue_cnt,
                "ap_balance": ap_bal,
                "tax_payable": tax_bal,
                "total_vouchers": v_cnt,
                "unposted_drafts": drafts,
                "risk_score": risk_score,
                "high_risk_count": high_risk_cnt,
                "period_closed": period_closed,
                "status_tag": status_tag,
            })

            tot_cash += cash
            tot_rev += rev
            tot_ytd_rev += ytd_rev
            tot_exp += exp
            tot_profit += profit
            tot_ytd_profit += ytd_profit
            tot_ar += ar_bal
            tot_overdue_ar += overdue_ar
            tot_overdue_cnt += overdue_cnt
            tot_ap += ap_bal
            tot_tax += tax_bal
            tot_vouchers += v_cnt
            tot_drafts += drafts

        # 预警按严重级别去重排序（高危优先）
        seen_alert: set[tuple[int, str]] = set()
        dedup_alerts: list[dict] = []
        for a in alerts:
            key = (int(a["ledger_id"]), str(a["title"]))
            if key in seen_alert:
                continue
            seen_alert.add(key)
            dedup_alerts.append(a)
        dedup_alerts.sort(key=lambda x: (0 if x["severity"] == "high" else 1, -int(x["ledger_id"])))

        # 默认按本月净利润降序排列公司对比表
        companies.sort(key=lambda c: (-float(c["profit"]), -float(c["revenue"]), int(c["ledger_id"])))

        trend_6m = []
        for ty, tm in _recent_six_periods(yr, mn):
            ym_key = f"{ty:04d}-{tm:02d}"
            t_rev, t_exp = trend_by_ym.get(ym_key, (0.0, 0.0))
            trend_6m.append({
                "period": ym_key,
                "year": ty,
                "month": tm,
                "revenue": t_rev,
                "expense": t_exp,
                "profit": round(t_rev - t_exp, 2),
            })

        group_margin = round((tot_profit / tot_rev * 100.0), 1) if abs(tot_rev) > 0.01 else 0.0

        return {
            "summary": {
                "year": yr,
                "month": mn,
                "period_label": f"{yr}年{mn:02d}月",
                "ledger_count": len(companies),
                "total_cash": round(tot_cash, 2),
                "total_revenue": round(tot_rev, 2),
                "ytd_revenue": round(tot_ytd_rev, 2),
                "total_expense": round(tot_exp, 2),
                "total_profit": round(tot_profit, 2),
                "ytd_profit": round(tot_ytd_profit, 2),
                "group_profit_margin": group_margin,
                "total_ar": round(tot_ar, 2),
                "overdue_ar_amount": round(tot_overdue_ar, 2),
                "overdue_ar_count": int(tot_overdue_cnt),
                "total_ap": round(tot_ap, 2),
                "total_tax_payable": round(tot_tax, 2),
                "total_vouchers": int(tot_vouchers),
                "unposted_drafts": int(tot_drafts),
            },
            "companies": companies,
            "alerts": dedup_alerts[:30],
            "trend_6m": trend_6m,
            "entitlement": entitlement,
        }

    @staticmethod
    def export_group_excel_bytes(
        actor: dict,
        year: Optional[int] = None,
        month: Optional[int] = None,
    ) -> tuple[bytes, str]:
        """在内存中生成多公司集团总览汇总 Excel 字节流（零落盘污染项目目录，到期只读仍允许导出）。"""
        import openpyxl
        from openpyxl.styles import Alignment, Font, PatternFill

        overview = GroupCockpitService.get_group_overview(actor, year=year, month=month)
        s = overview["summary"]
        wb = openpyxl.Workbook()

        hdr_fill = PatternFill(start_color="0F172A", end_color="0F172A", fill_type="solid")
        hdr_font = Font(name="Microsoft YaHei", size=11, bold=True, color="FFFFFF")
        bold_font = Font(name="Microsoft YaHei", size=10, bold=True)
        body_font = Font(name="Microsoft YaHei", size=10)

        # Sheet 1: 集团汇总
        ws1 = wb.active
        ws1.title = "集团汇总"
        ws1.append(["指标名称", "金额 / 数值", "说明"])
        for cell in ws1[1]:
            cell.fill = hdr_fill
            cell.font = hdr_font
            cell.alignment = Alignment(horizontal="center", vertical="center")

        rows_s1 = [
            ("会计期间", s["period_label"], f"已纳入 {s['ledger_count']} 家已授权企业"),
            ("总现金与银行存款", s["total_cash"], "1001 库存现金 + 1002 银行存款期末合计"),
            ("本月集团营业收入", s["total_revenue"], f"本年累计营收 ¥{s['ytd_revenue']:,.2f}"),
            ("本月集团营业费用", s["total_expense"], "不含期末损益结转凭证"),
            ("本月集团净利润", s["total_profit"], f"集团净利率 {s['group_profit_margin']:.1f}% | 本年累计 ¥{s['ytd_profit']:,.2f}"),
            ("集团应收账款余额", s["total_ar"], f"其中逾期应收 ¥{s['overdue_ar_amount']:,.2f}（{s['overdue_ar_count']} 家客户）"),
            ("集团应付账款余额", s["total_ap"], "2202 应付账款期末余额合计"),
            ("应交税费余额", s["total_tax_payable"], "2221 应交税费期末余额合计"),
            ("本月凭证 / 未过账草稿", f"{s['total_vouchers']} / {s['unposted_drafts']}", "张"),
        ]
        for r in rows_s1:
            ws1.append(list(r))
        for row in ws1.iter_rows(min_row=2, max_row=ws1.max_row):
            row[0].font = bold_font
            row[1].font = body_font
            row[2].font = body_font
        ws1.column_dimensions["A"].width = 24
        ws1.column_dimensions["B"].width = 20
        ws1.column_dimensions["C"].width = 48

        # Sheet 2: 各公司经营对比
        ws2 = wb.create_sheet("各公司经营对比")
        ws2.append([
            "账套ID", "公司名称", "账套名称", "状态", "资金余额(元)", "本月营收(元)",
            "本月费用(元)", "本月净利润(元)", "净利率(%)", "应收余额(元)", "逾期应收(元)",
            "应付余额(元)", "未过账草稿", "风险评分", "本月是否结账",
        ])
        for cell in ws2[1]:
            cell.fill = hdr_fill
            cell.font = hdr_font
            cell.alignment = Alignment(horizontal="center", vertical="center")
        for c in overview["companies"]:
            ws2.append([
                c["ledger_id"], c["company"], c["ledger_name"], c["status_tag"],
                c["cash"], c["revenue"], c["expense"], c["profit"], c["profit_margin"],
                c["ar_balance"], c["overdue_ar"], c["ap_balance"], c["unposted_drafts"],
                c["risk_score"], "已结账" if c["period_closed"] else "未结账",
            ])
        for col_idx in range(1, 16):
            col_letter = openpyxl.utils.get_column_letter(col_idx)
            ws2.column_dimensions[col_letter].width = 16 if col_idx not in (2, 3) else 24

        # Sheet 3: 跨公司风险预警
        ws3 = wb.create_sheet("跨公司风险预警")
        ws3.append(["严重级别", "公司名称", "预警分类", "预警标题", "详情说明"])
        for cell in ws3[1]:
            cell.fill = hdr_fill
            cell.font = hdr_font
            cell.alignment = Alignment(horizontal="center", vertical="center")
        for a in overview["alerts"]:
            ws3.append([
                "高危" if a["severity"] == "high" else "中危",
                a["company"], a["category"], a["title"], a["detail"],
            ])
        ws3.column_dimensions["A"].width = 12
        ws3.column_dimensions["B"].width = 24
        ws3.column_dimensions["C"].width = 14
        ws3.column_dimensions["D"].width = 36
        ws3.column_dimensions["E"].width = 56

        buf = io.BytesIO()
        wb.save(buf)
        wb.close()
        filename = f"Nivo_集团财务总览_{s['year']:04d}年{s['month']:02d}月.xlsx"
        return buf.getvalue(), filename
