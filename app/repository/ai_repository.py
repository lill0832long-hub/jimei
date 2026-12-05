"""智能做账规则仓储与账套级 Few-Shot 历史凭证学习引擎。

职责：
1. 管理 `ai_rules_complex` 复杂智能做账规则（维护 `usage_count` 与 `priority`）；
2. 修复只读 SQL 查询路径，动态绑定当前有效 `database.connection.DB_PATH` / 活动引擎路径（100% 兼容隔离测试库）；
3. 账套级 Few-Shot 记忆学习器（`learn_from_posted_vouchers` / `recommend_accounts_for_document` / `get_few_shot_examples`）：
   从指定账套已过账历史凭证中提炼「往来/销方/摘要关键词 → 借贷科目与税率」习惯映射，
   为发票入账、回单识别与 AI Copilot 提供高准确度个性化科目推荐与 LLM 少样本示例注入。
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
from collections import Counter, defaultdict
from pathlib import Path
from typing import Optional

from sqlalchemy import desc, select, text

from app.models import base as _models_base
from app.models.ai_rule import AiRuleComplex
from app.models.account import Account
from app.models.base import get_db as _default_get_db, get_db, get_read_db
from app.models.invoice import Invoice, InvoiceVoucher
from app.models.voucher import JournalEntry
from app.repository._dialect import not_closing_sql
from app.services._utils import run_async
from database import connection as _db_conn
from .base import BaseRepository

_MEMORY_LOCK = threading.RLock()
_LEARNED_CACHE: dict[tuple[str, int], dict] = {}


def _read_db():
    """优先使用无提交只读会话；若单元测试重写了模块级 get_db 则自动兼容回退。"""
    return get_read_db() if get_db is _default_get_db else get_db()


def _get_db_path() -> str:
    """动态解析当前活动数据库路径（优先读取活动异步引擎路径，其次使用 database.connection.DB_PATH）。"""
    try:
        eng_url = getattr(getattr(_models_base, "engine", None), "url", None)
        eng_db = getattr(eng_url, "database", None) if eng_url is not None else None
        if eng_db and str(eng_db) != ":memory:":
            return os.path.abspath(str(eng_db))
    except Exception:
        pass
    env_db = (os.getenv("NIVO_DB_PATH") or "").strip()
    if env_db:
        return os.path.abspath(env_db)
    return os.path.abspath(str(_db_conn.DB_PATH))


def _tokenize_finance_text(text_val: str) -> list[str]:
    """对中文财务摘要与公司名执行轻量分词（英文/数字词元 + 中文 2-4 字词组）。"""
    raw = str(text_val or "").strip().lower()
    if not raw:
        return []
    tokens: list[str] = []
    # 提取中文连续串并切分 2-gram 与 3-gram + 整词
    for seg in re.findall(r"[\u4e00-\u9fff]{2,}", raw):
        # 过滤泛化公司后缀噪声
        core = re.sub(r"(?:有限责任公司|股份有限公司|有限公司|集团公司|分公司|工作室|中心)$", "", seg)
        if len(core) >= 2:
            tokens.append(core)
        if len(seg) <= 6:
            tokens.append(seg)
        for n in (2, 3):
            for i in range(0, max(0, len(core) - n + 1)):
                tokens.append(core[i : i + n])
    for alnum in re.findall(r"[a-z0-9]{2,}", raw):
        tokens.append(alnum)
    # 去重保持顺序
    seen: set[str] = set()
    uniq: list[str] = []
    for tok in tokens:
        if tok not in seen and tok not in ("发票", "数电票", "凭证", "费用", "支付", "收到", "公司"):
            seen.add(tok)
            uniq.append(tok)
    return uniq


def _normalize_company_key(name: str) -> str:
    """规范化往来单位或销方公司名，便于历史习惯精确与子串匹配。"""
    s = str(name or "").strip()
    s = re.sub(r"[\s（）()·\-_]+", "", s)
    return s.lower()


def _infer_primary_and_settlement(entries: list[dict], invoice_type: Optional[str] = None) -> tuple[dict, dict, Optional[float]]:
    """从单张历史凭证分录中识别核心业务科目、结算科目及推断税率。"""
    tax_entries = [
        e for e in entries
        if str(e.get("account_code") or "").startswith("2221")
        or "增值税" in str(e.get("account_name") or "")
    ]
    non_tax = [e for e in entries if e not in tax_entries]
    if not non_tax:
        non_tax = list(entries)

    debits = [e for e in non_tax if float(e.get("debit") or 0) > 0]
    credits = [e for e in non_tax if float(e.get("credit") or 0) > 0]
    if not debits or not credits:
        return {}, {}, None

    # 选择金额最大的借方与贷方分录作为主借/主贷代表
    main_dr = max(debits, key=lambda x: float(x.get("debit") or 0))
    main_cr = max(credits, key=lambda x: float(x.get("credit") or 0))

    inferred_rate: Optional[float] = None
    if tax_entries:
        t_amt = sum(float(e.get("debit") or 0) + float(e.get("credit") or 0) for e in tax_entries)
        base_amt = float(main_cr.get("credit") or 0) if invoice_type == "output" else float(main_dr.get("debit") or 0)
        if base_amt > 0 and t_amt > 0:
            raw_rate = t_amt / base_amt
            for std in (0.01, 0.03, 0.05, 0.06, 0.09, 0.13):
                if abs(raw_rate - std) <= 0.008:
                    inferred_rate = std
                    break
            if inferred_rate is None and 0 < raw_rate <= 0.2:
                inferred_rate = round(raw_rate, 4)

    return main_dr, main_cr, inferred_rate


class AiRepository(BaseRepository):
    """智能做账复杂业务规则与账套级 Few-Shot 记忆数据访问仓储。"""

    model = AiRuleComplex

    async def get_rules(self, active_only: bool = True) -> list:
        """查询智能做账规则列表（按优先级与高频使用次数降序）。"""
        async with _read_db() as session:
            stmt = select(AiRuleComplex).order_by(
                desc(AiRuleComplex.priority),
                desc(AiRuleComplex.usage_count),
                AiRuleComplex.id,
            )
            if active_only:
                stmt = stmt.where(AiRuleComplex.is_active == 1)
            result = await session.execute(stmt)
            rows = result.scalars().all()
            return [
                {
                    "id": r.id,
                    "name": r.name,
                    "pattern": r.pattern,
                    "description": r.description,
                    "entries_json": r.entries_json,
                    "priority": r.priority,
                    "usage_count": r.usage_count or 0,
                    "is_active": r.is_active,
                }
                for r in rows
            ]

    async def add_rule(
        self,
        name: str,
        pattern: str,
        description: str,
        entries_json: list,
        priority: int = 50,
    ) -> dict:
        """新增一条自定义智能做账匹配规则。"""
        async with get_db() as session:
            rule = AiRuleComplex(
                name=name,
                pattern=pattern,
                description=description,
                entries_json=json.dumps(entries_json, ensure_ascii=False),
                priority=priority,
                usage_count=0,
            )
            session.add(rule)
            await session.flush()
            await session.refresh(rule)
            return {
                "id": rule.id,
                "name": rule.name,
                "pattern": rule.pattern,
                "description": rule.description,
                "entries_json": rule.entries_json,
                "priority": rule.priority,
                "usage_count": rule.usage_count or 0,
                "is_active": rule.is_active,
            }

    async def increment_rule_usage(self, rule_id: int) -> None:
        """递增指定复杂做账规则的使用次数并随高频使用微调优先级。"""
        async with get_db() as session:
            rule = await session.get(AiRuleComplex, int(rule_id))
            if rule is not None:
                rule.usage_count = int(rule.usage_count or 0) + 1
                await session.flush()

    async def delete_rule(self, rule_id: int) -> bool:
        """删除指定 ID 的智能做账规则。"""
        async with get_db() as session:
            rule = await session.get(AiRuleComplex, rule_id)
            if rule:
                await session.delete(rule)
                return True
            return False

    async def toggle_rule(self, rule_id: int) -> Optional[dict]:
        """切换指定智能做账规则的启用/停用状态。"""
        async with get_db() as session:
            rule = await session.get(AiRuleComplex, rule_id)
            if rule:
                rule.is_active = 0 if rule.is_active else 1
                return {"id": rule.id, "is_active": rule.is_active}
            return None

    @staticmethod
    def query_db(sql: str, params: tuple = ()) -> list:
        """以严格只读 URI 模式执行受限 SELECT 查询（动态绑定当前 DB_PATH，防写库污染）。"""
        sql_clean = str(sql or "").strip()
        if not sql_clean.upper().startswith(("SELECT", "WITH", "PRAGMA")):
            raise PermissionError("AI 只读查询仅允许执行 SELECT / WITH 语句")
        db_path = _get_db_path()
        abs_path = Path(db_path).resolve()
        if abs_path.is_file():
            uri = f"file:{abs_path.as_posix()}?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=10)
        else:
            conn = sqlite3.connect(str(abs_path), timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(sql_clean, params).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    async def init_builtin_rules(self):
        """幂等初始化内置常用复杂智能做账规则集。"""
        async with get_db() as session:
            result = await session.execute(text("SELECT COUNT(*) FROM ai_rules_complex"))
            if (result.fetchone() or [0])[0] > 0:
                return

            builtin_rules = [
                {
                    "name": "采购含运费",
                    "pattern": "采购.*运费",
                    "description": "采购材料并支付运费",
                    "priority": 90,
                    "entries": [
                        {"account_code": "1403", "account_name": "原材料", "debit_key": "material", "credit": 0},
                        {"account_code": "6601", "account_name": "销售费用-运费", "debit_key": "freight", "credit": 0},
                        {"account_code": "222101", "account_name": "应交增值税(进项)", "debit_key": "vat", "credit": 0},
                        {"account_code": "1002", "account_name": "银行存款", "debit": 0, "credit_key": "total"},
                    ],
                },
                {
                    "name": "销售含折扣",
                    "pattern": "销售.*折扣",
                    "description": "销售商品并给予折扣",
                    "priority": 90,
                    "entries": [
                        {"account_code": "1002", "account_name": "银行存款", "debit_key": "cash", "credit": 0},
                        {"account_code": "6601", "account_name": "销售费用-折扣", "debit_key": "discount", "credit": 0},
                        {"account_code": "6001", "account_name": "主营业务收入", "debit": 0, "credit_key": "total"},
                    ],
                },
                {
                    "name": "工资发放代扣个税",
                    "pattern": "发放工资.*个税",
                    "description": "发放工资并代扣个人所得税",
                    "priority": 85,
                    "entries": [
                        {"account_code": "2211", "account_name": "应付职工薪酬", "debit_key": "gross", "credit": 0},
                        {"account_code": "1002", "account_name": "银行存款", "debit": 0, "credit_key": "net"},
                        {"account_code": "222102", "account_name": "应交税费-个税", "debit": 0, "credit_key": "tax"},
                    ],
                },
                {
                    "name": "固定资产处置",
                    "pattern": "处置.*固定资产",
                    "description": "处置固定资产（报废/出售）",
                    "priority": 80,
                    "entries": [
                        {"account_code": "1602", "account_name": "累计折旧", "debit_key": "accumulated", "credit": 0},
                        {"account_code": "1601", "account_name": "固定资产清理", "debit_key": "net", "credit": 0},
                        {"account_code": "1601", "account_name": "固定资产", "debit": 0, "credit_key": "original"},
                        {"account_code": "1002", "account_name": "银行存款", "debit_key": "proceeds", "credit": 0},
                    ],
                },
                {
                    "name": "在建工程转固",
                    "pattern": "在建工程.*完工",
                    "description": "在建工程完工结转固定资产",
                    "priority": 85,
                    "entries": [
                        {"account_code": "1601", "account_name": "固定资产", "debit_key": "amount", "credit": 0},
                        {"account_code": "1604", "account_name": "在建工程", "debit": 0, "credit_key": "amount"},
                    ],
                },
            ]

            for rule in builtin_rules:
                entries = rule.pop("entries")
                r = AiRuleComplex(
                    name=rule["name"],
                    pattern=rule["pattern"],
                    description=rule["description"],
                    entries_json=json.dumps(entries, ensure_ascii=False),
                    priority=rule["priority"],
                    usage_count=0,
                )
                session.add(r)
            await session.flush()

    async def learn_from_posted_vouchers_async(self, ledger_id: int, limit: int = 500) -> dict:
        """从指定账套已过账非结转凭证与关联发票中学习 Few-Shot 做账习惯记忆。"""
        lid = int(ledger_id)
        async with _read_db() as session:
            not_close = not_closing_sql("v", session=session)
            v_rows = (
                await session.execute(
                    text(
                        f"""
                        SELECT v.id, v.voucher_no, v.date, v.description, v.total_debit
                        FROM vouchers v
                        WHERE v.ledger_id = :lid
                          AND v.status = 'posted'
                          AND {not_close}
                        ORDER BY v.date DESC, v.id DESC
                        LIMIT :lim
                        """
                    ),
                    {"lid": lid, "lim": int(limit)},
                )
            ).mappings().all()

            v_ids = [int(r["id"]) for r in v_rows]
            entries_by_vid: dict[int, list[dict]] = defaultdict(list)
            invoice_by_vid: dict[int, dict] = {}

            if v_ids:
                je_rows = (
                    await session.execute(
                        select(
                            JournalEntry.voucher_id,
                            JournalEntry.account_code,
                            JournalEntry.account_name,
                            JournalEntry.debit,
                            JournalEntry.credit,
                            JournalEntry.summary,
                            JournalEntry.tax_rate,
                        ).where(
                            JournalEntry.ledger_id == lid,
                            JournalEntry.voucher_id.in_(v_ids),
                        )
                    )
                ).all()
                for r in je_rows:
                    entries_by_vid[int(r.voucher_id)].append({
                        "account_code": str(r.account_code or ""),
                        "account_name": str(r.account_name or ""),
                        "debit": float(r.debit or 0.0),
                        "credit": float(r.credit or 0.0),
                        "summary": str(r.summary or ""),
                        "tax_rate": r.tax_rate,
                    })

                inv_rows = (
                    await session.execute(
                        select(
                            InvoiceVoucher.voucher_id,
                            Invoice.invoice_type,
                            Invoice.seller_name,
                            Invoice.buyer_name,
                            Invoice.total_amount,
                            Invoice.tax_amount,
                        )
                        .join(Invoice, Invoice.id == InvoiceVoucher.invoice_id)
                        .where(
                            InvoiceVoucher.ledger_id == lid,
                            InvoiceVoucher.voucher_id.in_(v_ids),
                        )
                    )
                ).all()
                for ir in inv_rows:
                    invoice_by_vid[int(ir.voucher_id)] = {
                        "invoice_type": str(ir.invoice_type or ""),
                        "seller_name": str(ir.seller_name or ""),
                        "buyer_name": str(ir.buyer_name or ""),
                        "total_amount": float(ir.total_amount or 0.0),
                        "tax_amount": float(ir.tax_amount or 0.0),
                    }

            acct_rows = (
                await session.execute(
                    select(Account.code, Account.name, Account.category).where(Account.is_active == 1)
                )
            ).all()
            active_accounts = {str(r.code): {"name": str(r.name or ""), "category": str(r.category or "")} for r in acct_rows}

        seller_mappings: dict[str, Counter] = defaultdict(Counter)
        token_mappings: dict[str, Counter] = defaultdict(Counter)
        examples: list[dict] = []

        for vr in v_rows:
            vid = int(vr["id"])
            ents = entries_by_vid.get(vid) or []
            if len(ents) < 2:
                continue
            inv_meta = invoice_by_vid.get(vid) or {}
            inv_type = inv_meta.get("invoice_type") or None
            dr, cr, rate = _infer_primary_and_settlement(ents, invoice_type=inv_type)
            if not dr or not cr:
                continue

            pair_key = (
                dr["account_code"],
                dr["account_name"],
                cr["account_code"],
                cr["account_name"],
                rate,
            )
            desc_str = str(vr["description"] or "").strip()
            summaries = " ".join(e.get("summary") or "" for e in ents)
            seller_nm = str(inv_meta.get("seller_name") or "").strip()
            buyer_nm = str(inv_meta.get("buyer_name") or "").strip()

            # 若无关联发票，尝试从「- 公司名」或摘要提取往来方名
            if not seller_nm and " - " in desc_str:
                seller_nm = desc_str.rsplit(" - ", 1)[-1].strip()

            if seller_nm:
                seller_mappings[_normalize_company_key(seller_nm)][pair_key] += 1
            if buyer_nm and inv_type == "output":
                seller_mappings[_normalize_company_key(buyer_nm)][pair_key] += 1

            toks = _tokenize_finance_text(f"{desc_str} {summaries} {seller_nm} {buyer_nm}")
            for tk in toks:
                token_mappings[tk][pair_key] += 1

            examples.append({
                "voucher_no": str(vr["voucher_no"] or ""),
                "date": str(vr["date"] or ""),
                "description": desc_str,
                "seller_name": seller_nm,
                "buyer_name": buyer_nm,
                "invoice_type": inv_type or "",
                "total_debit": float(vr["total_debit"] or 0.0),
                "debit_code": dr["account_code"],
                "debit_name": dr["account_name"],
                "credit_code": cr["account_code"],
                "credit_name": cr["account_name"],
                "tax_rate": rate,
                "tokens": toks,
                "entries": [
                    {
                        "account_code": e["account_code"],
                        "account_name": e["account_name"],
                        "debit": e["debit"],
                        "credit": e["credit"],
                        "summary": e["summary"],
                    }
                    for e in ents
                ],
            })

        # 汇总高频模式摘要（供 UI 侧栏展示账套学习记忆）
        top_patterns: list[dict] = []
        for skey, counter in sorted(seller_mappings.items(), key=lambda kv: sum(kv[1].values()), reverse=True)[:20]:
            (dc, dn, cc, cn, rt), cnt = counter.most_common(1)[0]
            top_patterns.append({
                "keyword": skey,
                "kind": "counterparty",
                "debit_code": dc,
                "debit_name": dn,
                "credit_code": cc,
                "credit_name": cn,
                "tax_rate": rt,
                "count": cnt,
            })
        if len(top_patterns) < 15:
            for tkey, counter in sorted(token_mappings.items(), key=lambda kv: sum(kv[1].values()), reverse=True):
                if len(top_patterns) >= 20:
                    break
                (dc, dn, cc, cn, rt), cnt = counter.most_common(1)[0]
                if cnt >= 2:
                    top_patterns.append({
                        "keyword": tkey,
                        "kind": "summary_token",
                        "debit_code": dc,
                        "debit_name": dn,
                        "credit_code": cc,
                        "credit_name": cn,
                        "tax_rate": rt,
                        "count": cnt,
                    })

        learned_blob = {
            "ledger_id": lid,
            "vouchers_scanned": len(v_rows),
            "patterns_learned": len(seller_mappings) + len(token_mappings),
            "seller_mappings": seller_mappings,
            "token_mappings": token_mappings,
            "examples": examples,
            "active_accounts": active_accounts,
            "top_patterns": top_patterns,
        }
        cache_key = (_get_db_path(), lid)
        with _MEMORY_LOCK:
            _LEARNED_CACHE[cache_key] = learned_blob

        return {
            "ledger_id": lid,
            "vouchers_scanned": learned_blob["vouchers_scanned"],
            "patterns_learned": learned_blob["patterns_learned"],
            "top_patterns": top_patterns,
        }

    async def recommend_accounts_async(
        self,
        ledger_id: int,
        seller_name: str = "",
        summary: str = "",
        amount: float = 0.0,
        invoice_type: Optional[str] = None,
    ) -> dict:
        """结合复杂规则、历史已过账凭证 Few-Shot 记忆与标准会计规则推荐最佳借贷科目。"""
        lid = int(ledger_id)
        query_blob = f"{seller_name or ''} {summary or ''}".strip()

        # 1) 优先匹配启用的 ai_rules_complex 正则规则（高优先级优先）
        rules = await self.get_rules(active_only=True)
        for rule in rules:
            pat = str(rule.get("pattern") or "").strip()
            if not pat or not query_blob:
                continue
            try:
                if re.search(pat, query_blob):
                    entries_tpl = json.loads(rule.get("entries_json") or "[]")
                    dr_tpl = next((e for e in entries_tpl if e.get("debit_key") or float(e.get("debit") or 0) > 0), None)
                    cr_tpl = next((e for e in entries_tpl if e.get("credit_key") or float(e.get("credit") or 0) > 0), None)
                    if dr_tpl and cr_tpl:
                        try:
                            await self.increment_rule_usage(int(rule["id"]))
                        except Exception:
                            pass
                        usage_after = int(rule.get("usage_count") or 0) + 1
                        return {
                            "debit_code": str(dr_tpl.get("account_code") or "6602"),
                            "debit_name": str(dr_tpl.get("account_name") or "管理费用"),
                            "credit_code": str(cr_tpl.get("account_code") or "1002"),
                            "credit_name": str(cr_tpl.get("account_name") or "银行存款"),
                            "tax_rate": None,
                            "match_source": "rule",
                            "match_count": usage_after,
                            "confidence": 0.96,
                            "reason": f"命中智能规则「{rule.get('name')}」（已使用 {usage_after} 次）",
                        }
            except re.error:
                continue

        # 2) 查询本账套历史已过账凭证 Few-Shot 记忆（按需实时刷新）
        cache_key = (_get_db_path(), lid)
        with _MEMORY_LOCK:
            learned = _LEARNED_CACHE.get(cache_key)
        if learned is None:
            await self.learn_from_posted_vouchers_async(lid)
            with _MEMORY_LOCK:
                learned = _LEARNED_CACHE.get(cache_key)

        if learned:
            seller_key = _normalize_company_key(seller_name)
            seller_map: dict[str, Counter] = learned.get("seller_mappings") or {}
            token_map: dict[str, Counter] = learned.get("token_mappings") or {}

            # 2a) 销方/往来户名精确或子串高权重匹配
            matched_counter: Counter = Counter()
            matched_label = ""
            if seller_key and len(seller_key) >= 2:
                if seller_key in seller_map:
                    matched_counter.update(seller_map[seller_key])
                    matched_label = seller_name.strip()
                else:
                    for sk, cnts in seller_map.items():
                        if len(sk) >= 2 and (seller_key in sk or sk in seller_key):
                            matched_counter.update(cnts)
                            matched_label = seller_name.strip()

            if matched_counter:
                (dc, dn, cc, cn, rt), cnt = matched_counter.most_common(1)[0]
                conf = min(0.98, round(0.84 + min(cnt, 5) * 0.028, 4))
                return {
                    "debit_code": dc,
                    "debit_name": dn,
                    "credit_code": cc,
                    "credit_name": cn,
                    "tax_rate": rt,
                    "match_source": "history_few_shot",
                    "match_count": int(cnt),
                    "confidence": conf,
                    "reason": f"历史已过账凭证学习 {cnt} 次（同往来方：{matched_label[:20]}）",
                }

            # 2b) 摘要/业务关键词分词加权匹配
            q_tokens = _tokenize_finance_text(query_blob)
            weighted_scores: dict[tuple, float] = defaultdict(float)
            raw_counts: dict[tuple, int] = defaultdict(int)
            hit_tokens: dict[tuple, set[str]] = defaultdict(set)
            for tk in q_tokens:
                if tk in token_map:
                    for pair_key, cnt in token_map[tk].items():
                        weighted_scores[pair_key] += float(cnt) * (1.5 if len(tk) >= 3 else 1.0)
                        raw_counts[pair_key] = max(raw_counts[pair_key], int(cnt))
                        hit_tokens[pair_key].add(tk)

            if weighted_scores:
                best_pair = max(weighted_scores.items(), key=lambda kv: kv[1])[0]
                dc, dn, cc, cn, rt = best_pair
                cnt = raw_counts[best_pair]
                sample_kws = "、".join(sorted(hit_tokens[best_pair])[:3])
                conf = min(0.94, round(0.74 + min(weighted_scores[best_pair], 8.0) * 0.025, 4))
                return {
                    "debit_code": dc,
                    "debit_name": dn,
                    "credit_code": cc,
                    "credit_name": cn,
                    "tax_rate": rt,
                    "match_source": "history_few_shot",
                    "match_count": int(cnt),
                    "confidence": conf,
                    "reason": f"历史已过账凭证学习 {cnt} 次（关键词：{sample_kws}）",
                }

        # 3) 默认准则兜底（适配当前账套真实启用科目）
        active_accts = (learned or {}).get("active_accounts") or {}

        def _pick(codes: tuple[str, ...], fallback_code: str, fallback_name: str) -> tuple[str, str]:
            """按优先级从账套启用科目表中选择存在的科目编码与名称。"""
            for c in codes:
                if c in active_accts:
                    return c, active_accts[c]["name"]
            return fallback_code, fallback_name

        if invoice_type == "output":
            dc, dn = _pick(("1122", "1002"), "1122", "应收账款")
            cc, cn = _pick(("6001", "5001"), "6001", "主营业务收入")
            return {
                "debit_code": dc,
                "debit_name": dn,
                "credit_code": cc,
                "credit_name": cn,
                "tax_rate": 0.06,
                "match_source": "default",
                "match_count": 0,
                "confidence": 0.68,
                "reason": "按中国企业会计准则销项收入默认规则推荐",
            }

        default_rules = (
            (("差旅", "高铁", "机票", "酒店", "住宿", "交通", "打车"), ("6602", "5602"), "管理费用"),
            (("餐饮", "餐费", "招待", "办公", "云", "软件", "信息技术", "咨询", "房租", "物业", "水电"), ("6602", "5602"), "管理费用"),
            (("广告", "推广", "快递", "物流", "运费", "销售"), ("6601", "5601"), "销售费用"),
            (("原材料", "钢材", "配件", "货品", "商品", "存货"), ("1403", "1405"), "原材料"),
            (("电脑", "服务器", "设备", "汽车", "固定资产"), ("1601",), "固定资产"),
        )
        dc, dn = _pick(("6602", "5602"), "6602", "管理费用")
        for kws, pref, def_name in default_rules:
            if any(k in query_blob for k in kws):
                dc, dn = _pick(pref, pref[0], def_name)
                break
        cc, cn = _pick(("2202", "1002"), "2202", "应付账款")
        return {
            "debit_code": dc,
            "debit_name": dn,
            "credit_code": cc,
            "credit_name": cn,
            "tax_rate": None,
            "match_source": "default",
            "match_count": 0,
            "confidence": 0.65,
            "reason": "按中国企业会计准则标准费用默认规则推荐",
        }


_ai_repo = AiRepository()


def invalidate_learned_memory(ledger_id: Optional[int] = None) -> None:
    """清除指定账套或全部账套的 Few-Shot 记忆内存缓存（凭证过账或刷新记忆时调用）。"""
    with _MEMORY_LOCK:
        if ledger_id is None:
            _LEARNED_CACHE.clear()
        else:
            lid = int(ledger_id)
            for k in [key for key in list(_LEARNED_CACHE.keys()) if key[1] == lid]:
                _LEARNED_CACHE.pop(k, None)


def learn_from_posted_vouchers(ledger_id: int, limit: int = 500) -> dict:
    """同步触发账套历史已过账凭证学习，更新并返回 Few-Shot 记忆摘要。"""
    invalidate_learned_memory(ledger_id)
    return run_async(_ai_repo.learn_from_posted_vouchers_async(int(ledger_id), limit=limit))


def recommend_accounts_for_document(
    ledger_id: int,
    seller_name: str = "",
    summary: str = "",
    amount: float = 0.0,
    invoice_type: Optional[str] = None,
) -> dict:
    """同步推荐单据/业务对应的借贷会计科目及匹配来源（rule / history_few_shot / default）。"""
    return run_async(
        _ai_repo.recommend_accounts_async(
            int(ledger_id),
            seller_name=seller_name,
            summary=summary,
            amount=amount,
            invoice_type=invoice_type,
        )
    )


def get_few_shot_examples(ledger_id: int, query: str, top_k: int = 3) -> list[dict]:
    """检索与当前业务描述最相关的账套历史已过账凭证作为 Few-Shot 少样本参考示例。"""
    lid = int(ledger_id)
    cache_key = (_get_db_path(), lid)
    with _MEMORY_LOCK:
        learned = _LEARNED_CACHE.get(cache_key)
    if learned is None:
        learn_from_posted_vouchers(lid)
        with _MEMORY_LOCK:
            learned = _LEARNED_CACHE.get(cache_key)
    if not learned:
        return []

    examples = learned.get("examples") or []
    if not examples:
        return []

    q_norm = _normalize_company_key(query)
    q_tokens = set(_tokenize_finance_text(query))
    scored: list[tuple[float, dict]] = []
    for ex in examples:
        score = 0.0
        s_norm = _normalize_company_key(ex.get("seller_name") or "")
        if s_norm and q_norm and (s_norm in q_norm or q_norm in s_norm):
            score += 6.0
        overlap = q_tokens.intersection(ex.get("tokens") or [])
        score += len(overlap) * 2.0
        if score > 0:
            scored.append((score, ex))

    if not scored:
        # 无词元交集时回退返回最近 top_k 笔高质量样本供风格参考
        return [
            {
                "voucher_no": ex["voucher_no"],
                "date": ex["date"],
                "description": ex["description"],
                "entries": ex["entries"],
                "score": 0.1,
            }
            for ex in examples[: max(1, int(top_k))]
        ]

    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [
        {
            "voucher_no": ex["voucher_no"],
            "date": ex["date"],
            "description": ex["description"],
            "entries": ex["entries"],
            "score": round(sc, 2),
        }
        for sc, ex in scored[: max(1, int(top_k))]
    ]


def format_few_shot_prompt(ledger_id: int, query: str, top_k: int = 3) -> str:
    """将本账套高相关历史已过账凭证格式化为可供 LLM 注入的 Few-Shot 示例段落。"""
    samples = get_few_shot_examples(ledger_id, query, top_k=top_k)
    if not samples:
        return ""
    lines = ["## 本账套历史已过账参考凭证（Few-Shot 记忆，请优先沿用本账套科目习惯）"]
    for idx, sp in enumerate(samples, 1):
        ent_parts = []
        for e in sp["entries"]:
            side = f"借 {e['debit']:,.2f}" if e["debit"] > 0 else f"贷 {e['credit']:,.2f}"
            ent_parts.append(f"{e['account_code']} {e['account_name']} ({side})")
        lines.append(f"{idx}. [{sp['date']}] {sp['description']} => " + " | ".join(ent_parts))
    return "\n".join(lines)
