"""账套管理仓储 — 管理多企业核算账套基础配置与生命周期。"""
from sqlalchemy import select, text
from app.models.ledger import Ledger
from app.models.voucher import Voucher, JournalEntry
from app.models.base import get_db as _default_get_db, get_db, get_read_db
from app.models.account import Account
from .base import BaseRepository


def _read_db():
    """优先使用无提交只读会话；若单元测试重写了模块级 get_db 则自动兼容回退。"""
    return get_read_db() if get_db is _default_get_db else get_db()


class LedgerRepository(BaseRepository):
    """核算账套主档与初始化配置数据访问仓储。"""
    model = Ledger

    async def get_all(self):
        """异步查询系统内全部核算账套列表。"""
        async with _read_db() as session:
            result = await session.execute(select(Ledger))
            return result.scalars().all()

    async def get_all_dicts(self) -> list[dict]:
        """以只读 Core 投影查询全部账套字典列表，跳过 ORM 转换。"""
        tbl = Ledger.__table__
        async with _read_db() as session:
            res = await session.execute(select(tbl))
            return [dict(r) for r in res.mappings().all()]

    async def get_by_id(self, ledger_id: int):
        """按账套 ID 异步查询单个账套记录。"""
        async with _read_db() as session:
            return await session.get(Ledger, ledger_id)

    async def create(self, name, company="默认公司", currency="CNY", **kwargs):
        """创建新核算账套并写入基础会计配置。"""
        async with get_db() as session:
            ledger = Ledger(name=name, company=company, currency=currency, **kwargs)
            session.add(ledger)
            await session.flush()
            await session.refresh(ledger)
            return ledger

    async def update(self, ledger_id: int, **kwargs):
        """更新指定账套的名称、公司名称或会计年度设置。"""
        async with get_db() as session:
            ledger = await session.get(Ledger, ledger_id)
            if ledger:
                for k, v in kwargs.items():
                    setattr(ledger, k, v)
            return ledger

    async def delete(self, ledger_id: int) -> bool:
        """删除指定账套及其级联关联数据。"""
        async with get_db() as session:
            ledger = await session.get(Ledger, ledger_id)
            if ledger:
                await session.delete(ledger)
                return True
            return False

    async def get_account_ledger(self, ledger_id: int, account_code: str, year: int, month: int) -> dict:
        """查询指定科目在期间范围内的逐笔明细账及滚算余额（只读会话 + 范围日期索引）。"""
        year_start = f"{int(year):04d}-01-01"
        month_end = f"{int(year):04d}-{int(month):02d}-31"
        async with _read_db() as session:
            acct_stmt = select(Account.code, Account.name, Account.category).where(
                Account.code == account_code,
                Account.is_active == 1,
            )
            acct = (await session.execute(acct_stmt)).first()
            if not acct:
                return None

            ob_stmt = text("""
                SELECT balance FROM opening_balances
                WHERE ledger_id = :lid AND account_code = :acode
                  AND (year < :y OR (year = :y AND month <= :m))
                ORDER BY year DESC, month DESC
                LIMIT 1
            """)
            ob_result = await session.execute(
                ob_stmt,
                {"lid": ledger_id, "acode": account_code, "y": year, "m": month},
            )
            ob_row = ob_result.fetchone()
            opening = ob_row[0] if ob_row else 0

            entries_stmt = text("""
                SELECT je.id, je.debit, je.credit, je.summary,
                       v.voucher_no, v.date, v.description as voucher_desc, v.status
                FROM journal_entries je
                JOIN vouchers v ON je.voucher_id = v.id
                WHERE je.ledger_id = :lid AND v.ledger_id = :lid AND je.account_code = :acode
                  AND v.date >= :ystart AND v.date <= :mend
                  AND v.status = 'posted'
                ORDER BY v.date, v.voucher_no, je.id
            """)
            entries_result = await session.execute(
                entries_stmt,
                {"lid": ledger_id, "acode": account_code, "ystart": year_start, "mend": month_end},
            )
            bal = float(opening or 0)
            is_debit_normal = acct.category in ("资产", "费用")
            rows = []
            for r in entries_result:
                d = dict(r._mapping)
                dr = float(d.get("debit") or 0)
                cr = float(d.get("credit") or 0)
                bal += (dr - cr) if is_debit_normal else (cr - dr)
                d["balance"] = round(bal, 2)
                rows.append(d)

            return {
                "account": {"code": acct.code, "name": acct.name, "category": acct.category},
                "opening_balance": round(opening, 2),
                "closing_balance": round(bal, 2),
                "entries": rows,
                "period": f"{year}-{month:02d}",
            }

    async def get_general_ledger(self, ledger_id: int, account_code: str = None, year: int = None, month: int = None) -> list:
        """按月汇总查询指定账套的总分类账发生额与余额（只读会话 + 范围日期索引）。"""
        date_filter = ""
        params = {"ledger_id": ledger_id}
        if account_code is not None:
            date_filter += " AND (je.account_code = :account_code OR je.account_code LIKE :account_code_prefix)"
            params["account_code"] = account_code
            params["account_code_prefix"] = f"{account_code}%"
        if year is not None and month is not None:
            date_filter += " AND v.date >= :d_start AND v.date <= :d_end"
            params["d_start"] = f"{int(year):04d}-{int(month):02d}-01"
            params["d_end"] = f"{int(year):04d}-{int(month):02d}-31"
        elif year is not None:
            date_filter += " AND v.date >= :d_start AND v.date <= :d_end"
            params["d_start"] = f"{int(year):04d}-01-01"
            params["d_end"] = f"{int(year):04d}-12-31"
        elif month is not None:
            date_filter += " AND substr(v.date, 6, 2) = :month"
            params["month"] = f"{int(month):02d}"
        sql = (
            "SELECT je.id, je.debit, je.credit, je.summary, "
            "je.account_code, je.account_name, "
            "v.voucher_no, v.date, v.description as voucher_desc, v.status "
            "FROM vouchers v "
            "JOIN journal_entries je ON je.voucher_id = v.id AND je.ledger_id = :ledger_id "
            "WHERE v.ledger_id = :ledger_id " + date_filter + " "
            "AND v.status = 'posted' "
            "ORDER BY v.date, v.voucher_no, je.id"
        )
        async with _read_db() as session:
            result = await session.execute(text(sql), params)
            return [dict(r._mapping) for r in result]
