"""智能财务风险体检服务 — 12 项深度规则全面监测资产负债、盈利、现金流、税务与内控风险。"""
from __future__ import annotations

import json
import logging
from collections import Counter, defaultdict
from typing import Any, Optional

from app.services import (
    ArApService,
    InvoiceService,
    ReportService,
    TaxService,
    VoucherService,
)

logger = logging.getLogger(__name__)

_SEVERITY_TO_LEVEL = {
    "high": "danger",
    "medium": "warning",
    "low": "info",
}


def _make_finding(
    code: str,
    severity: str,
    title: str,
    detail: str,
    suggestion: str,
    metric_value: Any = None,
) -> dict:
    """构造标准化的财务风险发现条目（同时兼容新 severity 与历史 level 字段）。"""
    sev = severity if severity in _SEVERITY_TO_LEVEL else "low"
    return {
        "code": code,
        "severity": sev,
        "level": _SEVERITY_TO_LEVEL[sev],
        "title": title,
        "detail": detail,
        "suggestion": suggestion,
        "metric_value": metric_value,
    }


def _extract_income_totals(income_data: Optional[dict]) -> tuple[float, float, float]:
    """从利润表结构化字典中提取本年累计营业收入、成本费用与净利润。"""
    if not income_data or not isinstance(income_data, dict):
        return 0.0, 0.0, 0.0
    if "total_revenue" in income_data and "net_profit" in income_data:
        rev = float(income_data.get("total_revenue") or 0.0)
        exp = float(income_data.get("total_expense") or 0.0)
        net = float(income_data.get("net_profit") or (rev - exp))
        return rev, exp, net
    revenue = 0.0
    expense = 0.0
    for r in (income_data.get("rows") or []):
        rtype = str(r.get("type") or "")
        val = float(r.get("ytd", r.get("current", 0)) or 0.0)
        if rtype.startswith("rev"):
            revenue += val
        elif rtype.startswith("exp"):
            expense += val
    return round(revenue, 2), round(expense, 2), round(revenue - expense, 2)


def analyze_period(
    lid: int,
    year: int,
    month: int,
    *,
    seal_issues: Optional[list[dict]] = None,
) -> dict:
    """对指定账套会计期间执行 12 项深度财务风险体检，返回异常清单、指标与建议。

    12 项检测规则：
    1. 资产负债率偏高/过高；2. 本期亏损；3. 净利率过低；4. 货币资金或经营现金流为负；
    5. 应收账款占总资产过高；6. 试算平衡或资产负债恒等式异常；7. 未过账草稿凭证积压超限；
    8. 增值税税负率异常偏高/偏低；9. 重复或未核验发票积压；10. 发票红章缺失/不符风险；
    11. 单一往来户应收/应付集中度过高；12. 连续期间盈利下滑或连续亏损预警。
    """
    result: dict[str, Any] = {
        "summary": "",
        "anomalies": [],
        "suggestions": [],
        "kpi": {},
        "rules_checked": 12,
        "risk_score": 100,
        "high_risk_count": 0,
        "medium_risk_count": 0,
        "low_risk_count": 0,
    }

    balances = ReportService.get_account_balances(lid, year, month) or []
    income = ReportService.get_income_statement(lid, year, month)
    bs = ReportService.get_balance_sheet(lid, year, month)

    if not balances:
        result["summary"] = f"{year}年{month}月暂无财务数据"
        return result

    # ── 基础核心财务指标计算 ──
    if isinstance(bs, dict) and bs.get("total_assets") is not None:
        total_assets = float(bs.get("total_assets") or 0.0)
        tl_raw = bs.get("total_liab") if bs.get("total_liab") is not None else bs.get("total_liabilities")
        total_liab = float(tl_raw or 0.0)
        total_equity = float(bs.get("total_equity") or 0.0)
    else:
        total_assets = sum(float(b.get("closing_balance", 0) or 0) for b in balances if b.get("category") == "资产")
        total_liab = abs(sum(float(b.get("closing_balance", 0) or 0) for b in balances if b.get("category") == "负债"))
        total_equity = abs(sum(float(b.get("closing_balance", 0) or 0) for b in balances if b.get("category") == "权益"))

    debt_ratio = (total_liab / total_assets * 100.0) if total_assets > 0 else 0.0
    revenue, expense, net_profit = _extract_income_totals(income)
    profit_margin = (net_profit / revenue * 100.0) if revenue > 0 else 0.0

    cash_balance = sum(
        float(b.get("closing_balance", 0) or 0)
        for b in balances
        if str(b.get("account_code") or "").startswith(("1001", "1002"))
    )
    ar_balance = sum(
        float(b.get("closing_balance", 0) or 0)
        for b in balances
        if str(b.get("account_code") or "").startswith("1122")
    )

    cf_operating_net = 0.0
    try:
        cf = ReportService.get_cash_flow_statement(lid, year, month, method="direct") or {}
        cf_operating_net = float(((cf.get("operating") or {}).get("net")) or 0.0)
    except Exception:
        pass

    result["kpi"] = {
        "total_assets": round(total_assets, 2),
        "total_liab": round(total_liab, 2),
        "total_equity": round(total_equity, 2),
        "debt_ratio": round(debt_ratio, 1),
        "revenue": round(revenue, 2),
        "expense": round(expense, 2),
        "net_profit": round(net_profit, 2),
        "profit_margin": round(profit_margin, 1),
        "cash_balance": round(cash_balance, 2),
        "ar_balance": round(ar_balance, 2),
        "operating_cash_flow": round(cf_operating_net, 2),
    }

    anomalies: list[dict] = []

    # ── 规则 1：资产负债率偏高 / 过高 ──
    if debt_ratio > 90.0:
        anomalies.append(_make_finding(
            "DEBT_RATIO_HIGH", "high", "资产负债率过高",
            f"当前资产负债率 {debt_ratio:.1f}%，已超过 90% 高危线，偿债压力极大",
            "立即评估短期到期债务，制定增资、债转股或资产变现计划",
            round(debt_ratio, 2),
        ))
    elif debt_ratio > 70.0:
        anomalies.append(_make_finding(
            "DEBT_RATIO_HIGH", "medium", "资产负债率偏高",
            f"当前资产负债率 {debt_ratio:.1f}%，超过 70% 稳健警戒线",
            "关注负债期限结构，控制新增有息负债并加快存货与应收变现",
            round(debt_ratio, 2),
        ))

    # ── 规则 2：本期亏损 ──
    if net_profit < -0.01:
        sev = "high" if (revenue > 0 and abs(net_profit) / revenue > 0.25) else "medium"
        anomalies.append(_make_finding(
            "PERIOD_LOSS", sev, "本期净利润亏损",
            f"累计净亏损 ¥{abs(net_profit):,.2f}（营业收入 ¥{revenue:,.2f}，成本费用 ¥{expense:,.2f}）",
            "按费用明细拆分最大亏损项，核查低毛利业务与固定开支压缩空间",
            round(net_profit, 2),
        ))

    # ── 规则 3：净利率过低 ──
    if revenue > 0 and 0.0 < profit_margin < 5.0:
        anomalies.append(_make_finding(
            "LOW_NET_MARGIN", "low", "净利润率偏低",
            f"当前净利润率仅 {profit_margin:.1f}%（低于 5% 常规盈利警戒线）",
            "复核定价策略、采购成本与管理/销售费用占比，寻找降本增效空间",
            round(profit_margin, 2),
        ))

    # ── 规则 4：货币资金或经营现金流为负 ──
    if cash_balance < -0.01:
        anomalies.append(_make_finding(
            "NEGATIVE_CASH_OR_FLOW", "high", "货币资金余额为负",
            f"库存现金与银行存款合计余额 ¥{cash_balance:,.2f}，出现异常红字",
            "立即核对银行对账单与未入账收款/透支凭证，排查录账错漏",
            round(cash_balance, 2),
        ))
    elif cf_operating_net < -1000.0 and revenue > 0 and abs(cf_operating_net) > revenue * 0.30:
        anomalies.append(_make_finding(
            "NEGATIVE_CASH_OR_FLOW", "medium", "经营活动现金净流出较大",
            f"本期经营性现金流净额 ¥{cf_operating_net:,.2f}，资金回笼明显滞后于收入",
            "加强客户回款考核，优化供应商账期匹配，防范流动性紧张",
            round(cf_operating_net, 2),
        ))

    # ── 规则 5：应收账款占比过高 ──
    if total_assets > 0 and (ar_balance / total_assets) > 0.40:
        ar_ratio = ar_balance / total_assets * 100.0
        anomalies.append(_make_finding(
            "AR_RATIO_HIGH", "high" if ar_ratio > 60.0 else "medium", "应收账款占总资产过高",
            f"应收账款余额 ¥{ar_balance:,.2f}，占总资产 {ar_ratio:.1f}%（警戒线 40%）",
            "按账龄清单重点催收超期应收款，评估是否需计提信用减值准备",
            round(ar_ratio, 2),
        ))

    # ── 规则 6：试算平衡或资产负债表平衡异常 ──
    total_debit = sum(float(b.get("period_debit", 0) or 0) for b in balances)
    total_credit = sum(float(b.get("period_credit", 0) or 0) for b in balances)
    tb_diff = abs(total_debit - total_credit)
    bs_diff = abs(total_assets - (total_liab + total_equity)) if isinstance(bs, dict) and bs.get("total_assets") is not None else 0.0
    if tb_diff > 0.01 or bs_diff > 0.05:
        anomalies.append(_make_finding(
            "TRIAL_BALANCE_IMBALANCE", "high", "试算平衡或报表恒等式异常",
            f"本期借贷差额 ¥{tb_diff:,.2f}，资产与负债+权益差额 ¥{bs_diff:,.2f}",
            "立即核查期初余额录入、未结转损益科目及异常凭证分录",
            round(max(tb_diff, bs_diff), 2),
        ))

    # ── 规则 7：未过账草稿/待审凭证积压超限 ──
    try:
        period_vouchers = VoucherService.get_all(lid, year=year, month=month, limit=500) or []
        unposted = [
            v for v in period_vouchers
            if (v.get("status") if isinstance(v, dict) else getattr(v, "status", "")) in ("draft", "pending_review", "rejected")
        ]
        unposted_cnt = len(unposted)
        total_v_cnt = len(period_vouchers)
        if unposted_cnt >= 5 or (total_v_cnt >= 4 and unposted_cnt / max(1, total_v_cnt) > 0.30):
            anomalies.append(_make_finding(
                "DRAFT_VOUCHER_BACKLOG", "medium" if unposted_cnt >= 10 else "low",
                "未过账凭证积压偏多",
                f"本期共有 {unposted_cnt} 张草稿/待审核/驳回凭证尚未过账（占本期凭证 {unposted_cnt}/{total_v_cnt}），影响报表完整性",
                "请在期末结账前及时完成审核过账或清理作废草稿",
                unposted_cnt,
            ))
    except Exception as exc:
        logger.debug("规则7草稿检查跳过: %s", exc)

    # ── 规则 8：增值税税负率异常偏高 / 偏低 ──
    try:
        tax_sum = TaxService.get_summary(lid, year, month) or {}
        vat_out = float(tax_sum.get("output_tax", tax_sum.get("vat_output", 0)) or 0.0)
        vat_in = float(tax_sum.get("input_tax", tax_sum.get("vat_input", 0)) or 0.0)
        vat_payable = vat_out - vat_in
        if revenue >= 10000.0 and (vat_out > 0 or vat_in > 0):
            vat_burden = (vat_payable / revenue) * 100.0
            if vat_burden > 10.0:
                anomalies.append(_make_finding(
                    "VAT_BURDEN_ABNORMAL", "medium", "增值税税负率偏高",
                    f"本期估算增值税税负率 {vat_burden:.2f}%（销项 ¥{vat_out:,.2f}，进项 ¥{vat_in:,.2f}），高于 10% 常规区间",
                    "核查是否尚有合规进项专票未勾选认证或未及时入账抵扣",
                    round(vat_burden, 2),
                ))
            elif vat_burden < 0.5:
                anomalies.append(_make_finding(
                    "VAT_BURDEN_ABNORMAL", "medium", "增值税税负率偏低/留抵偏大",
                    f"本期估算增值税税负率 {vat_burden:.2f}%（销项 ¥{vat_out:,.2f}，进项 ¥{vat_in:,.2f}），低于 0.5% 税务预警参考线",
                    "核查是否存在应税收入未及时开票申报或大额一次性进项囤积，备好留抵说明材料",
                    round(vat_burden, 2),
                ))
    except Exception as exc:
        logger.debug("规则8增值税检查跳过: %s", exc)

    # ── 规则 9 & 规则 10：重复/未核验发票积压 & 发票红章缺失/不符风险 ──
    try:
        all_invs = InvoiceService.get_all(lid, limit=500) or []
        unverified_cnt = 0
        inv_no_counter: Counter = Counter()
        seal_risk_items: list[str] = []
        for inv in all_invs:
            st = inv.get("status") if isinstance(inv, dict) else getattr(inv, "status", "")
            ino = str((inv.get("invoice_no") if isinstance(inv, dict) else getattr(inv, "invoice_no", "")) or "")
            remark = str((inv.get("remark") if isinstance(inv, dict) else getattr(inv, "remark", "")) or "")
            ocr_raw = inv.get("ocr_data") if isinstance(inv, dict) else getattr(inv, "ocr_data", None)
            if st == "unverified":
                unverified_cnt += 1
            if ino:
                inv_no_counter[ino] += 1
            # 检测持久化在 ocr_data 或 remark 中的红章不符/缺失记录
            if isinstance(ocr_raw, str) and ocr_raw.strip().startswith("{"):
                try:
                    ocr_obj = json.loads(ocr_raw)
                    if ocr_obj.get("seal_status") == "mismatch" or ocr_obj.get("seal_verified") is False:
                        seal_risk_items.append(f"发票 {ino} 红章与销方不符")
                    elif ocr_obj.get("seal_status") == "missing":
                        seal_risk_items.append(f"发票 {ino} 未检出红色发票章")
                except Exception:
                    pass
            elif any(k in remark for k in ("印章不符", "红章不符", "未检测到发票章", "未检出印章")):
                seal_risk_items.append(f"发票 {ino}（{remark[:24]}）")

        dup_nos = [k for k, c in inv_no_counter.items() if c > 1]
        if dup_nos or unverified_cnt >= 5:
            anomalies.append(_make_finding(
                "INVOICE_DUP_OR_UNVERIFIED_BACKLOG", "high" if dup_nos else "medium",
                "发票台账存在重复或未核验积压",
                f"重复发票号 {len(dup_nos)} 组，待核验/未生凭证发票 {unverified_cnt} 张",
                "前往发票管理页排查重复入账票据，尽快批量核验并关联记账凭证",
                {"duplicate_groups": len(dup_nos), "unverified_count": unverified_cnt},
            ))

        for ext_issue in (seal_issues or []):
            desc_s = str(ext_issue.get("seal_warning") or ext_issue.get("detail") or "票据印章核验异常")
            seal_risk_items.append(desc_s)
        if seal_risk_items:
            has_mismatch = any("不符" in s or "不一致" in s for s in seal_risk_items)
            anomalies.append(_make_finding(
                "INVOICE_SEAL_RISK", "high" if has_mismatch else "medium",
                "发票印章缺失或与销方不符风险",
                f"共发现 {len(seal_risk_items)} 处印章异常：{'；'.join(seal_risk_items[:3])}",
                "核实纸质/扫描发票是否加盖合规发票专用章且抬头税号与销方一致，必要时要求重开",
                len(seal_risk_items),
            ))
    except Exception as exc:
        logger.debug("规则9/10发票与印章检查跳过: %s", exc)

    # ── 规则 11：单一往来户集中度过高 ──
    try:
        for bill_type, label in (("receivable", "应收客户"), ("payable", "应付供应商")):
            bills = ArApService.list_bills(lid, bill_type=bill_type, limit=500) or []
            by_cp: dict[str, float] = defaultdict(float)
            for b in bills:
                st = str(b.get("status") or "")
                if st in ("void", "cancelled", "settled"):
                    continue
                rem = float(b.get("unpaid_amount_fen") or b.get("remaining_amount_fen") or b.get("amount_fen") or 0.0) / 100.0
                if rem > 0:
                    cp_name = str(b.get("counterparty_name") or f"往来户#{b.get('counterparty_id')}")
                    by_cp[cp_name] += rem
            total_rem = sum(by_cp.values())
            if len(by_cp) >= 2 and total_rem >= 1000.0:
                top_cp, top_val = max(by_cp.items(), key=lambda kv: kv[1])
                ratio = top_val / total_rem * 100.0
                if ratio > 60.0:
                    anomalies.append(_make_finding(
                        "COUNTERPARTY_CONCENTRATION_HIGH", "medium",
                        f"单一{label}集中度过高",
                        f"「{top_cp}」未结余额 ¥{top_val:,.2f}，占全部{label}余额的 {ratio:.1f}%（警戒线 60%）",
                        f"加强对「{top_cp}」的信用额度管控与定期在线对账，分散集中违约风险",
                        round(ratio, 2),
                    ))
                    break
    except Exception as exc:
        logger.debug("规则11往来集中度检查跳过: %s", exc)

    # ── 规则 12：连续期间盈利下滑 / 连续亏损预警 ──
    try:
        cmp = ReportService.get_period_compare_income(lid, year, month, months=3) or {}
        periods_data = cmp.get("periods") or []
        profits: list[float] = []
        for p_item in periods_data:
            if isinstance(p_item, dict):
                if "net_profit" in p_item:
                    profits.append(float(p_item.get("net_profit") or 0.0))
                else:
                    _, _, np_val = _extract_income_totals(p_item)
                    profits.append(np_val)
        if len(profits) >= 3:
            p1, p2, p3 = profits[-3], profits[-2], profits[-1]
            if p2 < 0 and p3 < 0:
                anomalies.append(_make_finding(
                    "CONSECUTIVE_PROFIT_DECLINE", "high", "连续多期亏损预警",
                    f"近三期净利润走势：¥{p1:,.2f} → ¥{p2:,.2f} → ¥{p3:,.2f}，已连续亏损",
                    "尽快召开经营复盘会，评估盈亏平衡点并制定止损预算",
                    [round(p1, 2), round(p2, 2), round(p3, 2)],
                ))
            elif p1 > 0 and p2 < p1 * 0.85 and p3 < p2 * 0.85:
                anomalies.append(_make_finding(
                    "CONSECUTIVE_PROFIT_DECLINE", "medium", "连续期间盈利持续下滑",
                    f"近三期净利润连续下滑：¥{p1:,.2f} → ¥{p2:,.2f} → ¥{p3:,.2f}",
                    "重点对比三期营收与费用增减项，排查核心客户流失或成本上涨原因",
                    [round(p1, 2), round(p2, 2), round(p3, 2)],
                ))
    except Exception as exc:
        logger.debug("规则12连续期间对比跳过: %s", exc)

    # ── 汇总风险分值与正向建议 ──
    high_cnt = sum(1 for a in anomalies if a["severity"] == "high")
    med_cnt = sum(1 for a in anomalies if a["severity"] == "medium")
    low_cnt = sum(1 for a in anomalies if a["severity"] == "low")
    risk_score = max(0, 100 - high_cnt * 22 - med_cnt * 10 - low_cnt * 4)

    suggestions: list[str] = []
    if net_profit > 0 and profit_margin >= 15.0:
        suggestions.append("盈利能力良好，净利润率处于健康区间（≥15%）")
    if 0.0 < debt_ratio <= 45.0:
        suggestions.append("资产负债率较低，资本结构稳健、财务风险可控")
    if cash_balance > 0 and total_assets > 0:
        cash_ratio = cash_balance / total_assets * 100.0
        if cash_ratio >= 20.0:
            suggestions.append(f"货币资金充裕（占总资产 {cash_ratio:.1f}%），可结合现金预算合理安排短期稳健资金管理")
    if not anomalies:
        suggestions.append("全部 12 项核心财务与税务内控体检均未发现明显异常，账务健康状态优秀")

    result["anomalies"] = anomalies
    result["suggestions"] = suggestions
    result["risk_score"] = risk_score
    result["high_risk_count"] = high_cnt
    result["medium_risk_count"] = med_cnt
    result["low_risk_count"] = low_cnt

    status_txt = "全部 12 项体检通过（无明显异常）" if not anomalies else f"共检出 {len(anomalies)} 项风险（高危 {high_cnt} / 中危 {med_cnt} / 提示 {low_cnt}）"
    result["summary"] = (
        f"{year}年{month}月财务深度体检（健康分 {risk_score}/100）— {status_txt}\n"
        f"总资产: ¥{total_assets:,.2f} | 总负债: ¥{total_liab:,.2f} | 负债率: {debt_ratio:.1f}%\n"
        f"营业收入: ¥{revenue:,.2f} | 净利润: ¥{net_profit:,.2f} | 净利率: {profit_margin:.1f}%"
    )
    return result
