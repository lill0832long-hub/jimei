"""税务管理仓储 — 管理纳税人税务参数配置与各期税款申报汇总。"""
from sqlalchemy import select, and_, or_, func, case
from app.models.tax import TaxConfig, TaxRate
from app.models.voucher import Voucher, JournalEntry
from app.models.base import get_db as _default_get_db, get_db, get_read_db
from .base import BaseRepository


def _read_db():
    """优先使用无提交只读会话；若单元测试重写了模块级 get_db 则自动兼容回退。"""
    return get_read_db() if get_db is _default_get_db else get_db()


class TaxRepository(BaseRepository):
    """税务参数配置与纳税申报数据访问仓储。"""
    model = TaxConfig

    async def get_config(self, ledger_id: int):
        """查询指定账套的纳税人身份与默认税率配置。"""
        async with _read_db() as session:
            stmt = select(TaxConfig).where(
                and_(TaxConfig.ledger_id == ledger_id, TaxConfig.is_active == 1)
            )
            result = await session.execute(stmt)
            return result.scalar_one_or_none()

    async def set_config(self, ledger_id: int, taxpayer_type: str = "general", default_tax_rate: float = 0.13):
        """保存或更新账套纳税人身份及默认增值税率。"""
        async with get_db() as session:
            stmt = select(TaxConfig).where(
                and_(TaxConfig.ledger_id == ledger_id, TaxConfig.is_active == 1)
            )
            config = (await session.execute(stmt)).scalar_one_or_none()
            if config:
                config.taxpayer_type = taxpayer_type
                config.default_tax_rate = default_tax_rate
                await session.flush()
                await session.refresh(config)
                return config
            config = TaxConfig(
                ledger_id=ledger_id,
                taxpayer_type=taxpayer_type,
                default_tax_rate=default_tax_rate,
            )
            session.add(config)
            await session.flush()
            await session.refresh(config)
            return config

    async def get_rates(self, ledger_id: int):
        """查询指定账套已配置的全部税率档次列表。"""
        async with _read_db() as session:
            stmt = select(TaxRate).where(
                and_(TaxRate.ledger_id == ledger_id, TaxRate.is_active == 1)
            ).order_by(TaxRate.rate)
            result = await session.execute(stmt)
            return result.scalars().all()

    async def add_rate(self, ledger_id: int, rate: float, name: str, description: str = "", is_default: int = 0):
        """为账套新增一条自定义税率配置记录。"""
        async with get_db() as session:
            tr = TaxRate(
                ledger_id=ledger_id, rate=rate, name=name,
                description=description, is_default=is_default,
            )
            session.add(tr)
            await session.flush()
            await session.refresh(tr)
            return tr

    async def get_tax_summary(self, ledger_id: int, year: int, month: int) -> dict:
        """单条范围条件聚合 SQL 汇总当月销项税额、进项税额与应交税额。"""
        month_start = f"{int(year):04d}-{int(month):02d}-01"
        month_end = f"{int(year):04d}-{int(month):02d}-31"
        async with _read_db() as session:
            input_cond = or_(
                JournalEntry.tax_type == "input",
                and_(
                    JournalEntry.tax_type.is_(None),
                    or_(
                        JournalEntry.account_code.like("222101%"),
                        JournalEntry.account_name.like("%进项税%"),
                    ),
                ),
            )
            input_amt = case(
                (JournalEntry.tax_amount > 0, JournalEntry.tax_amount),
                else_=JournalEntry.debit - JournalEntry.credit,
            )
            output_cond = or_(
                JournalEntry.tax_type == "output",
                and_(
                    JournalEntry.tax_type.is_(None),
                    or_(
                        JournalEntry.account_code.like("222102%"),
                        JournalEntry.account_name.like("%销项税%"),
                    ),
                ),
            )
            output_amt = case(
                (JournalEntry.tax_amount > 0, JournalEntry.tax_amount),
                else_=JournalEntry.credit - JournalEntry.debit,
            )
            agg_stmt = (
                select(
                    func.coalesce(func.sum(case((input_cond, input_amt), else_=0)), 0).label("total_input_tax"),
                    func.coalesce(func.sum(case((output_cond, output_amt), else_=0)), 0).label("total_output_tax"),
                )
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
                        Voucher.date >= month_start,
                        Voucher.date <= month_end,
                    )
                )
            )
            agg = (await session.execute(agg_stmt)).one()
            input_tax = round(float(agg.total_input_tax or 0), 2)
            output_tax = round(float(agg.total_output_tax or 0), 2)

            config = (await session.execute(
                select(TaxConfig.taxpayer_type, TaxConfig.default_tax_rate).where(
                    and_(TaxConfig.ledger_id == ledger_id, TaxConfig.is_active == 1)
                )
            )).first()

            return {
                "input_tax": input_tax,
                "output_tax": output_tax,
                "tax_payable": round(output_tax - input_tax, 2),
                "taxpayer_type": config.taxpayer_type if config else "general",
                "default_rate": config.default_tax_rate if config else 0.13,
            }

    async def get_tax_detail(self, ledger_id: int, year: int, month: int, tax_type: str = "input") -> list:
        """查询指定账套当月进项或销项税额的逐笔明细（范围日期索引）。"""
        month_start = f"{int(year):04d}-{int(month):02d}-01"
        month_end = f"{int(year):04d}-{int(month):02d}-31"
        async with _read_db() as session:
            if tax_type == "input":
                t_cond = or_(
                    JournalEntry.tax_type == "input",
                    and_(
                        JournalEntry.tax_type.is_(None),
                        or_(JournalEntry.account_code.like("222101%"), JournalEntry.account_name.like("%进项税%")),
                    ),
                )
                amt_expr = case((JournalEntry.tax_amount > 0, JournalEntry.tax_amount), else_=JournalEntry.debit - JournalEntry.credit)
            else:
                t_cond = or_(
                    JournalEntry.tax_type == "output",
                    and_(
                        JournalEntry.tax_type.is_(None),
                        or_(JournalEntry.account_code.like("222102%"), JournalEntry.account_name.like("%销项税%")),
                    ),
                )
                amt_expr = case((JournalEntry.tax_amount > 0, JournalEntry.tax_amount), else_=JournalEntry.credit - JournalEntry.debit)
            stmt = (
                select(
                    JournalEntry.account_code,
                    JournalEntry.account_name,
                    JournalEntry.tax_rate,
                    amt_expr.label("tax_amount"),
                    Voucher.voucher_no,
                    Voucher.date,
                    Voucher.description,
                )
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
                        t_cond,
                        Voucher.date >= month_start,
                        Voucher.date <= month_end,
                    )
                )
                .order_by(Voucher.date)
            )
            result = await session.execute(stmt)
            rows = result.all()
            return [
                {
                    "account_code": r.account_code,
                    "account_name": r.account_name,
                    "tax_rate": r.tax_rate,
                    "tax_amount": round(float(r.tax_amount or 0), 2),
                    "voucher_no": r.voucher_no,
                    "date": r.date,
                    "description": r.description,
                }
                for r in rows
            ]
