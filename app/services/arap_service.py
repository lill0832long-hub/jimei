"""应收应付（AR/AP）服务层 — 单据、核销、业财生单、6 档账龄与往来对账单"""
from typing import Optional
from app.repository import counterparty_repository as _cp_repo_mod
from app.repository.counterparty_repository import ArApRepository
from app.services._cache import (
    begin_cache_read,
    get_ledger_cached,
    run_async_write,
    set_ledger_cached,
)
from app.services._utils import run_async

_arap_repo = ArApRepository()
_ARAP_MODS = (_cp_repo_mod,)


class ArApService:
    """轻量业财闭环：应收/应付单据管理、核销生单、账龄分析、往来对账单"""

    @staticmethod
    def list_bills(
        ledger_id: int,
        bill_type: Optional[str] = None,
        counterparty_id: Optional[int] = None,
        status: Optional[str] = None,
        limit: int = 200,
    ):
        """按单据类型、往来单位、状态与门户可见性查询应收/应付单据列表（按账套隔离缓存）。"""
        key = (bill_type, counterparty_id, status, int(limit))
        hit, val = get_ledger_cached(ledger_id, "arap_bills", key, repo_modules=_ARAP_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        res = run_async(_arap_repo.list_bills(
            ledger_id, bill_type=bill_type, counterparty_id=counterparty_id, status=status, limit=limit,
        ))
        set_ledger_cached(ledger_id, "arap_bills", key, res, repo_modules=_ARAP_MODS, read_token=read_token)
        return res

    @staticmethod
    def get_bill(ledger_id: int, bill_id: int):
        """查询单笔应收/应付单据详情及其关联核销与凭证信息。"""
        return run_async(_arap_repo.get_bill_detail(ledger_id, bill_id))

    @staticmethod
    def create_bill(ledger_id: int, **data):
        """在账套内新建应收单或应付单（金额以分为单位精确入账）并失效该账套缓存。"""
        return run_async_write(_arap_repo.create_bill(ledger_id, **data), ledger_id=ledger_id)

    @staticmethod
    def confirm_bill(
        ledger_id: int,
        bill_id: int,
        auto_voucher: bool = True,
        direct_post: bool = False,
        user_id: Optional[int] = None,
    ):
        """确认应收/应付单据并按需自动生成关联记账凭证，完成后精准失效该账套缓存。"""
        return run_async_write(
            _arap_repo.confirm_bill(
                ledger_id, bill_id, auto_voucher=auto_voucher, direct_post=direct_post, user_id=user_id,
            ),
            ledger_id=ledger_id,
        )

    @staticmethod
    def settle_bill(
        ledger_id: int,
        bill_id: int,
        amount_fen: int,
        settlement_date: str,
        payment_method: str = "bank",
        bank_account_id: Optional[int] = None,
        auto_voucher: bool = True,
        direct_post: bool = False,
        idempotency_key: Optional[str] = None,
        remark: str = "",
        user_id: Optional[int] = None,
    ):
        """登记应收收款或应付付款核销记录并同步更新单据未结余额，落库后精准失效该账套缓存。"""
        return run_async_write(
            _arap_repo.settle_bill(
                ledger_id,
                bill_id,
                amount_fen=amount_fen,
                settlement_date=settlement_date,
                payment_method=payment_method,
                bank_account_id=bank_account_id,
                auto_voucher=auto_voucher,
                direct_post=direct_post,
                idempotency_key=idempotency_key,
                remark=remark,
                user_id=user_id,
            ),
            ledger_id=ledger_id,
        )

    @staticmethod
    def void_bill(ledger_id: int, bill_id: int):
        """作废未核销的应收/应付单据并失效该账套缓存。"""
        return run_async_write(_arap_repo.void_bill(ledger_id, bill_id), ledger_id=ledger_id)

    @staticmethod
    def set_portal_visibility(ledger_id: int, bill_id: int, visible: bool):
        """切换单笔应收/应付单据对外部客户自助门户的可见状态并失效该账套缓存。"""
        return run_async_write(
            _arap_repo.set_portal_visibility(ledger_id, bill_id, visible),
            ledger_id=ledger_id,
        )

    @staticmethod
    def get_aging_report(ledger_id: int, bill_type: str = "receivable", as_of_date: Optional[str] = None):
        """生成六档账龄分析报表（未到期至 360 天以上）及超授信预警（按账套隔离缓存）。"""
        key = (bill_type, as_of_date)
        hit, val = get_ledger_cached(ledger_id, "arap_aging", key, repo_modules=_ARAP_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        res = run_async(_arap_repo.get_aging_report(ledger_id, bill_type=bill_type, as_of_date=as_of_date))
        set_ledger_cached(ledger_id, "arap_aging", key, res, repo_modules=_ARAP_MODS, read_token=read_token)
        return res

    @staticmethod
    def get_statement(
        ledger_id: int,
        counterparty_id: int,
        bill_type: str = "receivable",
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ):
        """生成指定往来单位在日期区间内的期初、发生额与期末对账单（按账套与往来隔离缓存）。"""
        key = (int(counterparty_id), bill_type, start_date, end_date)
        hit, val = get_ledger_cached(ledger_id, "arap_statement", key, repo_modules=_ARAP_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        res = run_async(_arap_repo.get_statement(
            ledger_id, counterparty_id, bill_type=bill_type, start_date=start_date, end_date=end_date,
        ))
        set_ledger_cached(ledger_id, "arap_statement", key, res, repo_modules=_ARAP_MODS, read_token=read_token)
        return res
