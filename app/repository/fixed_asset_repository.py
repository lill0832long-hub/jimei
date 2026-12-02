"""Fixed asset repository."""
import math
from sqlalchemy import select, and_, func
from app.models.fixed_asset import FixedAsset, FaChange
from app.models.fa_category import FaCategory
from app.models.base import get_db, get_read_db
from .base import BaseRepository


class FixedAssetRepository(BaseRepository):
    """固定资产管理"""

    model = FixedAsset

    async def get_by_ledger(self, ledger_id: int, status: str = None):
        async with get_read_db() as session:
            stmt = select(FixedAsset).where(FixedAsset.ledger_id == ledger_id)
            if status:
                stmt = stmt.where(FixedAsset.status == status)
            stmt = stmt.order_by(FixedAsset.asset_code)
            result = await session.execute(stmt)
            return result.scalars().all()

    async def get_dicts_by_ledger(self, ledger_id: int, status: str = None) -> list[dict]:
        tbl = FixedAsset.__table__
        async with get_read_db() as session:
            stmt = select(tbl).where(tbl.c.ledger_id == ledger_id)
            if status:
                stmt = stmt.where(tbl.c.status == status)
            stmt = stmt.order_by(tbl.c.asset_code)
            result = await session.execute(stmt)
            return [dict(r) for r in result.mappings().all()]

    async def get_by_id(self, asset_id: int):
        async with get_read_db() as session:
            return await session.get(FixedAsset, asset_id)

    async def create(self, ledger_id: int, asset_code: str, asset_name: str,
                     original_value: int, useful_life_months: int, **kwargs):
        async with get_db() as session:
            category_id = kwargs.get("category_id")
            if category_id is not None:
                category = await session.get(FaCategory, category_id)
                if category is None or category.ledger_id != ledger_id:
                    raise ValueError("资产类别不属于当前账套")
            residual_rate = kwargs.pop("residual_rate", 0.05)
            residual_value = kwargs.pop("residual_value", int(round(original_value * residual_rate)))
            kwargs.pop("accumulated_depreciation", None)
            kwargs.pop("net_value", None)
            kwargs.pop("status", None)
            asset = FixedAsset(
                ledger_id=ledger_id,
                asset_code=asset_code,
                asset_name=asset_name,
                original_value=original_value,
                residual_rate=residual_rate,
                residual_value=residual_value,
                useful_life_months=useful_life_months,
                accumulated_depreciation=0,
                net_value=original_value,
                status="in_use",
                **kwargs,
            )
            session.add(asset)
            await session.flush()
            await session.refresh(asset)
            return asset

    async def dispose(self, asset_id: int, dispose_type: str, proceeds: int = 0):
        async with get_db() as session:
            asset = await session.get(FixedAsset, asset_id)
            if not asset:
                return None
            net_value = asset.original_value - asset.accumulated_depreciation
            gain_loss = proceeds - net_value
            asset.status = "disposed"
            asset.net_value = 0
            change = FaChange(
                asset_id=asset_id,
                change_type=f"dispose_{dispose_type}",
                old_value=net_value,
                new_value=0,
                reason=f"处置方式:{dispose_type}, 收入:{proceeds}",
            )
            session.add(change)
            await session.flush()
            return {
                "asset_id": asset_id,
                "original_value": asset.original_value,
                "accumulated_depreciation": asset.accumulated_depreciation,
                "net_value": net_value,
                "proceeds": proceeds,
                "gain_loss": gain_loss,
            }

    async def get_summary(self, ledger_id: int, dimension: str = "department") -> list:
        """按部门或资产类别汇总原值、累计折旧、减值和净值。"""
        if dimension not in {"department", "category"}:
            raise ValueError("汇总维度必须为 department 或 category")

        async with get_db() as session:
            if dimension == "department":
                dimension_expr = func.coalesce(func.nullif(FixedAsset.department, ""), "未分配部门")
                stmt = select(
                    dimension_expr.label("dimension"),
                    func.count(FixedAsset.id).label("asset_count"),
                    func.coalesce(func.sum(FixedAsset.original_value), 0).label("original_value"),
                    func.coalesce(func.sum(FixedAsset.accumulated_depreciation), 0).label("accumulated_depreciation"),
                    func.coalesce(func.sum(FixedAsset.net_value), 0).label("net_value"),
                ).where(
                    FixedAsset.ledger_id == ledger_id,
                    FixedAsset.status != "disposed",
                )
            else:
                dimension_expr = func.coalesce(func.nullif(FaCategory.name, ""), "未分类资产")
                stmt = select(
                    dimension_expr.label("dimension"),
                    func.count(FixedAsset.id).label("asset_count"),
                    func.coalesce(func.sum(FixedAsset.original_value), 0).label("original_value"),
                    func.coalesce(func.sum(FixedAsset.accumulated_depreciation), 0).label("accumulated_depreciation"),
                    func.coalesce(func.sum(FixedAsset.net_value), 0).label("net_value"),
                ).select_from(FixedAsset).outerjoin(
                    FaCategory,
                    and_(
                        FaCategory.id == FixedAsset.category_id,
                        FaCategory.ledger_id == ledger_id,
                    ),
                ).where(
                    FixedAsset.ledger_id == ledger_id,
                    FixedAsset.status != "disposed",
                )

            stmt = stmt.group_by(dimension_expr).order_by(dimension_expr)
            result = await session.execute(stmt)
            return [{
                "dimension": row.dimension,
                "asset_count": int(row.asset_count or 0),
                "original_value": int(row.original_value or 0),
                "accumulated_depreciation": int(row.accumulated_depreciation or 0),
                "impairment": max(
                    0,
                    int(row.original_value or 0)
                    - int(row.accumulated_depreciation or 0)
                    - int(row.net_value or 0),
                ),
                "net_value": int(row.net_value or 0),
            } for row in result]

    async def calculate_depreciation(self, asset_id: int, year: int, month: int, apply_change: bool = True) -> int:
        """Calculate and (by default) persist monthly depreciation for a single asset (in fen).

        Supports: straight_line, double_declining, sum_of_years.
        Guards against duplicate depreciation for the same (asset_id, year, month).
        """
        period_key = f"depreciation_{int(year):04d}-{int(month):02d}"
        async with get_db() as session:
            asset = await session.get(FixedAsset, asset_id)
            if not asset or asset.status != "in_use":
                return 0

            if apply_change:
                dup = (await session.execute(
                    select(FaChange.id).where(
                        FaChange.asset_id == asset_id,
                        FaChange.change_type == period_key,
                    ).limit(1)
                )).scalar_one_or_none()
                if dup is not None:
                    raise ValueError(f"{year}年{month}月已计提过折旧，无需重复计提")

            amount = _calc_depreciation(asset, year, month)
            if amount > 0 and apply_change:
                old_net = int(asset.net_value or 0)
                asset.accumulated_depreciation = int(asset.accumulated_depreciation or 0) + amount
                asset.net_value = max(0, int(asset.original_value or 0) - asset.accumulated_depreciation)
                session.add(FaChange(
                    asset_id=asset_id,
                    change_type=period_key,
                    old_value=old_net,
                    new_value=asset.net_value,
                    reason=f"{year}年{month}月折旧计提:{amount}",
                ))
                await session.flush()
            return amount

    async def batch_calculate_depreciation(self, ledger_id: int, year: int, month: int) -> list:
        """Batch calculate and persist monthly depreciation for all in-use assets.

        Skips assets already depreciated in the same (year, month).
        Returns list of (asset_id, amount) tuples where amount > 0.
        """
        assets = await self.get_by_ledger(ledger_id, status="in_use")
        results = []
        for asset in assets:
            try:
                amount = await self.calculate_depreciation(asset.id, year, month, apply_change=True)
            except ValueError:
                continue
            if amount > 0:
                results.append((asset.id, amount))
        return results


def _calc_depreciation(asset, year: int, month: int) -> int:
    """Pure in-memory depreciation calculation — mirrors FixedAssetRepository.calculate_depreciation
    but reads from the already-fetched asset object instead of hitting the DB."""
    if not asset or asset.status != "in_use":
        return 0

    remaining = asset.original_value - asset.accumulated_depreciation
    residual = asset.residual_value
    if remaining <= residual:
        return 0

    method = asset.depreciation_method
    original = asset.original_value
    life_months = asset.useful_life_months
    depreciable_base = original - residual

    if method == "straight_line":
        monthly = depreciable_base / life_months
    elif method == "double_declining":
        if depreciable_base > 0:
            monthly_sl = depreciable_base / life_months
            months_used = asset.accumulated_depreciation / monthly_sl
        else:
            months_used = 0
        remaining_life = life_months - months_used
        if remaining_life <= 24:
            monthly = (remaining - residual) / remaining_life if remaining_life > 0 else 0
        else:
            monthly = remaining * (2.0 / life_months)
    elif method == "sum_of_years":
        total_years = life_months / 12
        sum_years = total_years * (total_years + 1) / 2
        if depreciable_base > 0:
            monthly_sl = depreciable_base / life_months
            months_used = asset.accumulated_depreciation / monthly_sl
        else:
            months_used = 0
        current_year = int(months_used / 12) + 1
        remaining_years = total_years - current_year + 1
        monthly = depreciable_base * (remaining_years / sum_years) / 12
    else:
        monthly = depreciable_base / life_months

    depreciable = remaining - residual
    monthly = min(monthly, depreciable)
    return int(round(monthly))
