"""财务报表数据仓储 — 提供资产负债表、利润表、科目余额表与明细账异步查询。"""
import sys
from typing import NamedTuple

from sqlalchemy import select, and_, or_, func, case, text
from app.models.voucher import Voucher, JournalEntry
from app.models.account import Account
from app.models.opening_balance import OpeningBalance
from app.models.ledger import Ledger
from app.models.base import get_db as _default_get_db, get_db, get_read_db
from app.repository._dialect import is_closing_vno_sql
from app.repository.cash_flow_repository import (
    CashFlowRepository,
    not_closing_voucher_expr,
)
from app.repository._cache import (
    begin_cache_read,
    get_global_cached,
    get_ledger_cached,
    set_global_cached,
    set_ledger_cached,
)


def _read_db():
    """优先使用无提交只读会话；若单元测试重写了模块级 get_db 则自动兼容回退。"""
    return get_read_db() if get_db is _default_get_db else get_db()


class _AccountRec(NamedTuple):
    """轻量只读科目投影记录，避免报表高频读取时实例化全量 ORM 对象。"""
    code: str
    name: str
    category: str
    sub_category: str | None
    parent_code: str | None


class _IncomeTrendRow:
    """兼容 SQLAlchemy Row 协议（索引 / 属性 / _mapping）的月度收入趋势行。"""

    __slots__ = ("month", "income")

    def __init__(self, month: str, income: float):
        """初始化月度收入趋势行。"""
        self.month = month
        self.income = income

    def __getitem__(self, idx):
        """支持按位置索引或字段名读取（兼容 tuple/Row 用法）。"""
        if idx == 0 or idx == "month":
            return self.month
        if idx == 1 or idx == "income":
            return self.income
        raise IndexError(idx)

    def __iter__(self):
        """支持解包为 `(month, income)`。"""
        yield self.month
        yield self.income

    def __len__(self) -> int:
        """返回字段数量 2。"""
        return 2

    @property
    def _mapping(self) -> dict:
        """返回与 SQLAlchemy Row._mapping 兼容的字段字典。"""
        return {"month": self.month, "income": self.income}

    def __deepcopy__(self, memo):
        """防御性深拷贝当前收入趋势行，避免调用方修改 row.income 穿透污染缓存。"""
        return _IncomeTrendRow(self.month, self.income)


class _ExpenseTrendRow:
    """兼容 SQLAlchemy Row 协议（索引 / 属性 / _mapping）的月度费用趋势行。"""

    __slots__ = ("month", "expense")

    def __init__(self, month: str, expense: float):
        """初始化月度费用趋势行。"""
        self.month = month
        self.expense = expense

    def __getitem__(self, idx):
        """支持按位置索引或字段名读取（兼容 tuple/Row 用法）。"""
        if idx == 0 or idx == "month":
            return self.month
        if idx == 1 or idx == "expense":
            return self.expense
        raise IndexError(idx)

    def __iter__(self):
        """支持解包为 `(month, expense)`。"""
        yield self.month
        yield self.expense

    def __len__(self) -> int:
        """返回字段数量 2。"""
        return 2

    @property
    def _mapping(self) -> dict:
        """返回与 SQLAlchemy Row._mapping 兼容的字段字典。"""
        return {"month": self.month, "expense": self.expense}

    def __deepcopy__(self, memo):
        """防御性深拷贝当前费用趋势行，避免调用方修改 row.expense 穿透污染缓存。"""
        return _ExpenseTrendRow(self.month, self.expense)


def _latest_opening_map(ob_by_code: dict, month: int) -> dict[str, float]:
    """从年度期初快照中按截止月份提取各科目最新一条期初余额。"""
    opening_map: dict[str, float] = {}
    for code, entries in ob_by_code.items():
        for m_val, bal in entries:
            if m_val <= month:
                opening_map[code] = bal
                break
    return opening_map


def _compute_account_balances_from_snapshot(snapshot: dict, year: int, month: int) -> list[dict]:
    """基于年度账务快照纯内存计算指定年月的科目余额表（期初/本期/本年/期末）。"""
    accounts = snapshot["accounts"]
    if not accounts:
        return []
    acct_map = snapshot["acct_map"]
    opening_map = _latest_opening_map(snapshot["ob_by_code"], month)

    period_dr: dict[str, float] = {}
    period_cr: dict[str, float] = {}
    ytd_dr: dict[str, float] = {}
    ytd_cr: dict[str, float] = {}

    for m_val, code, _is_close, _is_cvno, dr, cr in snapshot["monthly_rows"]:
        if m_val > month or code not in acct_map:
            continue
        ytd_dr[code] = ytd_dr.get(code, 0.0) + dr
        ytd_cr[code] = ytd_cr.get(code, 0.0) + cr
        if m_val == month:
            period_dr[code] = period_dr.get(code, 0.0) + dr
            period_cr[code] = period_cr.get(code, 0.0) + cr

    # 检测存在非零期初子科目的父科目（防期初重复计数）
    parent_ob: dict[str, list[str]] = {}
    for acct in accounts:
        if acct.parent_code:
            ob_val = opening_map.get(acct.code, 0) or 0
            if ob_val != 0:
                parent_ob.setdefault(acct.parent_code, []).append(acct.code)

    balances = []
    for acct in accounts:
        code = acct.code
        opening = opening_map.get(code, 0)
        if code in parent_ob and opening:
            children_ob = sum(opening_map.get(cc, 0) or 0 for cc in parent_ob[code])
            opening = opening - children_ob if children_ob else opening
        p_dr = period_dr.get(code, 0)
        p_cr = period_cr.get(code, 0)
        y_dr = ytd_dr.get(code, 0)
        y_cr = ytd_cr.get(code, 0)

        if acct.category in ("资产", "费用"):
            closing = opening + y_dr - y_cr
        else:
            closing = opening + y_cr - y_dr

        balances.append({
            "account_code": code,
            "account_name": acct.name,
            "category": acct.category,
            "opening_balance": opening,
            "period_debit": p_dr,
            "period_credit": p_cr,
            "closing_balance": closing,
            "ytd_debit": y_dr,
            "ytd_credit": y_cr,
        })
    return balances


def _compute_balance_sheet_from_snapshot(snapshot: dict, year: int, month: int) -> dict:
    """基于年度账务快照纯内存组装资产负债表（含子科目子树汇总与记忆化加速）。"""
    accounts = snapshot["accounts"]
    if not accounts:
        return {
            "date": f"{year}-{month:02d}",
            "assets": [], "liabilities": [], "equity": [],
            "total_assets": 0, "total_liab": 0, "total_equity": 0,
        }

    acct_map = snapshot["acct_map"]
    children_by_parent = snapshot["children_by_parent"]
    opening_map = _latest_opening_map(snapshot["ob_by_code"], month)

    ytd_dr: dict[str, float] = {}
    ytd_cr: dict[str, float] = {}
    raw_dr: dict[str, float] = {}
    raw_cr: dict[str, float] = {}
    for m_val, code, is_close, is_cvno, dr, cr in snapshot["monthly_rows"]:
        if m_val > month or code not in acct_map:
            continue
        raw_dr[code] = raw_dr.get(code, 0.0) + dr
        raw_cr[code] = raw_cr.get(code, 0.0) + cr
        if not is_close and not is_cvno:
            ytd_dr[code] = ytd_dr.get(code, 0.0) + dr
            ytd_cr[code] = ytd_cr.get(code, 0.0) + cr

    # ── 记忆化子树计算辅助函数 ──
    subtree_codes_cache: dict[str, list[str]] = {}
    subtree_open_cache: dict[str, float] = {}
    end_bal_cache: dict[str, float] = {}
    raw_end_bal_cache: dict[str, float] = {}

    def _subtree_codes(root_code: str) -> list[str]:
        """收集指定科目及其全部下级子科目的编码列表并缓存结果。"""
        cached = subtree_codes_cache.get(root_code)
        if cached is not None:
            return cached
        visited = []
        stack = [root_code]
        seen = set()
        while stack:
            cur = stack.pop(0)
            if cur in seen:
                continue
            seen.add(cur)
            if cur in acct_map:
                visited.append(cur)
            for ch in children_by_parent.get(cur, ()):
                if ch not in seen:
                    stack.append(ch)
        subtree_codes_cache[root_code] = visited
        return visited

    def _subtree_open(code: str) -> float:
        """递归汇总科目或其下级子科目的年初/期初余额。"""
        cached = subtree_open_cache.get(code)
        if cached is not None:
            return cached
        if code not in acct_map:
            subtree_open_cache[code] = 0.0
            return 0.0
        own_ob = float(opening_map.get(code, 0) or 0)
        if abs(own_ob) > 1e-9:
            subtree_open_cache[code] = own_ob
            return own_ob
        total = 0.0
        for ch in children_by_parent.get(code, ()):
            total += _subtree_open(ch)
        subtree_open_cache[code] = total
        return total

    def _end_bal(code: str) -> float:
        """计算科目（含子科目）截至当期末的带方向期末余额。"""
        cached = end_bal_cache.get(code)
        if cached is not None:
            return cached
        acct = acct_map.get(code)
        if not acct:
            end_bal_cache[code] = 0.0
            return 0.0
        ob = _subtree_open(code)
        dr_sum = 0.0
        cr_sum = 0.0
        for c in _subtree_codes(code):
            dr_sum += ytd_dr.get(c, 0.0)
            cr_sum += ytd_cr.get(c, 0.0)
        val = (ob + (dr_sum - cr_sum)) if acct.category in ("资产", "费用") else (ob + (cr_sum - dr_sum))
        end_bal_cache[code] = val
        return val

    def _open_bal_signed(code: str) -> float:
        """返回指定科目（含子科目）带方向的期初余额。"""
        if code not in acct_map:
            return 0.0
        return _subtree_open(code)

    def _raw_end_bal(code: str) -> float:
        """计算科目含损益结转分录在内的原始期末余额。"""
        cached = raw_end_bal_cache.get(code)
        if cached is not None:
            return cached
        acct = acct_map.get(code)
        if not acct:
            raw_end_bal_cache[code] = 0.0
            return 0.0
        ob = _subtree_open(code)
        dr_sum = 0.0
        cr_sum = 0.0
        for c in _subtree_codes(code):
            dr_sum += raw_dr.get(c, 0.0)
            cr_sum += raw_cr.get(c, 0.0)
        val = (ob + (dr_sum - cr_sum)) if acct.category in ("资产", "费用") else (ob + (cr_sum - dr_sum))
        raw_end_bal_cache[code] = val
        return val

    def _raw_open_bal(code: str) -> float:
        """返回指定科目含子科目的原始期初余额。"""
        return _subtree_open(code)

    def _dr_bal(code: str) -> float:
        """提取科目期末借方净余额（用于往来科目重分类）。"""
        acct = acct_map.get(code)
        if not acct:
            return 0.0
        bal = _end_bal(code)
        return max(bal, 0) if acct.category == "资产" else max(-bal, 0)

    def _cr_bal(code: str) -> float:
        """提取科目期末贷方净余额（用于往来科目重分类）。"""
        acct = acct_map.get(code)
        if not acct:
            return 0.0
        bal = _end_bal(code)
        return max(-bal, 0) if acct.category == "资产" else max(bal, 0)

    def _dr_open(code: str) -> float:
        """提取科目期初借方净余额（用于往来科目重分类）。"""
        acct = acct_map.get(code)
        if not acct:
            return 0.0
        bal = _open_bal_signed(code)
        return max(bal, 0) if acct.category == "资产" else max(-bal, 0)

    def _cr_open(code: str) -> float:
        """提取科目期初贷方净余额（用于往来科目重分类）。"""
        acct = acct_map.get(code)
        if not acct:
            return 0.0
        bal = _open_bal_signed(code)
        return max(-bal, 0) if acct.category == "资产" else max(bal, 0)

    def _add(target, code, name, level, end_val, open_val, cat, is_parent=False):
        """向资产负债表项目列表追加标准化行条目。"""
        item = {
            "code": code, "name": name, "level": level,
            "end": round(end_val, 2), "open": round(open_val, 2),
            "cat": cat,
        }
        if is_parent:
            item["is_parent"] = True
        target.append(item)

    # ── 资产 ──
    assets = []
    ca_end, ca_open = 0.0, 0.0

    cash_codes = (("1001", "库存现金"), ("1002", "银行存款"), ("1012", "其他货币资金"))
    cash_end = sum(max(_end_bal(c), 0) for c, _ in cash_codes)
    cash_open = sum(max(_open_bal_signed(c), 0) for c, _ in cash_codes)
    if cash_end or cash_open:
        _add(assets, "1000", "货币资金", 1, cash_end, cash_open, "流动资产", is_parent=True)
        for c, n in cash_codes:
            ev, ov = max(_end_bal(c), 0), max(_open_bal_signed(c), 0)
            if ev or ov:
                _add(assets, c, n, 2, ev, ov, "流动资产")
        ca_end += cash_end
        ca_open += cash_open

    for code, name in (("1121", "应收票据"),):
        ev, ov = max(_end_bal(code), 0), max(_open_bal_signed(code), 0)
        if ev or ov:
            _add(assets, code, name, 1, ev, ov, "流动资产")
            ca_end += ev
            ca_open += ov

    ar_end = _dr_bal("1122") + _dr_bal("2203")
    ar_open = _dr_open("1122") + _dr_open("2203")
    if ar_end or ar_open:
        _add(assets, "1122", "应收账款", 1, ar_end, ar_open, "流动资产", is_parent=True)
        for c, n in (("1122", "应收账款"), ("2203", "预收账款重分类")):
            ev, ov = _dr_bal(c), _dr_open(c)
            if ev or ov:
                _add(assets, c, n, 2, ev, ov, "流动资产")
        ca_end += ar_end
        ca_open += ar_open

    prepay_end = _dr_bal("1123") + _dr_bal("2202")
    prepay_open = _dr_open("1123") + _dr_open("2202")
    if prepay_end or prepay_open:
        _add(assets, "1123", "预付款项", 1, prepay_end, prepay_open, "流动资产", is_parent=True)
        for c, n in (("1123", "预付账款"), ("2202", "应付账款重分类")):
            ev, ov = _dr_bal(c), _dr_open(c)
            if ev or ov:
                _add(assets, c, n, 2, ev, ov, "流动资产")
        ca_end += prepay_end
        ca_open += prepay_open

    for code, name in (("1221", "其他应收款"),):
        ev, ov = max(_end_bal(code), 0), max(_open_bal_signed(code), 0)
        if ev or ov:
            _add(assets, code, name, 1, ev, ov, "流动资产")
            ca_end += ev
            ca_open += ov

    inv_codes = (
        ("1401", "材料采购"), ("1403", "原材料"), ("1402", "在途物资"),
        ("1411", "周转材料"), ("1405", "库存商品"), ("1406", "发出商品"),
        ("5101", "生产成本"), ("1408", "委托加工物资"),
    )
    inv_end = sum(max(_end_bal(c), 0) for c, _ in inv_codes)
    inv_open = sum(max(_open_bal_signed(c), 0) for c, _ in inv_codes)
    if inv_end or inv_open:
        _add(assets, "1400", "存货", 1, inv_end, inv_open, "流动资产", is_parent=True)
        for c, n in inv_codes:
            ev, ov = max(_end_bal(c), 0), max(_open_bal_signed(c), 0)
            if ev or ov:
                _add(assets, c, n, 2, ev, ov, "流动资产")
        ca_end += inv_end
        ca_open += inv_open
    _add(assets, "", "流动资产合计", 0, ca_end, ca_open, "流动资产_total")

    # 非流动资产
    nca_end, nca_open = 0.0, 0.0
    fv_g = _end_bal("1601")
    fv_g_open = _open_bal_signed("1601")
    fv_d = _end_bal("1602")
    fv_d_open = _open_bal_signed("1602")
    fv_imp = _end_bal("1603")
    fv_imp_open = _open_bal_signed("1603")
    fv_net = fv_g + fv_d + fv_imp
    fv_net_open = fv_g_open + fv_d_open + fv_imp_open
    if fv_g or fv_g_open or fv_d or fv_d_open or fv_imp or fv_imp_open:
        _add(assets, "1601", "固定资产原价", 1, fv_g, fv_g_open, "非流动资产", is_parent=True)
        _add(assets, "1602", "减：累计折旧", 2, -fv_d, -fv_d_open, "非流动资产")
        _add(assets, "1603", "减：固定资产减值准备", 2, -fv_imp, -fv_imp_open, "非流动资产")
        _add(assets, "1601N", "固定资产账面价值", 2, fv_net, fv_net_open, "非流动资产")
        nca_end += fv_net
        nca_open += fv_net_open

    ia_g = _end_bal("1701")
    ia_g_open = _open_bal_signed("1701")
    ia_a = _end_bal("1702")
    ia_a_open = _open_bal_signed("1702")
    ia_imp = _end_bal("1703")
    ia_imp_open = _open_bal_signed("1703")
    ia_net = ia_g + ia_a + ia_imp
    ia_net_open = ia_g_open + ia_a_open + ia_imp_open
    if ia_g or ia_g_open or ia_a or ia_a_open or ia_imp or ia_imp_open:
        _add(assets, "1701", "无形资产原价", 1, ia_g, ia_g_open, "非流动资产", is_parent=True)
        _add(assets, "1702", "减：累计摊销", 2, -ia_a, -ia_a_open, "非流动资产")
        _add(assets, "1703", "减：无形资产减值准备", 2, -ia_imp, -ia_imp_open, "非流动资产")
        _add(assets, "1701N", "无形资产账面价值", 2, ia_net, ia_net_open, "非流动资产")
        nca_end += ia_net
        nca_open += ia_net_open

    for code, name in (
        ("1501", "长期债券投资"), ("1511", "长期股权投资"), ("1521", "投资性房地产"),
        ("1604", "在建工程"), ("1605", "工程物资"), ("1606", "固定资产清理"),
        ("1801", "长期待摊费用"), ("1811", "递延所得税资产"),
        ("1901", "待处理财产损溢"),
    ):
        ev, ov = max(_end_bal(code), 0), max(_open_bal_signed(code), 0)
        if ev or ov:
            _add(assets, code, name, 1, ev, ov, "非流动资产")
            nca_end += ev
            nca_open += ov
    _add(assets, "", "非流动资产合计", 0, nca_end, nca_open, "非流动资产_total")

    total_assets = ca_end + nca_end
    total_assets_open = ca_open + nca_open
    _add(assets, "", "资产总计", 0, total_assets, total_assets_open, "total")

    # ── 负债 ──
    liabilities = []
    cl_end, cl_open = 0.0, 0.0

    for code, name in (("2001", "短期借款"), ("2201", "应付票据")):
        ev, ov = max(_end_bal(code), 0), max(_open_bal_signed(code), 0)
        if ev or ov:
            _add(liabilities, code, name, 1, ev, ov, "流动负债")
            cl_end += ev
            cl_open += ov

    ap_end = _cr_bal("2202") + _cr_bal("1123")
    ap_open = _cr_open("2202") + _cr_open("1123")
    if ap_end or ap_open:
        _add(liabilities, "2202", "应付账款", 1, ap_end, ap_open, "流动负债", is_parent=True)
        for c, n in (("2202", "应付账款"), ("1123", "预付账款重分类")):
            ev, ov = _cr_bal(c), _cr_open(c)
            if ev or ov:
                _add(liabilities, c, n, 2, ev, ov, "流动负债")
        cl_end += ap_end
        cl_open += ap_open

    unearned_end = _cr_bal("2203") + _cr_bal("1122")
    unearned_open = _cr_open("2203") + _cr_open("1122")
    if unearned_end or unearned_open:
        _add(liabilities, "2203", "预收款项", 1, unearned_end, unearned_open, "流动负债", is_parent=True)
        for c, n in (("2203", "预收账款"), ("1122", "应收账款重分类")):
            ev, ov = _cr_bal(c), _cr_open(c)
            if ev or ov:
                _add(liabilities, c, n, 2, ev, ov, "流动负债")
        cl_end += unearned_end
        cl_open += unearned_open

    for code, name in (
        ("2211", "应付职工薪酬"), ("2221", "应交税费"),
        ("2231", "应付利息"), ("2232", "应付股利"), ("2241", "其他应付款"),
    ):
        if code in ("2211", "2221", "2241"):
            ev, ov = _end_bal(code), _open_bal_signed(code)
        else:
            ev, ov = max(_end_bal(code), 0), max(_open_bal_signed(code), 0)
        if ev or ov:
            _add(liabilities, code, name, 1, ev, ov, "流动负债")
            cl_end += ev
            cl_open += ov

    _add(liabilities, "", "流动负债合计", 0, cl_end, cl_open, "流动负债_total")

    ncl_end, ncl_open = 0.0, 0.0
    for code, name in (
        ("2501", "长期借款"), ("2502", "应付债券"), ("2701", "长期应付款"),
        ("2801", "预计负债"), ("2401", "递延收益"), ("2901", "递延所得税负债"),
    ):
        ev, ov = max(_end_bal(code), 0), max(_open_bal_signed(code), 0)
        if ev or ov:
            _add(liabilities, code, name, 1, ev, ov, "非流动负债")
            ncl_end += ev
            ncl_open += ov
    _add(liabilities, "", "非流动负债合计", 0, ncl_end, ncl_open, "非流动负债_total")
    total_liab = cl_end + ncl_end
    _add(liabilities, "", "负债合计", 0, total_liab, cl_open + ncl_open, "liab_total")

    # ── 所有者权益 ──
    equity = []
    eq_end, eq_open = 0.0, 0.0
    for codes, display_code, name in (
        (("3001", "4001"), "3001", "实收资本"),
        (("3002", "4002"), "3002", "资本公积"),
        (("3101", "4101"), "3101", "盈余公积"),
    ):
        ev = sum(_raw_end_bal(c) for c in codes)
        ov = sum(_raw_open_bal(c) for c in codes)
        if ev or ov:
            _add(equity, display_code, name, 1, ev, ov, "权益")
            eq_end += ev
            eq_open += ov

    rp_dist_end = _raw_end_bal("3104") + _raw_end_bal("4104")
    rp_curr_end = _raw_end_bal("3103") + _raw_end_bal("4103")
    rp_dist_open = _raw_open_bal("3104") + _raw_open_bal("4104")
    rp_curr_open = _raw_open_bal("3103") + _raw_open_bal("4103")

    unclosed_pnl = 0.0
    for a in accounts:
        dr = raw_dr.get(a.code, 0.0)
        cr = raw_cr.get(a.code, 0.0)
        if dr or cr:
            if a.category == "收入":
                unclosed_pnl += cr - dr
            elif a.category == "费用":
                unclosed_pnl -= dr - cr

    rp_end = rp_dist_end + rp_curr_end + unclosed_pnl
    rp_open = rp_dist_open + rp_curr_open
    if abs(rp_end) > 0.005 or abs(rp_open) > 0.005:
        _add(equity, "3104", "未分配利润", 1, rp_end, rp_open, "权益")
        eq_end += rp_end
        eq_open += rp_open

    total_equity = eq_end
    total_equity_open = eq_open
    _add(equity, "", "所有者权益合计", 0, total_equity, total_equity_open, "eq_total")
    _add(
        equity, "", "负债和所有者权益总计", 0,
        total_liab + total_equity, cl_open + ncl_open + total_equity_open, "grand_total",
    )

    return {
        "date": f"{year}-{month:02d}",
        "assets": assets, "liabilities": liabilities, "equity": equity,
        "total_assets": round(total_assets, 2),
        "total_liab": round(total_liab, 2),
        "total_equity": round(total_equity, 2),
    }


def _compute_income_statement_from_snapshot(
    snapshot: dict,
    je_names: dict[str, str],
    year: int,
    month: int,
) -> dict:
    """基于年度账务快照纯内存组装利润表（零冗余子科目查表，含防重汇总）。"""
    accounts = snapshot["accounts"]
    if not accounts:
        return {
            "date": f"{year}-{month:02d}",
            "rows": [],
            "total_revenue": 0, "total_revenue_ytd": 0,
            "total_expense": 0, "total_expense_ytd": 0,
            "net_profit": 0, "net_profit_ytd": 0,
            "summary": {
                "total_revenue": 0, "total_revenue_ytd": 0,
                "total_expense": 0, "total_expense_ytd": 0,
                "net_profit": 0, "net_profit_ytd": 0,
            },
        }

    acct_map = snapshot["acct_map"]
    children_map = snapshot["children_info_by_parent"]

    period_dr: dict[str, float] = {}
    period_cr: dict[str, float] = {}
    ytd_dr: dict[str, float] = {}
    ytd_cr: dict[str, float] = {}
    for m_val, code, is_close, is_cvno, dr, cr in snapshot["monthly_rows"]:
        if m_val > month or is_close or is_cvno or code not in acct_map:
            continue
        ytd_dr[code] = ytd_dr.get(code, 0.0) + dr
        ytd_cr[code] = ytd_cr.get(code, 0.0) + cr
        if m_val == month:
            period_dr[code] = period_dr.get(code, 0.0) + dr
            period_cr[code] = period_cr.get(code, 0.0) + cr

    def _find_code(target_code: str) -> str:
        """在小企业(5xxx)与一般企业(6xxx)会计准则科目编码间自动回退映射。"""
        if target_code in acct_map:
            return target_code
        if target_code.startswith("5"):
            alt = "6" + target_code[1:]
            if alt in acct_map:
                return alt
        if target_code.startswith("6"):
            alt = "5" + target_code[1:]
            if alt in acct_map:
                return alt
        return target_code

    pl_codes = [a.code for a in accounts if a.category in ("收入", "费用")]
    is_sp = False
    is_sy = False
    if pl_codes:
        ns = sum(
            abs(period_dr.get(c, 0.0) - period_cr.get(c, 0.0))
            for c in pl_codes
            if max(period_dr.get(c, 0.0), period_cr.get(c, 0.0)) > 0
        )
        tt = sum(max(period_dr.get(c, 0.0), period_cr.get(c, 0.0)) for c in pl_codes)
        if tt > 0 and (ns / tt) < 0.01:
            is_sp = True
        ns2 = sum(
            abs(ytd_dr.get(c, 0.0) - ytd_cr.get(c, 0.0))
            for c in pl_codes
            if max(ytd_dr.get(c, 0.0), ytd_cr.get(c, 0.0)) > 0
        )
        tt2 = sum(max(ytd_dr.get(c, 0.0), ytd_cr.get(c, 0.0)) for c in pl_codes)
        if tt2 > 0 and (ns2 / tt2) < 0.01:
            is_sy = True

    def _expense_month(code=None):
        """计算费用类科目本月发生净额。"""
        code = _find_code(code) if code else code
        acct = acct_map.get(code) if code else None
        if acct and acct.category == "费用":
            dr = period_dr.get(code, 0.0)
            cr = period_cr.get(code, 0.0)
            return round(dr, 2) if is_sp else round(dr - cr, 2)
        return 0

    def _expense_ytd(code=None):
        """计算费用类科目本年累计发生净额。"""
        code = _find_code(code) if code else code
        acct = acct_map.get(code) if code else None
        if acct and acct.category == "费用":
            dr = ytd_dr.get(code, 0.0)
            cr = ytd_cr.get(code, 0.0)
            return round(dr, 2) if is_sy else round(dr - cr, 2)
        return 0

    def _revenue_month(code=None):
        """计算收入类科目本月发生净额。"""
        acct = acct_map.get(code) if code else None
        if acct and acct.category == "收入":
            dr = period_dr.get(code, 0.0)
            cr = period_cr.get(code, 0.0)
            return round(cr, 2) if is_sp else round(cr - dr, 2)
        return 0

    def _revenue_ytd(code=None):
        """计算收入类科目本年累计发生净额。"""
        acct = acct_map.get(code) if code else None
        if acct and acct.category == "收入":
            dr = ytd_dr.get(code, 0.0)
            cr = ytd_cr.get(code, 0.0)
            return round(cr, 2) if is_sy else round(cr - dr, 2)
        return 0

    def _descendant_accounts(parent_code: str):
        """深度优先遍历并防环展开指定父科目的全部下级明细科目。"""
        result = []
        visited = {parent_code}
        stack = [(ch, 2) for ch in reversed(children_map.get(parent_code, ()))]
        while stack:
            ch, depth = stack.pop()
            code = ch["code"]
            if code in visited:
                continue
            visited.add(code)
            result.append((ch, depth))
            for grand in reversed(children_map.get(code, ())):
                if grand["code"] not in visited:
                    stack.append((grand, depth + 1))
        return result

    rows = []
    rows.append({"name": "一、营业收入", "code": "", "level": 0, "month": None, "ytd": None, "type": "header"})
    all_op_rev_accts = [a for a in accounts if a.category == "收入" and a.sub_category == "营业收入"]
    rev_codes = [a for a in all_op_rev_accts if not a.parent_code]
    rev_set = {a.code for a in all_op_rev_accts}
    for acct in accounts:
        if acct.code not in rev_set and not acct.parent_code:
            jn = je_names.get(acct.code, "")
            if "收入" in jn and acct.category == "费用":
                rev_codes.append(acct)
                rev_set.add(acct.code)

    total_rev_month = 0.0
    total_rev_ytd = 0.0
    seen_rev: set[str] = set()

    def _visit_rev_branch(root_acct):
        """遍历单个营业收入根科目及其子科目并累加收入行项。"""
        nonlocal total_rev_month, total_rev_ytd
        if root_acct.code in seen_rev:
            return
        seen_rev.add(root_acct.code)
        m_parent = _revenue_month(code=root_acct.code)
        y_parent = _revenue_ytd(code=root_acct.code)
        if m_parent or y_parent:
            rows.append({
                "name": root_acct.name, "code": root_acct.code, "level": 1,
                "month": m_parent, "ytd": y_parent, "type": "revenue_item",
            })
            total_rev_month += m_parent
            total_rev_ytd += y_parent
        for ch, depth in _descendant_accounts(root_acct.code):
            cc = ch["code"]
            if cc in seen_rev:
                continue
            seen_rev.add(cc)
            m = _revenue_month(code=cc)
            y = _revenue_ytd(code=cc)
            if m or y:
                rows.append({
                    "name": ch["name"], "code": cc, "level": depth,
                    "month": m, "ytd": y, "type": "revenue_item",
                })
                total_rev_month += m
                total_rev_ytd += y

    for r in rev_codes:
        _visit_rev_branch(r)
    for orphan_or_cycle in all_op_rev_accts:
        if orphan_or_cycle.code not in seen_rev:
            _visit_rev_branch(orphan_or_cycle)
    total_rev_month = round(total_rev_month, 2)
    total_rev_ytd = round(total_rev_ytd, 2)
    rows.append({"name": "营业收入合计", "code": "", "level": 0, "month": total_rev_month, "ytd": total_rev_ytd, "type": "rev_total"})

    seen_exp: set[str] = set()

    def _collect_exp_group(codes):
        """汇总一组费用科目及下级明细的本月与本年累计发生额。"""
        tot_m, tot_y = 0.0, 0.0
        child_rows = []
        for c in codes:
            resolved = _find_code(c)
            if resolved not in acct_map or resolved in seen_exp:
                continue
            seen_exp.add(resolved)
            tot_m += _expense_month(code=resolved)
            tot_y += _expense_ytd(code=resolved)
            for ch, depth in _descendant_accounts(resolved):
                cc = _find_code(ch["code"])
                if cc not in acct_map or cc in seen_exp:
                    continue
                seen_exp.add(cc)
                m = _expense_month(code=cc)
                y = _expense_ytd(code=cc)
                tot_m += m
                tot_y += y
                if m or y:
                    child_rows.append({"name": ch["name"], "code": cc, "level": depth, "month": m, "ytd": y, "type": "expense_item"})
        return round(tot_m, 2), round(tot_y, 2), child_rows

    def _collect_rev_group(codes):
        """汇总一组非主营收入/利得科目及下级明细的本月与本年累计发生额。"""
        tot_m, tot_y = 0.0, 0.0
        child_rows = []
        for c in codes:
            resolved = _find_code(c)
            if resolved not in acct_map or resolved in seen_rev:
                continue
            seen_rev.add(resolved)
            tot_m += _revenue_month(code=resolved)
            tot_y += _revenue_ytd(code=resolved)
            for ch, depth in _descendant_accounts(resolved):
                cc = _find_code(ch["code"])
                if cc not in acct_map or cc in seen_rev:
                    continue
                seen_rev.add(cc)
                m = _revenue_month(code=cc)
                y = _revenue_ytd(code=cc)
                tot_m += m
                tot_y += y
                if m or y:
                    child_rows.append({"name": ch["name"], "code": cc, "level": depth, "month": m, "ytd": y, "type": "revenue_item"})
        return round(tot_m, 2), round(tot_y, 2), child_rows

    cogs_month, cogs_ytd, cogs_children = _collect_exp_group(("6401", "5401", "6402", "5402"))
    rows.append({"name": "减：营业成本", "code": "", "level": 0, "month": cogs_month, "ytd": cogs_ytd, "type": "expense_header"})
    rows.extend(cogs_children)

    tax_month, tax_ytd, tax_children = _collect_exp_group(("6403", "5403"))
    rows.append({"name": "税金及附加", "code": _find_code("6403"), "level": 0, "month": tax_month, "ytd": tax_ytd, "type": "expense_header"})
    rows.extend(tax_children)

    sfa_month, sfa_ytd, sfa_children = _collect_exp_group(("6601", "5601"))
    rows.append({"name": "销售费用", "code": _find_code("6601"), "level": 0, "month": sfa_month, "ytd": sfa_ytd, "type": "expense_header"})
    rows.extend(sfa_children)

    ma_month, ma_ytd, ma_children = _collect_exp_group(("6602", "5602"))
    rows.append({"name": "管理费用", "code": _find_code("6602"), "level": 0, "month": ma_month, "ytd": ma_ytd, "type": "expense_header"})
    rows.extend(ma_children)

    if "5001" in rev_set:
        rd_month, rd_ytd, rd_children = 0.0, 0.0, []
    else:
        rd_month, rd_ytd, rd_children = _collect_exp_group(("5001", "5301_rd"))
    rows.append({"name": "研发费用", "code": "5001", "level": 0, "month": rd_month, "ytd": rd_ytd, "type": "expense_header"})
    rows.extend(rd_children)

    fa_month, fa_ytd, fa_children = _collect_exp_group(("6603", "5603"))
    rows.append({"name": "财务费用", "code": _find_code("6603"), "level": 0, "month": fa_month, "ytd": fa_ytd, "type": "expense_header"})
    rows.extend(fa_children)

    inv_month, inv_ytd, _ = _collect_rev_group(("6111", "5111"))
    rows.append({"name": "加：投资收益", "code": _find_code("6111"), "level": 1, "month": inv_month, "ytd": inv_ytd, "type": "revenue_item"})

    fv_month, fv_ytd, _ = _collect_rev_group(("6101",))
    rows.append({"name": "加：公允价值变动收益", "code": _find_code("6101"), "level": 1, "month": fv_month, "ytd": fv_ytd, "type": "revenue_item"})

    rows.append({"name": "加：其他收益", "code": "", "level": 1, "month": 0, "ytd": 0, "type": "revenue_item"})

    cl_month, cl_ytd, _ = _collect_exp_group(("6702",))
    rows.append({"name": "减：信用减值损失", "code": _find_code("6702"), "level": 0, "month": cl_month, "ytd": cl_ytd, "type": "expense_header"})

    imp_month, imp_ytd, _ = _collect_exp_group(("6701",))
    rows.append({"name": "减：资产减值损失", "code": _find_code("6701"), "level": 0, "month": imp_month, "ytd": imp_ytd, "type": "expense_header"})

    rows.append({"name": "加：资产处置收益", "code": "", "level": 1, "month": 0, "ytd": 0, "type": "revenue_item"})

    total_expense_month = round(cogs_month + tax_month + sfa_month + ma_month + rd_month + fa_month + cl_month + imp_month, 2)
    total_expense_ytd = round(cogs_ytd + tax_ytd + sfa_ytd + ma_ytd + rd_ytd + fa_ytd + cl_ytd + imp_ytd, 2)
    op_month = round(total_rev_month - total_expense_month + inv_month + fv_month, 2)
    op_ytd = round(total_rev_ytd - total_expense_ytd + inv_ytd + fv_ytd, 2)
    rows.append({"name": "二、营业利润", "code": "", "level": 0, "month": op_month, "ytd": op_ytd, "type": "subtotal"})

    oi_month, oi_ytd, oi_children = _collect_rev_group(("6301", "5301"))
    rows.append({"name": "加：营业外收入", "code": _find_code("6301"), "level": 0, "month": oi_month, "ytd": oi_ytd, "type": "revenue_header"})
    rows.extend(oi_children)

    oe_month, oe_ytd, oe_children = _collect_exp_group(("6711", "5711"))
    rows.append({"name": "减：营业外支出", "code": _find_code("6711"), "level": 0, "month": oe_month, "ytd": oe_ytd, "type": "expense_header"})
    rows.extend(oe_children)

    bt_month = round(op_month + oi_month - oe_month, 2)
    bt_ytd = round(op_ytd + oi_ytd - oe_ytd, 2)
    rows.append({"name": "三、利润总额", "code": "", "level": 0, "month": bt_month, "ytd": bt_ytd, "type": "subtotal"})

    tax_exp_month, tax_exp_ytd, _ = _collect_exp_group(("6801", "5801"))
    rows.append({"name": "减：所得税费用", "code": _find_code("6801"), "level": 1, "month": tax_exp_month, "ytd": tax_exp_ytd, "type": "expense_item"})

    np_month = round(bt_month - tax_exp_month, 2)
    np_ytd = round(bt_ytd - tax_exp_ytd, 2)
    rows.append({"name": "四、净利润", "code": "", "level": 0, "month": np_month, "ytd": np_ytd, "type": "total"})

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


def _compute_dashboard_kpi_from_snapshot(snapshot: dict, year: int, month: int) -> dict:
    """基于年度账务快照纯内存计算仪表盘核心 KPI（零额外 SQL 往返）。"""
    acct_map = snapshot["acct_map"]
    ob_by_code = snapshot["ob_by_code"]

    def _prefix_opening(root_code: str) -> float:
        """按科目编码前缀汇总截至目标月份的最新期初余额。"""
        latest: dict[str, float] = {}
        for code, entries in ob_by_code.items():
            if not code.startswith(root_code):
                continue
            for m_val, bal in entries:
                if m_val <= month:
                    latest[code] = float(bal or 0)
                    break
        if root_code in latest and abs(latest[root_code]) > 1e-9:
            return latest[root_code]
        return sum(v for k, v in latest.items() if k != root_code)

    ar_ytd = 0.0
    ap_ytd = 0.0
    bank_ytd = 0.0
    month_revenue = 0.0
    month_expense = 0.0
    net_cash_flow = 0.0

    for m_val, code, is_close, is_cvno, dr, cr in snapshot["monthly_rows"]:
        if m_val > month:
            continue
        if code.startswith("1122"):
            ar_ytd += dr - cr
        elif code.startswith("2202"):
            ap_ytd += cr - dr
        elif code.startswith("1002"):
            bank_ytd += dr - cr

        if m_val == month:
            if code.startswith("1001") or code.startswith("1002"):
                net_cash_flow += dr - cr
            if not is_close and not is_cvno:
                acct = acct_map.get(code)
                if acct is not None:
                    if acct.category == "收入":
                        month_revenue += cr - dr
                    elif acct.category == "费用":
                        month_expense += dr - cr

    return {
        "ar_balance": round(_prefix_opening("1122") + ar_ytd, 2),
        "ap_balance": round(_prefix_opening("2202") + ap_ytd, 2),
        "bank_balance": round(_prefix_opening("1002") + bank_ytd, 2),
        "month_revenue": month_revenue,
        "month_expense": month_expense,
        "month_profit": month_revenue - month_expense,
        "net_cash_flow": net_cash_flow,
    }


class ReportRepository:
    """三大财务报表、试算平衡与多维明细账只读查询仓储。"""

    async def _load_active_accounts(self, session) -> list[_AccountRec]:
        """以轻量列投影加载全部启用科目（带全局只读缓存与读令牌防并发脏回填）。"""
        self_mod = sys.modules[__name__]
        hit, cached = get_global_cached("active_accounts_recs", (), repo_modules=(self_mod,), clone=False)
        if hit:
            return cached

        read_token = begin_cache_read()
        stmt = (
            select(
                Account.code,
                Account.name,
                Account.category,
                Account.sub_category,
                Account.parent_code,
            )
            .where(Account.is_active == 1)
            .order_by(Account.code)
        )
        rows = (await session.execute(stmt)).all()
        recs = [_AccountRec(r[0], r[1], r[2], r[3], r[4]) for r in rows]
        set_global_cached(
            "active_accounts_recs", (), recs, repo_modules=(self_mod,), clone=False, read_token=read_token
        )
        return recs

    async def _load_year_snapshot(self, session, ledger_id: int, year: int) -> dict:
        """在当前会话内以 2 条范围索引 SQL 构造 `(ledger_id, year)` 年度聚合快照并按账套缓存。"""
        self_mod = sys.modules[__name__]
        lid = int(ledger_id)
        yr = int(year)
        hit, cached = get_ledger_cached(lid, "year_snapshot", (yr,), repo_modules=(self_mod,), clone=False)
        if hit:
            return cached

        read_token = begin_cache_read(lid)
        accounts = await self._load_active_accounts(session)
        acct_map = {a.code: a for a in accounts}
        children_by_parent: dict[str, list[str]] = {}
        children_info_by_parent: dict[str, list[dict]] = {}
        for a in accounts:
            if a.parent_code:
                children_by_parent.setdefault(a.parent_code, []).append(a.code)
                children_info_by_parent.setdefault(a.parent_code, []).append({"code": a.code, "name": a.name})

        if not accounts:
            snap = {
                "accounts": accounts,
                "acct_map": acct_map,
                "children_by_parent": children_by_parent,
                "children_info_by_parent": children_info_by_parent,
                "ob_by_code": {},
                "monthly_rows": [],
            }
            set_ledger_cached(
                lid, "year_snapshot", (yr,), snap, repo_modules=(self_mod,), clone=False, read_token=read_token
            )
            return snap

        # 1) 该账套全年期初余额（命中 idx_ob_ledger_year_code_month，消除 139 项 IN 列表与临时 B-Tree 排序）
        ob_rows = (
            await session.execute(
                select(
                    OpeningBalance.account_code,
                    OpeningBalance.month,
                    OpeningBalance.balance,
                ).where(
                    and_(
                        OpeningBalance.ledger_id == lid,
                        OpeningBalance.year == yr,
                    )
                )
            )
        ).all()
        ob_by_code: dict[str, list[tuple[int, float]]] = {}
        for code, m_val, bal in ob_rows:
            ob_by_code.setdefault(code, []).append((int(m_val or 0), float(bal or 0)))
        for entries in ob_by_code.values():
            entries.sort(key=lambda item: item[0], reverse=True)

        # 2) 单条范围索引 SQL 聚合全年分月借贷发生额（精确识别 %结转% / %-CLOSE / 14 位数字编号 JZYYYYMMDDNNNN）
        ystart = f"{yr:04d}-01-01"
        yend = f"{yr:04d}-12-31"
        closing_vno_cond = is_closing_vno_sql("v", session=session)
        agg_rows = (
            await session.execute(
                text(
                    f"""
                    SELECT
                        CAST(substr(v.date, 6, 2) AS INTEGER) AS m,
                        je.account_code,
                        CASE WHEN v.description IS NULL OR v.description NOT LIKE '%结转%' THEN 0 ELSE 1 END AS is_closing,
                        CASE WHEN {closing_vno_cond} THEN 1 ELSE 0 END AS is_close_vno,
                        COALESCE(SUM(je.debit), 0) AS dr,
                        COALESCE(SUM(je.credit), 0) AS cr
                    FROM vouchers v
                    JOIN journal_entries je ON je.voucher_id = v.id AND je.ledger_id = :lid
                    WHERE v.ledger_id = :lid
                      AND v.status = 'posted'
                      AND v.date >= :ystart
                      AND v.date <= :yend
                    GROUP BY m, je.account_code, is_closing, is_close_vno
                    """
                ),
                {"lid": lid, "ystart": ystart, "yend": yend},
            )
        ).all()
        monthly_rows = [
            (int(r[0] or 0), str(r[1]), int(r[2] or 0), int(r[3] or 0), float(r[4] or 0), float(r[5] or 0))
            for r in agg_rows
        ]

        snap = {
            "accounts": accounts,
            "acct_map": acct_map,
            "children_by_parent": children_by_parent,
            "children_info_by_parent": children_info_by_parent,
            "ob_by_code": ob_by_code,
            "monthly_rows": monthly_rows,
        }
        set_ledger_cached(
            lid, "year_snapshot", (yr,), snap, repo_modules=(self_mod,), clone=False, read_token=read_token
        )
        return snap

    async def _load_ledger_je_names(self, session, ledger_id: int) -> dict[str, str]:
        """按账套缓存已过账分录的科目名称映射（供利润表兼容误分类收入科目识别）。"""
        self_mod = sys.modules[__name__]
        lid = int(ledger_id)
        hit, cached = get_ledger_cached(lid, "je_names", (), repo_modules=(self_mod,), clone=False)
        if hit:
            return cached

        read_token = begin_cache_read(lid)
        je_names: dict[str, str] = {}
        try:
            rows = (
                await session.execute(
                    text(
                        """
                        SELECT je.account_code, MAX(je.account_name) AS account_name
                        FROM vouchers v
                        JOIN journal_entries je ON je.voucher_id = v.id AND je.ledger_id = :lid
                        WHERE v.ledger_id = :lid AND v.status = 'posted'
                        GROUP BY je.account_code
                        """
                    ),
                    {"lid": lid},
                )
            ).all()
            for code, name in rows:
                je_names[code] = name or ""
        except Exception:
            pass
        set_ledger_cached(
            lid, "je_names", (), je_names, repo_modules=(self_mod,), clone=False, read_token=read_token
        )
        return je_names

    async def get_account_balances(self, ledger_id: int, year: int, month: int):
        """高效聚合计算账套指定年月的科目余额表（期初/本期/本年/期末）。"""
        async with _read_db() as session:
            snapshot = await self._load_year_snapshot(session, ledger_id, year)
        return _compute_account_balances_from_snapshot(snapshot, year, month)

    async def get_balance_sheet_data(self, ledger_id: int, year: int, month: int) -> dict:
        """按会计准则结构组装资产负债表（资产/负债/权益及平衡校验）。"""
        async with _read_db() as session:
            snapshot = await self._load_year_snapshot(session, ledger_id, year)
        return _compute_balance_sheet_from_snapshot(snapshot, year, month)

    async def get_balance_sheet_batch(self, ledger_id: int, periods: list) -> tuple[list[dict], dict[str, _AccountRec]]:
        """在单次只读会话内批量计算多期资产负债表并返回科目元数据映射。"""
        if not periods:
            return [], {}
        snapshots: dict[int, dict] = {}
        async with _read_db() as session:
            for year, _ in periods:
                yr = int(year)
                if yr not in snapshots:
                    snapshots[yr] = await self._load_year_snapshot(session, ledger_id, yr)
        results = [
            _compute_balance_sheet_from_snapshot(snapshots[int(y)], int(y), int(m))
            for y, m in periods
        ]
        first_acct_map = snapshots[int(periods[0][0])]["acct_map"]
        return results, first_acct_map

    async def get_income_statement_data(self, ledger_id: int, year: int, month: int) -> dict:
        """按会计准则结构组装利润表（含多级子科目汇总与防重逻辑）。"""
        async with _read_db() as session:
            snapshot = await self._load_year_snapshot(session, ledger_id, year)
            if not snapshot["accounts"]:
                je_names = {}
            else:
                je_names = await self._load_ledger_je_names(session, ledger_id)
        return _compute_income_statement_from_snapshot(snapshot, je_names, year, month)

    async def get_income_statement_batch(self, ledger_id: int, periods: list) -> tuple[list[dict], dict[str, _AccountRec]]:
        """在单次只读会话内批量计算多期利润表并返回科目元数据映射。"""
        if not periods:
            return [], {}
        snapshots: dict[int, dict] = {}
        async with _read_db() as session:
            for year, _ in periods:
                yr = int(year)
                if yr not in snapshots:
                    snapshots[yr] = await self._load_year_snapshot(session, ledger_id, yr)
            first_acct_map = snapshots[int(periods[0][0])]["acct_map"]
            je_names = (
                await self._load_ledger_je_names(session, ledger_id)
                if first_acct_map
                else {}
            )
        results = [
            _compute_income_statement_from_snapshot(snapshots[int(y)], je_names, int(y), int(m))
            for y, m in periods
        ]
        return results, first_acct_map

    async def get_dashboard_kpi_fast(self, ledger_id: int, year: int, month: int) -> dict:
        """复用年度账务快照计算仪表盘核心 KPI（同年度零额外 SQL）。"""
        async with _read_db() as session:
            snapshot = await self._load_year_snapshot(session, ledger_id, year)
        return _compute_dashboard_kpi_from_snapshot(snapshot, year, month)

    async def get_chart_series(self, ledger_id: int, periods: list) -> dict:
        """单会话双范围 SQL 批量计算多期间经营分析营收/费用/利润与直接法现金流序列。"""
        labels = [f"{year:04d}-{month:02d}" for year, month in periods]
        if not periods:
            return {"labels": [], "revenue": [], "expense": [], "profit": [], "cash_flow": []}

        period_keys = set(labels)
        min_y, min_m = min(periods)
        max_y, max_m = max(periods)
        min_start = f"{min_y:04d}-{min_m:02d}-01"
        max_end = f"{max_y:04d}-{max_m:02d}-31"

        async with _read_db() as session:
            stmt = (
                select(
                    func.substr(Voucher.date, 1, 7).label("period"),
                    Account.category,
                    func.coalesce(func.sum(JournalEntry.debit), 0).label("debit"),
                    func.coalesce(func.sum(JournalEntry.credit), 0).label("credit"),
                )
                .join(
                    JournalEntry,
                    and_(
                        Voucher.id == JournalEntry.voucher_id,
                        JournalEntry.ledger_id == ledger_id,
                    ),
                )
                .join(Account, Account.code == JournalEntry.account_code)
                .where(
                    and_(
                        Voucher.ledger_id == ledger_id,
                        Voucher.status == "posted",
                        Voucher.date >= min_start,
                        Voucher.date <= max_end,
                        Account.is_active == 1,
                        not_closing_voucher_expr(session=session),
                    )
                )
                .group_by(func.substr(Voucher.date, 1, 7), Account.category)
            )
            pnl = {period: {"revenue": 0.0, "expense": 0.0} for period in labels}
            for row in (await session.execute(stmt)).all():
                if row.period not in period_keys:
                    continue
                if row.category == "收入":
                    pnl[row.period]["revenue"] += float(row.credit or 0) - float(row.debit or 0)
                elif row.category == "费用":
                    pnl[row.period]["expense"] += float(row.debit or 0) - float(row.credit or 0)

            cash_flow = await CashFlowRepository().get_cash_flow_series_in_session(
                session, ledger_id, periods
            )

        return {
            "labels": labels,
            "revenue": [round(pnl[label]["revenue"], 2) for label in labels],
            "expense": [round(pnl[label]["expense"], 2) for label in labels],
            "profit": [round(pnl[label]["revenue"] - pnl[label]["expense"], 2) for label in labels],
            "cash_flow": cash_flow,
        }

    async def get_income_structure(self, ledger_id: int, year: int, month: int) -> dict:
        """汇总指定期间各收入与费用科目的构成明细（范围索引扫描）。"""
        month_start = f"{year:04d}-{month:02d}-01"
        month_end = f"{year:04d}-{month:02d}-31"
        async with _read_db() as session:
            stmt = (
                select(
                    JournalEntry.account_code,
                    JournalEntry.account_name,
                    Account.category,
                    func.coalesce(func.sum(JournalEntry.debit), 0).label("debit"),
                    func.coalesce(func.sum(JournalEntry.credit), 0).label("credit"),
                )
                .join(Voucher, Voucher.id == JournalEntry.voucher_id)
                .join(Account, Account.code == JournalEntry.account_code)
                .where(
                    and_(
                        Voucher.ledger_id == ledger_id,
                        JournalEntry.ledger_id == ledger_id,
                        Voucher.status == "posted",
                        Voucher.date >= month_start,
                        Voucher.date <= month_end,
                        Account.category.in_(["收入", "费用"]),
                        Account.is_active == 1,
                        not_closing_voucher_expr(session=session),
                    )
                )
                .group_by(JournalEntry.account_code, JournalEntry.account_name, Account.category)
                .order_by(JournalEntry.account_code)
            )
            revenue, expense = [], []
            for row in (await session.execute(stmt)).all():
                if row.category == "收入":
                    amount = float(row.credit or 0) - float(row.debit or 0)
                    target = revenue
                else:
                    amount = float(row.debit or 0) - float(row.credit or 0)
                    target = expense
                if amount > 0.01:
                    target.append({
                        "code": row.account_code,
                        "name": row.account_name,
                        "value": round(amount, 2),
                    })
            return {"revenue": revenue, "expense": expense}

    async def get_monthly_trend(self, ledger_id: int, months: int = 6):
        """单条聚合 SQL 计算最近 N 个月的月度收支趋势。"""
        async with _read_db() as session:
            stmt = (
                select(
                    func.substr(Voucher.date, 1, 7).label("month"),
                    Account.category,
                    func.coalesce(func.sum(JournalEntry.debit), 0).label("dr"),
                    func.coalesce(func.sum(JournalEntry.credit), 0).label("cr"),
                )
                .join(
                    JournalEntry,
                    and_(
                        Voucher.id == JournalEntry.voucher_id,
                        JournalEntry.ledger_id == ledger_id,
                    ),
                )
                .join(Account, Account.code == JournalEntry.account_code)
                .where(
                    and_(
                        Voucher.ledger_id == ledger_id,
                        Voucher.status == "posted",
                        Account.category.in_(["收入", "费用"]),
                        Account.is_active == 1,
                        not_closing_voucher_expr(session=session),
                    )
                )
                .group_by(func.substr(Voucher.date, 1, 7), Account.category)
                .order_by(func.substr(Voucher.date, 1, 7).desc())
            )
            income_rows = []
            expense_rows = []
            for m_str, cat, dr, cr in (await session.execute(stmt)).all():
                if cat == "收入" and len(income_rows) < months:
                    income_rows.append(_IncomeTrendRow(m_str, float(cr or 0) - float(dr or 0)))
                elif cat == "费用" and len(expense_rows) < months:
                    expense_rows.append(_ExpenseTrendRow(m_str, float(dr or 0) - float(cr or 0)))
            return {"income": income_rows, "expense": expense_rows}

    async def get_ledger_info(self, ledger_id: int) -> dict:
        """查询导出报表抬头所需的账套与企业名称信息。"""
        async with _read_db() as session:
            stmt = select(Ledger.id, Ledger.company).where(Ledger.id == ledger_id)
            row = (await session.execute(stmt)).first()
            if not row:
                return {"company": "", "id": ledger_id}
            return {
                "id": row.id,
                "company": row.company or "",
            }

    async def get_vouchers_for_export(self, ledger_id: int, year: int, month: int, limit: int = 10000) -> list:
        """查询指定期间已过账记账凭证及分录明细供报表导出（消除 N+1，批量分片拉取分录）。"""
        month_start = f"{year:04d}-{month:02d}-01"
        month_end = f"{year:04d}-{month:02d}-31"
        async with _read_db() as session:
            voucher_stmt = (
                select(
                    Voucher.id,
                    Voucher.voucher_no,
                    Voucher.date,
                    Voucher.description,
                    Voucher.status,
                    Voucher.total_debit,
                    Voucher.total_credit,
                )
                .where(
                    and_(
                        Voucher.ledger_id == ledger_id,
                        Voucher.date >= month_start,
                        Voucher.date <= month_end,
                        Voucher.status == "posted",
                    )
                )
                .order_by(Voucher.date, Voucher.voucher_no)
                .limit(limit)
            )
            vouchers = (await session.execute(voucher_stmt)).all()
            if not vouchers:
                return []

            v_ids = [v.id for v in vouchers]
            entries_by_vid: dict[int, list[dict]] = {}
            chunk_size = 900
            for idx in range(0, len(v_ids), chunk_size):
                chunk = v_ids[idx:idx + chunk_size]
                entry_rows = (
                    await session.execute(
                        select(
                            JournalEntry.voucher_id,
                            JournalEntry.account_code,
                            JournalEntry.account_name,
                            JournalEntry.debit,
                            JournalEntry.credit,
                        )
                        .where(
                            and_(
                                JournalEntry.ledger_id == ledger_id,
                                JournalEntry.voucher_id.in_(chunk),
                            )
                        )
                        .order_by(JournalEntry.voucher_id, JournalEntry.id)
                    )
                ).all()
                for vid, code, name, dr, cr in entry_rows:
                    entries_by_vid.setdefault(vid, []).append({
                        "account_code": code,
                        "account_name": name,
                        "debit": dr,
                        "credit": cr,
                    })

            return [
                {
                    "voucher_no": v.voucher_no,
                    "date": v.date,
                    "description": v.description or "",
                    "status": v.status,
                    "total_debit": v.total_debit,
                    "total_credit": v.total_credit,
                    "entries": entries_by_vid.get(v.id, []),
                }
                for v in vouchers
            ]
