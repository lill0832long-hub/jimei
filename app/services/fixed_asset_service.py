"""固定资产服务层 — 使用 Repository 模式"""
from app.services._utils import run_async
from app.repository.fixed_asset_repository import FixedAssetRepository

_fa_repo = FixedAssetRepository()


class FixedAssetService:
    """固定资产管理"""

    @staticmethod
    def get_all(ledger_id, status=None):
        return run_async(_fa_repo.get_by_ledger(ledger_id, status=status))

    @staticmethod
    def get_by_id(asset_id):
        return run_async(_fa_repo.get_by_id(asset_id))

    @staticmethod
    def get_summary(ledger_id, dimension="department"):
        return run_async(_fa_repo.get_summary(ledger_id, dimension=dimension))

    @staticmethod
    def create(ledger_id, asset_code, asset_name, original_value,
               useful_life_months, **kwargs):
        code = str(asset_code or "").strip()
        name = str(asset_name or "").strip()
        if not code or not name:
            raise ValueError("资产编码和资产名称不能为空")
        if (original_value or 0) <= 0:
            raise ValueError("资产原值必须大于 0")
        if int(useful_life_months or 0) <= 0:
            raise ValueError("使用年限（月）必须大于 0")
        residual_rate = float(kwargs.get("residual_rate", 0.05) if kwargs.get("residual_rate") is not None else 0.05)
        if residual_rate < 0 or residual_rate >= 1:
            raise ValueError("残值率必须在 0 到 1 之间（不含 1）")
        kwargs["residual_rate"] = residual_rate
        return run_async(_fa_repo.create(
            ledger_id=ledger_id, asset_code=code,
            asset_name=name, original_value=original_value,
            useful_life_months=int(useful_life_months), **kwargs,
        ))

    @staticmethod
    def dispose(asset_id, dispose_type, proceeds=0):
        if (proceeds or 0) < 0:
            raise ValueError("处置收入不能为负数")
        return run_async(_fa_repo.dispose(asset_id, dispose_type, proceeds=proceeds))

    # ── 折旧计算（业务逻辑，保留在服务层） ──

    @staticmethod
    def calculate_depreciation(asset_id, year, month):
        """计算单资产月折旧额"""
        return run_async(_fa_repo.calculate_depreciation(asset_id, year, month))

    @staticmethod
    def batch_calculate_depreciation(ledger_id, year, month):
        """批量计提折旧"""
        return run_async(_fa_repo.batch_calculate_depreciation(ledger_id, year, month))
