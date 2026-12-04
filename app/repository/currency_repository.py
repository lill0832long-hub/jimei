"""多币种与汇率仓储 — 管理核算币种档案及历史汇率记录。"""
from sqlalchemy import select, and_
from app.models.currency import Currency
from app.models.exchange_rate import ExchangeRate
from app.models.base import get_db as _default_get_db, get_db, get_read_db
from .base import BaseRepository


def _read_db():
    """优先使用无提交只读会话；若单元测试重写了模块级 get_db 则自动兼容回退。"""
    return get_read_db() if get_db is _default_get_db else get_db()


class CurrencyRepository(BaseRepository):
    """币种管理"""

    model = Currency

    async def get_all(self, active_only: bool = True):
        """查询系统维护的币种列表（默认仅返回启用状态）。"""
        async with _read_db() as session:
            stmt = select(Currency)
            if active_only:
                stmt = stmt.where(Currency.is_active == 1)
            stmt = stmt.order_by(Currency.sort_order, Currency.code)
            result = await session.execute(stmt)
            return result.scalars().all()

    async def get_by_code(self, code: str):
        """按币种代码查询单个币种记录。"""
        async with _read_db() as session:
            stmt = select(Currency).where(Currency.code == code)
            result = await session.execute(stmt)
            return result.scalar_one_or_none()

    async def get_active_codes(self):
        """查询全部已启用币种的代码集合。"""
        async with _read_db() as session:
            stmt = select(Currency.code).where(Currency.is_active == 1).order_by(Currency.code)
            result = await session.execute(stmt)
            return [row[0] for row in result.all()]

    async def create_currency(self, code: str, name: str, symbol: str = ""):
        """新增币种主数据记录并校验唯一代码。"""
        async with get_db() as session:
            currency = Currency(code=code.upper(), name=name, symbol=symbol)
            session.add(currency)
            await session.flush()
            await session.refresh(currency)
            return currency


class ExchangeRateRepository(BaseRepository):
    """汇率管理"""

    model = ExchangeRate

    async def get_latest(self, from_currency: str, to_currency: str):
        """查询源币种到目标币种的最新一条有效汇率记录。"""
        async with _read_db() as session:
            stmt = select(ExchangeRate).where(
                and_(
                    ExchangeRate.from_currency == from_currency,
                    ExchangeRate.to_currency == to_currency,
                )
            ).order_by(ExchangeRate.date.desc()).limit(1)
            result = await session.execute(stmt)
            return result.scalar_one_or_none()

    async def get_all_rates(self, base_currency: str = None):
        """查询全部或按基准币种筛选的历史汇率列表。"""
        async with _read_db() as session:
            stmt = select(ExchangeRate)
            if base_currency:
                stmt = stmt.where(ExchangeRate.from_currency == base_currency)
            stmt = stmt.order_by(ExchangeRate.date.desc())
            result = await session.execute(stmt)
            return result.scalars().all()

    async def get_all_rates_with_currency(self, limit: int = 50):
        """联表查询带币种中文名与符号的最近汇率记录。"""
        from app.models.currency import Currency as C
        async with _read_db() as session:
            stmt = select(ExchangeRate, C).join(
                C, ExchangeRate.from_currency == C.code, isouter=True
            ).order_by(ExchangeRate.date.desc()).limit(limit)
            result = await session.execute(stmt)
            return result.all()

    async def add_rate(self, from_currency: str, to_currency: str, rate: float, date: str = None):
        """写入一条新的外币汇率记录。"""
        from datetime import date as date_type
        async with get_db() as session:
            er = ExchangeRate(
                from_currency=from_currency,
                to_currency=to_currency,
                rate=rate,
                date=date or date_type.today().isoformat(),
            )
            session.add(er)
            await session.flush()
            await session.refresh(er)
            return er
