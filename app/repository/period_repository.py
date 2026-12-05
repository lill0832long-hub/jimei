"""会计期间仓储 — 管理会计期间开闭状态、期末结账与反结账锁。"""
import calendar
from sqlalchemy import select, and_, text
from app.models.closing_entry import ClosingEntry
from app.repository._dialect import not_closing_sql
from app.models.opening_balance import OpeningBalance
from app.models.base import get_db as _default_get_db, get_db, get_read_db, get_write_db
from .base import BaseRepository


def _read_db():
    """优先使用无提交只读会话；若单元测试重写了模块级 get_db 则自动兼容回退。"""
    return get_read_db() if get_db is _default_get_db else get_db()


class PeriodRepository(BaseRepository):
    """期间管理 — opening balances and period closing."""

    async def _get_period_status_in_session(self, session, ledger_id: int, year: int, month: int) -> dict:
        """在复用只读会话内检查指定会计期间的结账状态。"""
        period_str = f"{year:04d}-{month:02d}"
        month_start = f"{year:04d}-{month:02d}-01"
        month_end = f"{year:04d}-{month:02d}-31"
        close_vno = f"PZ-{year:04d}{month:02d}-CLOSE"
        stmt = select(ClosingEntry).where(
            and_(
                ClosingEntry.ledger_id == ledger_id,
                ClosingEntry.period == period_str,
                ClosingEntry.status == "completed",
            )
        )
        result = await session.execute(stmt)
        entry = result.first()
        if entry:
            row = entry[0]
            vno = ""
            if row.voucher_id:
                v_res = await session.execute(
                    text("SELECT voucher_no FROM vouchers WHERE id = :vid"),
                    {"vid": row.voucher_id},
                )
                v_row = v_res.fetchone()
                vno = v_row[0] if v_row else str(row.voucher_id)
            return {
                "closed": True,
                "voucher_no": vno,
                "closed_at": str(row.created_at) if row.created_at else "",
            }
        v_res = await session.execute(
            text(
                "SELECT voucher_no, created_at FROM vouchers "
                "WHERE ledger_id = :lid AND status = 'posted' "
                "AND (voucher_no = :cvno OR (date >= :mstart AND date <= :mend AND description LIKE :pat)) "
                "ORDER BY id DESC LIMIT 1"
            ),
            {
                "lid": ledger_id,
                "cvno": close_vno,
                "mstart": month_start,
                "mend": month_end,
                "pat": f"%结转{year}年{month}月损益%",
            },
        )
        v_row = v_res.fetchone()
        if v_row:
            return {
                "closed": True,
                "voucher_no": v_row[0] or "",
                "closed_at": str(v_row[1]) if v_row[1] else "",
            }
        return {"closed": False, "voucher_no": "", "closed_at": ""}

    async def get_period_status(self, ledger_id: int, year: int, month: int) -> dict:
        """查询账套指定年月的会计期间结账状态（只读会话 + 范围日期索引）。"""
        async with _read_db() as session:
            return await self._get_period_status_in_session(session, ledger_id, year, month)

    async def get_opening_balance(self, ledger_id: int, account_code: str, year: int, month: int):
        """查询账套指定科目与会计期间的期初余额。"""
        async with _read_db() as session:
            stmt = select(OpeningBalance.balance).where(
                and_(
                    OpeningBalance.ledger_id == ledger_id,
                    OpeningBalance.account_code == account_code,
                    OpeningBalance.year == year,
                    OpeningBalance.month == month,
                )
            )
            val = (await session.execute(stmt)).scalar_one_or_none()
            return val if val is not None else 0

    async def set_opening_balance(self, ledger_id: int, account_code: str, year: int, month: int, balance: float):
        """幂等设置或更新指定科目与期间的期初余额。"""
        async with get_db() as session:
            stmt = select(OpeningBalance).where(
                and_(
                    OpeningBalance.ledger_id == ledger_id,
                    OpeningBalance.account_code == account_code,
                    OpeningBalance.year == year,
                    OpeningBalance.month == month,
                )
            )
            result = await session.execute(stmt)
            ob = result.scalar_one_or_none()
            if ob:
                ob.balance = balance
            else:
                ob = OpeningBalance(
                    ledger_id=ledger_id, account_code=account_code,
                    year=year, month=month, balance=balance,
                )
                session.add(ob)
                await session.flush()
            return ob

    async def get_close_period_checklist(self, ledger_id: int, year: int, month: int) -> list:
        """单只读会话合并生成期末结账前检查清单（草稿凭证、借贷平衡、损益余额与期间状态）。"""
        month_end = f"{year:04d}-{month:02d}-31"
        async with _read_db() as session:
            items = []

            v_check = (
                await session.execute(
                    text(
                        """
                        SELECT
                            COALESCE(SUM(CASE WHEN status != 'posted' THEN 1 ELSE 0 END), 0) AS unposted_cnt,
                            COALESCE(SUM(CASE WHEN status = 'posted' AND ABS(total_debit - total_credit) > 0.01 THEN 1 ELSE 0 END), 0) AS imb_cnt
                        FROM vouchers
                        WHERE ledger_id = :lid
                        """
                    ),
                    {"lid": ledger_id},
                )
            ).one()
            unposted_cnt = int(v_check[0] or 0)
            imb_cnt = int(v_check[1] or 0)
            items.append({
                "name": "所有凭证已过账",
                "ok": unposted_cnt == 0,
                "desc": f"有 {unposted_cnt} 张凭证未过账" if unposted_cnt else "所有凭证已过账",
            })
            items.append({
                "name": "借贷平衡检查",
                "ok": imb_cnt == 0,
                "desc": f"{imb_cnt} 张凭证借贷不平衡" if imb_cnt else "全部平衡",
            })

            revenue = await session.execute(
                text(
                    "SELECT COALESCE(SUM(je.credit - je.debit), 0) as bal "
                    "FROM vouchers v "
                    "JOIN journal_entries je ON je.voucher_id = v.id AND je.ledger_id = :lid "
                    "JOIN accounts a ON je.account_code = a.code "
                    "WHERE v.ledger_id = :lid AND v.status = 'posted' "
                    "AND a.category = '收入' AND v.date <= :mend"
                ),
                {"lid": ledger_id, "mend": month_end},
            )
            rev_bal = revenue.fetchone()[0]
            items.append({
                "name": "损益科目余额",
                "ok": True,
                "desc": f"待结转收入类余额 ¥{rev_bal:,.2f}" if abs(rev_bal) > 0.005 else "收入类余额已结清 (¥0.00)",
            })

            period_status = await self._get_period_status_in_session(session, ledger_id, year, month)
            items.append({
                "name": "期间状态",
                "ok": not period_status.get("closed", False),
                "desc": f"当前状态: {'已结账' if period_status.get('closed') else '未结账'}",
            })

            return items

    async def close_period(self, ledger_id: int, year: int, month: int,
                           user_id: int = None, operator_name: str = None) -> str:
        """在串行写事务内执行期末损益结转至「本年利润」，防并发重复结账并拦截当期未过账草稿凭证。"""
        async with get_write_db() as session:
            # 1) 联合校验 closing_entries 与已过账结转凭证，杜绝并发/重复结账
            period_str = f"{year:04d}-{month:02d}"
            close_vno = f"PZ-{year:04d}{month:02d}-CLOSE"
            ce_existing = await session.execute(
                text(
                    "SELECT id FROM closing_entries WHERE ledger_id = :lid AND period = :period AND status = 'completed' LIMIT 1"
                ),
                {"lid": ledger_id, "period": period_str},
            )
            if ce_existing.fetchone():
                raise ValueError(f"{year}年{month}月已执行过损益结转")

            existing = await session.execute(
                text(
                    "SELECT id FROM vouchers WHERE ledger_id = :lid AND status = 'posted' "
                    "AND (voucher_no = :cvno OR description LIKE :pattern)"
                ),
                {"lid": ledger_id, "cvno": close_vno, "pattern": f"%结转{year}年{month}月损益%"},
            )
            if existing.fetchone():
                raise ValueError(f"{year}年{month}月已执行过损益结转")

            # 2) 拦截当期仍处于草稿/待审核/已审核/已驳回状态的未过账凭证，防止草稿永久锁死在已结账期
            m_start = f"{int(year):04d}-{int(month):02d}-01"
            m_end = f"{int(year):04d}-{int(month):02d}-31"
            unposted_res = await session.execute(
                text(
                    "SELECT COUNT(*) FROM vouchers WHERE ledger_id = :lid "
                    "AND date >= :mstart AND date <= :mend "
                    "AND status IN ('draft', 'pending_review', 'approved', 'rejected')"
                ),
                {"lid": ledger_id, "mstart": m_start, "mend": m_end},
            )
            unposted_cnt = int(unposted_res.scalar() or 0)
            if unposted_cnt > 0:
                raise ValueError(f"{year}年{month}月尚有 {unposted_cnt} 张未过账凭证，请先完成过账或清理草稿后再执行结账")

            # Calculate income/expense net amounts (ANSI SQL 范围日期边界，兼容 SQLite 与 PostgreSQL 且命中日期索引)
            not_close_cond = not_closing_sql("v", session=session)
            income_expense = await session.execute(
                text(f"""
                    SELECT a.code, a.name, a.category,
                           COALESCE(SUM(je.debit), 0) AS total_dr,
                           COALESCE(SUM(je.credit), 0) AS total_cr
                    FROM accounts a
                    INNER JOIN journal_entries je ON je.account_code = a.code AND je.ledger_id = :lid
                    INNER JOIN vouchers v ON je.voucher_id = v.id
                    WHERE a.category IN ('收入', '费用') AND a.is_active = 1
                      AND v.ledger_id = :lid AND v.status = 'posted'
                      AND v.date >= :mstart AND v.date <= :mend
                      AND {not_close_cond}
                    GROUP BY a.code, a.name, a.category
                    ORDER BY a.category DESC, a.code
                """),
                {"lid": ledger_id, "mstart": m_start, "mend": m_end},
            )

            entries = []
            total_income = 0
            total_expense = 0

            for row in income_expense:
                r = dict(row._mapping)
                dr = r["total_dr"]
                cr = r["total_cr"]
                if r["category"] == "收入":
                    net = round(cr - dr, 2)
                    if abs(net) > 0.001:
                        entries.append({
                            "account_code": r["code"], "account_name": r["name"],
                            "debit": net, "credit": 0,
                            "summary": f"结转{year}年{month}月收入",
                        })
                        total_income += net
                elif r["category"] == "费用":
                    net = round(dr - cr, 2)
                    if abs(net) > 0.001:
                        entries.append({
                            "account_code": r["code"], "account_name": r["name"],
                            "debit": 0, "credit": net,
                            "summary": f"结转{year}年{month}月费用",
                        })
                        total_expense += net

            net_profit = total_income - total_expense

            if abs(net_profit) > 0.001:
                # 优先检查 accounts 表中实际存在的「本年利润」科目（小企业 3103 / 一般企业 4103），
                # 避免写入不存在的科目编码导致资产负债表与科目余额表漏计本年利润。
                avail_rows = (await session.execute(
                    text("SELECT code FROM accounts WHERE code IN ('3103', '4103') AND is_active = 1")
                )).fetchall()
                avail_codes = {r[0] for r in avail_rows}

                if avail_codes == {"3103"}:
                    profit_code = "3103"
                elif avail_codes == {"4103"}:
                    profit_code = "4103"
                elif avail_codes == {"3103", "4103"}:
                    has_3xxx = (await session.execute(
                        text(
                            "SELECT 1 FROM opening_balances WHERE ledger_id=:lid AND account_code LIKE '3%' "
                            "UNION ALL "
                            "SELECT 1 FROM journal_entries WHERE ledger_id=:lid AND account_code LIKE '3%' "
                            "LIMIT 1"
                        ),
                        {"lid": ledger_id},
                    )).fetchone()
                    profit_code = "3103" if has_3xxx else "4103"
                else:
                    # 按名称兜底或自动补建 3103 本年利润，杜绝写入悬空科目
                    by_name = (await session.execute(
                        text("SELECT code FROM accounts WHERE name LIKE '%本年利润%' AND is_active = 1 LIMIT 1")
                    )).fetchone()
                    if by_name:
                        profit_code = by_name[0]
                    else:
                        profit_code = "3103"
                        await session.execute(
                            text(
                                "INSERT INTO accounts (code, name, category, is_active) "
                                "VALUES ('3103', '本年利润', '权益', 1)"
                            )
                        )
                if net_profit > 0:
                    entries.append({
                        "account_code": profit_code, "account_name": "本年利润",
                        "debit": 0, "credit": round(net_profit, 2),
                        "summary": f"结转{year}年{month}月利润",
                    })
                else:
                    entries.append({
                        "account_code": profit_code, "account_name": "本年利润",
                        "debit": round(-net_profit, 2), "credit": 0,
                        "summary": f"结转{year}年{month}月亏损",
                    })

            if not entries:
                return None

            # Verify debit-credit balance
            total_dr = sum(e["debit"] for e in entries)
            total_cr = sum(e["credit"] for e in entries)
            if abs(total_dr - total_cr) > 0.01:
                raise ValueError(f"结转凭证借贷不平衡：借方 {total_dr} != 贷方 {total_cr}")

            # Build globally unique closing voucher number (vouchers.voucher_no 为全库 UNIQUE，须跨账套防碰撞)
            last_day = calendar.monthrange(year, month)[1]
            date_str = f"{year}-{month:02d}-{last_day:02d}"
            prefix = f"JZ{date_str.replace('-', '')}"
            existing_vno_rows = (
                await session.execute(
                    text("SELECT voucher_no FROM vouchers WHERE voucher_no LIKE :prefix"),
                    {"prefix": prefix + "%"},
                )
            ).fetchall()
            existing_vnos = {str(r[0]) for r in existing_vno_rows if r and r[0]}
            max_seq = 0
            prefix_len = len(prefix)
            for vno_str in existing_vnos:
                tail = vno_str[prefix_len:]
                if tail.isdigit():
                    max_seq = max(max_seq, int(tail))
            next_seq = max_seq + 1
            voucher_no = f"{prefix}{next_seq:04d}"
            while voucher_no in existing_vnos:
                next_seq += 1
                voucher_no = f"{prefix}{next_seq:04d}"

            # Create voucher
            v_result = await session.execute(
                text(
                    "INSERT INTO vouchers (ledger_id, voucher_no, date, description, total_debit, total_credit, status) "
                    "VALUES (:lid, :vno, :date, :desc, :td, :tc, 'posted')"
                ),
                {
                    "lid": ledger_id, "vno": voucher_no, "date": date_str,
                    "desc": f"结转{year}年{month}月损益",
                    "td": total_dr, "tc": total_cr,
                },
            )
            # Get the new voucher ID
            v_id_result = await session.execute(
                text("SELECT id FROM vouchers WHERE voucher_no = :vno AND ledger_id = :lid"),
                {"vno": voucher_no, "lid": ledger_id},
            )
            voucher_id = v_id_result.fetchone()[0]

            for e in entries:
                await session.execute(
                    text(
                        "INSERT INTO journal_entries (ledger_id, voucher_id, account_code, account_name, debit, credit, summary) "
                        "VALUES (:lid, :vid, :acode, :aname, :dr, :cr, :summary)"
                    ),
                    {
                        "lid": ledger_id, "vid": voucher_id,
                        "acode": e["account_code"], "aname": e["account_name"],
                        "dr": e["debit"], "cr": e["credit"], "summary": e["summary"],
                    },
                )

            # Record closing entry
            period_str = f"{year:04d}-{month:02d}"
            ce = ClosingEntry(
                ledger_id=ledger_id, period=period_str,
                close_type="month_end", voucher_id=voucher_id, status="completed",
            )
            session.add(ce)

            return voucher_no

    async def reverse_close_period(self, ledger_id: int, year: int, month: int) -> dict:
        """在串行写事务内执行反结账操作（仅对当前已结账且后续期间未结账的账期生效）。"""
        period_str = f"{year:04d}-{month:02d}"
        async with get_write_db() as session:
            cur_status = await self._get_period_status_in_session(session, ledger_id, year, month)
            if not cur_status.get("closed"):
                return {"success": False, "message": f"{year}年{month}月当前尚未结账，无需反结账"}

            # Check if next period is closed
            if month < 12:
                next_period = f"{year:04d}-{month + 1:02d}"
            else:
                next_period = f"{year + 1:04d}-01"

            next_closed = await session.execute(
                text(
                    "SELECT COUNT(*) as cnt FROM closing_entries "
                    "WHERE ledger_id = :lid AND period = :period AND status = 'completed'"
                ),
                {"lid": ledger_id, "period": next_period},
            )
            if next_closed.fetchone()[0] > 0:
                return {"success": False, "message": f"下一期间 {next_period} 已结账，无法反结账"}

            # Find and delete closing vouchers (matching closing_entries, description, or PZ-YYYYMM-CLOSE)
            close_vno = f"PZ-{year:04d}{month:02d}-CLOSE"
            v_rows = await session.execute(
                text(
                    "SELECT id FROM vouchers WHERE ledger_id = :lid AND status = 'posted' "
                    "AND (voucher_no = :cvno OR description LIKE :pattern "
                    "     OR id IN (SELECT voucher_id FROM closing_entries WHERE ledger_id = :lid AND period = :period AND voucher_id IS NOT NULL))"
                ),
                {"lid": ledger_id, "cvno": close_vno, "pattern": f"%结转{year}年{month}月损益%", "period": period_str},
            )
            for v_row in v_rows:
                vid = v_row[0]
                await session.execute(
                    text("DELETE FROM journal_entries WHERE voucher_id = :vid"),
                    {"vid": vid},
                )
                await session.execute(
                    text("DELETE FROM vouchers WHERE id = :vid"),
                    {"vid": vid},
                )

            # Delete closing entries
            await session.execute(
                text("DELETE FROM closing_entries WHERE ledger_id = :lid AND period = :period"),
                {"lid": ledger_id, "period": period_str},
            )

            return {"success": True, "message": f"{year}年{month}月反结账成功"}
