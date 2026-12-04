"""账套服务层 — 使用 Repository 模式"""
from app.services._utils import run_async, to_dict
from app.services._cache import (
    begin_cache_read,
    get_global_cached,
    get_ledger_cached,
    run_async_write,
    set_global_cached,
    set_ledger_cached,
)
from app.repository import (
    ledger_repository as _ledger_repo_mod,
    period_repository as _period_repo_mod,
)
from app.repository.ledger_repository import LedgerRepository
from app.repository.period_repository import PeriodRepository
from app.services.account_service import AccountService

_ledger_repo = LedgerRepository()
_period_repo = PeriodRepository()
_LEDGER_MODS = (_ledger_repo_mod,)
_PERIOD_MODS = (_period_repo_mod,)


class LedgerService:
    """账套管理"""

    @staticmethod
    def create(name, company="默认公司", currency="CNY", fiscal_start=None, fiscal_end=None, settings=None):
        """新建独立核算账套并初始化会计年度与本位币设置，同时刷新全局账套缓存。"""
        kwargs = {}
        if fiscal_start is not None:
            kwargs["fiscal_year_start"] = fiscal_start
        if fiscal_end is not None:
            kwargs["fiscal_year_end"] = fiscal_end
        if settings is not None:
            kwargs["settings"] = settings
        ledger = run_async_write(
            _ledger_repo.create(name=name, company=company, currency=currency, **kwargs),
            ledger_id=None,
            invalidate_global=True,
        )
        return ledger.id if ledger is not None else None

    @staticmethod
    def get_all():
        """获取系统内全部核算账套列表（只读 Core 投影 + 全局元数据缓存）。"""
        hit, val = get_global_cached("ledgers_all", (), repo_modules=_LEDGER_MODS)
        if hit:
            return val
        read_token = begin_cache_read()
        res = run_async(_ledger_repo.get_all_dicts())
        set_global_cached("ledgers_all", (), res, repo_modules=_LEDGER_MODS, read_token=read_token)
        return res

    @staticmethod
    def get_by_id(ledger_id):
        """按账套 ID 查询单个账套的完整配置信息（按账套隔离缓存）。"""
        hit, val = get_ledger_cached(ledger_id, "ledger_by_id", (), repo_modules=_LEDGER_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        res = to_dict(run_async(_ledger_repo.get_by_id(ledger_id)))
        set_ledger_cached(ledger_id, "ledger_by_id", (), res, repo_modules=_LEDGER_MODS, read_token=read_token)
        return res

    @staticmethod
    def update(ledger_id, **kwargs):
        """更新指定账套的名称、公司抬头或会计配置字段并失效对应缓存。"""
        return run_async_write(
            _ledger_repo.update(ledger_id, **kwargs),
            ledger_id=ledger_id,
            invalidate_global=True,
        )

    @staticmethod
    def delete(ledger_id):
        """删除指定账套及其关联数据并失效对应缓存。"""
        return run_async_write(
            _ledger_repo.delete(ledger_id),
            ledger_id=ledger_id,
            invalidate_global=True,
        )

    @staticmethod
    def set_opening_balance(ledger_id, account_code, year, month, balance):
        """设置指定账套、科目及会计期间的期初余额并精准失效该账套缓存。"""
        return run_async_write(
            _period_repo.set_opening_balance(ledger_id, account_code, year, month, balance),
            ledger_id=ledger_id,
        )

    @staticmethod
    def get_opening_balance(ledger_id, account_code, year, month):
        """查询指定账套、科目及会计期间的期初余额（按账套隔离缓存）。"""
        key = (str(account_code), int(year), int(month))
        hit, val = get_ledger_cached(ledger_id, "opening_balance", key, repo_modules=_PERIOD_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        res = run_async(_period_repo.get_opening_balance(ledger_id, account_code, year, month))
        set_ledger_cached(ledger_id, "opening_balance", key, res, repo_modules=_PERIOD_MODS, read_token=read_token)
        return res

    # ── 期间管理 ──
    @staticmethod
    def get_period_status(ledger_id, year, month):
        """查询指定账套会计期间的结账/未结账状态（按账套隔离缓存）。"""
        key = (int(year), int(month))
        hit, val = get_ledger_cached(ledger_id, "period_status", key, repo_modules=_PERIOD_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        res = run_async(_period_repo.get_period_status(ledger_id, year, month))
        set_ledger_cached(ledger_id, "period_status", key, res, repo_modules=_PERIOD_MODS, read_token=read_token)
        return res

    @staticmethod
    def close_period(ledger_id, year, month, user_id=None):
        """执行期末结账锁定指定会计期间，完成后精准失效该账套缓存。"""
        return run_async_write(
            _period_repo.close_period(ledger_id, year, month),
            ledger_id=ledger_id,
        )

    @staticmethod
    def reverse_close_period(ledger_id, year, month):
        """执行反结账以重新开放指定会计期间，完成后精准失效该账套缓存。"""
        return run_async_write(
            _period_repo.reverse_close_period(ledger_id, year, month),
            ledger_id=ledger_id,
        )

    # ── 科目初始化（委托给 AccountService） ──
    @staticmethod
    def get_default_accounts():
        """获取系统内置标准会计科目表默认定义。"""
        return AccountService.get_defaults()

    @staticmethod
    def import_accounts_from_template(ledger_id, template_name):
        """从标准会计准则模板批量导入初始科目至目标账套。"""
        return AccountService.import_from_template(ledger_id, template_name)
