"""税务服务层 — 使用 Repository 模式"""
from app.services._utils import run_async, to_dict
from app.services._cache import (
    begin_cache_read,
    get_ledger_cached,
    run_async_write,
    set_ledger_cached,
)
from app.repository import tax_repository as _tax_repo_mod
from app.repository.tax_repository import TaxRepository

_tax_repo = TaxRepository()
_TAX_MODS = (_tax_repo_mod,)


class TaxService:
    """税务管理"""

    @staticmethod
    def get_config(ledger_id):
        """获取指定账套的纳税人类型与默认增值税率配置（按账套隔离缓存）。"""
        hit, val = get_ledger_cached(ledger_id, "tax_config", (), repo_modules=_TAX_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        res = to_dict(run_async(_tax_repo.get_config(ledger_id)))
        set_ledger_cached(ledger_id, "tax_config", (), res, repo_modules=_TAX_MODS, read_token=read_token)
        return res

    @staticmethod
    def set_config(ledger_id, taxpayer_type="general", default_tax_rate=0.13):
        """保存账套纳税人资质（一般纳税人/小规模）及默认税率并精准失效该账套缓存。"""
        if taxpayer_type not in ("general", "small", "small_scale"):
            raise ValueError("纳税人类型必须为一般纳税人或小规模纳税人")
        rate = float(default_tax_rate if default_tax_rate is not None else 0.13)
        if rate < 0 or rate > 1:
            raise ValueError("税率必须在 0 到 1 之间（例如 13% 请填 0.13）")
        return to_dict(run_async_write(
            _tax_repo.set_config(ledger_id, taxpayer_type=taxpayer_type, default_tax_rate=rate),
            ledger_id=ledger_id,
        ))

    @staticmethod
    def get_rates(ledger_id):
        """获取指定账套已维护的全部税率档次配置列表（按账套隔离缓存）。"""
        hit, val = get_ledger_cached(ledger_id, "tax_rates", (), repo_modules=_TAX_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        res = to_dict(run_async(_tax_repo.get_rates(ledger_id)))
        set_ledger_cached(ledger_id, "tax_rates", (), res, repo_modules=_TAX_MODS, read_token=read_token)
        return res

    @staticmethod
    def add_rate(ledger_id, rate, name, description="", is_default=0):
        """为账套新增自定义税率档次并校验税率名称与数值合法性，落库后失效该账套缓存。"""
        clean_name = str(name or "").strip()
        if not clean_name:
            raise ValueError("税率名称不能为空")
        rate_val = float(rate if rate is not None else 0)
        if rate_val < 0 or rate_val > 1:
            raise ValueError("税率必须在 0 到 1 之间（例如 13% 请填 0.13）")
        return run_async_write(
            _tax_repo.add_rate(ledger_id, rate_val, clean_name, description=description, is_default=is_default),
            ledger_id=ledger_id,
        )

    @staticmethod
    def get_summary(ledger_id, year, month):
        """汇总指定账套当月的销项税额、进项税额与应交增值税概览（按账套隔离缓存）。"""
        key = (int(year), int(month))
        hit, val = get_ledger_cached(ledger_id, "tax_summary", key, repo_modules=_TAX_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        res = run_async(_tax_repo.get_tax_summary(ledger_id, year, month))
        set_ledger_cached(ledger_id, "tax_summary", key, res, repo_modules=_TAX_MODS, read_token=read_token)
        return res

    @staticmethod
    def get_detail(ledger_id, year, month, tax_type="input"):
        """查询指定账套当月进项税或销项税的逐笔明细数据。"""
        return run_async(_tax_repo.get_tax_detail(ledger_id, year, month, tax_type=tax_type))
