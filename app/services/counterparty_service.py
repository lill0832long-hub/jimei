"""往来单位主档服务层（自动双向同步辅助核算）"""
from typing import Optional
from app.repository import counterparty_repository as _cp_repo_mod
from app.repository.counterparty_repository import CounterpartyRepository
from app.services._cache import (
    begin_cache_read,
    get_ledger_cached,
    run_async_write,
    set_ledger_cached,
)
from app.services._utils import run_async, to_dict

_cp_repo = CounterpartyRepository()
_CP_MODS = (_cp_repo_mod,)


class CounterpartyService:
    """往来单位（客户 / 供应商 / 双向）主档管理"""

    @staticmethod
    def list(ledger_id: int, role_type: Optional[str] = None, keyword: Optional[str] = None, active_only: bool = True):
        """按角色类型、关键词与启用状态查询往来单位主档列表（按账套隔离缓存）。"""
        key = (role_type, keyword, bool(active_only))
        hit, val = get_ledger_cached(ledger_id, "counterparties_list", key, repo_modules=_CP_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        res = run_async(_cp_repo.list_by_ledger(
            ledger_id, role_type=role_type, keyword=keyword, active_only=active_only,
        ))
        set_ledger_cached(ledger_id, "counterparties_list", key, res, repo_modules=_CP_MODS, read_token=read_token)
        return res

    @staticmethod
    def get(ledger_id: int, counterparty_id: int):
        """在账套隔离范围内查询单个往来单位详情。"""
        return to_dict(run_async(_cp_repo.get_for_ledger(ledger_id, counterparty_id)))

    @staticmethod
    def create(ledger_id: int, **data):
        """创建往来单位并自动同步生成对应的辅助核算项目，落库后精准失效该账套缓存。"""
        return to_dict(run_async_write(
            _cp_repo.create_with_aux_sync(ledger_id, **data),
            ledger_id=ledger_id,
        ))

    @staticmethod
    def update(ledger_id: int, counterparty_id: int, **data):
        """更新往来单位资料并同步刷新关联的辅助核算档案与账套缓存。"""
        return to_dict(run_async_write(
            _cp_repo.update_with_aux_sync(ledger_id, counterparty_id, **data),
            ledger_id=ledger_id,
        ))

    @staticmethod
    def delete(ledger_id: int, counterparty_id: int):
        """在校验无未清应收应付单据后软删除往来单位并失效该账套缓存。"""
        return run_async_write(
            _cp_repo.soft_delete(ledger_id, counterparty_id),
            ledger_id=ledger_id,
        )
