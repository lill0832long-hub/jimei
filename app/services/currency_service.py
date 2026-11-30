"""币种服务层 — 使用 Repository 模式"""
from app.services._utils import run_async, to_dict
from app.repository.currency_repository import CurrencyRepository, ExchangeRateRepository

_currency_repo = CurrencyRepository()
_rate_repo = ExchangeRateRepository()


class CurrencyService:
    """币种与汇率管理"""

    @staticmethod
    def get_all(active_only=True):
        return to_dict(run_async(_currency_repo.get_all(active_only=active_only)))

    @staticmethod
    def get_by_code(code):
        return to_dict(run_async(_currency_repo.get_by_code(code)))

    @staticmethod
    def get_active_codes():
        return to_dict(run_async(_currency_repo.get_active_codes()))

    @staticmethod
    def create_currency(code, name, symbol=""):
        clean_code = str(code or "").strip().upper()
        clean_name = str(name or "").strip()
        if not clean_code or not clean_code.isalpha() or not (2 <= len(clean_code) <= 5):
            raise ValueError("币种代码须为 2–5 位英文字母（如 USD、EUR、GBP）")
        if not clean_name:
            raise ValueError("币种名称不能为空")
        return to_dict(run_async(_currency_repo.create_currency(clean_code, clean_name, (symbol or "").strip())))

    @staticmethod
    def get_exchange_rate(from_currency, to_currency):
        return to_dict(run_async(_rate_repo.get_latest(from_currency, to_currency)))

    @staticmethod
    def get_all_rates(base_currency=None):
        return to_dict(run_async(_rate_repo.get_all_rates(base_currency=base_currency)))

    @staticmethod
    def get_all_rates_with_currency(limit=50):
        return to_dict(run_async(_rate_repo.get_all_rates_with_currency(limit=limit)))

    @staticmethod
    def add_rate(from_currency, to_currency, rate, date=None):
        src = str(from_currency or "").strip().upper()
        dst = str(to_currency or "").strip().upper()
        if not src or not dst:
            raise ValueError("请选择源币种和目标币种")
        if src == dst:
            raise ValueError("源币种与目标币种不能相同")
        rate_val = float(rate or 0)
        if rate_val <= 0:
            raise ValueError("汇率必须大于 0")
        return to_dict(run_async(_rate_repo.add_rate(src, dst, rate_val, date)))
