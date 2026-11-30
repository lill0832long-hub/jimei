"""税务服务层 — 使用 Repository 模式"""
from app.services._utils import run_async, to_dict
from app.repository.tax_repository import TaxRepository

_tax_repo = TaxRepository()


class TaxService:
    """税务管理"""

    @staticmethod
    def get_config(ledger_id):
        return to_dict(run_async(_tax_repo.get_config(ledger_id)))

    @staticmethod
    def set_config(ledger_id, taxpayer_type="general", default_tax_rate=0.13):
        if taxpayer_type not in ("general", "small", "small_scale"):
            raise ValueError("纳税人类型必须为一般纳税人或小规模纳税人")
        rate = float(default_tax_rate if default_tax_rate is not None else 0.13)
        if rate < 0 or rate > 1:
            raise ValueError("税率必须在 0 到 1 之间（例如 13% 请填 0.13）")
        return to_dict(run_async(_tax_repo.set_config(ledger_id, taxpayer_type=taxpayer_type, default_tax_rate=rate)))

    @staticmethod
    def get_rates(ledger_id):
        return to_dict(run_async(_tax_repo.get_rates(ledger_id)))

    @staticmethod
    def add_rate(ledger_id, rate, name, description="", is_default=0):
        clean_name = str(name or "").strip()
        if not clean_name:
            raise ValueError("税率名称不能为空")
        rate_val = float(rate if rate is not None else 0)
        if rate_val < 0 or rate_val > 1:
            raise ValueError("税率必须在 0 到 1 之间（例如 13% 请填 0.13）")
        return run_async(_tax_repo.add_rate(ledger_id, rate_val, clean_name, description=description, is_default=is_default))

    @staticmethod
    def get_summary(ledger_id, year, month):
        return run_async(_tax_repo.get_tax_summary(ledger_id, year, month))

    @staticmethod
    def get_detail(ledger_id, year, month, tax_type="input"):
        return run_async(_tax_repo.get_tax_detail(ledger_id, year, month, tax_type=tax_type))
