"""二期外部客户自助门户服务层 — 传票审核、经营与纳税简报、在线对账签认、工单协同"""
from datetime import date
import threading
from typing import Optional

from app.repository import portal_repository as _portal_repo_mod
from app.repository.invoice_repository import InvoiceRepository
from app.repository.portal_repository import PortalRepository
from app.services._cache import (
    begin_cache_read,
    get_ledger_cached,
    run_async_write,
    set_ledger_cached,
)
from app.services._utils import run_async, to_dict
from app.services.account_service import AccountService
from app.services.arap_service import ArApService
from app.services.auth_service import AuthService
from app.services.counterparty_service import CounterpartyService
from app.services.invoice_service import InvoiceService
from app.services.storage_service import StorageService
from app.services.voucher_service import VoucherService

_portal_repo = PortalRepository()
_invoice_repo = InvoiceRepository()
_PORTAL_MODS = (_portal_repo_mod,)
_DOC_CONVERT_META_LOCK = threading.Lock()
_DOC_CONVERT_LOCKS: dict[tuple[int, int], threading.Lock] = {}


def _get_doc_convert_lock(ledger_id: int, doc_id: int) -> threading.Lock:
    """按 `(ledger_id, doc_id)` 获取客户票据转换互斥锁，防止连点重复生凭证或重复登记发票。"""
    key = (int(ledger_id), int(doc_id))
    with _DOC_CONVERT_META_LOCK:
        if len(_DOC_CONVERT_LOCKS) > 512:
            _DOC_CONVERT_LOCKS.clear()
        lock = _DOC_CONVERT_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _DOC_CONVERT_LOCKS[key] = lock
        return lock


class PortalService:
    """外部客户自助门户与会计协同业务服务"""

    # ── 门户账号管理 ──

    @staticmethod
    def list_accounts(ledger_id: int) -> list[dict]:
        """查询指定账套下已开通的全部外部客户门户账号列表（按账套严格隔离缓存）。"""
        hit, val = get_ledger_cached(ledger_id, "portal_accounts", (), repo_modules=_PORTAL_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        res = run_async(_portal_repo.list_portal_accounts(ledger_id))
        set_ledger_cached(ledger_id, "portal_accounts", (), res, repo_modules=_PORTAL_MODS, read_token=read_token)
        return res

    @staticmethod
    def create_account(
        ledger_id: int,
        username: str,
        password: str,
        display_name: str = "",
        phone: str = "",
        counterparty_id: Optional[int] = None,
    ) -> dict:
        """由内部会计为客户开通外部自助门户账号并绑定往来单位，落库后失效对应账套及用户缓存。"""
        if not password or len(str(password)) < 6:
            raise ValueError("初始密码长度不能少于 6 位")
        pwd_hash = AuthService.hash_password(str(password))
        return run_async_write(
            _portal_repo.create_portal_account(
                ledger_id=ledger_id,
                username=username,
                password_hash=pwd_hash,
                display_name=display_name,
                phone=phone,
                counterparty_id=counterparty_id,
            ),
            ledger_id=ledger_id,
            invalidate_global=True,
        )

    @staticmethod
    def toggle_account(ledger_id: int, user_id: int, is_active: bool) -> dict:
        """启用或停用指定外部客户门户账号并实时失效其认证与账套缓存。"""
        res = run_async_write(
            _portal_repo.toggle_portal_account(ledger_id, user_id, is_active),
            ledger_id=ledger_id,
            invalidate_global=True,
        )
        from app.security import invalidate_user_auth_cache
        invalidate_user_auth_cache(user_id)
        return res

    @staticmethod
    def reset_account_password(ledger_id: int, user_id: int, new_password: str) -> dict:
        """由会计重置客户门户账号密码并强制吊销其历史登录会话。"""
        if not new_password or len(str(new_password)) < 6:
            raise ValueError("新密码长度不能少于 6 位")
        pwd_hash = AuthService.hash_password(str(new_password))
        res = run_async_write(
            _portal_repo.reset_portal_password(ledger_id, user_id, pwd_hash),
            ledger_id=ledger_id,
            invalidate_global=True,
        )
        from app.security import invalidate_user_auth_cache
        invalidate_user_auth_cache(user_id)
        return res

    @staticmethod
    def change_own_password(user_id: int, old_password: str, new_password: str) -> dict:
        """校验旧密码后由客户自助修改本人的门户登录密码。"""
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
        run_async_write(_portal_repo.update_user_password_hash(int(user_id), new_hash), ledger_id=None, invalidate_global=True)
        from app.security import invalidate_user_auth_cache
        invalidate_user_auth_cache(user_id)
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
        """接收并校验客户上传的发票/回单二进制附件后登记票据记录并失效该账套缓存。"""
        stored = StorageService.save_upload(ledger_id, file_name, content)
        return run_async_write(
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
            ),
            ledger_id=ledger_id,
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
        """仅提交外部已存票据的元数据记录（用于对象存储直传场景）并失效该账套缓存。"""
        return run_async_write(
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
            ),
            ledger_id=ledger_id,
        )

    @staticmethod
    def list_documents(
        ledger_id: int,
        counterparty_id: Optional[int] = None,
        review_status: Optional[str] = None,
        doc_category: Optional[str] = None,
        limit: int = 200,
    ) -> list[dict]:
        """按往来单位、审核状态与票据类别分页查询客户上传票据（按账套与往来严格隔离缓存）。"""
        key = (counterparty_id, review_status, doc_category, int(limit))
        hit, val = get_ledger_cached(ledger_id, "portal_docs", key, repo_modules=_PORTAL_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        res = run_async(
            _portal_repo.list_documents(
                ledger_id,
                counterparty_id=counterparty_id,
                review_status=review_status,
                doc_category=doc_category,
                limit=limit,
            )
        )
        set_ledger_cached(ledger_id, "portal_docs", key, res, repo_modules=_PORTAL_MODS, read_token=read_token)
        return res

    @staticmethod
    def get_document(ledger_id: int, doc_id: int, counterparty_id: Optional[int] = None) -> Optional[dict]:
        """在账套与往来单位行级隔离下查询单条客户票据详情。"""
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
        """由会计审核客户票据（标记已入账或退回补传并记录审核备注），落库后精准失效该账套缓存。"""
        return run_async_write(
            _portal_repo.review_document(
                ledger_id=ledger_id,
                doc_id=doc_id,
                action=action,
                reviewer_id=reviewer_id,
                review_note=review_note,
                linked_voucher_no=linked_voucher_no,
            ),
            ledger_id=ledger_id,
        )

    # ── 经营与纳税简报 / 往来概览 ──

    @staticmethod
    def get_summary(
        ledger_id: int,
        counterparty_id: Optional[int] = None,
        year: Optional[int] = None,
        month: Optional[int] = None,
    ) -> dict:
        """汇总客户工作台或企业老板视角的账单、票据与经营简报指标（按账套与往来严格隔离缓存）。"""
        today = date.today()
        yr = int(year or today.year)
        mn = int(month or today.month)
        key = (counterparty_id, yr, mn)
        hit, val = get_ledger_cached(ledger_id, "portal_summary", key, repo_modules=_PORTAL_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        res = run_async(
            _portal_repo.get_summary_consolidated(
                ledger_id=ledger_id,
                counterparty_id=counterparty_id,
                year=yr,
                month=mn,
            )
        )
        set_ledger_cached(ledger_id, "portal_summary", key, res, repo_modules=_PORTAL_MODS, read_token=read_token)
        return res

    # ── 在线账单与对账单签认 ──

    @staticmethod
    def list_bills(
        ledger_id: int,
        counterparty_id: Optional[int] = None,
        bill_type: Optional[str] = None,
        status: Optional[str] = None,
    ) -> list[dict]:
        """查询对当前客户门户可见的应收/应付账单列表（按账套与往来严格隔离缓存）。"""
        key = (counterparty_id, bill_type, status)
        hit, val = get_ledger_cached(ledger_id, "portal_bills", key, repo_modules=_PORTAL_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        res = run_async(_portal_repo.list_portal_bills(ledger_id, counterparty_id, bill_type, status))
        set_ledger_cached(ledger_id, "portal_bills", key, res, repo_modules=_PORTAL_MODS, read_token=read_token)
        return res

    @staticmethod
    def confirm_bill(
        ledger_id: int,
        bill_id: int,
        user_id: int,
        counterparty_id: Optional[int] = None,
    ) -> dict:
        """由客户在门户中对单笔账单执行在线确认操作并精准失效该账套缓存。"""
        return run_async_write(
            _portal_repo.confirm_portal_bill(ledger_id, bill_id, user_id, counterparty_id),
            ledger_id=ledger_id,
        )

    @staticmethod
    def get_statement(
        ledger_id: int,
        counterparty_id: int,
        bill_type: str = "receivable",
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> dict:
        """按日期区间生成当前客户专属的往来对账单明细。"""
        stmt = ArApService.get_statement(
            ledger_id, counterparty_id, bill_type=bill_type, start_date=start_date, end_date=end_date
        )
        stmt["confirmations"] = PortalService.list_confirmations(
            ledger_id, counterparty_id=counterparty_id, limit=20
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
        """提交客户对账单签认或异议反馈（异议时自动创建协同工单并失效该账套缓存）。"""
        return run_async_write(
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
            ),
            ledger_id=ledger_id,
        )

    @staticmethod
    def list_confirmations(
        ledger_id: int,
        counterparty_id: Optional[int] = None,
        limit: int = 50,
    ) -> list[dict]:
        """查询账套或指定客户的历史对账签认记录列表（按账套与往来严格隔离缓存）。"""
        key = (counterparty_id, int(limit))
        hit, val = get_ledger_cached(ledger_id, "portal_confirmations", key, repo_modules=_PORTAL_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        res = run_async(_portal_repo.list_statement_confirmations(ledger_id, counterparty_id, limit))
        set_ledger_cached(ledger_id, "portal_confirmations", key, res, repo_modules=_PORTAL_MODS, read_token=read_token)
        return res

    # ── 工单沟通 ──

    @staticmethod
    def list_tickets(
        ledger_id: int,
        counterparty_id: Optional[int] = None,
        status: Optional[str] = None,
        limit: int = 100,
    ) -> list[dict]:
        """按往来单位与工单状态查询客户与会计协同工单列表（按账套与往来严格隔离缓存）。"""
        key = (counterparty_id, status, int(limit))
        hit, val = get_ledger_cached(ledger_id, "portal_tickets", key, repo_modules=_PORTAL_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        res = run_async(_portal_repo.list_tickets(ledger_id, counterparty_id, status, limit))
        set_ledger_cached(ledger_id, "portal_tickets", key, res, repo_modules=_PORTAL_MODS, read_token=read_token)
        return res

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
        """创建客户咨询、票据或对账异议协同工单并写入首条消息，落库后失效该账套缓存。"""
        return run_async_write(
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
            ),
            ledger_id=ledger_id,
        )

    @staticmethod
    def get_ticket_detail(
        ledger_id: int,
        ticket_id: int,
        counterparty_id: Optional[int] = None,
        viewer_role: Optional[str] = None,
    ) -> Optional[dict]:
        """查询工单详情及全部往来对话记录并同步清除对应方未读计数。"""
        if viewer_role:
            return run_async_write(
                _portal_repo.get_ticket_detail(ledger_id, ticket_id, counterparty_id, viewer_role),
                ledger_id=ledger_id,
            )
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
        """在指定协同工单下发送纯文本回复消息并失效该账套缓存。"""
        return run_async_write(
            _portal_repo.post_message(
                ledger_id=ledger_id,
                ticket_id=ticket_id,
                body=body,
                sender_id=sender_id,
                sender_name=sender_name,
                sender_role=sender_role,
                counterparty_id=counterparty_id,
                attachment_path=attachment_path,
            ),
            ledger_id=ledger_id,
        )

    @staticmethod
    def update_ticket_status(
        ledger_id: int,
        ticket_id: int,
        new_status: str,
        counterparty_id: Optional[int] = None,
    ) -> dict:
        """更新协同工单流转状态（待受理/处理中/已解决/已关闭）并失效该账套缓存。"""
        return run_async_write(
            _portal_repo.update_ticket_status(ledger_id, ticket_id, new_status, counterparty_id),
            ledger_id=ledger_id,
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
        """在协同工单中发送带安全校验附件文件的回复消息并失效该账套缓存。"""
        att_path = None
        clean_body = (body or "").strip()
        if file_bytes is not None and file_name:
            stored = StorageService.save_upload(ledger_id, file_name, file_bytes)
            att_path = stored["file_path"]
            if not clean_body:
                clean_body = f"[附件] {stored['file_name']}"
        if not clean_body:
            raise ValueError("回复内容与附件不能同时为空")
        res = run_async_write(
            _portal_repo.post_message(
                ledger_id=ledger_id,
                ticket_id=ticket_id,
                body=clean_body,
                sender_id=sender_id,
                sender_name=sender_name,
                sender_role=sender_role,
                counterparty_id=counterparty_id,
                attachment_path=att_path,
            ),
            ledger_id=ledger_id,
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
        """按行级隔离权限获取工单单条消息关联的附件元数据与存储路径。"""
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
        """由会计将客户上传票据一键转换为记账凭证并自动标记票据已入账（防连点与已入账重转）。"""
        amt = round(float(amount_yuan or 0), 2)
        if amt <= 0:
            raise ValueError("记账金额必须大于 0")
        dr_code = str(debit_code or "").strip()
        cr_code = str(credit_code or "").strip()
        if not dr_code or not cr_code:
            raise ValueError("请选择借方科目和贷方科目")
        if dr_code == cr_code:
            raise ValueError("借方科目与贷方科目不能相同")

        with _get_doc_convert_lock(ledger_id, doc_id):
            doc = PortalService.get_document(ledger_id, doc_id)
            if not doc:
                raise FileNotFoundError("客户票据不存在")
            if doc.get("review_status") == "booked" or str(doc.get("linked_voucher_no") or "").strip():
                raise ValueError(f"该客户票据已入账（关联 {doc.get('linked_voucher_no') or '凭证'}），请勿重复转换")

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
                status="posted" if direct_post else "draft",
                user_id=reviewer_id,
            )
            vno = getattr(created, "voucher_no", None) or (created.get("voucher_no") if isinstance(created, dict) else str(created))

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
        """由会计将客户上传票据一键登记为发票档案并原子生凭证回写审核状态（杜绝重转与孤儿发票）。"""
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

        with _get_doc_convert_lock(ledger_id, doc_id):
            doc = PortalService.get_document(ledger_id, doc_id)
            if not doc:
                raise FileNotFoundError("客户票据不存在")
            if doc.get("review_status") == "booked" or str(doc.get("linked_voucher_no") or "").strip():
                raise ValueError(f"该客户票据已入账（关联 {doc.get('linked_voucher_no') or '记录'}），请勿重复转换")

            cp = CounterpartyService.get(ledger_id, int(doc["counterparty_id"])) if doc.get("counterparty_id") else None
            cp_title = (cp.get("invoice_title") or cp.get("name") or "") if cp else (doc.get("counterparty_name") or "")
            cp_tax = (cp.get("tax_no") or "") if cp else ""
            inv_payload = {
                "invoice_type": itype,
                "invoice_no": ino,
                "invoice_date": invoice_date,
                "seller_name": cp_title if itype == "input" else "",
                "seller_tax_no": cp_tax if itype == "input" else "",
                "buyer_name": cp_title if itype == "output" else "",
                "buyer_tax_no": cp_tax if itype == "output" else "",
                "total_amount": amt,
                "tax_amount": tax,
                "total_with_tax": round(amt + tax, 2),
                "remark": f"来自客户传票：{doc['file_name']}",
                "counterparty_id": int(doc["counterparty_id"]) if doc.get("counterparty_id") else None,
            }

            vno = ""
            if auto_voucher:
                primary_code, settlement_code = ("6602", "2202") if itype == "input" else ("6001", "1122")
                accounts = AccountService.get_all(ledger_id) or []
                acc_map = {str(a["code"]): a.get("name") or str(a["code"]) for a in accounts if a.get("code")}
                if itype == "input" and "5602" in acc_map and "6602" not in acc_map:
                    primary_code = "5602"
                if itype == "output" and "5001" in acc_map and "6001" not in acc_map:
                    primary_code = "5001"
                entries = InvoiceService.build_voucher_entries(
                    inv_payload,
                    primary_account_code=primary_code,
                    primary_account_name=acc_map.get(primary_code, primary_code),
                    settlement_account_code=settlement_code,
                    settlement_account_name=acc_map.get(settlement_code, settlement_code),
                    deductible_tax=(itype == "input"),
                )
                type_lbl = "进项" if itype == "input" else "销项"
                desc = f"{type_lbl}发票 {ino}" + (f" - {cp_title}" if cp_title else "")
                # 单事务原子落库发票与凭证，彻底杜绝已结账期失败遗留孤儿发票
                pair = run_async_write(
                    _invoice_repo.create_invoice_and_voucher_atomic(
                        ledger_id=ledger_id,
                        invoice_payload=inv_payload,
                        voucher_date=invoice_date,
                        description=desc,
                        entries=entries,
                        voucher_status="draft",
                        user_id=reviewer_id,
                    ),
                    ledger_id=ledger_id,
                )
                vno = pair.get("voucher_no") or ""
                inv_obj = run_async(_invoice_repo.get_by_id(int(pair["invoice_id"])))
                inv = to_dict(inv_obj) if inv_obj is not None else {**inv_payload, "id": pair["invoice_id"], "ledger_id": ledger_id, "status": "verified"}
            else:
                inv = InvoiceService.create(ledger_id, **inv_payload)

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
        """聚合会计顶部通知中心的待审票据、未读工单、注册待审与逾期催收提醒（按账套隔离缓存）。"""
        hit, val = get_ledger_cached(ledger_id, "accountant_notifs", (), repo_modules=_PORTAL_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        snap = run_async(_portal_repo.get_notification_snapshot(ledger_id))
        over_credit_cnt = int(snap.get("over_credit_count") or 0)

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
        result = {
            "total_badge": total_badge,
            "counts": {
                **snap,
                "over_credit_count": over_credit_cnt,
            },
            "items": items,
        }
        set_ledger_cached(ledger_id, "accountant_notifs", (), result, repo_modules=_PORTAL_MODS, read_token=read_token)
        return result

    @staticmethod
    def send_dunning_reminder(
        ledger_id: int,
        counterparty_id: int,
        sender_id: Optional[int],
        sender_name: str,
        custom_note: str = "",
    ) -> dict:
        """针对存在逾期应收款的往来客户一键发送催收通知工单。"""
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
