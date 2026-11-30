"""二期外部客户自助门户服务层 — 传票审核、经营与纳税简报、在线对账签认、工单协同"""
from datetime import date
from typing import Optional

from app.repository.portal_repository import PortalRepository
from app.services._utils import run_async
from app.services.arap_service import ArApService
from app.services.auth_service import AuthService
from app.services.ledger_service import LedgerService
from app.services.report_service import ReportService
from app.services.storage_service import StorageService
from app.services.tax_service import TaxService

_portal_repo = PortalRepository()


class PortalService:
    """外部客户自助门户与会计协同业务服务"""

    # ── 门户账号管理 ──

    @staticmethod
    def list_accounts(ledger_id: int) -> list[dict]:
        return run_async(_portal_repo.list_portal_accounts(ledger_id))

    @staticmethod
    def create_account(
        ledger_id: int,
        username: str,
        password: str,
        display_name: str = "",
        phone: str = "",
        counterparty_id: Optional[int] = None,
    ) -> dict:
        if not password or len(str(password)) < 6:
            raise ValueError("初始密码长度不能少于 6 位")
        pwd_hash = AuthService.hash_password(str(password))
        return run_async(
            _portal_repo.create_portal_account(
                ledger_id=ledger_id,
                username=username,
                password_hash=pwd_hash,
                display_name=display_name,
                phone=phone,
                counterparty_id=counterparty_id,
            )
        )

    @staticmethod
    def toggle_account(ledger_id: int, user_id: int, is_active: bool) -> dict:
        return run_async(_portal_repo.toggle_portal_account(ledger_id, user_id, is_active))

    # ── 票据自助上传与审核 ──

    @staticmethod
    def upload_document(
        ledger_id: int,
        file_name: str,
        content: bytes,
        doc_category: str = "invoice",
        client_note: str = "",
        uploaded_by: Optional[int] = None,
        counterparty_id: Optional[int] = None,
    ) -> dict:
        stored = StorageService.save_upload(ledger_id, file_name, content)
        return run_async(
            _portal_repo.submit_document(
                ledger_id=ledger_id,
                file_name=stored["file_name"],
                file_type=stored["file_type"],
                file_size=stored["file_size"],
                file_path=stored["file_path"],
                doc_category=doc_category,
                client_note=client_note,
                uploaded_by=uploaded_by,
                counterparty_id=counterparty_id,
            )
        )

    @staticmethod
    def submit_document_metadata(
        ledger_id: int,
        file_name: str,
        doc_category: str = "invoice",
        client_note: str = "",
        file_type: str = "",
        file_size: int = 0,
        uploaded_by: Optional[int] = None,
        counterparty_id: Optional[int] = None,
    ) -> dict:
        return run_async(
            _portal_repo.submit_document(
                ledger_id=ledger_id,
                file_name=file_name,
                file_type=file_type,
                file_size=file_size,
                file_path="",
                doc_category=doc_category,
                client_note=client_note,
                uploaded_by=uploaded_by,
                counterparty_id=counterparty_id,
            )
        )

    @staticmethod
    def list_documents(
        ledger_id: int,
        counterparty_id: Optional[int] = None,
        review_status: Optional[str] = None,
        doc_category: Optional[str] = None,
        limit: int = 200,
    ) -> list[dict]:
        return run_async(
            _portal_repo.list_documents(
                ledger_id,
                counterparty_id=counterparty_id,
                review_status=review_status,
                doc_category=doc_category,
                limit=limit,
            )
        )

    @staticmethod
    def get_document(ledger_id: int, doc_id: int, counterparty_id: Optional[int] = None) -> Optional[dict]:
        return run_async(_portal_repo.get_document(ledger_id, doc_id, counterparty_id=counterparty_id))

    @staticmethod
    def review_document(
        ledger_id: int,
        doc_id: int,
        action: str,
        reviewer_id: Optional[int] = None,
        review_note: str = "",
        linked_voucher_no: Optional[str] = None,
    ) -> dict:
        return run_async(
            _portal_repo.review_document(
                ledger_id=ledger_id,
                doc_id=doc_id,
                action=action,
                reviewer_id=reviewer_id,
                review_note=review_note,
                linked_voucher_no=linked_voucher_no,
            )
        )

    # ── 经营与纳税简报 / 往来概览 ──

    @staticmethod
    def get_summary(
        ledger_id: int,
        counterparty_id: Optional[int] = None,
        year: Optional[int] = None,
        month: Optional[int] = None,
    ) -> dict:
        today = date.today()
        yr = int(year or today.year)
        mn = int(month or today.month)
        counters = run_async(_portal_repo.get_portal_counters(ledger_id, counterparty_id=counterparty_id))
        ledger = LedgerService.get_by_id(ledger_id) or {"id": ledger_id, "name": ""}

        # 绑定了具体往来单位的外部客户：仅暴露该往来单位专属账单/传票/工单数据，绝不泄漏企业内部经营利润
        if counterparty_id is not None:
            return {
                "mode": "counterparty",
                "ledger_name": ledger.get("name", ""),
                "company_name": ledger.get("company", "") or ledger.get("name", ""),
                "period": f"{yr}-{mn:02d}",
                "counterparty": counters["counterparty"],
                "bills": counters["bills"],
                "documents": counters["documents"],
                "tickets": counters["tickets"],
                "briefing": None,
            }

        # 未绑定具体往来单位的企业老板（代账客户视角）：展示该账套的月度经营与纳税预估简报
        revenue = 0.0
        expense = 0.0
        net_profit = 0.0
        cash_balance = 0.0
        est_vat_payable = 0.0
        try:
            inc = ReportService.get_income_statement(ledger_id, yr, mn) or {}
            revenue = round(float(inc.get("total_revenue", 0) or 0), 2)
            expense = round(float(inc.get("total_expense", 0) or 0), 2)
            net_profit = round(float(inc.get("net_profit", revenue - expense) or 0), 2)
        except Exception:
            pass
        try:
            kpi = ReportService.get_dashboard_kpi(ledger_id, yr, mn) or {}
            cash_balance = round(float(kpi.get("bank_balance", 0) or 0) + float(kpi.get("cash_balance", 0) or 0), 2)
        except Exception:
            pass
        try:
            vat = TaxService.calculate_vat(ledger_id, yr, mn) or {}
            est_vat_payable = round(float(vat.get("vat_payable", vat.get("payable", 0)) or 0), 2)
        except Exception:
            pass

        return {
            "mode": "enterprise",
            "ledger_name": ledger.get("name", ""),
            "company_name": ledger.get("company", "") or ledger.get("name", ""),
            "period": f"{yr}-{mn:02d}",
            "counterparty": None,
            "bills": counters["bills"],
            "documents": counters["documents"],
            "tickets": counters["tickets"],
            "briefing": {
                "revenue": revenue,
                "expense": expense,
                "net_profit": net_profit,
                "cash_balance": cash_balance,
                "est_vat_payable": est_vat_payable,
            },
        }

    # ── 在线账单与对账单签认 ──

    @staticmethod
    def list_bills(
        ledger_id: int,
        counterparty_id: Optional[int] = None,
        bill_type: Optional[str] = None,
        status: Optional[str] = None,
    ) -> list[dict]:
        return run_async(_portal_repo.list_portal_bills(ledger_id, counterparty_id, bill_type, status))

    @staticmethod
    def confirm_bill(
        ledger_id: int,
        bill_id: int,
        user_id: int,
        counterparty_id: Optional[int] = None,
    ) -> dict:
        return run_async(_portal_repo.confirm_portal_bill(ledger_id, bill_id, user_id, counterparty_id))

    @staticmethod
    def get_statement(
        ledger_id: int,
        counterparty_id: int,
        bill_type: str = "receivable",
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> dict:
        stmt = ArApService.get_statement(
            ledger_id, counterparty_id, bill_type=bill_type, start_date=start_date, end_date=end_date
        )
        stmt["confirmations"] = run_async(
            _portal_repo.list_statement_confirmations(ledger_id, counterparty_id=counterparty_id, limit=20)
        )
        return stmt

    @staticmethod
    def confirm_statement(
        ledger_id: int,
        counterparty_id: int,
        bill_type: str,
        start_date: str,
        end_date: str,
        status: str,
        user_id: int,
        user_name: str,
        client_comment: str = "",
        create_ticket_on_dispute: bool = True,
    ) -> dict:
        return run_async(
            _portal_repo.confirm_statement(
                ledger_id=ledger_id,
                counterparty_id=counterparty_id,
                bill_type=bill_type,
                start_date=start_date,
                end_date=end_date,
                status=status,
                user_id=user_id,
                user_name=user_name,
                client_comment=client_comment,
                create_ticket_on_dispute=create_ticket_on_dispute,
            )
        )

    @staticmethod
    def list_confirmations(
        ledger_id: int,
        counterparty_id: Optional[int] = None,
        limit: int = 50,
    ) -> list[dict]:
        return run_async(_portal_repo.list_statement_confirmations(ledger_id, counterparty_id, limit))

    # ── 工单沟通 ──

    @staticmethod
    def list_tickets(
        ledger_id: int,
        counterparty_id: Optional[int] = None,
        status: Optional[str] = None,
        limit: int = 100,
    ) -> list[dict]:
        return run_async(_portal_repo.list_tickets(ledger_id, counterparty_id, status, limit))

    @staticmethod
    def create_ticket(
        ledger_id: int,
        title: str,
        body: str,
        created_by: Optional[int],
        created_by_name: str,
        sender_role: str = "client_portal",
        counterparty_id: Optional[int] = None,
        category: str = "general",
        priority: str = "normal",
        related_bill_id: Optional[int] = None,
        related_document_id: Optional[int] = None,
    ) -> dict:
        return run_async(
            _portal_repo.create_ticket(
                ledger_id=ledger_id,
                title=title,
                body=body,
                created_by=created_by,
                created_by_name=created_by_name,
                sender_role=sender_role,
                counterparty_id=counterparty_id,
                category=category,
                priority=priority,
                related_bill_id=related_bill_id,
                related_document_id=related_document_id,
            )
        )

    @staticmethod
    def get_ticket_detail(
        ledger_id: int,
        ticket_id: int,
        counterparty_id: Optional[int] = None,
        viewer_role: Optional[str] = None,
    ) -> Optional[dict]:
        return run_async(
            _portal_repo.get_ticket_detail(ledger_id, ticket_id, counterparty_id, viewer_role)
        )

    @staticmethod
    def post_message(
        ledger_id: int,
        ticket_id: int,
        body: str,
        sender_id: Optional[int],
        sender_name: str,
        sender_role: str,
        counterparty_id: Optional[int] = None,
        attachment_path: Optional[str] = None,
    ) -> dict:
        return run_async(
            _portal_repo.post_message(
                ledger_id=ledger_id,
                ticket_id=ticket_id,
                body=body,
                sender_id=sender_id,
                sender_name=sender_name,
                sender_role=sender_role,
                counterparty_id=counterparty_id,
                attachment_path=attachment_path,
            )
        )

    @staticmethod
    def update_ticket_status(
        ledger_id: int,
        ticket_id: int,
        new_status: str,
        counterparty_id: Optional[int] = None,
    ) -> dict:
        return run_async(
            _portal_repo.update_ticket_status(ledger_id, ticket_id, new_status, counterparty_id)
        )
