"""预算管理仓储 — 管理账套年度/月度预算编制与执行监控数据。"""
from sqlalchemy import select, and_, func, case, literal_column
from app.models.budget import Budget, BudgetExecution
from app.models.voucher import Voucher, JournalEntry
from app.models.base import get_db as _default_get_db, get_db, get_read_db
from .base import BaseRepository


def _read_db():
    """优先使用无提交只读会话；若单元测试重写了模块级 get_db 则自动兼容回退。"""
    return get_read_db() if get_db is _default_get_db else get_db()


class BudgetRepository(BaseRepository):
    """预算编制与执行监控数据访问仓储。"""
    model = Budget

    # ── Budget CRUD ──────────────────────────────────────────────────────

    async def get_by_ledger(self, ledger_id: int, year: int = None, month: int = None):
        """按账套及可选年月查询预算条目列表。"""
        async with _read_db() as session:
            stmt = select(Budget).where(Budget.ledger_id == ledger_id)
            if year is not None:
                stmt = stmt.where(Budget.budget_year == year)
            if month is not None:
                stmt = stmt.where(Budget.budget_month == month)
            stmt = stmt.order_by(Budget.account_code, Budget.budget_month)
            result = await session.execute(stmt)
            return result.scalars().all()

    async def get_by_account(self, ledger_id: int, account_code: str, year: int):
        """查询指定账套、科目及期间的单条预算记录。"""
        async with _read_db() as session:
            stmt = select(Budget).where(
                and_(
                    Budget.ledger_id == ledger_id,
                    Budget.account_code == account_code,
                    Budget.budget_year == year,
                )
            )
            result = await session.execute(stmt)
            return result.scalars().all()

    async def set_budget(
        self,
        ledger_id: int,
        account_code: str,
        account_name: str,
        year: int,
        month: int,
        amount: float,
        description: str = "",
    ):
        """创建或更新指定科目与会计期间的预算额度。"""
        from datetime import datetime

        async with get_db() as session:
            stmt = select(Budget).where(
                and_(
                    Budget.ledger_id == ledger_id,
                    Budget.account_code == account_code,
                    Budget.budget_year == year,
                    Budget.budget_month == month if month is not None else Budget.budget_month.is_(None),
                )
            )
            result = await session.execute(stmt)
            existing = result.scalar_one_or_none()

            now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            if existing:
                existing.budget_amount = amount
                existing.account_name = account_name
                existing.description = description
                existing.updated_at = now
            else:
                budget = Budget(
                    ledger_id=ledger_id,
                    account_code=account_code,
                    account_name=account_name,
                    budget_year=year,
                    budget_month=month,
                    budget_amount=amount,
                    description=description,
                    created_at=now,
                    updated_at=now,
                )
                session.add(budget)

            await session.flush()
            if existing:
                return existing
            await session.refresh(budget)
            return budget

    # ── Budget Execution ────────────────────────────────────────────────

    async def get_execution(self, ledger_id: int, year: int, month: int = None) -> list[dict]:
        """计算指定期间各科目的预算执行金额与完成率（只读会话 + 范围日期索引）。"""
        async with _read_db() as session:
            b_conds = [Budget.ledger_id == ledger_id, Budget.budget_year == year]
            if month is not None:
                b_conds.append(Budget.budget_month == month)
            budgets = (await session.execute(select(Budget).where(and_(*b_conds)))).scalars().all()

            if not budgets:
                return []

            if month is not None:
                d_start = f"{int(year):04d}-{int(month):02d}-01"
                d_end = f"{int(year):04d}-{int(month):02d}-31"
            else:
                d_start = f"{int(year):04d}-01-01"
                d_end = f"{int(year):04d}-12-31"

            v_conds = [
                Voucher.ledger_id == ledger_id,
                Voucher.status == "posted",
                Voucher.date >= d_start,
                Voucher.date <= d_end,
                (Voucher.description.is_(None) | ~Voucher.description.like("%结转%")),
                ~Voucher.voucher_no.like("%-CLOSE"),
            ]

            all_actual_result = await session.execute(
                select(
                    JournalEntry.account_code,
                    func.coalesce(func.sum(JournalEntry.debit - JournalEntry.credit), 0).label("net_debit"),
                )
                .select_from(Voucher)
                .join(
                    JournalEntry,
                    and_(
                        JournalEntry.voucher_id == Voucher.id,
                        JournalEntry.ledger_id == ledger_id,
                    ),
                )
                .where(and_(*v_conds))
                .group_by(JournalEntry.account_code)
            )
            actual_map = {row.account_code: float(row.net_debit or 0) for row in all_actual_result}

            results = []
            for b in budgets:
                # 汇总预算科目及其全部下级子科目净发生额
                actual = round(
                    sum(val for code, val in actual_map.items() if code == b.account_code or code.startswith(b.account_code)),
                    2,
                )
                budget_amount = float(b.budget_amount or 0)
                variance = round(actual - budget_amount, 2)
                variance_pct = (variance / budget_amount * 100) if budget_amount > 0 else 0
                is_over = actual > budget_amount if budget_amount > 0 else False

                results.append({
                    "id": b.id,
                    "account_code": b.account_code,
                    "account_name": b.account_name,
                    "budget_amount": budget_amount,
                    "actual_amount": actual,
                    "variance": variance,
                    "variance_pct": round(variance_pct, 2),
                    "is_over_budget": is_over,
                })

            return results

    async def get_summary(self, ledger_id: int, year: int, month: int = None) -> dict:
        """汇总指定账套年度或月度的预算总览指标。"""
        execution = await self.get_execution(ledger_id, year, month)
        total_budget = sum(e["budget_amount"] for e in execution)
        total_actual = sum(e["actual_amount"] for e in execution)
        over_budget_count = sum(1 for e in execution if e["is_over_budget"])
        return {
            "total_budget": total_budget,
            "total_actual": total_actual,
            "total_variance": total_actual - total_budget,
            "over_budget_count": over_budget_count,
            "item_count": len(execution),
        }

    async def check_exceeded(
        self,
        ledger_id: int,
        account_code: str,
        year: int,
        month: int,
        additional_amount: float = 0,
    ) -> dict:
        """核查指定科目追加金额后是否超出当期预算上限（只读会话 + 范围日期索引）。"""
        d_start = f"{int(year):04d}-{int(month):02d}-01"
        d_end = f"{int(year):04d}-{int(month):02d}-31"
        async with _read_db() as session:
            budget_stmt = select(Budget).where(
                and_(
                    Budget.ledger_id == ledger_id,
                    Budget.account_code == account_code,
                    Budget.budget_year == year,
                    Budget.budget_month == month,
                )
            )
            budget_result = await session.execute(budget_stmt)
            budget = budget_result.scalar_one_or_none()

            if not budget or not budget.budget_amount or budget.budget_amount <= 0:
                return {"has_budget": False, "exceeded": False}

            actual_stmt = (
                select(func.coalesce(func.sum(JournalEntry.debit), 0))
                .select_from(Voucher)
                .join(
                    JournalEntry,
                    and_(
                        JournalEntry.voucher_id == Voucher.id,
                        JournalEntry.ledger_id == ledger_id,
                    ),
                )
                .where(
                    and_(
                        Voucher.ledger_id == ledger_id,
                        Voucher.status == "posted",
                        JournalEntry.account_code == account_code,
                        Voucher.date >= d_start,
                        Voucher.date <= d_end,
                    )
                )
            )
            actual_result = await session.execute(actual_stmt)
            actual = actual_result.scalar() or 0

            projected = actual + additional_amount
            budget_amount = budget.budget_amount
            return {
                "has_budget": True,
                "budget_amount": budget_amount,
                "actual_amount": actual,
                "projected": projected,
                "exceeded": projected > budget_amount,
                "remaining": budget_amount - projected,
            }

    # ── BudgetExecution records ─────────────────────────────────────────

    async def add_execution(
        self,
        ledger_id: int,
        budget_id: int | None,
        account_code: str,
        year: int,
        month: int,
        actual_amount: float,
    ):
        """记录一条预算实际消耗流水。"""
        from datetime import datetime

        async with get_db() as session:
            exec_record = BudgetExecution(
                ledger_id=ledger_id,
                budget_id=budget_id,
                account_code=account_code,
                budget_year=year,
                budget_month=month,
                actual_amount=actual_amount,
                created_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            )
            session.add(exec_record)
            await session.flush()
            return exec_record

    async def get_execution_history(
        self, ledger_id: int, account_code: str, year: int
    ):
        """查询指定预算条目的历史执行记录。"""
        async with _read_db() as session:
            stmt = select(BudgetExecution).where(
                and_(
                    BudgetExecution.ledger_id == ledger_id,
                    BudgetExecution.account_code == account_code,
                    BudgetExecution.budget_year == year,
                )
            ).order_by(BudgetExecution.budget_month)
            result = await session.execute(stmt)
            return result.scalars().all()
