"""Nivo V2.1 统一 12 工具 AI 财务副驾驶引擎（AiCopilotService）。

核心特性：
1. 内置 12 项本地账务只读与分析工具（科目余额、资产负债表、利润表、现金流量表、试算平衡、
   往来账龄、未过账草稿凭证、发票税额汇总、银行对账未达项、凭证多维检索、12 项深度风险体检、
   混合知识库 Hybrid RAG），全部直连真实账套数据，绝不编造任何金额；
2. 100% 离线意图路由（零 `LLM_API_KEY` 完整可用）：无云端 Key 时通过精准中文意图识别自动调度
   12 项本地工具、历史 Few-Shot 凭证草稿生成与上传文档问答；配置 Key 后自动升级为云端多工具融合模式并保留离线托底；
3. 结构化互动卡片（`action_cards`）：输出 `voucher_draft`、`risk_report`、`report_snapshot`、
   `kb_citations`、`bank_statement_table`、`doc_context` 供前端一键渲染与闭环操作；
4. 对话内统一文档分流引擎 `process_chat_document(ledger_id, filename, content)`：无缝路由数电票、
   红章发票照片、扫描版银行流水表格、银行回单/报销小票与多页合同/制度 PDF。
"""
from __future__ import annotations

import datetime
import hashlib
import json
import logging
import os
import re
import threading
import time
from typing import Any, Optional

from app.repository.ai_repository import (
    invalidate_learned_memory,
    recommend_accounts_for_document,
)
from app.services import (
    AccountService,
    ArApService,
    InvoiceService,
    ReportService,
    TaxService,
    VoucherService,
    analysis_service,
    knowledge_service,
    llm_service,
)
from app.services._cache import invalidate_ledger_cache
from app.services.einvoice_parser import (
    parse_einvoice_bytes,
    parse_receipt_bytes,
)
from app.services.ocr_engine import (
    detect_and_read_seal,
    doc_to_markdown,
    extract_bank_statement_table,
    get_ocr_backend_info,
)

logger = logging.getLogger(__name__)

# ── 12 项本地账务工具 OpenAI / Anthropic 统一 Function Calling 定义 ──
COPILOT_TOOLS: list[dict] = [
    {
        "type": "function",
        "function": {
            "name": "query_account_balance",
            "description": "查询当前账套指定科目或全部科目的期初/本期/期末余额",
            "parameters": {
                "type": "object",
                "properties": {
                    "account_code": {"type": "string", "description": "可选科目编码前缀，如 1002、1122"},
                    "keyword": {"type": "string", "description": "可选科目名称关键词，如 银行存款、管理费用"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_balance_sheet",
            "description": "查询指定期间的资产负债表摘要（总资产、总负债、所有者权益与平衡校验）",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_income_statement",
            "description": "查询指定期间的利润表与营业收入、成本费用、净利润及净利率分析",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_cash_flow",
            "description": "查询指定期间的现金流量表（经营/投资/筹资活动现金净流量）",
            "parameters": {
                "type": "object",
                "properties": {
                    "method": {"type": "string", "enum": ["direct", "indirect"], "description": "direct 直接法或 indirect 间接法"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "check_trial_balance",
            "description": "执行指定期间试算平衡表检查，核验借贷发生额与余额是否严格平衡",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_arap_aging",
            "description": "查询应收账款或应付账款账龄结构与逾期分布",
            "parameters": {
                "type": "object",
                "properties": {
                    "bill_type": {"type": "string", "enum": ["receivable", "payable", "both"], "description": "receivable 应收 / payable 应付 / both 全部"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_draft_vouchers",
            "description": "查询当前期间尚未过账的草稿、待审核与已驳回凭证清单",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_invoice_summary",
            "description": "查询当前账套进项/销项发票台账汇总与预估增值税销进项税额",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_bank_reconciliation",
            "description": "查询当前账套各银行账户对账进度与未达账项数量",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_vouchers",
            "description": "按摘要关键词、金额范围或状态检索记账凭证",
            "parameters": {
                "type": "object",
                "properties": {
                    "keyword": {"type": "string", "description": "凭证摘要关键词"},
                    "min_amount": {"type": "number", "description": "最小金额（元）"},
                    "max_amount": {"type": "number", "description": "最大金额（元）"},
                    "status": {"type": "string", "description": "可选状态：draft/pending_review/approved/posted"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "analyze_financial_risks",
            "description": "执行 12 项深度财务风险全面体检（含资产负债率、亏损、税负率、草稿积压、印章风险与集中度）",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_knowledge",
            "description": "在混合检索财税知识库（含企业自定义制度/合同 PDF）中检索准则与政策并返回页码引用",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "财税法规或企业制度检索问题"},
                    "limit": {"type": "integer", "description": "返回条数，默认 4"},
                },
                "required": ["query"],
            },
        },
    },
]

# ── 12 项前端快捷财务指令清单（全 Quasar Material Icons，零 Emoji） ──
QUICK_COMMANDS: list[dict] = [
    {"id": "risk", "label": "12项风险体检", "icon": "health_and_safety", "tool": "analyze_financial_risks", "prompt": "请对本期财务做一次全面风险体检"},
    {"id": "income", "label": "利润表分析", "icon": "trending_up", "tool": "query_income_statement", "prompt": "查看本期利润表和净利润率"},
    {"id": "bs", "label": "资产负债表", "icon": "account_balance", "tool": "query_balance_sheet", "prompt": "查询本期资产负债表摘要"},
    {"id": "cf", "label": "现金流量表", "icon": "payments", "tool": "query_cash_flow", "prompt": "查询本期现金流量表"},
    {"id": "tb", "label": "试算平衡检查", "icon": "balance", "tool": "check_trial_balance", "prompt": "检查本期试算平衡表是否平衡"},
    {"id": "bal", "label": "科目余额查询", "icon": "account_balance_wallet", "tool": "query_account_balance", "prompt": "查询银行存款和主要科目余额"},
    {"id": "arap", "label": "应收应付账龄", "icon": "schedule", "tool": "query_arap_aging", "prompt": "分析当前应收和应付账龄分布"},
    {"id": "drafts", "label": "未过账草稿", "icon": "pending_actions", "tool": "query_draft_vouchers", "prompt": "列出本期所有未过账草稿和待审凭证"},
    {"id": "inv", "label": "发票与税额", "icon": "receipt_long", "tool": "query_invoice_summary", "prompt": "汇总本期进销项发票和增值税情况"},
    {"id": "bank", "label": "银行未达项", "icon": "account_balance", "tool": "query_bank_reconciliation", "prompt": "查看银行对账进度与未达账项"},
    {"id": "search_v", "label": "凭证检索", "icon": "manage_search", "tool": "search_vouchers", "prompt": "检索本期最新记账凭证"},
    {"id": "kb", "label": "财税法规检索", "icon": "menu_book", "tool": "search_knowledge", "prompt": "查询增值税税率与研发费用加计扣除政策"},
]


def _fmt_cny(val: Any) -> str:
    """将金额格式化为带千分位的人民币展示字符串。"""
    try:
        return f"¥{float(val or 0.0):,.2f}"
    except (TypeError, ValueError):
        return "¥0.00"


def _extract_amount_from_query(text_val: str) -> float:
    """从自然语言业务描述中稳健解析人民币金额（支持「万元 / 千元 / 元」单位）。"""
    raw = str(text_val or "").replace(",", "").replace("，", "")
    m_wan = re.search(r"(\d+(?:\.\d{1,4})?)\s*万", raw)
    if m_wan:
        return round(float(m_wan.group(1)) * 10000.0, 2)
    m_qian = re.search(r"(\d+(?:\.\d{1,4})?)\s*千", raw)
    if m_qian:
        return round(float(m_qian.group(1)) * 1000.0, 2)
    m_num = re.search(r"(?:[¥￥]|金额|支付|付款|收到|报销|采购|销售|共|合计)?\s*(\d+(?:\.\d{1,2})?)\s*(?:元|块|rmb|cny)?", raw, re.I)
    if m_num:
        # 跳过形如 2026 的年份数字
        for cand in re.finditer(r"(\d+(?:\.\d{1,2})?)", raw):
            val = float(cand.group(1))
            if 1990 <= val <= 2099 and "." not in cand.group(1):
                # 若紧跟“年”字则跳过
                end_pos = cand.end()
                if end_pos < len(raw) and raw[end_pos] in ("年", "-", "/"):
                    continue
            if val > 0:
                return round(val, 2)
    return 0.0


def _build_voucher_draft_from_text(
    ledger_id: int,
    description: str,
    *,
    amount: Optional[float] = None,
    voucher_date: Optional[str] = None,
    seller_name: str = "",
) -> dict:
    """结合本账套 Few-Shot 记忆、复杂规则与自然语言业务描述构造平衡凭证草稿卡片。"""
    lid = int(ledger_id)
    v_date = voucher_date or datetime.date.today().isoformat()
    amt = float(amount) if amount and amount > 0 else _extract_amount_from_query(description)
    inv_type = "output" if any(k in description for k in ("销售", "收款", "收到货款", "服务收入", "开出")) else "input"

    rec = recommend_accounts_for_document(
        lid,
        seller_name=seller_name,
        summary=description,
        amount=amt,
        invoice_type=inv_type,
    )

    entries: list[dict] = []
    if amt > 0:
        entries = [
            {
                "account_code": rec["debit_code"],
                "account_name": rec["debit_name"],
                "debit": round(amt, 2),
                "credit": 0.0,
                "summary": description[:60],
            },
            {
                "account_code": rec["credit_code"],
                "account_name": rec["credit_name"],
                "debit": 0.0,
                "credit": round(amt, 2),
                "summary": description[:60],
            },
        ]
    else:
        # 尝试复用 VoucherService.generate_from_text 解析金额和分录
        try:
            gen = VoucherService.generate_from_text(lid, description)
            if isinstance(gen, dict) and gen.get("entries"):
                entries = gen["entries"]
                amt = sum(float(e.get("debit") or 0) for e in entries)
        except Exception:
            pass

    total_dr = round(sum(float(e.get("debit") or 0) for e in entries), 2)
    total_cr = round(sum(float(e.get("credit") or 0) for e in entries), 2)
    return {
        "type": "voucher_draft",
        "title": "AI 凭证草稿建议",
        "date": v_date,
        "description": description[:120],
        "entries": entries,
        "total_debit": total_dr,
        "total_credit": total_cr,
        "balanced": abs(total_dr - total_cr) <= 0.01 and total_dr > 0,
        "account_recommendation": rec,
        "seal_info": None,
        "invoice_payload": None,
    }


def _answer_from_doc_context(doc_context: dict, question: str) -> tuple[str, list[dict]]:
    """基于当前对话激活的上传文档上下文执行离线 BM25 切片检索并输出带页码溯源的回答。"""
    filename = str(doc_context.get("filename") or "上传文档")
    md_text = str(doc_context.get("markdown") or "")
    pages = doc_context.get("pages") or []
    if not md_text and pages:
        md_text = "\n\n".join(f"<!-- page: {p.get('page', idx+1)} -->\n{p.get('markdown') or p.get('text') or ''}" for idx, p in enumerate(pages))

    chunks = knowledge_service.chunk_markdown_document(
        md_text,
        title=filename,
        category="当前文档",
        block_size=320,
        overlap=60,
        force_chunk=True,
    )
    if not chunks:
        return f"当前文档「{filename}」暂无可检索文本内容。", []

    q_tokens = set(knowledge_service._tokenize_cjk(question))
    scored: list[tuple[float, dict]] = []
    for ch in chunks:
        c_toks = knowledge_service._tokenize_cjk(ch["content"])
        overlap = sum(1 for tk in c_toks if tk in q_tokens)
        if overlap > 0:
            scored.append((float(overlap) / max(1.0, len(c_toks) ** 0.35), ch))
    if not scored:
        scored = [(0.5, ch) for ch in chunks[:3]]
    scored.sort(key=lambda pair: pair[0], reverse=True)
    top = scored[:3]

    citations: list[dict] = []
    lines = [f"基于当前上传文档 **「{filename}」**（共 {doc_context.get('page_count') or len(pages) or 1} 页）检索到以下最相关条款：", ""]
    for sc, ch in top:
        pno = int(ch.get("page") or 1)
        cite = f"[来源: {filename} · 第{pno}页]"
        snippet = ch["content"].strip()
        lines.append(f"- {cite}\n  {snippet}")
        citations.append({
            "citation": cite,
            "title": filename,
            "page": pno,
            "snippet": snippet[:220],
            "score": round(sc, 3),
        })
    return "\n".join(lines), citations


class AiCopilotService:
    """统一 12 工具 AI 财务副驾驶服务（全方法线程安全，可直接经 `asyncio.to_thread` 调用）。"""

    @staticmethod
    def get_engine_status() -> dict:
        """返回当前 AI 副驾驶运行模式（离线/云端融合）、OCR 状态与工具数元数据。"""
        cfg = llm_service.get_llm_config()
        ocr_info = get_ocr_backend_info()
        hybrid = bool(cfg["has_llm_key"])
        return {
            "mode": "hybrid" if hybrid else "offline",
            "label": "云端大模型 + 离线引擎融合" if hybrid else "离线智能引擎就绪 · 12 项本地账务工具",
            "has_llm_key": hybrid,
            "has_vlm_key": bool(cfg["has_vlm_key"]),
            "has_paddleocr_vl": bool(cfg["has_paddleocr_vl"]),
            "provider": cfg["provider"] if hybrid else "local_offline",
            "model": cfg["model"] if hybrid else "Nivo-Finance-Router-v2",
            "ocr_available": bool(ocr_info["available"]),
            "ocr_engine": str(ocr_info["engine_name"] or ""),
            "tool_count": len(COPILOT_TOOLS),
        }

    @staticmethod
    def get_quick_commands() -> list[dict]:
        """返回 12 项快捷财务指令按钮配置（全 Quasar Material Icons，零 Emoji）。"""
        return list(QUICK_COMMANDS)

    @staticmethod
    def execute_tool(
        tool_name: str,
        arguments: Optional[dict] = None,
        *,
        ledger_id: int,
        year: int,
        month: int,
    ) -> tuple[dict, list[dict], str]:
        """执行指定本地账务工具并返回 `(原始结构化数据, 互动卡片列表, 离线可读 Markdown 回答)`。"""
        args = arguments or {}
        lid = int(ledger_id)
        yr = int(year)
        mn = int(month)
        period = f"{yr:04d}-{mn:02d}"
        cards: list[dict] = []

        # ── 工具 1：科目余额查询 ──
        if tool_name == "query_account_balance":
            code = str(args.get("account_code") or "").strip()
            kw = str(args.get("keyword") or "").strip()
            balances = ReportService.get_account_balances(lid, yr, mn) or []
            filtered = balances
            if code:
                filtered = [b for b in filtered if str(b.get("account_code") or "").startswith(code)]
            if kw:
                filtered = [b for b in filtered if kw in str(b.get("account_name") or "") or kw in str(b.get("account_code") or "")]
            non_zero = [b for b in filtered if abs(float(b.get("closing_balance") or 0)) > 0.001 or abs(float(b.get("period_debit") or 0)) > 0.001]
            show = (non_zero or filtered)[:20]
            rows = [
                {
                    "code": str(b.get("account_code") or ""),
                    "name": str(b.get("account_name") or ""),
                    "category": str(b.get("category") or ""),
                    "closing": round(float(b.get("closing_balance") or 0.0), 2),
                }
                for b in show
            ]
            cards.append({
                "type": "report_snapshot",
                "title": f"{period} 科目余额快照",
                "report_kind": "account_balance",
                "period": period,
                "metrics": [{"label": "命中科目数", "value": f"{len(rows)} 项", "tone": "default"}],
                "rows": rows[:10],
            })
            if not rows:
                md = f"**{period} 科目余额查询**：暂无匹配科目的余额记录。"
            else:
                lines = [f"### {period} 科目余额查询（前 {len(rows)} 项）", "", "| 科目编码 | 科目名称 | 类别 | 期末余额 |", "| :--- | :--- | :---: | ---: |"]
                for r in rows[:12]:
                    lines.append(f"| {r['code']} | {r['name']} | {r['category']} | {_fmt_cny(r['closing'])} |")
                md = "\n".join(lines)
            return {"period": period, "count": len(rows), "balances": rows}, cards, md

        # ── 工具 2：资产负债表摘要 ──
        if tool_name == "query_balance_sheet":
            bs = ReportService.get_balance_sheet(lid, yr, mn) or {}
            ta = float(bs.get("total_assets") or 0.0)
            tl_raw = bs.get("total_liab") if bs.get("total_liab") is not None else bs.get("total_liabilities")
            tl = float(tl_raw or 0.0)
            te = float(bs.get("total_equity") or 0.0)
            bal_ok = abs(ta - (tl + te)) <= 0.05
            dr = (tl / ta * 100.0) if ta > 0 else 0.0
            cards.append({
                "type": "report_snapshot",
                "title": f"{period} 资产负债表摘要",
                "report_kind": "balance_sheet",
                "period": period,
                "metrics": [
                    {"label": "资产总计", "value": _fmt_cny(ta), "tone": "default"},
                    {"label": "负债合计", "value": _fmt_cny(tl), "tone": "warn" if dr > 70 else "default"},
                    {"label": "所有者权益", "value": _fmt_cny(te), "tone": "good" if te >= 0 else "danger"},
                    {"label": "资产负债率", "value": f"{dr:.1f}%", "tone": "danger" if dr > 90 else ("warn" if dr > 70 else "good")},
                ],
                "rows": [],
            })
            md = (
                f"### {period} 资产负债表摘要\n\n"
                f"- **资产总计**：{_fmt_cny(ta)}\n"
                f"- **负债合计**：{_fmt_cny(tl)}（资产负债率 **{dr:.1f}%**）\n"
                f"- **所有者权益合计**：{_fmt_cny(te)}\n"
                f"- **恒等式校验**：{'平衡（资产 = 负债 + 权益）' if bal_ok else f'存在差额 {_fmt_cny(abs(ta - tl - te))}'}"
            )
            return {"period": period, "total_assets": ta, "total_liabilities": tl, "total_equity": te, "debt_ratio": round(dr, 2), "balanced": bal_ok}, cards, md

        # ── 工具 3：利润表与净利分析 ──
        if tool_name == "query_income_statement":
            inc = ReportService.get_income_statement(lid, yr, mn) or {}
            rev, exp, net = analysis_service._extract_income_totals(inc)
            margin = (net / rev * 100.0) if rev > 0 else 0.0
            cards.append({
                "type": "report_snapshot",
                "title": f"{period} 利润表摘要",
                "report_kind": "income_statement",
                "period": period,
                "metrics": [
                    {"label": "累计营业收入", "value": _fmt_cny(rev), "tone": "default"},
                    {"label": "累计成本费用", "value": _fmt_cny(exp), "tone": "default"},
                    {"label": "累计净利润", "value": _fmt_cny(net), "tone": "good" if net >= 0 else "danger"},
                    {"label": "净利润率", "value": f"{margin:.1f}%", "tone": "good" if margin >= 10 else ("warn" if margin >= 0 else "danger")},
                ],
                "rows": [],
            })
            md = (
                f"### {period} 利润表分析\n\n"
                f"- **本年累计营业收入**：{_fmt_cny(rev)}\n"
                f"- **本年累计成本费用**：{_fmt_cny(exp)}\n"
                f"- **本年累计净利润**：{_fmt_cny(net)}（净利润率 **{margin:.1f}%**）"
            )
            return {"period": period, "revenue": rev, "expense": exp, "net_profit": net, "profit_margin": round(margin, 2)}, cards, md

        # ── 工具 4：现金流量表 ──
        if tool_name == "query_cash_flow":
            method = str(args.get("method") or "direct")
            if method not in ("direct", "indirect"):
                method = "direct"
            cf = ReportService.get_cash_flow_statement(lid, yr, mn, method=method) or {}
            op_net = float(((cf.get("operating") or {}).get("net")) or 0.0)
            inv_net = float(((cf.get("investing") or {}).get("net")) or 0.0)
            fin_net = float(((cf.get("financing") or {}).get("net")) or 0.0)
            net_chg = float(cf.get("net_cash_change") or (op_net + inv_net + fin_net))
            cards.append({
                "type": "report_snapshot",
                "title": f"{period} 现金流量表（{'直接法' if method == 'direct' else '间接法'}）",
                "report_kind": "cash_flow",
                "period": period,
                "metrics": [
                    {"label": "经营活动净额", "value": _fmt_cny(op_net), "tone": "good" if op_net >= 0 else "warn"},
                    {"label": "投资活动净额", "value": _fmt_cny(inv_net), "tone": "default"},
                    {"label": "筹资活动净额", "value": _fmt_cny(fin_net), "tone": "default"},
                    {"label": "现金净增加额", "value": _fmt_cny(net_chg), "tone": "good" if net_chg >= 0 else "warn"},
                ],
                "rows": [],
            })
            md = (
                f"### {period} 现金流量表（{'直接法' if method == 'direct' else '间接法'}）\n\n"
                f"- **经营活动现金流量净额**：{_fmt_cny(op_net)}\n"
                f"- **投资活动现金流量净额**：{_fmt_cny(inv_net)}\n"
                f"- **筹资活动现金流量净额**：{_fmt_cny(fin_net)}\n"
                f"- **现金及现金等价物净增加额**：{_fmt_cny(net_chg)}"
            )
            return {"period": period, "method": method, "operating_net": op_net, "investing_net": inv_net, "financing_net": fin_net, "net_cash_change": net_chg}, cards, md

        # ── 工具 5：试算平衡表检查 ──
        if tool_name == "check_trial_balance":
            balances = ReportService.get_account_balances(lid, yr, mn) or []
            p_dr = round(sum(float(b.get("period_debit") or 0) for b in balances), 2)
            p_cr = round(sum(float(b.get("period_credit") or 0) for b in balances), 2)
            diff = round(abs(p_dr - p_cr), 2)
            is_bal = diff <= 0.01
            cards.append({
                "type": "report_snapshot",
                "title": f"{period} 试算平衡校验",
                "report_kind": "trial_balance",
                "period": period,
                "metrics": [
                    {"label": "本期借方合计", "value": _fmt_cny(p_dr), "tone": "default"},
                    {"label": "本期贷方合计", "value": _fmt_cny(p_cr), "tone": "default"},
                    {"label": "试算差额", "value": _fmt_cny(diff), "tone": "good" if is_bal else "danger"},
                    {"label": "状态", "value": "试算平衡" if is_bal else "存在不平衡", "tone": "good" if is_bal else "danger"},
                ],
                "rows": [],
            })
            md = (
                f"### {period} 试算平衡表检查\n\n"
                f"- **本期借方发生额合计**：{_fmt_cny(p_dr)}\n"
                f"- **本期贷方发生额合计**：{_fmt_cny(p_cr)}\n"
                f"- **校验结论**：{'试算严格平衡（差额 ¥0.00）' if is_bal else f'检测到借贷不平衡，差额 {_fmt_cny(diff)}，请立即排查分录'}"
            )
            return {"period": period, "period_debit": p_dr, "period_credit": p_cr, "diff": diff, "balanced": is_bal}, cards, md

        # ── 工具 6：应收/应付账龄分析 ──
        if tool_name == "query_arap_aging":
            btype = str(args.get("bill_type") or "both")
            as_of_arg = str(args.get("as_of_date") or "").strip() or None
            targets = ["receivable", "payable"] if btype == "both" else [btype]
            aging_data: dict[str, Any] = {}
            md_lines = [f"### {period} 往来应收/应付账龄分析", ""]
            metrics: list[dict] = []
            for bt in targets:
                rep = ArApService.get_aging_report(lid, bill_type=bt, as_of_date=as_of_arg) or {}
                summary = rep.get("summary") or {}
                rows = rep.get("rows") or []
                total_fen = (
                    summary.get("total_remaining_fen")
                    if summary.get("total_remaining_fen") is not None
                    else rep.get("total_unpaid_fen", rep.get("total_fen", 0))
                )
                overdue_fen = (
                    summary.get("overdue_fen")
                    if summary.get("overdue_fen") is not None
                    else rep.get("overdue_fen", 0)
                )
                total_yuan = float(total_fen or 0.0) / 100.0
                overdue_yuan = float(overdue_fen or 0.0) / 100.0
                buckets = rep.get("buckets") or {
                    "not_due": round(sum(float(r.get("not_due_fen") or 0) for r in rows) / 100.0, 2),
                    "d1_30": round(sum(float(r.get("d1_30_fen") or 0) for r in rows) / 100.0, 2),
                    "d31_60": round(sum(float(r.get("d31_60_fen") or 0) for r in rows) / 100.0, 2),
                    "d61_90": round(sum(float(r.get("d61_90_fen") or 0) for r in rows) / 100.0, 2),
                    "d91_180": round(sum(float(r.get("d91_180_fen") or 0) for r in rows) / 100.0, 2),
                    "d180_plus": round(sum(float(r.get("d180_plus_fen") or 0) for r in rows) / 100.0, 2),
                }
                lbl = "应收账款" if bt == "receivable" else "应付账款"
                aging_data[bt] = {"total": round(total_yuan, 2), "overdue": round(overdue_yuan, 2), "buckets": buckets}
                metrics.append({"label": f"{lbl}未结", "value": _fmt_cny(total_yuan), "tone": "warn" if overdue_yuan > 0 else "default"})
                md_lines.append(f"- **{lbl}未结总额**：{_fmt_cny(total_yuan)}（其中已逾期 **{_fmt_cny(overdue_yuan)}**）")
            cards.append({
                "type": "report_snapshot",
                "title": f"{period} 往来账龄快照",
                "report_kind": "arap_aging",
                "period": period,
                "metrics": metrics,
                "rows": [],
            })
            return {"period": period, "aging": aging_data}, cards, "\n".join(md_lines)

        # ── 工具 7：未过账草稿凭证查询 ──
        if tool_name == "query_draft_vouchers":
            all_v = VoucherService.get_all(lid, year=yr, month=mn, limit=300) or []
            unposted = []
            for v in all_v:
                st = v.get("status") if isinstance(v, dict) else getattr(v, "status", "")
                if st in ("draft", "pending_review", "rejected"):
                    unposted.append({
                        "voucher_no": v.get("voucher_no") if isinstance(v, dict) else getattr(v, "voucher_no", ""),
                        "date": v.get("date") if isinstance(v, dict) else getattr(v, "date", ""),
                        "description": v.get("description") if isinstance(v, dict) else getattr(v, "description", ""),
                        "amount": round(float((v.get("total_debit") if isinstance(v, dict) else getattr(v, "total_debit", 0)) or 0.0), 2),
                        "status": st,
                    })
            cards.append({
                "type": "report_snapshot",
                "title": f"{period} 未过账凭证清单",
                "report_kind": "draft_vouchers",
                "period": period,
                "metrics": [{"label": "未过账总数", "value": f"{len(unposted)} 张", "tone": "warn" if unposted else "good"}],
                "rows": unposted[:10],
            })
            if not unposted:
                md = f"### {period} 未过账凭证查询\n\n本期所有记账凭证均已过账，**无草稿或待审积压**。"
            else:
                lines = [f"### {period} 未过账凭证（共 {len(unposted)} 张）", "", "| 凭证号 | 日期 | 状态 | 摘要 | 金额 |", "| :--- | :---: | :---: | :--- | ---: |"]
                for u in unposted[:15]:
                    lines.append(f"| {u['voucher_no']} | {u['date']} | {u['status']} | {u['description'][:24]} | {_fmt_cny(u['amount'])} |")
                md = "\n".join(lines)
            return {"period": period, "count": len(unposted), "vouchers": unposted[:30]}, cards, md

        # ── 工具 8：发票台账与销进项税额汇总 ──
        if tool_name == "query_invoice_summary":
            inv_sum = InvoiceService.get_summary(lid, yr, mn) or {}
            tax_sum = TaxService.get_summary(lid, yr, mn) or {}
            in_cnt = int(inv_sum.get("input_count") or 0)
            in_tot = float(inv_sum.get("input_total") or 0.0)
            out_cnt = int(inv_sum.get("output_count") or 0)
            out_tot = float(inv_sum.get("output_total") or 0.0)
            unver = int(inv_sum.get("unverified_count") or 0)
            vat_out = float(tax_sum.get("output_tax", tax_sum.get("vat_output", 0)) or 0.0)
            vat_in = float(tax_sum.get("input_tax", tax_sum.get("vat_input", 0)) or 0.0)
            cards.append({
                "type": "report_snapshot",
                "title": f"{period} 发票与增值税汇总",
                "report_kind": "invoice_summary",
                "period": period,
                "metrics": [
                    {"label": f"进项发票（{in_cnt}张）", "value": _fmt_cny(in_tot), "tone": "default"},
                    {"label": f"销项发票（{out_cnt}张）", "value": _fmt_cny(out_tot), "tone": "default"},
                    {"label": "待核验发票", "value": f"{unver} 张", "tone": "warn" if unver > 0 else "good"},
                    {"label": "估算应交增值税", "value": _fmt_cny(vat_out - vat_in), "tone": "default"},
                ],
                "rows": [],
            })
            md = (
                f"### {period} 发票台账与税额汇总\n\n"
                f"- **进项发票**：{in_cnt} 张，价税合计 {_fmt_cny(in_tot)}\n"
                f"- **销项发票**：{out_cnt} 张，价税合计 {_fmt_cny(out_tot)}\n"
                f"- **待核验发票**：{unver} 张\n"
                f"- **销项税额 / 进项税额**：{_fmt_cny(vat_out)} / {_fmt_cny(vat_in)}（差额 {_fmt_cny(vat_out - vat_in)}）"
            )
            return {"period": period, "invoice_summary": inv_sum, "tax_summary": tax_sum}, cards, md

        # ── 工具 9：银行对账未达项状态 ──
        if tool_name == "query_bank_reconciliation":
            banks = AccountService.get_bank_accounts(lid) or []
            bank_rows = []
            total_unmatched = 0
            for ba in banks:
                bid = ba.get("id") if isinstance(ba, dict) else getattr(ba, "id", None)
                bname = ba.get("bank_name") if isinstance(ba, dict) else getattr(ba, "bank_name", "银行账户")
                unm = AccountService.get_unmatched(lid, bid) if bid else []
                cnt = len(unm or [])
                total_unmatched += cnt
                bank_rows.append({"bank_id": bid, "bank_name": bname, "unmatched_count": cnt})
            cards.append({
                "type": "report_snapshot",
                "title": "银行对账未达项状态",
                "report_kind": "bank_reconciliation",
                "period": period,
                "metrics": [
                    {"label": "银行账户数", "value": f"{len(bank_rows)} 个", "tone": "default"},
                    {"label": "未达对账流水", "value": f"{total_unmatched} 笔", "tone": "warn" if total_unmatched > 0 else "good"},
                ],
                "rows": bank_rows,
            })
            if not bank_rows:
                md = "### 银行对账未达项状态\n\n当前账套尚未配置银行账户，可在「银行对账」页新增账户并导入扫描流水。"
            else:
                lines = [f"### 银行对账进度（共 {len(bank_rows)} 个账户，未达流水 {total_unmatched} 笔）", ""]
                for br in bank_rows:
                    lines.append(f"- **{br['bank_name']}**：未匹配流水 **{br['unmatched_count']} 笔**")
                md = "\n".join(lines)
            return {"bank_accounts": bank_rows, "total_unmatched": total_unmatched}, cards, md

        # ── 工具 10：凭证多维检索 ──
        if tool_name == "search_vouchers":
            kw = str(args.get("keyword") or "").strip()
            min_amt = args.get("min_amount")
            max_amt = args.get("max_amount")
            st_filter = args.get("status")
            v_list = VoucherService.get_all(lid, year=yr, month=mn, status=st_filter, limit=200) or []
            matched = []
            for v in v_list:
                vno = v.get("voucher_no") if isinstance(v, dict) else getattr(v, "voucher_no", "")
                vdt = v.get("date") if isinstance(v, dict) else getattr(v, "date", "")
                vdesc = str((v.get("description") if isinstance(v, dict) else getattr(v, "description", "")) or "")
                vamt = float((v.get("total_debit") if isinstance(v, dict) else getattr(v, "total_debit", 0)) or 0.0)
                vst = v.get("status") if isinstance(v, dict) else getattr(v, "status", "")
                if kw and (kw not in vdesc and kw not in str(vno)):
                    continue
                if min_amt is not None and vamt < float(min_amt):
                    continue
                if max_amt is not None and vamt > float(max_amt):
                    continue
                matched.append({"voucher_no": vno, "date": vdt, "description": vdesc, "amount": round(vamt, 2), "status": vst})
            cards.append({
                "type": "report_snapshot",
                "title": f"{period} 凭证检索结果",
                "report_kind": "voucher_search",
                "period": period,
                "metrics": [{"label": "命中凭证", "value": f"{len(matched)} 张", "tone": "default"}],
                "rows": matched[:10],
            })
            if not matched:
                md = f"### {period} 凭证检索\n\n未找到符合条件的记账凭证。"
            else:
                lines = [f"### {period} 凭证检索（命中 {len(matched)} 张，展示前 {min(len(matched), 12)} 张）", "", "| 凭证号 | 日期 | 状态 | 摘要 | 金额 |", "| :--- | :---: | :---: | :--- | ---: |"]
                for m in matched[:12]:
                    lines.append(f"| {m['voucher_no']} | {m['date']} | {m['status']} | {m['description'][:26]} | {_fmt_cny(m['amount'])} |")
                md = "\n".join(lines)
            return {"period": period, "count": len(matched), "vouchers": matched[:30]}, cards, md

        # ── 工具 11：12 项深度财务风险全面体检 ──
        if tool_name == "analyze_financial_risks":
            rep = analysis_service.analyze_period(lid, yr, mn)
            cards.append({
                "type": "risk_report",
                "title": f"{period} 12 项深度财务风险体检",
                "period": period,
                "risk_score": rep.get("risk_score", 100),
                "rules_checked": rep.get("rules_checked", 12),
                "high_risk_count": rep.get("high_risk_count", 0),
                "medium_risk_count": rep.get("medium_risk_count", 0),
                "low_risk_count": rep.get("low_risk_count", 0),
                "anomalies": rep.get("anomalies") or [],
                "suggestions": rep.get("suggestions") or [],
            })
            lines = [f"### {period} 财务深度体检报告（健康分 **{rep.get('risk_score', 100)}/100**，已检查 **12** 项规则）", ""]
            anomalies = rep.get("anomalies") or []
            if not anomalies:
                lines.append("全部 12 项财务、税务与内控风险规则均已通过，暂未发现异常风险。")
            else:
                sev_map = {"high": "高危", "medium": "中危", "low": "提示"}
                for idx, a in enumerate(anomalies, 1):
                    lines.append(f"{idx}. **[{sev_map.get(a['severity'], '提示')}] {a['title']}**：{a['detail']}  \n   建议：{a['suggestion']}")
            if rep.get("suggestions"):
                lines.append("\n**正向财务亮点与建议**：")
                for s in rep["suggestions"]:
                    lines.append(f"- {s}")
            return rep, cards, "\n".join(lines)

        # ── 工具 12：混合检索财税知识库 Hybrid RAG ──
        if tool_name == "search_knowledge":
            q = str(args.get("query") or "").strip()
            lim = int(args.get("limit") or 4)
            hits = knowledge_service.search(q, limit=lim, ledger_id=lid)
            cites = [
                {
                    "citation": h["citation"],
                    "title": h["title"],
                    "page": h["page"],
                    "snippet": h["snippet"],
                    "score": h["score"],
                }
                for h in hits
            ]
            if cites:
                cards.append({
                    "type": "kb_citations",
                    "title": f"知识库溯源引用（命中 {len(cites)} 条）",
                    "citations": cites,
                })
                lines = [f"### 财税知识库检索结果（关键词：{q}）", ""]
                for h in hits:
                    lines.append(f"- {h['citation']} **{h['title']}**：{h['content']}")
                md = "\n".join(lines)
            else:
                md = f"在内置财税知识库及当前账套导入制度中未检索到与「{q}」直接相关的条目，您可上传企业制度或合同 PDF 扩充知识库。"
            return {"query": q, "count": len(cites), "hits": cites}, cards, md

        return {"error": f"未知工具: {tool_name}"}, [], f"暂不支持工具「{tool_name}」。"

    @staticmethod
    def _route_offline_intent(
        user_message: str,
        *,
        ledger_id: int,
        year: int,
        month: int,
        doc_context: Optional[dict] = None,
    ) -> tuple[str, list[str], list[dict], list[dict]]:
        """100% 离线中文意图路由器：无云端 API Key 时精准调度 12 项账务工具、凭证生成与文档问答。"""
        q = str(user_message or "").strip()
        ql = q.lower()

        # 1) 若存在激活的上传文档上下文且用户提问指向文档/合同/制度/条款，优先执行文档溯源问答
        if doc_context and doc_context.get("markdown"):
            doc_hints = ("文档", "合同", "附件", "这份", "上面", "刚才上传", "制度", "条款", "违约", "付款条件", "第几页", "里面", "内容")
            if any(h in q for h in doc_hints):
                reply, cites = _answer_from_doc_context(doc_context, q)
                cards = [{"type": "kb_citations", "title": f"文档溯源引用（{doc_context.get('filename')}）", "citations": cites}] if cites else []
                return reply, ["doc_context_qa"], cards, cites

        # 2) 凭证生成意图（含金额或明确做账指令）
        voucher_verbs = ("生成凭证", "做一张凭证", "帮我做账", "怎么记账", "分录怎么写", "记账凭证", "做分录", "录一张凭证")
        business_verbs = ("支付", "付款", "报销", "采购", "购买", "收到", "收款", "销售")
        parsed_amt = _extract_amount_from_query(q)
        if any(v in q for v in voucher_verbs) or (parsed_amt > 0 and any(b in q for b in business_verbs) and not any(k in q for k in ("搜索", "检索", "查询", "大于", "超过"))):
            card = _build_voucher_draft_from_text(ledger_id, q, amount=parsed_amt if parsed_amt > 0 else None)
            rec = card["account_recommendation"]
            if card["entries"]:
                ent_lines = [
                    f"- 借：{e['account_code']} {e['account_name']} {_fmt_cny(e['debit'])}"
                    if e["debit"] > 0
                    else f"- 贷：{e['account_code']} {e['account_name']} {_fmt_cny(e['credit'])}"
                    for e in card["entries"]
                ]
                reply = (
                    f"### 已为您生成平衡凭证草稿\n\n"
                    f"- **推荐来源**：{rec['reason']}（置信度 {int(rec['confidence'] * 100)}%）\n"
                    + "\n".join(ent_lines)
                    + "\n\n可直接在下方互动卡片点击 **「保存为草稿凭证」** 一键入账。"
                )
            else:
                reply = (
                    f"已按 **{rec['reason']}** 推荐科目：借 **{rec['debit_code']} {rec['debit_name']}** / "
                    f"贷 **{rec['credit_code']} {rec['credit_name']}**；请在描述中补充具体金额（如「支付云服务费 5000 元」）即可生成可保存的平衡凭证草稿。"
                )
            return reply, ["build_voucher_draft"], [card], []

        # 3) 精准路由至 12 项本地账务工具
        if any(k in q for k in ("体检", "风险", "异常检测", "健康", "审计检查", "风险检查")):
            _, cards, md = AiCopilotService.execute_tool("analyze_financial_risks", {}, ledger_id=ledger_id, year=year, month=month)
            return md, ["analyze_financial_risks"], cards, []

        if any(k in q for k in ("资产负债表", "总资产", "总负债", "所有者权益", "资产负债率")):
            _, cards, md = AiCopilotService.execute_tool("query_balance_sheet", {}, ledger_id=ledger_id, year=year, month=month)
            return md, ["query_balance_sheet"], cards, []

        if any(k in q for k in ("利润表", "损益表", "净利润", "营业收入", "净利率", "毛利", "赚了多少", "盈利")):
            _, cards, md = AiCopilotService.execute_tool("query_income_statement", {}, ledger_id=ledger_id, year=year, month=month)
            return md, ["query_income_statement"], cards, []

        if any(k in q for k in ("现金流", "现金流量表", "经营活动现金")):
            method = "indirect" if "间接" in q else "direct"
            _, cards, md = AiCopilotService.execute_tool("query_cash_flow", {"method": method}, ledger_id=ledger_id, year=year, month=month)
            return md, ["query_cash_flow"], cards, []

        if any(k in q for k in ("试算平衡", "借贷平衡", "平不平")):
            _, cards, md = AiCopilotService.execute_tool("check_trial_balance", {}, ledger_id=ledger_id, year=year, month=month)
            return md, ["check_trial_balance"], cards, []

        if any(k in q for k in ("账龄", "逾期", "应收账款", "应付账款", "欠款", "催收")):
            bt = "receivable" if ("应收" in q and "应付" not in q) else ("payable" if ("应付" in q and "应收" not in q) else "both")
            _, cards, md = AiCopilotService.execute_tool("query_arap_aging", {"bill_type": bt}, ledger_id=ledger_id, year=year, month=month)
            return md, ["query_arap_aging"], cards, []

        if any(k in q for k in ("草稿", "未过账", "待审核", "驳回凭证")):
            _, cards, md = AiCopilotService.execute_tool("query_draft_vouchers", {}, ledger_id=ledger_id, year=year, month=month)
            return md, ["query_draft_vouchers"], cards, []

        if any(k in q for k in ("发票汇总", "发票台账", "进项发票", "销项发票", "增值税汇总", "本期发票", "税额汇总")):
            _, cards, md = AiCopilotService.execute_tool("query_invoice_summary", {}, ledger_id=ledger_id, year=year, month=month)
            return md, ["query_invoice_summary"], cards, []

        if any(k in q for k in ("银行对账", "未达账", "未达项", "银行流水匹配")):
            _, cards, md = AiCopilotService.execute_tool("query_bank_reconciliation", {}, ledger_id=ledger_id, year=year, month=month)
            return md, ["query_bank_reconciliation"], cards, []

        if any(k in q for k in ("检索凭证", "查凭证", "搜索凭证", "找凭证", "最新凭证")) or ("凭证" in q and any(k in q for k in ("大于", "超过", "以上", "小于", "查", "找"))):
            min_a = parsed_amt if any(k in q for k in ("大于", "超过", "以上", ">=")) and parsed_amt > 0 else None
            max_a = parsed_amt if any(k in q for k in ("小于", "低于", "以下", "<=")) and parsed_amt > 0 else None
            kw_m = re.search(r"(?:包含|关键词|关于|摘要)\s*[：:「\"']?([\u4e00-\u9fffA-Za-z0-9]{2,16})", q)
            kw_val = kw_m.group(1) if kw_m else ""
            _, cards, md = AiCopilotService.execute_tool(
                "search_vouchers",
                {"keyword": kw_val, "min_amount": min_a, "max_amount": max_a},
                ledger_id=ledger_id,
                year=year,
                month=month,
            )
            return md, ["search_vouchers"], cards, []

        if any(k in q for k in ("科目余额", "余额", "银行存款", "库存现金", "管理费用", "主营业务")) or re.search(r"\b[1-6]\d{3}\b", ql):
            code_m = re.search(r"\b([1-6]\d{3,5})\b", ql)
            code_val = code_m.group(1) if code_m else ""
            kw_val = ""
            for acct_kw in ("银行存款", "库存现金", "应收账款", "应付账款", "管理费用", "销售费用", "固定资产", "应交税费", "主营业务收入"):
                if acct_kw in q:
                    kw_val = acct_kw
                    break
            _, cards, md = AiCopilotService.execute_tool(
                "query_account_balance",
                {"account_code": code_val, "keyword": kw_val},
                ledger_id=ledger_id,
                year=year,
                month=month,
            )
            return md, ["query_account_balance"], cards, []

        # 4) 若有文档上下文且未命中特定报表，优先混合搜索当前文档与知识库
        if doc_context and doc_context.get("markdown"):
            doc_reply, doc_cites = _answer_from_doc_context(doc_context, q)
            if doc_cites and doc_cites[0]["score"] >= 0.4:
                return doc_reply, ["doc_context_qa"], [{"type": "kb_citations", "title": f"文档溯源（{doc_context.get('filename')}）", "citations": doc_cites}], doc_cites

        # 5) 混合知识库 Hybrid RAG 检索（财税法规、会计准则、用户导入制度 PDF）
        kb_data, kb_cards, kb_md = AiCopilotService.execute_tool(
            "search_knowledge", {"query": q, "limit": 4}, ledger_id=ledger_id, year=year, month=month,
        )
        if kb_data.get("count", 0) > 0:
            return kb_md, ["search_knowledge"], kb_cards, kb_data.get("hits") or []

        # 6) 最终综合经营速览兜底（绝不回空话）
        _, risk_cards, risk_md = AiCopilotService.execute_tool("analyze_financial_risks", {}, ledger_id=ledger_id, year=year, month=month)
        intro = (
            "离线智能财务引擎已为您生成当前期间经营体检摘要；您也可以直接提问如："
            "「查银行存款余额」「看利润表」「查未过账草稿凭证」「支付云主机托管费 5000 元生成凭证」或上传发票/合同/银行流水。\n\n"
        )
        return intro + risk_md, ["analyze_financial_risks"], risk_cards, []

    @staticmethod
    def _is_actor_read_only(actor: Optional[dict], ledger_id: int) -> bool:
        """校验调用者账套权限并返回其是否处于 AI 经营参谋只读分析模式（无 `ai_write_voucher` 权限）。"""
        if actor is None:
            return False
        from app.services.auth_service import AuthService

        if not AuthService.can_access_ledger(actor, ledger_id):
            raise PermissionError("无权访问未授权的企业账套数据")
        return not AuthService.check_permission(actor, "ai_write_voucher", ledger_id=ledger_id)

    @staticmethod
    def _apply_read_only_guard(result: dict, read_only: bool) -> dict:
        """在只读模式下剥离可写凭证草稿卡片并附加清晰的只读分析提示。"""
        out = dict(result)
        out["read_only"] = bool(read_only)
        if not read_only:
            return out
        raw_cards = list(out.get("action_cards") or [])
        had_draft = any(isinstance(c, dict) and c.get("type") == "voucher_draft" for c in raw_cards)
        safe_cards = [c for c in raw_cards if not (isinstance(c, dict) and c.get("type") == "voucher_draft")]
        out["action_cards"] = safe_cards
        if had_draft:
            note = "\n\n> 当前角色处于「AI 经营参谋 · 只读分析模式」，仅提供财务分析、12 项风险体检与制度问答，不开放直接保存凭证草稿。"
            out["reply"] = (str(out.get("reply") or "").rstrip() + note).strip()
        return out

    @classmethod
    def chat(
        cls,
        ledger_id: int,
        year: int,
        month: int,
        user_message: str,
        *,
        history: Optional[list[dict]] = None,
        doc_context: Optional[dict] = None,
        actor: Optional[dict] = None,
    ) -> dict:
        """统一财务副驾驶对话入口（无 API Key 100% 离线完整可用；传入 `actor` 时自动执行多账套隔离与只读分析模式保护）。"""
        t0 = time.perf_counter()
        lid = int(ledger_id)
        yr = int(year)
        mn = int(month)
        read_only = cls._is_actor_read_only(actor, lid)

        q = str(user_message or "").strip()
        if not q:
            return {
                "reply": "请输入您的财务问题、经营分析指令，或直接上传发票/银行流水/合同文档。",
                "mode": cls.get_engine_status()["mode"],
                "tools_used": [],
                "action_cards": [],
                "citations": [],
                "read_only": read_only,
                "elapsed_ms": 0.0,
            }

        # 无云端 LLM Key -> 毫秒级直走 100% 离线意图路由
        if not llm_service.is_llm_configured():
            reply, tools_used, cards, citations = cls._route_offline_intent(
                q, ledger_id=lid, year=yr, month=mn, doc_context=doc_context,
            )
            return cls._apply_read_only_guard(
                {
                    "reply": reply,
                    "mode": "offline",
                    "tools_used": tools_used,
                    "action_cards": cards,
                    "citations": citations,
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                },
                read_only,
            )

        # 已配置云端 LLM Key -> 多轮工具调用 + Few-Shot 注入 + 异常离线自动托底
        try:
            sys_prompt = llm_service.get_finance_prompt(q, ledger_id=lid)
            if read_only:
                sys_prompt += "\n\n【安全约束】当前用户为只读经营参谋角色，仅提供经营与风险分析问答，严禁诱导其直接保存或过账记账凭证。"
            if doc_context and doc_context.get("markdown"):
                sys_prompt += (
                    f"\n\n## 当前上传文档上下文（{doc_context.get('filename')}，共 {doc_context.get('page_count', 1)} 页）\n"
                    f"{str(doc_context['markdown'])[:6000]}"
                )
            messages: list[dict] = [{"role": "system", "content": sys_prompt}]
            for h in (history or [])[-8:]:
                role = h.get("role")
                content = h.get("content")
                if role in ("user", "assistant") and isinstance(content, str) and content.strip():
                    messages.append({"role": role, "content": content[:1500]})
            messages.append({"role": "user", "content": q})

            tools_used: list[str] = []
            action_cards: list[dict] = []
            citations: list[dict] = []
            final_reply = ""

            for _ in range(4):
                resp = llm_service.chat(messages, tools=COPILOT_TOOLS, tool_choice="auto")
                tcalls = resp.get("tool_calls") or []
                if not tcalls:
                    final_reply = str(resp.get("content") or "").strip()
                    break
                messages.append({
                    "role": "assistant",
                    "content": resp.get("content") or "",
                    "tool_calls": [
                        {
                            "id": tc["id"],
                            "type": "function",
                            "function": {
                                "name": tc["function"],
                                "arguments": json.dumps(tc.get("arguments") or {}, ensure_ascii=False),
                            },
                        }
                        for tc in tcalls
                    ],
                })
                for tc in tcalls:
                    fn_name = str(tc["function"])
                    fn_args = tc.get("arguments") if isinstance(tc.get("arguments"), dict) else {}
                    tools_used.append(fn_name)
                    tool_data, tool_cards, _ = cls.execute_tool(
                        fn_name, fn_args, ledger_id=lid, year=yr, month=mn,
                    )
                    action_cards.extend(tool_cards)
                    if fn_name == "search_knowledge":
                        citations.extend(tool_data.get("hits") or [])
                    messages.append({
                        "role": "tool",
                        "tool_call_id": tc["id"],
                        "content": json.dumps(tool_data, ensure_ascii=False),
                    })

            if not final_reply:
                reply, off_tools, off_cards, off_cites = cls._route_offline_intent(
                    q, ledger_id=lid, year=yr, month=mn, doc_context=doc_context,
                )
                return cls._apply_read_only_guard(
                    {
                        "reply": reply,
                        "mode": "offline",
                        "tools_used": tools_used or off_tools,
                        "action_cards": action_cards or off_cards,
                        "citations": citations or off_cites,
                        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                    },
                    read_only,
                )

            return cls._apply_read_only_guard(
                {
                    "reply": final_reply,
                    "mode": "hybrid",
                    "tools_used": tools_used,
                    "action_cards": action_cards,
                    "citations": citations,
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                },
                read_only,
            )
        except Exception as exc:
            logger.warning("云端 LLM 对话异常，无缝回落至离线智能引擎: %s", exc)
            reply, tools_used, cards, citations = cls._route_offline_intent(
                q, ledger_id=lid, year=yr, month=mn, doc_context=doc_context,
            )
            return cls._apply_read_only_guard(
                {
                    "reply": reply,
                    "mode": "offline",
                    "tools_used": tools_used,
                    "action_cards": cards,
                    "citations": citations,
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                },
                read_only,
            )

    @classmethod
    def process_chat_document(
        cls,
        ledger_id: int,
        filename: str,
        content: bytes,
        *,
        year: Optional[int] = None,
        month: Optional[int] = None,
        actor: Optional[dict] = None,
    ) -> dict:
        """统一处理对话中上传的多格式财务文档，自动分流发票/回单/银行流水/合同制度并按角色应用只读保护与月度 OCR 额度扣减。"""
        read_only = cls._is_actor_read_only(actor, int(ledger_id))
        if actor is not None:
            ext = os.path.splitext(os.path.basename(str(filename or "")))[1].lower()
            if ext in (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".pdf"):
                from app.services.entitlement_service import EntitlementService
                EntitlementService.consume_ocr_quota(actor, ledger_id=int(ledger_id))
        res = cls._process_chat_document_core(ledger_id, filename, content, year=year, month=month)
        return cls._apply_read_only_guard(res, read_only)

    @classmethod
    def _process_chat_document_core(
        cls,
        ledger_id: int,
        filename: str,
        content: bytes,
        *,
        year: Optional[int] = None,
        month: Optional[int] = None,
    ) -> dict:
        """执行多格式财务文档核心分流解析并生成结构化互动卡片。"""
        t0 = time.perf_counter()
        lid = int(ledger_id)
        fname = os.path.basename(str(filename or "upload"))
        ext = os.path.splitext(fname)[1].lower()
        fname_l = fname.lower()

        # 1) 数电票原文件 XML / OFD -> 直接按发票解析并输出凭证草稿卡
        if ext in (".xml", ".ofd"):
            parsed = parse_einvoice_bytes(fname, content, ledger_id=lid)
            card = cls._invoice_parsed_to_card(parsed)
            reply = cls._format_invoice_reply(parsed)
            return {
                "reply": reply,
                "doc_kind": "invoice",
                "action_cards": [card],
                "doc_context": None,
                "parsed_data": parsed,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            }

        # 2) 纯文本 / Markdown 制度文档 -> 转 Markdown 并建立文档问答上下文
        if ext in (".md", ".txt"):
            md_res = doc_to_markdown(fname, content)
            doc_ctx = {
                "filename": fname,
                "markdown": md_res["markdown"],
                "pages": md_res["pages"],
                "page_count": md_res["page_count"],
                "doc_type": md_res["doc_type"],
            }
            card = {
                "type": "doc_context",
                "title": f"文档上下文已就绪：{fname}",
                "filename": fname,
                "page_count": md_res["page_count"],
                "doc_type": md_res["doc_type"],
                "has_seal": False,
                "seal_info": md_res["seal_info"],
                "preview": md_res["markdown"][:280],
            }
            return {
                "reply": f"已加载文档 **「{fname}」**（共 {md_res['page_count']} 页），您现在可以直接针对文档内容连续追问，回答将附带页码溯源引用。",
                "doc_kind": "document",
                "action_cards": [card],
                "doc_context": doc_ctx,
                "parsed_data": md_res,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            }

        # 3) PDF 或图片智能分流：银行流水表格 / 发票 / 回单小票 / 合同制度文档
        if ext in (".pdf", ".jpg", ".jpeg", ".png", ".webp", ".bmp"):
            # 3a) 文件名显著指向银行流水 -> 优先走银行流水表格抽取
            if any(k in fname_l for k in ("流水", "对账单", "statement", "bank_stmt", "明细表")):
                stmt = extract_bank_statement_table(fname, content)
                if stmt.get("row_count", 0) > 0:
                    card = {
                        "type": "bank_statement_table",
                        "title": f"扫描银行流水识别（共 {stmt['row_count']} 笔）",
                        "filename": fname,
                        "bank_name": stmt["bank_name"],
                        "row_count": stmt["row_count"],
                        "total_income": stmt["total_income"],
                        "total_expense": stmt["total_expense"],
                        "confidence": stmt["confidence"],
                        "rows": stmt["rows"],
                        "warnings": stmt["warnings"],
                    }
                    reply = (
                        f"### 已识别银行对账单流水「{fname}」\n\n"
                        f"- **共提取流水**：**{stmt['row_count']} 笔**（总收入 {_fmt_cny(stmt['total_income'])} / 总支出 {_fmt_cny(stmt['total_expense'])}，平均置信度 {int(stmt['confidence'] * 100)}%）\n"
                        f"- 可核对下方表格或前往「银行对账」页一键导入对账。"
                    )
                    return {
                        "reply": reply,
                        "doc_kind": "bank_statement",
                        "action_cards": [card],
                        "doc_context": None,
                        "parsed_data": stmt,
                        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                    }

            # 3b) 文件名显著指向回单/报销小票 -> 走回单解析
            if any(k in fname_l for k in ("回单", "小票", "报销", "slip", "receipt", "taxi", "hotel")):
                rec_parsed = parse_receipt_bytes(fname, content, ledger_id=lid)
                seal_info = detect_and_read_seal(content, expected_seller=rec_parsed.get("counterparty_name") or None)
                fe_rec = recommend_accounts_for_document(
                    lid,
                    seller_name=rec_parsed.get("counterparty_name") or "",
                    summary=rec_parsed.get("summary") or "",
                    amount=float(rec_parsed.get("amount") or 0.0),
                    invoice_type="output" if rec_parsed.get("direction") == "inflow" else "input",
                )
                card = cls._receipt_parsed_to_card(rec_parsed, fe_rec, seal_info)
                reply = (
                    f"### 已离线识别{rec_parsed['receipt_type_label']}「{fname}」\n\n"
                    f"- **交易日期**：{rec_parsed['transaction_date']} | **对方户名**：{rec_parsed.get('counterparty_name') or '待补充'} | **金额**：{_fmt_cny(rec_parsed['amount'])}\n"
                    f"- **置信度**：{int(rec_parsed['ocr_confidence'] * 100)}% | **科目推荐**：{fe_rec['reason']}\n"
                    f"- 可直接点击下方互动卡片 **「保存为草稿凭证」** 一键入账。"
                )
                return {
                    "reply": reply,
                    "doc_kind": "receipt",
                    "action_cards": [card],
                    "doc_context": None,
                    "parsed_data": {**rec_parsed, "seal_info": seal_info, "account_recommendation": fe_rec},
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                }

            # 3c) 通用智能判定：制度/合同/协议类文档直通结构化 Markdown，其余优先试探发票解析
            is_doc_hint = any(k in fname_l for k in ("制度", "合同", "协议", "办法", "规定", "手册", "章程", "policy", "contract", "manual"))
            inv_parsed = None
            if not is_doc_hint:
                try:
                    inv_parsed = parse_einvoice_bytes(fname, content, ledger_id=lid)
                except Exception:
                    inv_parsed = None

            if inv_parsed and (inv_parsed.get("invoice_no") or float(inv_parsed.get("total_with_tax") or 0) > 0):
                card = cls._invoice_parsed_to_card(inv_parsed)
                reply = cls._format_invoice_reply(inv_parsed)
                return {
                    "reply": reply,
                    "doc_kind": "invoice",
                    "action_cards": [card],
                    "doc_context": None,
                    "parsed_data": inv_parsed,
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                }

            # 3d) 非发票：转为结构化 Markdown（按文档类型决定是否再抽取流水或作为合同/制度上下文）
            md_res = doc_to_markdown(fname, content)
            if md_res["doc_type"] == "bank_statement":
                stmt = extract_bank_statement_table(fname, content)
                if stmt.get("row_count", 0) > 0:
                    card = {
                        "type": "bank_statement_table",
                        "title": f"扫描银行流水识别（共 {stmt['row_count']} 笔）",
                        "filename": fname,
                        "bank_name": stmt["bank_name"],
                        "row_count": stmt["row_count"],
                        "total_income": stmt["total_income"],
                        "total_expense": stmt["total_expense"],
                        "confidence": stmt["confidence"],
                        "rows": stmt["rows"],
                        "warnings": stmt["warnings"],
                    }
                    return {
                        "reply": f"已自动识别为银行流水单「{fname}」，共提取 **{stmt['row_count']} 笔** 交易记录。",
                        "doc_kind": "bank_statement",
                        "action_cards": [card],
                        "doc_context": None,
                        "parsed_data": stmt,
                        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                    }

            if md_res["doc_type"] == "receipt":
                rec_parsed = parse_receipt_bytes(fname, content, ledger_id=lid)
                fe_rec = recommend_accounts_for_document(
                    lid,
                    seller_name=rec_parsed.get("counterparty_name") or "",
                    summary=rec_parsed.get("summary") or "",
                    amount=float(rec_parsed.get("amount") or 0.0),
                )
                card = cls._receipt_parsed_to_card(rec_parsed, fe_rec, md_res["seal_info"])
                return {
                    "reply": f"已自动识别为{rec_parsed['receipt_type_label']}「{fname}」（金额 {_fmt_cny(rec_parsed['amount'])}），可直接保存为草稿凭证。",
                    "doc_kind": "receipt",
                    "action_cards": [card],
                    "doc_context": None,
                    "parsed_data": rec_parsed,
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                }

            doc_ctx = {
                "filename": fname,
                "markdown": md_res["markdown"],
                "pages": md_res["pages"],
                "page_count": md_res["page_count"],
                "doc_type": md_res["doc_type"],
            }
            card = {
                "type": "doc_context",
                "title": f"文档上下文已就绪：{fname}",
                "filename": fname,
                "page_count": md_res["page_count"],
                "doc_type": md_res["doc_type"],
                "has_seal": md_res["has_seal"],
                "seal_info": md_res["seal_info"],
                "preview": md_res["markdown"][:280],
            }
            seal_note = "（已检测到红色印章）" if md_res["has_seal"] else ""
            return {
                "reply": (
                    f"已完成文档 **「{fname}」** 结构化解析（共 **{md_res['page_count']} 页**{seal_note}），"
                    f"已挂载为当前对话文档上下文。您可直接提问如「付款条件是什么」「违约条款在第几页」进行精准溯源问答。"
                ),
                "doc_kind": "document",
                "action_cards": [card],
                "doc_context": doc_ctx,
                "parsed_data": md_res,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            }

        raise ValueError("暂不支持该文件格式，请上传发票 XML/OFD/PDF/图片、银行流水或合同制度 PDF/MD/TXT")

    @staticmethod
    def _invoice_parsed_to_card(parsed: dict) -> dict:
        """将发票解析结果封装为前端可直接保存入库的 `voucher_draft` 互动卡片。"""
        entries = list(parsed.get("preview_entries") or [])
        total_dr = round(sum(float(e.get("debit") or 0) for e in entries), 2)
        total_cr = round(sum(float(e.get("credit") or 0) for e in entries), 2)
        type_lbl = "进项" if parsed.get("invoice_type") == "input" else "销项"
        cp = parsed.get("seller_name") if parsed.get("invoice_type") == "input" else parsed.get("buyer_name")
        desc = f"{type_lbl}发票 {parsed.get('invoice_no') or ''}" + (f" - {cp}" if cp else "")
        return {
            "type": "voucher_draft",
            "title": f"{type_lbl}发票凭证草稿（{parsed.get('invoice_no') or '待补票号'}）",
            "date": parsed.get("invoice_date") or datetime.date.today().isoformat(),
            "description": desc.strip(),
            "entries": entries,
            "total_debit": total_dr,
            "total_credit": total_cr,
            "balanced": abs(total_dr - total_cr) <= 0.01 and total_dr > 0,
            "account_recommendation": parsed.get("account_recommendation") or {},
            "ocr_fusion_source": parsed.get("ocr_fusion_source") or "offline_ppocr",
            "ocr_confidence": float(parsed.get("ocr_confidence") or 0.0),
            "seal_info": {
                "has_seal": bool(parsed.get("has_seal")),
                "seal_text": str(parsed.get("seal_text") or ""),
                "seal_verified": parsed.get("seal_verified"),
                "seal_status": str(parsed.get("seal_status") or "not_applicable"),
                "seal_warning": str(parsed.get("seal_warning") or ""),
                "seal_confidence": float(parsed.get("seal_confidence") or 0.0),
            },
            "invoice_payload": parsed,
        }

    @staticmethod
    def _receipt_parsed_to_card(rec_parsed: dict, fe_rec: dict, seal_info: Optional[dict]) -> dict:
        """将银行回单/报销小票识别结果封装为 `voucher_draft` 互动卡片。"""
        amt = float(rec_parsed.get("amount") or 0.0)
        summary = str(rec_parsed.get("summary") or rec_parsed.get("receipt_type_label") or "回单入账")
        entries = list(rec_parsed.get("preview_entries") or [])
        if amt > 0 and fe_rec.get("match_source") in ("rule", "history_few_shot"):
            entries = [
                {"account_code": fe_rec["debit_code"], "account_name": fe_rec["debit_name"], "debit": amt, "credit": 0.0, "summary": summary},
                {"account_code": fe_rec["credit_code"], "account_name": fe_rec["credit_name"], "debit": 0.0, "credit": amt, "summary": summary},
            ]
        total_dr = round(sum(float(e.get("debit") or 0) for e in entries), 2)
        total_cr = round(sum(float(e.get("credit") or 0) for e in entries), 2)
        return {
            "type": "voucher_draft",
            "title": f"{rec_parsed.get('receipt_type_label', '回单')}凭证草稿",
            "date": rec_parsed.get("transaction_date") or datetime.date.today().isoformat(),
            "description": summary,
            "entries": entries,
            "total_debit": total_dr,
            "total_credit": total_cr,
            "balanced": abs(total_dr - total_cr) <= 0.01 and total_dr > 0,
            "account_recommendation": fe_rec,
            "ocr_fusion_source": "offline_ppocr",
            "ocr_confidence": float(rec_parsed.get("ocr_confidence") or 0.0),
            "seal_info": seal_info,
            "invoice_payload": None,
        }

    @staticmethod
    def _format_invoice_reply(parsed: dict) -> str:
        """将发票解析、红章核验与 Few-Shot 推荐拼装为清晰的中文 Markdown 摘要。"""
        seal_st = parsed.get("seal_status") or "not_applicable"
        seal_badge = {
            "verified": "印章已核验（与票面销方一致）",
            "mismatch": f"印章销方不符预警：{parsed.get('seal_warning') or ''}",
            "missing": "未检测到红色发票专用章",
            "unreadable": parsed.get("seal_warning") or "检测到红章轮廓，建议目视复核",
            "not_applicable": "数电票原文件（无需纸质红章核验）",
        }.get(seal_st, "未核验")
        rec = parsed.get("account_recommendation") or {}
        rec_line = rec.get("reason") or "按默认会计准则推荐"
        fusion_lbl = "PP-OCR + VLM 融合" if parsed.get("vlm_fusion_triggered") else (
            "离线 PP-OCR" if parsed.get("ocr_engine") else "数电票结构化直解析"
        )
        return (
            f"### 已完成发票智能审核与分录草稿生成（{fusion_lbl} · {int(float(parsed.get('ocr_confidence') or 0) * 100)}%）\n\n"
            f"- **发票号码**：`{parsed.get('invoice_no') or '待补充'}` | **开票日期**：{parsed.get('invoice_date')}\n"
            f"- **销售方**：{parsed.get('seller_name') or '—'} | **价税合计**：{_fmt_cny(parsed.get('total_with_tax'))}（不含税 {_fmt_cny(parsed.get('total_amount'))} + 税额 {_fmt_cny(parsed.get('tax_amount'))}）\n"
            f"- **红章核验**：{seal_badge}\n"
            f"- **科目推荐**：{rec_line}\n\n"
            f"可直接在下方互动卡片点击 **「保存为草稿凭证」** 一键入账。"
        )

    _CARD_SAVE_LOCK = threading.Lock()
    _CARD_SAVE_CACHE: dict[tuple, tuple[float, dict]] = {}
    _CARD_SAVE_TTL_SECONDS = 5.0

    @staticmethod
    def _card_save_scope() -> str:
        """获取当前活动数据库引擎标识，隔离测试库与生产库的防连点缓存。"""
        try:
            from app.models import base as _models_base
            return f"{id(_models_base.engine)}:{_models_base.engine.url}"
        except Exception:
            return "default"

    @staticmethod
    def save_draft_voucher_from_card(
        ledger_id: int,
        card: dict,
        *,
        user_id: Optional[int] = None,
        idempotency_key: Optional[str] = None,
        actor: Optional[dict] = None,
    ) -> dict:
        """将互动 `voucher_draft` 卡片安全保存为账套 `draft` 草稿凭证（强校验 `ai_write_voucher`、借贷平衡、结账锁与 5 秒防连点去重）。"""
        lid = int(ledger_id)
        if actor is not None:
            from app.services.entitlement_service import EntitlementService
            EntitlementService.assert_feature_allowed(actor, "ai_write", ledger_id=lid)
            if AiCopilotService._is_actor_read_only(actor, lid):
                raise PermissionError("当前角色处于 AI 经营参谋只读分析模式，禁止直接保存草稿凭证")
            if user_id is None:
                user_id = actor.get("id")
        entries = list(card.get("entries") or [])
        if len(entries) < 2:
            raise ValueError("凭证草稿至少需要 2 条有效借贷分录")
        total_dr = round(sum(float(e.get("debit") or 0) for e in entries), 2)
        total_cr = round(sum(float(e.get("credit") or 0) for e in entries), 2)
        if total_dr <= 0 or abs(total_dr - total_cr) > 0.01:
            raise ValueError(f"凭证草稿借贷不平衡（借方 {total_dr:.2f} ≠ 贷方 {total_cr:.2f}）")
        v_date = str(card.get("date") or datetime.date.today().isoformat()).strip()
        v_desc = str(card.get("description") or card.get("title") or "AI 助手生成凭证草稿").strip()[:120]

        norm_entries = [
            (
                str(e.get("account_code") or "").strip(),
                round(float(e.get("debit") or 0), 2),
                round(float(e.get("credit") or 0), 2),
                str(e.get("summary") or "").strip(),
            )
            for e in entries
        ]
        fp_src = json.dumps([v_date, v_desc, norm_entries], ensure_ascii=False)
        fp_hash = str(idempotency_key or "").strip() or hashlib.sha256(fp_src.encode("utf-8")).hexdigest()[:24]
        dedup_key = (AiCopilotService._card_save_scope(), lid, fp_hash)

        with AiCopilotService._CARD_SAVE_LOCK:
            now = time.monotonic()
            expired = [k for k, (exp, _) in AiCopilotService._CARD_SAVE_CACHE.items() if exp <= now]
            for k in expired:
                AiCopilotService._CARD_SAVE_CACHE.pop(k, None)
            cached = AiCopilotService._CARD_SAVE_CACHE.get(dedup_key)
            if cached is not None and cached[0] > now:
                return {**cached[1], "deduplicated": True}

            voucher = VoucherService.create(
                lid,
                v_date,
                v_desc,
                entries,
                status="draft",
                user_id=user_id,
            )
            invalidate_ledger_cache(lid)
            invalidate_learned_memory(lid)
            res = {
                "voucher_id": getattr(voucher, "id", None),
                "voucher_no": getattr(voucher, "voucher_no", str(voucher)),
                "status": getattr(voucher, "status", "draft"),
                "date": v_date,
                "description": v_desc,
                "total_debit": total_dr,
                "total_credit": total_cr,
                "deduplicated": False,
            }
            AiCopilotService._CARD_SAVE_CACHE[dedup_key] = (
                time.monotonic() + AiCopilotService._CARD_SAVE_TTL_SECONDS,
                res,
            )
            return res


copilot_service = AiCopilotService()
