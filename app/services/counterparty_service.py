"""往来单位主档服务层（自动双向同步辅助核算）"""
from typing import Optional
from app.repository.counterparty_repository import CounterpartyRepository
from app.services._utils import run_async, to_dict

_cp_repo = CounterpartyRepository()


class CounterpartyService:
    """往来单位（客户 / 供应商 / 双向）主档管理"""

    @staticmethod
    def list(ledger_id: int, role_type: Optional[str] = None, keyword: Optional[str] = None, active_only: bool = True):
        """按角色类型、关键词与启用状态查询往来单位主档列表。"""
        return run_async(_cp_repo.list_by_ledger(
            ledger_id, role_type=role_type, keyword=keyword, active_only=active_only,
        ))

    @staticmethod
    def get(ledger_id: int, counterparty_id: int):
        """在账套隔离范围内查询单个往来单位详情。"""
        return to_dict(run_async(_cp_repo.get_for_ledger(ledger_id, counterparty_id)))

    @staticmethod
    def create(ledger_id: int, **data):
        """创建往来单位并自动同步生成对应的辅助核算项目。"""
        return to_dict(run_async(_cp_repo.create_with_aux_sync(ledger_id, **data)))

    @staticmethod
    def update(ledger_id: int, counterparty_id: int, **data):
        """更新往来单位资料并同步刷新关联的辅助核算档案。"""
        return to_dict(run_async(_cp_repo.update_with_aux_sync(ledger_id, counterparty_id, **data)))

    @staticmethod
    def delete(ledger_id: int, counterparty_id: int):
        """在校验无未清应收应付单据后软删除往来单位。"""
        return run_async(_cp_repo.soft_delete(ledger_id, counterparty_id))
