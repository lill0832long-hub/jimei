"""固定资产服务层 — 使用 Repository 模式"""
import math
from app.services._utils import run_async
from app.services._cache import (
    begin_cache_read,
    get_ledger_cached,
    run_async_write,
    set_ledger_cached,
)
from app.repository import fixed_asset_repository as _fa_repo_mod
from app.repository.fixed_asset_repository import FixedAssetRepository

_fa_repo = FixedAssetRepository()
_FA_MODS = (_fa_repo_mod,)
_MAX_FA_AMOUNT_CENTS = 10**14  # 资产金额上限：1 万亿元（10^14 分，远低于 SQLite 64 位有符号整数上限）
_MAX_USEFUL_LIFE_MONTHS = 12000  # 1000 年


def _validate_cents_amount(raw, field_name: str, allow_zero: bool = False) -> int:
    """校验以分为单位的固资金额为有限非负整数且不超过安全上限。"""
    if isinstance(raw, bool):
        raise ValueError(f"{field_name}必须是有效数字")
    if isinstance(raw, float) and not math.isfinite(raw):
        raise ValueError(f"{field_name}不能为 NaN 或无穷大")
    try:
        val = int(round(raw)) if isinstance(raw, float) else int(raw)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{field_name}必须是有效数字") from exc
    if not allow_zero and val <= 0:
        raise ValueError(f"{field_name}必须大于 0")
    if allow_zero and val < 0:
        raise ValueError(f"{field_name}不能为负数")
    if val > _MAX_FA_AMOUNT_CENTS:
        raise ValueError(f"{field_name}超出允许范围")
    return val


class FixedAssetService:
    """固定资产管理"""

    @staticmethod
    def get_all(ledger_id, status=None):
        """按账套及可选资产状态查询固定资产 ORM 列表。"""
        return run_async(_fa_repo.get_by_ledger(ledger_id, status=status))

    @staticmethod
    def get_all_dicts(ledger_id, status=None):
        """按账套查询固定资产字典列表供前端表格渲染（按账套隔离缓存）。"""
        key = (status,)
        hit, val = get_ledger_cached(ledger_id, "fa_dicts", key, repo_modules=_FA_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        res = run_async(_fa_repo.get_dicts_by_ledger(ledger_id, status=status))
        set_ledger_cached(ledger_id, "fa_dicts", key, res, repo_modules=_FA_MODS, read_token=read_token)
        return res

    @staticmethod
    def get_by_id(asset_id):
        """按主键 ID 查询单条固定资产档案记录。"""
        return run_async(_fa_repo.get_by_id(asset_id))

    @staticmethod
    def get_summary(ledger_id, dimension="department"):
        """按部门或类别等维度汇总固定资产原值、累计折旧与净值（按账套隔离缓存）。"""
        key = (dimension,)
        hit, val = get_ledger_cached(ledger_id, "fa_summary", key, repo_modules=_FA_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        res = run_async(_fa_repo.get_summary(ledger_id, dimension=dimension))
        set_ledger_cached(ledger_id, "fa_summary", key, res, repo_modules=_FA_MODS, read_token=read_token)
        return res

    @staticmethod
    def create(ledger_id, asset_code, asset_name, original_value,
               useful_life_months, **kwargs):
        """校验编码、原值与使用年限后登记新的固定资产卡片并失效该账套缓存。"""
        code = str(asset_code or "").strip()
        name = str(asset_name or "").strip()
        if not code or not name:
            raise ValueError("资产编码和资产名称不能为空")
        ov_cents = _validate_cents_amount(original_value, "资产原值", allow_zero=False)
        if isinstance(useful_life_months, bool):
            raise ValueError("使用年限（月）必须是正整数")
        try:
            life = int(useful_life_months or 0)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("使用年限（月）必须是正整数") from exc
        if life <= 0 or life > _MAX_USEFUL_LIFE_MONTHS:
            raise ValueError("使用年限（月）必须在 1 到 12000 之间")
        raw_rr = kwargs.get("residual_rate", 0.05)
        if isinstance(raw_rr, bool):
            raise ValueError("残值率必须是有效数字")
        try:
            residual_rate = float(0.05 if raw_rr is None else raw_rr)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("残值率必须是有效数字") from exc
        if not math.isfinite(residual_rate) or residual_rate < 0 or residual_rate >= 1:
            raise ValueError("残值率必须在 0 到 1 之间（不含 1）")
        kwargs["residual_rate"] = residual_rate
        return run_async_write(
            _fa_repo.create(
                ledger_id=ledger_id, asset_code=code,
                asset_name=name, original_value=ov_cents,
                useful_life_months=life, **kwargs,
            ),
            ledger_id=ledger_id,
        )

    @staticmethod
    def dispose(asset_id, dispose_type, proceeds=0, ledger_id=None):
        """执行固定资产报废或出售处置并校验处置收入与资产归属合法性，落库后失效缓存。"""
        proceeds_cents = _validate_cents_amount(0 if proceeds is None else proceeds, "处置收入", allow_zero=True)
        return run_async_write(
            _fa_repo.dispose(asset_id, dispose_type, proceeds=proceeds_cents, ledger_id=ledger_id),
            ledger_id=ledger_id,
        )

    # ── 折旧计算（业务逻辑，保留在服务层） ──

    @staticmethod
    def calculate_depreciation(asset_id, year, month):
        """计算单资产月折旧额并失效缓存。"""
        return run_async_write(_fa_repo.calculate_depreciation(asset_id, year, month), ledger_id=None)

    @staticmethod
    def batch_calculate_depreciation(ledger_id, year, month):
        """批量计提折旧并精准失效该账套缓存。"""
        return run_async_write(_fa_repo.batch_calculate_depreciation(ledger_id, year, month), ledger_id=ledger_id)
