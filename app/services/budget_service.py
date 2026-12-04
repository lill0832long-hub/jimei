"""预算服务层 — 使用 Repository 模式"""
from app.services._utils import run_async, to_dict
from app.repository.budget_repository import BudgetRepository

_budget_repo = BudgetRepository()


class BudgetService:
    """预算管理"""

    @staticmethod
    def get_all(ledger_id, year=None, month=None):
        """按账套及可选年月查询全部预算条目列表。"""
        return to_dict(run_async(_budget_repo.get_by_ledger(ledger_id, year=year, month=month)))

    @staticmethod
    def set(ledger_id, account_code, account_name, year, month, amount, description=""):
        """创建或更新指定科目与会计期间的预算额度。"""
        return to_dict(run_async(_budget_repo.set_budget(ledger_id, account_code, account_name, year, month, amount, description)))

    @staticmethod
    def get_execution(ledger_id, year, month):
        """查询指定账套与月份的预算执行进度与偏差明细。"""
        return to_dict(run_async(_budget_repo.get_execution(ledger_id, year, month)))

    @staticmethod
    def get_summary(ledger_id, year, month=None):
        """汇总指定账套年度或月度的预算总额与实际消耗情况。"""
        return to_dict(run_async(_budget_repo.get_summary(ledger_id, year, month)))

    @staticmethod
    def check_exceeded(ledger_id, account_code, year, month, amount):
        """校验某科目新增发生额是否超出当期预算上限。"""
        return to_dict(run_async(_budget_repo.check_exceeded(ledger_id, account_code, year, month, amount)))
