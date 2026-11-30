"""二期外部客户自助门户服务层 — 传票审核、经营与纳税简报、在线对账签认、工单协同"""
from datetime import date
from typing import Optional

from app.repository.portal_repository import PortalRepository
from app.services._utils import run_async
from app.services.account_service import AccountService
from app.services.arap_service import ArApService
from app.services.auth_service import AuthService
from app.services.counterparty_service import CounterpartyService
from app.services.invoice_service import InvoiceService
from app.services.ledger_service import LedgerService
from app.services.report_service import ReportService
from app.services.storage_service import StorageService
from app.services.tax_service import TaxService
from app.services.voucher_service import VoucherService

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

    @staticmethod
    def reset_account_password(ledger_id: int, user_id: int, new_password: str) -> dict:
        if not new_password or len(str(new_password)) < 6:
            raise ValueError("新密码长度不能少于 6 位")
        pwd_hash = AuthService.hash_password(str(new_password))
        return run_async(_portal_repo.reset_portal_password(ledger_id, user_id, pwd_hash))

    @staticmethod
    def change_own_password(user_id: int, old_password: str, new_password: str) -> dict:
        if not old_password:
            raise ValueError("请输入当前原密码")
        if not new_password or len(str(new_password)) < 6:
            raise ValueError("新密码长度不能少于 6 位")
        if str(old_password) == str(new_password):
            raise ValueError("新密码不能与原密码相同")
        rec = run_async(_portal_repo.get_user_with_hash(int(user_id)))
        if rec is None:
            raise FileNotFoundError("用户不存在")
        if not AuthService.verify_password(str(old_password), rec["password_hash"]):
            raise ValueError("当前原密码不正确")
        new_hash = AuthService.hash_password(str(new_password))
        run_async(_portal_repo.update_user_password_hash(int(user_id), new_hash))
        return {"id": rec["id"], "username": rec["username"], "changed": True}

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

    @staticmethod
    def post_message_with_attachment(
        ledger_id: int,
        ticket_id: int,
        body: str,
        sender_id: Optional[int],
        sender_name: str,
        sender_role: str,
        counterparty_id: Optional[int] = None,
        file_name: Optional[str] = None,
        file_bytes: Optional[bytes] = None,
    ) -> dict:
        att_path = None
        clean_body = (body or "").strip()
        if file_bytes is not None and file_name:
            stored = StorageService.save_upload(ledger_id, file_name, file_bytes)
            att_path = stored["file_path"]
            if not clean_body:
                clean_body = f"[附件] {stored['file_name']}"
        if not clean_body:
            raise ValueError("回复内容与附件不能同时为空")
        res = run_async(
            _portal_repo.post_message(
                ledger_id=ledger_id,
                ticket_id=ticket_id,
                body=clean_body,
                sender_id=sender_id,
                sender_name=sender_name,
                sender_role=sender_role,
                counterparty_id=counterparty_id,
                attachment_path=att_path,
            )
        )
        res["attachment_path"] = att_path or ""
        res["attachment_name"] = _portal_repo._display_attachment_name(att_path)
        return res

    @staticmethod
    def get_message_attachment(
        ledger_id: int,
        message_id: int,
        counterparty_id: Optional[int] = None,
    ) -> Optional[dict]:
        return run_async(_portal_repo.get_message_for_download(ledger_id, message_id, counterparty_id))

    # ── 客户传票一键转单（生成凭证 / 转入发票台账并自动回填入账状态） ──

    @staticmethod
    def convert_document_to_voucher(
        ledger_id: int,
        doc_id: int,
        voucher_date: str,
        amount_yuan: float,
        debit_code: str,
        credit_code: str,
        summary: str = "",
        direct_post: bool = False,
        reviewer_id: Optional[int] = None,
    ) -> dict:
        doc = PortalService.get_document(ledger_id, doc_id)
        if not doc:
            raise FileNotFoundError("客户票据不存在")
        amt = round(float(amount_yuan or 0), 2)
        if amt <= 0:
            raise ValueError("记账金额必须大于 0")
        dr_code = str(debit_code or "").strip()
        cr_code = str(credit_code or "").strip()
        if not dr_code or not cr_code:
            raise ValueError("请选择借方科目和贷方科目")
        if dr_code == cr_code:
            raise ValueError("借方科目与贷方科目不能相同")

        accounts = AccountService.get_all(ledger_id) or []
        acc_map = {str(a["code"]): a.get("name") or str(a["code"]) for a in accounts if a.get("code")}
        desc = (summary or f"客户传票入账：{doc['file_name']}").strip()

        created = VoucherService.create(
            ledger_id,
            voucher_date,
            desc,
            [
                {"account_code": dr_code, "account_name": acc_map.get(dr_code, dr_code), "debit": amt, "credit": 0.0, "summary": desc},
                {"account_code": cr_code, "account_name": acc_map.get(cr_code, cr_code), "debit": 0.0, "credit": amt, "summary": desc},
            ],
            status="draft",
        )
        vno = getattr(created, "voucher_no", None) or (created.get("voucher_no") if isinstance(created, dict) else str(created))
        if direct_post:
            VoucherService.approve_and_post(ledger_id, vno)

        updated_doc = PortalService.review_document(
            ledger_id=ledger_id,
            doc_id=doc_id,
            action="booked",
            reviewer_id=reviewer_id,
            review_note=f"已一键生成{'过账' if direct_post else '草稿'}凭证 {vno}",
            linked_voucher_no=vno,
        )
        return {"voucher_no": vno, "posted": bool(direct_post), "document": updated_doc}

    @staticmethod
    def convert_document_to_invoice(
        ledger_id: int,
        doc_id: int,
        invoice_type: str,
        invoice_no: str,
        invoice_date: str,
        total_amount: float,
        tax_amount: float = 0.0,
        auto_voucher: bool = True,
        reviewer_id: Optional[int] = None,
    ) -> dict:
        doc = PortalService.get_document(ledger_id, doc_id)
        if not doc:
            raise FileNotFoundError("客户票据不存在")
        itype = str(invoice_type or "input").strip().lower()
        if itype not in ("input", "output"):
            raise ValueError("发票类型须为 input（进项）或 output（销项）")
        ino = str(invoice_no or "").strip()
        if not ino:
            raise ValueError("请填写发票号码")
        amt = round(float(total_amount or 0), 2)
        tax = round(float(tax_amount or 0), 2)
        if amt <= 0 or tax < 0:
            raise ValueError("不含税金额须大于 0 且税额不能为负")

        cp = CounterpartyService.get(ledger_id, int(doc["counterparty_id"])) if doc.get("counterparty_id") else None
        cp_title = (cp.get("invoice_title") or cp.get("name") or "") if cp else (doc.get("counterparty_name") or "")
        cp_tax = (cp.get("tax_no") or "") if cp else ""

        inv = InvoiceService.create(
            ledger_id,
            invoice_type=itype,
            invoice_no=ino,
            invoice_date=invoice_date,
            seller_name=cp_title if itype == "input" else "",
            seller_tax_no=cp_tax if itype == "input" else "",
            buyer_name=cp_title if itype == "output" else "",
            buyer_tax_no=cp_tax if itype == "output" else "",
            total_amount=amt,
            tax_amount=tax,
            total_with_tax=round(amt + tax, 2),
            remark=f"来自客户传票：{doc['file_name']}",
            counterparty_id=int(doc["counterparty_id"]) if doc.get("counterparty_id") else None,
        )

        vno = ""
        if auto_voucher:
            primary_code, settlement_code = ("6602", "2202") if itype == "input" else ("6001", "1122")
            accounts = AccountService.get_all(ledger_id) or []
            acc_map = {str(a["code"]): a.get("name") or str(a["code"]) for a in accounts if a.get("code")}
            if itype == "input" and "5602" in acc_map and "6602" not in acc_map:
                primary_code = "5602"
            if itype == "output" and "5001" in acc_map and "6001" not in acc_map:
                primary_code = "5001"
            vres = InvoiceService.generate_voucher(
                ledger_id,
                int(inv["id"]),
                primary_account_code=primary_code,
                primary_account_name=acc_map.get(primary_code, primary_code),
                settlement_account_code=settlement_code,
                settlement_account_name=acc_map.get(settlement_code, settlement_code),
                deductible_tax=(itype == "input"),
            )
            vno = vres.get("voucher_no") or ""

        updated_doc = PortalService.review_document(
            ledger_id=ledger_id,
            doc_id=doc_id,
            action="booked",
            reviewer_id=reviewer_id,
            review_note=f"已转入发票台账 {ino}" + (f" 并生成草稿凭证 {vno}" if vno else ""),
            linked_voucher_no=vno or f"INV:{ino}",
        )
        return {"invoice": inv, "voucher_no": vno, "document": updated_doc}

    # ── 实时通知聚合中心 & 逾期催收提醒 ──

    @staticmethod
    def get_accountant_notifications(ledger_id: int) -> dict:
        snap = run_async(_portal_repo.get_notification_snapshot(ledger_id))
        over_credit_cnt = 0
        try:
            aging = ArApService.get_aging_report(ledger_id, bill_type="receivable")
            over_credit_cnt = int((aging.get("summary") or {}).get("over_credit_count") or 0)
        except Exception:
            pass

        items = []
        if snap["pending_docs_count"] > 0:
            items.append({
                "key": "pending_docs",
                "title": f"{snap['pending_docs_count']} 份客户票据待审核入账",
                "detail": "来自外部客户门户上传的发票 / 银行回单",
                "severity": "warning",
                "page": "counterparties",
                "subtab": "portal",
            })
        if snap["open_tickets_count"] > 0:
            items.append({
                "key": "open_tickets",
                "title": f"{snap['open_tickets_count']} 个客户咨询/异议工单待回复",
                "detail": "点击前往客户门户协同工单箱回复",
                "severity": "info",
                "page": "counterparties",
                "subtab": "portal",
            })
        if snap["disputed_statements_count"] > 0:
            items.append({
                "key": "disputed_statements",
                "title": f"{snap['disputed_statements_count']} 条往来对账异议待核实",
                "detail": "客户在 /portal 提出金额或收付款差异",
                "severity": "negative",
                "page": "counterparties",
                "subtab": "portal",
            })
        if snap["overdue_bills_count"] > 0:
            items.append({
                "key": "overdue_bills",
                "title": f"{snap['overdue_bills_count']} 笔应收单已逾期（合计 ¥{snap['overdue_amount_fen']/100:,.2f}）",
                "detail": "可前往账龄分析向客户一键发送催收提醒",
                "severity": "negative",
                "page": "counterparties",
                "subtab": "aging",
            })
        if over_credit_cnt > 0:
            items.append({
                "key": "over_credit",
                "title": f"{over_credit_cnt} 家往来客户超出授信额度",
                "detail": "建议立即复核授信与回款进度",
                "severity": "negative",
                "page": "counterparties",
                "subtab": "aging",
            })

        if snap.get("pending_registrations_count", 0) > 0:
            items.append({
                "key": "pending_regs",
                "title": f"{snap['pending_registrations_count']} 份外部客户门户开通申请待审批",
                "detail": "点击前往客户门户协同审批并绑定往来单位",
                "severity": "warning",
                "page": "counterparties",
                "subtab": "portal",
            })

        total_badge = (
            snap["pending_docs_count"]
            + snap["open_tickets_count"]
            + snap["disputed_statements_count"]
            + snap["overdue_bills_count"]
            + snap.get("pending_registrations_count", 0)
            + over_credit_cnt
        )
        return {
            "total_badge": total_badge,
            "counts": {
                **snap,
                "over_credit_count": over_credit_cnt,
            },
            "items": items,
        }

    @staticmethod
    def send_dunning_reminder(
        ledger_id: int,
        counterparty_id: int,
        sender_id: Optional[int],
        sender_name: str,
        custom_note: str = "",
    ) -> dict:
        cp = CounterpartyService.get(ledger_id, int(counterparty_id))
        if not cp:
            raise FileNotFoundError("往来单位不存在")
        today_str = date.today().isoformat()
        bills = ArApService.list_bills(ledger_id, bill_type="receivable", counterparty_id=int(counterparty_id), limit=200) or []
        overdue = [
            b for b in bills
            if b.get("status") in ("open", "partial") and (b.get("due_date") or "") < today_str and int(b.get("remaining_amount_fen") or 0) > 0
        ]
        if not overdue:
            raise ValueError(f"客户「{cp['name']}」当前没有已逾期的应收单据")

        total_overdue_fen = sum(int(b["remaining_amount_fen"]) for b in overdue)
        lines = [
            f"尊敬的 {cp['name']}：",
            f"截至 {today_str}，贵司共有 {len(overdue)} 笔应收账款已过约定到期日，逾期未结总额 ¥{total_overdue_fen/100:,.2f}：",
        ]
        for b in overdue[:10]:
            lines.append(f"• {b['bill_no']}（到期日 {b['due_date']}）：未结余额 ¥{b['remaining_amount_fen']/100:,.2f}")
        if custom_note and custom_note.strip():
            lines.append(f"\n补充说明：{custom_note.strip()}")
        lines.append("\n如已安排付款，请直接在本工单或「票据上传」中上传银行回单，感谢配合！")

        ticket = PortalService.create_ticket(
            ledger_id=ledger_id,
            title=f"逾期应收催收提醒（¥{total_overdue_fen/100:,.2f}）",
            body="\n".join(lines),
            created_by=sender_id,
            created_by_name=sender_name or "专属会计",
            sender_role="accountant",
            counterparty_id=int(counterparty_id),
            category="billing",
            priority="urgent",
        )
        return {
            "counterparty_id": int(counterparty_id),
            "counterparty_name": cp["name"],
            "overdue_count": len(overdue),
            "overdue_amount_fen": total_overdue_fen,
            "ticket": ticket,
        }
