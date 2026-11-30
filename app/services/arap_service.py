"""应收应付（AR/AP）服务层 — 单据、核销、业财生单、6 档账龄与往来对账单"""
from typing import Optional
from app.repository.counterparty_repository import ArApRepository
from app.services._utils import run_async

_arap_repo = ArApRepository()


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
        return run_async(_arap_repo.list_bills(
            ledger_id, bill_type=bill_type, counterparty_id=counterparty_id, status=status, limit=limit,
        ))

    @staticmethod
    def get_bill(ledger_id: int, bill_id: int):
        return run_async(_arap_repo.get_bill_detail(ledger_id, bill_id))

    @staticmethod
    def create_bill(ledger_id: int, **data):
        return run_async(_arap_repo.create_bill(ledger_id, **data))

    @staticmethod
    def confirm_bill(
        ledger_id: int,
        bill_id: int,
        auto_voucher: bool = True,
        direct_post: bool = False,
        user_id: Optional[int] = None,
    ):
        return run_async(_arap_repo.confirm_bill(
            ledger_id, bill_id, auto_voucher=auto_voucher, direct_post=direct_post, user_id=user_id,
        ))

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
        return run_async(_arap_repo.settle_bill(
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
        ))

    @staticmethod
    def void_bill(ledger_id: int, bill_id: int):
        return run_async(_arap_repo.void_bill(ledger_id, bill_id))

    @staticmethod
    def set_portal_visibility(ledger_id: int, bill_id: int, visible: bool):
        return run_async(_arap_repo.set_portal_visibility(ledger_id, bill_id, visible))

    @staticmethod
    def get_aging_report(ledger_id: int, bill_type: str = "receivable", as_of_date: Optional[str] = None):
        return run_async(_arap_repo.get_aging_report(ledger_id, bill_type=bill_type, as_of_date=as_of_date))

    @staticmethod
    def get_statement(
        ledger_id: int,
        counterparty_id: int,
        bill_type: str = "receivable",
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ):
        return run_async(_arap_repo.get_statement(
            ledger_id, counterparty_id, bill_type=bill_type, start_date=start_date, end_date=end_date,
        ))
