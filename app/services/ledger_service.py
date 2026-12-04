"""账套服务层 — 使用 Repository 模式"""
from app.services._utils import run_async, to_dict
from app.repository.ledger_repository import LedgerRepository
from app.repository.period_repository import PeriodRepository
from app.services.account_service import AccountService

_ledger_repo = LedgerRepository()
_period_repo = PeriodRepository()


class LedgerService:
    """账套管理"""

    @staticmethod
    def create(name, company="默认公司", currency="CNY", fiscal_start=None, fiscal_end=None, settings=None):
        """新建独立核算账套并初始化会计年度与本位币设置。"""
        kwargs = {}
        if fiscal_start is not None:
            kwargs["fiscal_year_start"] = fiscal_start
        if fiscal_end is not None:
            kwargs["fiscal_year_end"] = fiscal_end
        if settings is not None:
            kwargs["settings"] = settings
        ledger = run_async(_ledger_repo.create(
            name=name, company=company, currency=currency, **kwargs,
        ))
        return ledger.id if ledger is not None else None

    @staticmethod
    def get_all():
        """获取系统内全部核算账套列表。"""
        return to_dict(run_async(_ledger_repo.get_all()))

    @staticmethod
    def get_by_id(ledger_id):
        """按账套 ID 查询单个账套的完整配置信息。"""
        return to_dict(run_async(_ledger_repo.get_by_id(ledger_id)))

    @staticmethod
    def update(ledger_id, **kwargs):
        """更新指定账套的名称、公司抬头或会计配置字段。"""
        return run_async(_ledger_repo.update(ledger_id, **kwargs))

    @staticmethod
    def delete(ledger_id):
        """删除指定账套及其关联数据。"""
        return run_async(_ledger_repo.delete(ledger_id))

    @staticmethod
    def set_opening_balance(ledger_id, account_code, year, month, balance):
        """设置指定账套、科目及会计期间的期初余额。"""
        return run_async(_period_repo.set_opening_balance(ledger_id, account_code, year, month, balance))

    @staticmethod
    def get_opening_balance(ledger_id, account_code, year, month):
        """查询指定账套、科目及会计期间的期初余额。"""
        return run_async(_period_repo.get_opening_balance(ledger_id, account_code, year, month))

    # ── 期间管理 ──
    @staticmethod
    def get_period_status(ledger_id, year, month):
        """查询指定账套会计期间的结账/未结账状态。"""
        return run_async(_period_repo.get_period_status(ledger_id, year, month))

    @staticmethod
    def close_period(ledger_id, year, month, user_id=None):
        """执行期末结账锁定指定会计期间，禁止继续增改凭证。"""
        return run_async(_period_repo.close_period(ledger_id, year, month))

    @staticmethod
    def reverse_close_period(ledger_id, year, month):
        """执行反结账以重新开放指定会计期间的凭证编辑权限。"""
        return run_async(_period_repo.reverse_close_period(ledger_id, year, month))

    # ── 科目初始化（委托给 AccountService） ──
    @staticmethod
    def get_default_accounts():
        """获取系统内置标准会计科目表默认定义。"""
        return AccountService.get_defaults()

    @staticmethod
    def import_accounts_from_template(ledger_id, template_name):
        """从标准会计准则模板批量导入初始科目至目标账套。"""
        return AccountService.import_from_template(ledger_id, template_name)
