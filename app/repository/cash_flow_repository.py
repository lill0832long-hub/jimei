"""现金流量仓储 — 提供现金流量项目维护与直接法/间接法现金流量表异步查询。"""
from sqlalchemy import select, func, case, and_, or_, text
from app.models.base import get_db as _default_get_db, get_db, get_read_db
from app.models.voucher import Voucher, JournalEntry
from app.models.account import Account
from app.models.cash_flow_category import CashFlowCategory
from app.repository.base import BaseRepository

_FINANCING_PREFIXES = ("3001", "3002", "4001", "4002", "2001", "2501", "2502", "2232")
_INVESTING_PREFIXES = ("1501", "1511", "1521", "1601", "1604", "1606", "1701", "6111", "5111")
_CASH_PREFIXES = ("1001", "1002", "1012")

_INFER_LABELS = {
    "operating_inflow": ("经营活动现金流入", "operating"),
    "operating_outflow": ("经营活动现金流出", "operating"),
    "investing_inflow": ("投资活动现金流入", "investing"),
    "investing_outflow": ("投资活动现金流出", "investing"),
    "financing_inflow": ("筹资活动现金流入", "financing"),
    "financing_outflow": ("筹资活动现金流出", "financing"),
}

_INVEST_FIN_NAME_MAP = {
    "investing_inflow": "投资活动现金流入",
    "investing_outflow": "投资活动现金流出",
    "financing_inflow": "筹资活动现金流入",
    "financing_outflow": "筹资活动现金流出",
}

_VALID_CF_TYPES = frozenset(_INFER_LABELS.keys())
_CF_ORDER = (
    "operating_inflow",
    "operating_outflow",
    "investing_inflow",
    "investing_outflow",
    "financing_inflow",
    "financing_outflow",
)

_JZ_CLOSE_GLOB = "JZ[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]"

IS_CLOSING_VNO_SQL_COND = (
    "(v.voucher_no IS NOT NULL AND ("
    "v.voucher_no LIKE '%-CLOSE' "
    "OR (LENGTH(v.voucher_no) = 14 AND v.voucher_no GLOB "
    "'JZ[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]')"
    "))"
)

NOT_CLOSING_SQL_COND = (
    "(v.description IS NULL OR v.description NOT LIKE '%结转%') "
    "AND (v.voucher_no IS NULL OR ("
    "v.voucher_no NOT LIKE '%-CLOSE' "
    "AND NOT (LENGTH(v.voucher_no) = 14 AND v.voucher_no GLOB "
    "'JZ[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]')"
    "))"
)

_NON_OPERATING_FIN_PREFIXES = ("2001", "2501", "2502", "2231", "2232", "3001", "3002", "4001", "4002")
_WC_RECEIVABLE_PREFIXES = ("1121", "1122", "1123", "1221", "1231")
_WC_PAYABLE_PREFIXES = ("2201", "2202", "2203", "2205", "2211", "2221", "2241")


def not_closing_voucher_expr():
    """返回统一的损益结转凭证排除 ORM 谓词（精确匹配 %-CLOSE、14 位数字编号 JZYYYYMMDDNNNN 及 %结转%，绝不误杀 JZ- 常规凭证）。"""
    return and_(
        or_(Voucher.description.is_(None), ~Voucher.description.like("%结转%")),
        or_(Voucher.voucher_no.is_(None), ~Voucher.voucher_no.like("%-CLOSE")),
        or_(
            Voucher.voucher_no.is_(None),
            func.length(Voucher.voucher_no) != 14,
            ~Voucher.voucher_no.op("GLOB")(_JZ_CLOSE_GLOB),
        ),
    )


def _is_non_operating_bs_entry(code: str, dr: float) -> bool:
    """判断单条分录是否属于投资类(15xx/16xx/17xx/18xx 不含折旧摊销、5111/6111 投资收益)或筹资类非经营科目。"""
    if not code:
        return False
    if code.startswith(_NON_OPERATING_FIN_PREFIXES) or code.startswith(("5111", "6111")):
        return True
    if code.startswith("15"):
        return True
    if code.startswith("16") and not code.startswith("1602"):
        return True
    if code.startswith("17") and not code.startswith("1702"):
        return True
    if code.startswith("18") and not (code.startswith("1801") and dr <= 0.0):
        return True
    return False


def _compute_non_operating_wc_offsets(entry_rows: list) -> tuple[float, float, float]:
    """按单张凭证计算未付现投筹资挂账净额，精确分摊扣减存货/应收/应付中的非经营变动部分。"""
    by_voucher: dict[int, list] = {}
    for row in entry_rows:
        by_voucher.setdefault(row[0], []).append(row)

    inv_offset = 0.0
    rec_offset = 0.0
    pay_offset = 0.0

    for v_entries in by_voucher.values():
        non_op_net = 0.0
        has_non_op = False
        inv_v = 0.0
        rec_v = 0.0
        pay_v = 0.0

        for _, code, dr, cr, *_ in v_entries:
            c = str(code or "")
            dr_f = float(dr or 0)
            cr_f = float(cr or 0)
            if _is_non_operating_bs_entry(c, dr_f):
                has_non_op = True
                non_op_net += dr_f - cr_f
            elif c.startswith("14"):
                inv_v += cr_f - dr_f
            elif c.startswith(_WC_RECEIVABLE_PREFIXES):
                rec_v += cr_f - dr_f
            elif c.startswith(_WC_PAYABLE_PREFIXES):
                pay_v += cr_f - dr_f

        if not has_non_op:
            continue

        v_cf = _compute_merged_cf_buckets(v_entries)
        v_inv_fin_cash_net = (
            (v_cf["investing_inflow"] - v_cf["investing_outflow"])
            + (v_cf["financing_inflow"] - v_cf["financing_outflow"])
        )
        rem = round(non_op_net + v_inv_fin_cash_net, 2)
        if abs(rem) < 0.005:
            continue

        # 仅在本凭证内按同向匹配顺序（应付 -> 应收 -> 存货）精确扣减，绝不误伤同凭证上的经营性往来分录
        for bucket_kind, bucket_val in (("pay", pay_v), ("rec", rec_v), ("inv", inv_v)):
            if abs(rem) < 0.005:
                break
            if rem > 0 and bucket_val > 0.005:
                take = min(rem, bucket_val)
            elif rem < 0 and bucket_val < -0.005:
                take = max(rem, bucket_val)
            else:
                continue
            if bucket_kind == "pay":
                pay_offset += take
            elif bucket_kind == "rec":
                rec_offset += take
            else:
                inv_offset += take
            rem = round(rem - take, 2)

    return round(inv_offset, 2), round(rec_offset, 2), round(pay_offset, 2)


def _read_db():
    """优先使用无提交只读会话；若单元测试重写了模块级 get_db 则自动兼容回退。"""
    return get_read_db() if get_db is _default_get_db else get_db()


def _infer_cash_flow_from_rows(entry_rows: list) -> list:
    """基于当期凭证分录元组列表纯内存推断经营/投资/筹资现金流分类。"""
    by_voucher: dict[int, list] = {}
    for row in entry_rows:
        by_voucher.setdefault(row[0], []).append(row)

    buckets = {
        "operating_inflow": 0.0,
        "operating_outflow": 0.0,
        "investing_inflow": 0.0,
        "investing_outflow": 0.0,
        "financing_inflow": 0.0,
        "financing_outflow": 0.0,
    }

    for entries in by_voucher.values():
        cash_dr = 0.0
        cash_cr = 0.0
        counter_codes = []
        for _, code, dr, cr, *_ in entries:
            c_str = str(code or "")
            if c_str.startswith(_CASH_PREFIXES):
                cash_dr += float(dr or 0)
                cash_cr += float(cr or 0)
            else:
                counter_codes.append(c_str)
        net_cash = round(cash_dr - cash_cr, 2)
        if abs(net_cash) < 0.005:
            continue

        section = "operating"
        if any(c.startswith(_FINANCING_PREFIXES) for c in counter_codes):
            section = "financing"
        elif any(c.startswith(_INVESTING_PREFIXES) for c in counter_codes):
            section = "investing"

        if net_cash > 0:
            buckets[f"{section}_inflow"] += net_cash
        else:
            buckets[f"{section}_outflow"] += abs(net_cash)

    result_list = []
    for btype, amount in buckets.items():
        if amount > 0.005:
            name, sec = _INFER_LABELS[btype]
            is_in = btype.endswith("_inflow")
            result_list.append({
                "type": btype,
                "name": name,
                "section": sec,
                "debit": round(amount, 2) if is_in else 0.0,
                "credit": 0.0 if is_in else round(amount, 2),
                "net": round(amount, 2) if is_in else round(-amount, 2),
            })
    return result_list


def _aggregate_explicit_cf(entry_rows: list) -> list[tuple[str, float, float]]:
    """从单期分录元组中汇总已显式标记 cash_flow_type 的借贷发生额。"""
    grouped: dict[str, list[float]] = {}
    for _, _, dr, cr, cf_type in entry_rows:
        if not cf_type:
            continue
        acc = grouped.get(cf_type)
        if acc is None:
            acc = [0.0, 0.0]
            grouped[cf_type] = acc
        dr_f = float(dr or 0)
        cr_f = float(cr or 0)
        if dr_f > 0:
            acc[0] += dr_f
        if cr_f > 0:
            acc[1] += cr_f
    return [(k, v[0], v[1]) for k, v in sorted(grouped.items())]


def _compute_merged_cf_buckets(entry_rows: list) -> dict:
    """按凭证/分录逐笔合并显式 cash_flow_type 与未标注现金流的自动推断结果，彻底消除混合标注漏计。"""
    by_voucher: dict[int, list] = {}
    for row in entry_rows:
        by_voucher.setdefault(row[0], []).append(row)

    explicit_by_type: dict[str, list[float]] = {}
    untagged_rows: list = []

    for v_entries in by_voucher.values():
        tagged = [r for r in v_entries if (r[4] or "") in _VALID_CF_TYPES]
        if not tagged:
            untagged_rows.extend(v_entries)
            continue

        # 累加该凭证中全部已显式标注 cash_flow_type 的分录
        for _, _, dr, cr, cf_type in tagged:
            acc = explicit_by_type.get(cf_type)
            if acc is None:
                acc = [0.0, 0.0]
                explicit_by_type[cf_type] = acc
            dr_f = float(dr or 0)
            cr_f = float(cr or 0)
            if dr_f > 0:
                acc[0] += dr_f
            if cr_f > 0:
                acc[1] += cr_f

        # 若同一张凭证中既有已标注现金分录，又有未标注现金分录（且无非现金科目代标），
        # 仅将未标注的现金分录连同对方科目送入自动推断补算，杜绝漏计且绝不重算已标注分录。
        has_non_cash_tag = any(not str(r[1] or "").startswith(_CASH_PREFIXES) for r in tagged)
        if not has_non_cash_tag:
            untagged_cash = [
                r for r in v_entries
                if (r[4] or "") not in _VALID_CF_TYPES and str(r[1] or "").startswith(_CASH_PREFIXES)
            ]
            if untagged_cash:
                non_cash_entries = [
                    r for r in v_entries if not str(r[1] or "").startswith(_CASH_PREFIXES)
                ]
                untagged_rows.extend(untagged_cash)
                untagged_rows.extend(non_cash_entries)

    inferred_list = _infer_cash_flow_from_rows(untagged_rows) if untagged_rows else []
    inferred_by_type = {d["type"]: d for d in inferred_list}

    operating_inflow = 0.0
    operating_outflow = 0.0
    investing_inflow = 0.0
    investing_outflow = 0.0
    financing_inflow = 0.0
    financing_outflow = 0.0

    for cf_type, (tot_dr, tot_cr) in explicit_by_type.items():
        if cf_type == "investing_inflow":
            investing_inflow += tot_dr
        elif cf_type == "investing_outflow":
            investing_outflow += tot_cr
        elif cf_type == "financing_inflow":
            financing_inflow += tot_dr
        elif cf_type == "financing_outflow":
            financing_outflow += tot_cr
        elif cf_type == "operating_inflow":
            operating_inflow += tot_dr
        elif cf_type == "operating_outflow":
            operating_outflow += tot_cr

    for d in inferred_list:
        btype = d["type"]
        if btype == "operating_inflow":
            operating_inflow += max(d["net"], 0.0)
        elif btype == "operating_outflow":
            operating_outflow += abs(min(d["net"], 0.0))
        elif btype == "investing_inflow":
            investing_inflow += max(d["net"], 0.0)
        elif btype == "investing_outflow":
            investing_outflow += abs(min(d["net"], 0.0))
        elif btype == "financing_inflow":
            financing_inflow += max(d["net"], 0.0)
        elif btype == "financing_outflow":
            financing_outflow += abs(min(d["net"], 0.0))

    detail_rows = []
    for btype in _CF_ORDER:
        exp_pair = explicit_by_type.get(btype)
        inf_item = inferred_by_type.get(btype)
        if exp_pair is None and inf_item is None:
            continue
        name, sec = _INFER_LABELS[btype]
        if exp_pair is not None and inf_item is not None:
            tot_dr = round(exp_pair[0] + float(inf_item["debit"] or 0), 2)
            tot_cr = round(exp_pair[1] + float(inf_item["credit"] or 0), 2)
            net_val = round((exp_pair[0] - exp_pair[1]) + float(inf_item["net"] or 0), 2)
            detail_rows.append({
                "type": btype,
                "name": name,
                "section": sec,
                "debit": tot_dr,
                "credit": tot_cr,
                "net": net_val,
            })
        elif exp_pair is not None:
            tot_dr, tot_cr = exp_pair[0], exp_pair[1]
            detail_rows.append({
                "type": btype,
                "name": name,
                "section": sec,
                "debit": tot_dr,
                "credit": tot_cr,
                "net": tot_dr - tot_cr,
            })
        else:
            detail_rows.append(dict(inf_item))

    return {
        "operating_inflow": round(operating_inflow, 2),
        "operating_outflow": round(operating_outflow, 2),
        "investing_inflow": round(investing_inflow, 2),
        "investing_outflow": round(investing_outflow, 2),
        "financing_inflow": round(financing_inflow, 2),
        "financing_outflow": round(financing_outflow, 2),
        "detail_rows": detail_rows,
        "explicit_by_type": explicit_by_type,
        "inferred_by_type": inferred_by_type,
    }


def _compute_direct_cf_from_entries(year: int, month: int, entry_rows: list) -> dict:
    """在内存中一次性基于单期分录元组计算直接法现金流量表（逐凭证合并显式标注与自动推断）。"""
    merged = _compute_merged_cf_buckets(entry_rows)
    operating_inflow = merged["operating_inflow"]
    operating_outflow = merged["operating_outflow"]
    investing_inflow = merged["investing_inflow"]
    investing_outflow = merged["investing_outflow"]
    financing_inflow = merged["financing_inflow"]
    financing_outflow = merged["financing_outflow"]

    net_operating = round(operating_inflow - operating_outflow, 2)
    net_investing = round(investing_inflow - investing_outflow, 2)
    net_financing = round(financing_inflow - financing_outflow, 2)
    net_cash_change = round(net_operating + net_investing + net_financing, 2)

    return {
        "method": "direct",
        "year": year,
        "month": month,
        "operating": {
            "inflow": operating_inflow,
            "outflow": operating_outflow,
            "net": net_operating,
        },
        "investing": {
            "inflow": investing_inflow,
            "outflow": investing_outflow,
            "net": net_investing,
        },
        "financing": {
            "inflow": financing_inflow,
            "outflow": financing_outflow,
            "net": net_financing,
        },
        "net_cash_change": net_cash_change,
        "detail": merged["detail_rows"],
    }


class CashFlowRepository(BaseRepository):
    """现金流量分类维护与直接法/间接法现金流量表数据访问仓储。"""

    model = CashFlowCategory

    async def get_cash_flow_categories(self, ledger_id: int) -> list:
        """查询账套维护的现金流量分类目录。"""
        async with _read_db() as session:
            stmt = (
                select(CashFlowCategory)
                .where(
                    and_(
                        CashFlowCategory.ledger_id == ledger_id,
                        CashFlowCategory.is_active == 1,
                    )
                )
                .order_by(CashFlowCategory.category, CashFlowCategory.code)
            )
            result = await session.execute(stmt)
            rows = result.scalars().all()
            return [self._category_to_dict(r) for r in rows]

    async def add_cash_flow_category(
        self, ledger_id: int, code: str, name: str, category: str, parent_code: str = None
    ):
        """为账套新增自定义现金流量分类项。"""
        async with get_db() as session:
            stmt = select(CashFlowCategory).where(
                and_(
                    CashFlowCategory.ledger_id == ledger_id,
                    CashFlowCategory.code == code,
                )
            )
            result = await session.execute(stmt)
            existing = result.scalar_one_or_none()
            if existing:
                existing.name = name
                existing.category = category
                existing.parent_code = parent_code
                existing.is_active = 1
            else:
                obj = CashFlowCategory(
                    ledger_id=ledger_id,
                    code=code,
                    name=name,
                    category=category,
                    parent_code=parent_code,
                )
                session.add(obj)
            await session.flush()

    async def init_cash_flow_categories(self, ledger_id: int):
        """单事务幂等初始化账套标准经营/投资/筹资现金流分类（替代 16 次独立会话往返）。"""
        default_categories = [
            ("OI01", "销售商品/提供劳务收到的现金", "operating_inflow"),
            ("OI02", "收到的税费返还", "operating_inflow"),
            ("OI03", "其他经营活动现金流入", "operating_inflow"),
            ("OO01", "购买商品/接受劳务支付的现金", "operating_outflow"),
            ("OO02", "支付给职工的现金", "operating_outflow"),
            ("OO03", "支付的税费", "operating_outflow"),
            ("OO04", "其他经营活动现金流出", "operating_outflow"),
            ("II01", "收回投资收到的现金", "investing_inflow"),
            ("II02", "取得投资收益收到的现金", "investing_inflow"),
            ("II03", "处置固定资产收回的现金", "investing_inflow"),
            ("IO01", "购建固定资产支付的现金", "investing_outflow"),
            ("IO02", "投资支付的现金", "investing_outflow"),
            ("FI01", "吸收投资收到的现金", "financing_inflow"),
            ("FI02", "借款收到的现金", "financing_inflow"),
            ("FO01", "偿还债务支付的现金", "financing_outflow"),
            ("FO02", "分配利润支付的现金", "financing_outflow"),
        ]
        async with get_db() as session:
            existing_rows = (
                await session.execute(
                    select(CashFlowCategory).where(CashFlowCategory.ledger_id == ledger_id)
                )
            ).scalars().all()
            existing_map = {r.code: r for r in existing_rows}
            for code, name, category in default_categories:
                cur = existing_map.get(code)
                if cur is not None:
                    cur.name = name
                    cur.category = category
                    cur.is_active = 1
                else:
                    session.add(
                        CashFlowCategory(
                            ledger_id=ledger_id,
                            code=code,
                            name=name,
                            category=category,
                        )
                    )
            await session.flush()

    async def get_cash_flow_series_in_session(
        self,
        session,
        ledger_id: int,
        periods: list,
    ) -> list[dict]:
        """在复用会话内用单条范围索引 SQL 批量计算多期间直接法现金流净额序列。"""
        if not periods:
            return []
        min_y, min_m = min(periods)
        max_y, max_m = max(periods)
        min_start = f"{min_y:04d}-{min_m:02d}-01"
        max_end = f"{max_y:04d}-{max_m:02d}-31"
        period_keys = {f"{y:04d}-{m:02d}" for y, m in periods}

        stmt = (
            select(
                func.substr(Voucher.date, 1, 7).label("period"),
                JournalEntry.voucher_id,
                JournalEntry.account_code,
                JournalEntry.debit,
                JournalEntry.credit,
                JournalEntry.cash_flow_type,
            )
            .join(Voucher, JournalEntry.voucher_id == Voucher.id)
            .where(
                and_(
                    Voucher.ledger_id == ledger_id,
                    JournalEntry.ledger_id == ledger_id,
                    Voucher.status == "posted",
                    Voucher.date >= min_start,
                    Voucher.date <= max_end,
                    not_closing_voucher_expr(),
                )
            )
        )
        rows = (await session.execute(stmt)).all()
        by_period: dict[str, list] = {}
        for r in rows:
            p = r[0]
            if p in period_keys:
                by_period.setdefault(p, []).append((r[1], r[2], r[3], r[4], r[5] or ""))

        series = []
        for year, month in periods:
            label = f"{year:04d}-{month:02d}"
            p_rows = by_period.get(label)
            if not p_rows:
                series.append({
                    "operating": 0.0,
                    "investing": 0.0,
                    "financing": 0.0,
                    "net": 0.0,
                })
                continue
            cf = _compute_direct_cf_from_entries(year, month, p_rows)
            series.append({
                "operating": float(cf["operating"]["net"] or 0),
                "investing": float(cf["investing"]["net"] or 0),
                "financing": float(cf["financing"]["net"] or 0),
                "net": float(cf["net_cash_change"] or 0),
            })
        return series

    async def get_cash_flow_statement(
        self, ledger_id: int, year: int, month: int, method: str = "direct"
    ) -> dict:
        """按直接法或间接法汇总生成现金流量表数据（范围索引扫描 + 合并查询）。"""
        month_start = f"{year:04d}-{month:02d}-01"
        month_end = f"{year:04d}-{month:02d}-31"

        async with _read_db() as session:
            # 1) 单次范围扫描读取当月已过账非结转分录，同时支撑显式 cash_flow_type 聚合与自动推断
            not_closing = not_closing_voucher_expr()
            entries_stmt = (
                select(
                    JournalEntry.voucher_id,
                    JournalEntry.account_code,
                    JournalEntry.debit,
                    JournalEntry.credit,
                    JournalEntry.cash_flow_type,
                )
                .join(Voucher, JournalEntry.voucher_id == Voucher.id)
                .where(
                    and_(
                        Voucher.ledger_id == ledger_id,
                        JournalEntry.ledger_id == ledger_id,
                        Voucher.status == "posted",
                        Voucher.date >= month_start,
                        Voucher.date <= month_end,
                        not_closing,
                    )
                )
            )
            entry_rows = [
                (r[0], r[1], r[2], r[3], r[4] or "")
                for r in (await session.execute(entries_stmt)).all()
            ]

            if method != "indirect":
                return _compute_direct_cf_from_entries(year, month, entry_rows)

            # ── 间接法：投资/筹资复用逐凭证合并结果，经营活动 1 条条件聚合 SQL + 按凭证精算投筹资非付现挂账扣减 ──
            merged_inv_fin = _compute_merged_cf_buckets(entry_rows)
            investing_inflow = merged_inv_fin["investing_inflow"]
            investing_outflow = merged_inv_fin["investing_outflow"]
            financing_inflow = merged_inv_fin["financing_inflow"]
            financing_outflow = merged_inv_fin["financing_outflow"]
            detail_rows = []

            inv_offset, rec_offset, pay_offset = _compute_non_operating_wc_offsets(entry_rows)

            indirect_stmt = (
                select(
                    func.coalesce(
                        func.sum(
                            case(
                                (and_(not_closing, Account.category == "收入"), JournalEntry.credit - JournalEntry.debit),
                                else_=0,
                            )
                        ),
                        0,
                    ).label("rev_net"),
                    func.coalesce(
                        func.sum(
                            case(
                                (and_(not_closing, Account.category == "费用"), JournalEntry.debit - JournalEntry.credit),
                                else_=0,
                            )
                        ),
                        0,
                    ).label("exp_net"),
                    func.coalesce(
                        func.sum(
                            case(
                                (
                                    and_(
                                        not_closing,
                                        or_(
                                            JournalEntry.account_code.like("1602%"),
                                            JournalEntry.account_name.like("%累计折旧%"),
                                        ),
                                    ),
                                    JournalEntry.credit - JournalEntry.debit,
                                ),
                                else_=0,
                            )
                        ),
                        0,
                    ).label("depreciation"),
                    func.coalesce(
                        func.sum(
                            case(
                                (
                                    and_(
                                        not_closing,
                                        or_(
                                            JournalEntry.account_code.like("1702%"),
                                            JournalEntry.account_code.like("1801%"),
                                            JournalEntry.account_name.like("%累计摊销%"),
                                        ),
                                    ),
                                    JournalEntry.credit,
                                ),
                                else_=0,
                            )
                        ),
                        0,
                    ).label("amortization"),
                    func.coalesce(
                        func.sum(
                            case(
                                (
                                    and_(
                                        not_closing,
                                        or_(
                                            JournalEntry.account_code.like("5111%"),
                                            JournalEntry.account_code.like("6111%"),
                                            JournalEntry.account_name.like("%投资收益%"),
                                        ),
                                    ),
                                    JournalEntry.credit - JournalEntry.debit,
                                ),
                                else_=0,
                            )
                        ),
                        0,
                    ).label("invest_income"),
                    # 营运资本变动调整：存货的减少（排除结转凭证，贷-借，再扣减单凭证未付现投筹资分摊）
                    func.coalesce(
                        func.sum(
                            case(
                                (
                                    and_(not_closing, JournalEntry.account_code.like("14%")),
                                    JournalEntry.credit - JournalEntry.debit,
                                ),
                                else_=0,
                            )
                        ),
                        0,
                    ).label("inventory_decrease"),
                    # 营运资本变动调整：经营性应收项目的减少（排除结转凭证，贷-借，再扣减单凭证未付现投筹资分摊）
                    func.coalesce(
                        func.sum(
                            case(
                                (
                                    and_(
                                        not_closing,
                                        or_(
                                            JournalEntry.account_code.like("1121%"),
                                            JournalEntry.account_code.like("1122%"),
                                            JournalEntry.account_code.like("1123%"),
                                            JournalEntry.account_code.like("1221%"),
                                            JournalEntry.account_code.like("1231%"),
                                        ),
                                    ),
                                    JournalEntry.credit - JournalEntry.debit,
                                ),
                                else_=0,
                            )
                        ),
                        0,
                    ).label("receivable_decrease"),
                    # 营运资本变动调整：经营性应付项目的增加（排除结转凭证，贷-借，再扣减单凭证未付现投筹资分摊）
                    func.coalesce(
                        func.sum(
                            case(
                                (
                                    and_(
                                        not_closing,
                                        or_(
                                            JournalEntry.account_code.like("2201%"),
                                            JournalEntry.account_code.like("2202%"),
                                            JournalEntry.account_code.like("2203%"),
                                            JournalEntry.account_code.like("2205%"),
                                            JournalEntry.account_code.like("2211%"),
                                            JournalEntry.account_code.like("2221%"),
                                            JournalEntry.account_code.like("2241%"),
                                        ),
                                    ),
                                    JournalEntry.credit - JournalEntry.debit,
                                ),
                                else_=0,
                            )
                        ),
                        0,
                    ).label("payable_increase"),
                )
                .select_from(Voucher)
                .join(
                    JournalEntry,
                    and_(
                        JournalEntry.voucher_id == Voucher.id,
                        JournalEntry.ledger_id == ledger_id,
                    ),
                )
                .outerjoin(Account, Account.code == JournalEntry.account_code)
                .where(
                    and_(
                        Voucher.ledger_id == ledger_id,
                        Voucher.status == "posted",
                        Voucher.date >= month_start,
                        Voucher.date <= month_end,
                    )
                )
            )
            ind_row = (await session.execute(indirect_stmt)).one()
            net_profit = round(float(ind_row.rev_net or 0) - float(ind_row.exp_net or 0), 2)
            depreciation = round(max(float(ind_row.depreciation or 0), 0.0), 2)
            amortization = round(max(float(ind_row.amortization or 0), 0.0), 2)
            invest_income = round(float(ind_row.invest_income or 0), 2)
            inventory_decrease = round(float(ind_row.inventory_decrease or 0) - inv_offset, 2)
            receivable_decrease = round(float(ind_row.receivable_decrease or 0) - rec_offset, 2)
            payable_increase = round(float(ind_row.payable_increase or 0) - pay_offset, 2)

            operating_cf = round(
                net_profit
                + depreciation
                + amortization
                - invest_income
                + inventory_decrease
                + receivable_decrease
                + payable_increase,
                2,
            )
            operating_inflow = max(operating_cf, 0.0)
            operating_outflow = abs(min(operating_cf, 0.0))

            detail_rows.append({
                "type": "indirect_net_profit",
                "name": "净利润",
                "section": "operating",
                "debit": net_profit,
                "credit": 0,
                "net": net_profit,
            })
            if depreciation > 0:
                detail_rows.append({
                    "type": "indirect_depreciation",
                    "name": "加：折旧费用",
                    "section": "operating",
                    "debit": depreciation,
                    "credit": 0,
                    "net": depreciation,
                })
            if amortization > 0:
                detail_rows.append({
                    "type": "indirect_amortization",
                    "name": "加：摊销费用",
                    "section": "operating",
                    "debit": amortization,
                    "credit": 0,
                    "net": amortization,
                })
            if invest_income != 0:
                detail_rows.append({
                    "type": "indirect_invest_income",
                    "name": "减：投资收益",
                    "section": "operating",
                    "debit": 0,
                    "credit": invest_income,
                    "net": -invest_income,
                })
            if abs(inventory_decrease) >= 0.005:
                detail_rows.append({
                    "type": "indirect_inventory",
                    "name": "存货的减少（减：增加）",
                    "section": "operating",
                    "debit": max(inventory_decrease, 0.0),
                    "credit": abs(min(inventory_decrease, 0.0)),
                    "net": inventory_decrease,
                })
            if abs(receivable_decrease) >= 0.005:
                detail_rows.append({
                    "type": "indirect_receivables",
                    "name": "经营性应收项目的减少（减：增加）",
                    "section": "operating",
                    "debit": max(receivable_decrease, 0.0),
                    "credit": abs(min(receivable_decrease, 0.0)),
                    "net": receivable_decrease,
                })
            if abs(payable_increase) >= 0.005:
                detail_rows.append({
                    "type": "indirect_payables",
                    "name": "经营性应付项目的增加（减：减少）",
                    "section": "operating",
                    "debit": max(payable_increase, 0.0),
                    "credit": abs(min(payable_increase, 0.0)),
                    "net": payable_increase,
                })

            for d in merged_inv_fin["detail_rows"]:
                if d["section"] in ("investing", "financing"):
                    detail_rows.append(d)

            net_operating = operating_cf
            net_investing = round(investing_inflow - investing_outflow, 2)
            net_financing = round(financing_inflow - financing_outflow, 2)
            net_cash_change = round(net_operating + net_investing + net_financing, 2)

            return {
                "method": method,
                "year": year,
                "month": month,
                "operating": {
                    "inflow": operating_inflow,
                    "outflow": operating_outflow,
                    "net": net_operating,
                },
                "investing": {
                    "inflow": investing_inflow,
                    "outflow": investing_outflow,
                    "net": net_investing,
                },
                "financing": {
                    "inflow": financing_inflow,
                    "outflow": financing_outflow,
                    "net": net_financing,
                },
                "net_cash_change": net_cash_change,
                "detail": detail_rows,
            }

    async def _infer_cash_flow(self, session, ledger_id: int, year: int, month: int) -> list:
        """根据对方科目编码自动推断资金流向对应的现金流大类（兼容外部直接调用）。"""
        month_start = f"{year:04d}-{month:02d}-01"
        month_end = f"{year:04d}-{month:02d}-31"

        cash_v_stmt = (
            select(
                JournalEntry.voucher_id,
                JournalEntry.account_code,
                JournalEntry.debit,
                JournalEntry.credit,
                JournalEntry.cash_flow_type,
            )
            .join(Voucher, JournalEntry.voucher_id == Voucher.id)
            .where(
                and_(
                    Voucher.ledger_id == ledger_id,
                    JournalEntry.ledger_id == ledger_id,
                    Voucher.status == "posted",
                    Voucher.date >= month_start,
                    Voucher.date <= month_end,
                    not_closing_voucher_expr(),
                )
            )
        )
        all_rows = [
            (r[0], r[1], r[2], r[3], r[4] or "")
            for r in (await session.execute(cash_v_stmt)).all()
        ]
        return _infer_cash_flow_from_rows(all_rows)

    @staticmethod
    def _category_to_dict(obj) -> dict:
        """将现金流分类 ORM 实例序列化为标准字典。"""
        return {
            "id": obj.id,
            "ledger_id": obj.ledger_id,
            "code": obj.code,
            "name": obj.name,
            "category": obj.category,
            "parent_code": obj.parent_code,
            "is_active": obj.is_active,
            "created_at": obj.created_at,
        }

    async def get_cash_flow_detail(self, ledger_id: int, cf_type: str, year: int, month: int) -> list:
        """查询指定现金流大类在当期的逐笔资金明细（范围索引扫描）。"""
        month_start = f"{year:04d}-{month:02d}-01"
        month_end = f"{year:04d}-{month:02d}-31"
        async with _read_db() as session:
            stmt = (
                select(
                    Voucher.voucher_no,
                    Voucher.date,
                    Voucher.description,
                    Account.code.label("acct_code"),
                    Account.name.label("acct_name"),
                    JournalEntry.debit,
                    JournalEntry.credit,
                )
                .join(
                    JournalEntry,
                    and_(
                        JournalEntry.voucher_id == Voucher.id,
                        JournalEntry.ledger_id == ledger_id,
                    ),
                )
                .join(Account, Account.code == JournalEntry.account_code)
                .where(
                    and_(
                        Voucher.ledger_id == ledger_id,
                        JournalEntry.cash_flow_type == cf_type,
                        Voucher.date >= month_start,
                        Voucher.date <= month_end,
                        Voucher.status == "posted",
                        not_closing_voucher_expr(),
                    )
                )
                .order_by(Voucher.date.desc())
                .limit(50)
            )
            result = await session.execute(stmt)
            rows = result.all()
            return [dict(r._mapping) for r in rows]
