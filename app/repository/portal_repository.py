"""二期外部客户自助门户数据仓库 — 传票审核、经营简报、在线对账签认、工单沟通与门户账号管理"""
from datetime import date, datetime
from typing import Optional

from sqlalchemy import and_, func, select

from app.models.base import get_db
from app.models.counterparty import ArApBill, Counterparty
from app.models.document import Document
from app.models.portal import PortalMessage, PortalTicket, StatementConfirmation
from app.models.registration import PortalRegistrationRequest
from app.models.user import User
from app.repository.base import BaseRepository
from app.repository.counterparty_repository import ArApRepository

VALID_DOC_CATEGORIES = {"invoice", "bank_slip", "contract", "other"}
VALID_REVIEW_ACTIONS = {"booked", "rejected"}
VALID_TICKET_CATEGORIES = {"billing", "tax", "document", "reconciliation", "general"}
VALID_TICKET_PRIORITIES = {"normal", "urgent"}
VALID_TICKET_STATUSES = {"open", "in_progress", "resolved", "closed"}
VALID_CONFIRM_STATUSES = {"confirmed", "disputed"}


def _now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class PortalRepository(BaseRepository):
    model = PortalTicket

    # ═══════════════════════════════════════
    #  1. 客户门户账号开通与管理
    # ═══════════════════════════════════════

    async def list_portal_accounts(self, ledger_id: int) -> list[dict]:
        async with get_db() as session:
            users = list(
                (
                    await session.execute(
                        select(User)
                        .where(and_(User.ledger_id == ledger_id, User.role == "client_portal"))
                        .order_by(User.id.desc())
                    )
                ).scalars().all()
            )
            cp_ids = {u.counterparty_id for u in users if u.counterparty_id}
            cps = (
                (await session.execute(select(Counterparty).where(Counterparty.id.in_(cp_ids)))).scalars().all()
                if cp_ids else []
            )
            cp_map = {c.id: c for c in cps}
            out = []
            for u in users:
                cp = cp_map.get(u.counterparty_id)
                out.append({
                    "id": u.id,
                    "username": u.username,
                    "display_name": u.display_name or u.username,
                    "phone": u.phone or "",
                    "role": u.role,
                    "ledger_id": u.ledger_id,
                    "counterparty_id": u.counterparty_id,
                    "counterparty_code": cp.code if cp else "",
                    "counterparty_name": cp.name if cp else "企业老板（全账套简报视角）",
                    "is_active": bool(u.is_active),
                    "created_at": u.created_at,
                })
            return out

    async def create_portal_account(
        self,
        ledger_id: int,
        username: str,
        password_hash: str,
        display_name: str = "",
        phone: str = "",
        counterparty_id: Optional[int] = None,
    ) -> dict:
        uname = str(username or "").strip()
        if len(uname) < 3:
            raise ValueError("登录账号至少 3 个字符")
        async with get_db() as session:
            dup = (await session.execute(select(User.id).where(User.username == uname))).scalar_one_or_none()
            if dup is not None:
                raise ValueError(f"用户名 '{uname}' 已被占用")

            cp = None
            if counterparty_id is not None:
                cp = (
                    await session.execute(
                        select(Counterparty).where(
                            and_(Counterparty.ledger_id == ledger_id, Counterparty.id == int(counterparty_id))
                        )
                    )
                ).scalar_one_or_none()
                if cp is None:
                    raise FileNotFoundError("绑定的往来单位不存在于当前账套")

            user = User(
                username=uname,
                password_hash=password_hash,
                role="client_portal",
                ledger_id=ledger_id,
                counterparty_id=cp.id if cp else None,
                display_name=(display_name or (cp.name if cp else uname)).strip(),
                phone=(phone or "").strip(),
                is_active=1,
            )
            session.add(user)
            await session.flush()
            await session.refresh(user)
            return {
                "id": user.id,
                "username": user.username,
                "display_name": user.display_name or user.username,
                "phone": user.phone or "",
                "role": user.role,
                "ledger_id": user.ledger_id,
                "counterparty_id": user.counterparty_id,
                "counterparty_name": cp.name if cp else "企业老板（全账套简报视角）",
                "is_active": bool(user.is_active),
                "created_at": user.created_at,
            }

    async def toggle_portal_account(self, ledger_id: int, user_id: int, is_active: bool) -> dict:
        async with get_db() as session:
            user = (
                await session.execute(
                    select(User).where(
                        and_(User.id == int(user_id), User.ledger_id == ledger_id, User.role == "client_portal")
                    )
                )
            ).scalar_one_or_none()
            if user is None:
                raise FileNotFoundError("客户门户账号不存在")
            user.is_active = 1 if is_active else 0
            if not is_active:
                user.token_version = int(getattr(user, "token_version", None) or 1) + 1
            await session.flush()
            return {
                "id": user.id,
                "username": user.username,
                "is_active": bool(user.is_active),
            }

    async def reset_portal_password(self, ledger_id: int, user_id: int, new_password_hash: str) -> dict:
        async with get_db() as session:
            user = (
                await session.execute(
                    select(User).where(
                        and_(User.id == int(user_id), User.ledger_id == ledger_id, User.role == "client_portal")
                    )
                )
            ).scalar_one_or_none()
            if user is None:
                raise FileNotFoundError("客户门户账号不存在")
            user.password_hash = new_password_hash
            user.token_version = int(getattr(user, "token_version", None) or 1) + 1
            await session.flush()
            return {"id": user.id, "username": user.username, "reset": True}

    async def get_user_with_hash(self, user_id: int) -> Optional[dict]:
        async with get_db() as session:
            user = (await session.execute(select(User).where(User.id == int(user_id)))).scalar_one_or_none()
            if user is None:
                return None
            return {
                "id": user.id,
                "username": user.username,
                "role": user.role,
                "password_hash": user.password_hash,
                "is_active": bool(user.is_active),
            }

    async def update_user_password_hash(self, user_id: int, new_password_hash: str) -> bool:
        async with get_db() as session:
            user = (await session.execute(select(User).where(User.id == int(user_id)))).scalar_one_or_none()
            if user is None:
                raise FileNotFoundError("用户不存在")
            user.password_hash = new_password_hash
            user.token_version = int(getattr(user, "token_version", None) or 1) + 1
            await session.flush()
            return True

    # ═══════════════════════════════════════
    #  2. 客户票据自助上传与会计审核流
    # ═══════════════════════════════════════

    def _serialize_doc(self, doc: Document, cp_map: dict, user_map: dict) -> dict:
        cp = cp_map.get(doc.counterparty_id)
        uploader = user_map.get(doc.uploaded_by)
        return {
            "id": doc.id,
            "ledger_id": doc.ledger_id,
            "counterparty_id": doc.counterparty_id,
            "counterparty_name": cp.name if cp else "企业自传",
            "file_name": doc.file_name,
            "file_type": doc.file_type or "",
            "file_size": int(doc.file_size or 0),
            "file_path": doc.file_path or "",
            "doc_category": doc.doc_category or "other",
            "review_status": doc.review_status or "pending",
            "client_note": doc.client_note or "",
            "review_note": doc.review_note or "",
            "linked_voucher_no": doc.linked_voucher_no or "",
            "uploaded_by": doc.uploaded_by,
            "uploader_name": (uploader.display_name or uploader.username) if uploader else "",
            "reviewed_by": doc.reviewed_by,
            "reviewed_at": doc.reviewed_at or "",
            "created_at": doc.created_at,
        }

    async def submit_document(
        self,
        ledger_id: int,
        file_name: str,
        file_type: str = "",
        file_size: int = 0,
        file_path: str = "",
        doc_category: str = "invoice",
        client_note: str = "",
        uploaded_by: Optional[int] = None,
        counterparty_id: Optional[int] = None,
    ) -> dict:
        cat = str(doc_category or "other").strip().lower()
        if cat not in VALID_DOC_CATEGORIES:
            raise ValueError("票据分类须为 invoice / bank_slip / contract / other")
        fname = str(file_name or "").strip()
        if not fname:
            raise ValueError("文件名不能为空")

        async with get_db() as session:
            doc = Document(
                ledger_id=ledger_id,
                counterparty_id=int(counterparty_id) if counterparty_id else None,
                file_name=fname,
                file_type=str(file_type or "").strip(),
                file_size=int(file_size or 0),
                file_path=str(file_path or "").strip(),
                processing_status="pending",
                doc_category=cat,
                review_status="pending",
                uploaded_by=int(uploaded_by) if uploaded_by else None,
                client_note=str(client_note or "").strip(),
            )
            session.add(doc)
            await session.flush()
            await session.refresh(doc)
            cp_map = {}
            if doc.counterparty_id:
                cp = (await session.execute(select(Counterparty).where(Counterparty.id == doc.counterparty_id))).scalar_one_or_none()
                if cp:
                    cp_map[cp.id] = cp
            user_map = {}
            if doc.uploaded_by:
                u = (await session.execute(select(User).where(User.id == doc.uploaded_by))).scalar_one_or_none()
                if u:
                    user_map[u.id] = u
            return self._serialize_doc(doc, cp_map, user_map)

    async def list_documents(
        self,
        ledger_id: int,
        counterparty_id: Optional[int] = None,
        review_status: Optional[str] = None,
        doc_category: Optional[str] = None,
        limit: int = 200,
    ) -> list[dict]:
        async with get_db() as session:
            stmt = select(Document).where(Document.ledger_id == ledger_id)
            if counterparty_id is not None:
                stmt = stmt.where(Document.counterparty_id == int(counterparty_id))
            if review_status and review_status != "all":
                stmt = stmt.where(Document.review_status == review_status)
            if doc_category and doc_category != "all":
                stmt = stmt.where(Document.doc_category == doc_category)
            stmt = stmt.order_by(Document.id.desc()).limit(limit)
            docs = list((await session.execute(stmt)).scalars().all())
            if not docs:
                return []
            cp_ids = {d.counterparty_id for d in docs if d.counterparty_id}
            u_ids = {d.uploaded_by for d in docs if d.uploaded_by}
            cps = (
                (await session.execute(select(Counterparty).where(Counterparty.id.in_(cp_ids)))).scalars().all()
                if cp_ids else []
            )
            users = (
                (await session.execute(select(User).where(User.id.in_(u_ids)))).scalars().all()
                if u_ids else []
            )
            cp_map = {c.id: c for c in cps}
            user_map = {u.id: u for u in users}
            return [self._serialize_doc(d, cp_map, user_map) for d in docs]

    async def get_document(
        self,
        ledger_id: int,
        doc_id: int,
        counterparty_id: Optional[int] = None,
    ) -> Optional[dict]:
        async with get_db() as session:
            cond = [Document.ledger_id == ledger_id, Document.id == int(doc_id)]
            if counterparty_id is not None:
                cond.append(Document.counterparty_id == int(counterparty_id))
            doc = (await session.execute(select(Document).where(and_(*cond)))).scalar_one_or_none()
            if doc is None:
                return None
            cp_map = {}
            if doc.counterparty_id:
                cp = (await session.execute(select(Counterparty).where(Counterparty.id == doc.counterparty_id))).scalar_one_or_none()
                if cp:
                    cp_map[cp.id] = cp
            return self._serialize_doc(doc, cp_map, {})

    async def review_document(
        self,
        ledger_id: int,
        doc_id: int,
        action: str,
        reviewer_id: Optional[int] = None,
        review_note: str = "",
        linked_voucher_no: Optional[str] = None,
    ) -> dict:
        act = str(action or "").strip().lower()
        if act not in VALID_REVIEW_ACTIONS:
            raise ValueError("审核动作须为 booked（已入账）或 rejected（退回）")
        note = str(review_note or "").strip()
        if act == "rejected" and not note:
            raise ValueError("退回票据时必须填写退回原因")

        async with get_db() as session:
            doc = (
                await session.execute(
                    select(Document).where(and_(Document.ledger_id == ledger_id, Document.id == int(doc_id)))
                )
            ).scalar_one_or_none()
            if doc is None:
                raise FileNotFoundError("票据文档不存在")

            doc.review_status = act
            doc.processing_status = "completed" if act == "booked" else "rejected"
            doc.review_note = note
            if linked_voucher_no is not None:
                doc.linked_voucher_no = str(linked_voucher_no).strip()
            doc.reviewed_by = int(reviewer_id) if reviewer_id else None
            doc.reviewed_at = _now_iso()
            await session.flush()
            await session.refresh(doc)
            return self._serialize_doc(doc, {}, {})

    # ═══════════════════════════════════════
    #  3. 在线账单与对账单签认
    # ═══════════════════════════════════════

    async def list_portal_bills(
        self,
        ledger_id: int,
        counterparty_id: Optional[int] = None,
        bill_type: Optional[str] = None,
        status: Optional[str] = None,
    ) -> list[dict]:
        async with get_db() as session:
            cond = [ArApBill.ledger_id == ledger_id, ArApBill.portal_visible == 1]
            if counterparty_id is not None:
                cond.append(ArApBill.counterparty_id == int(counterparty_id))
            if bill_type in ("receivable", "payable"):
                cond.append(ArApBill.bill_type == bill_type)
            if status and status != "all":
                cond.append(ArApBill.status == status)
            else:
                cond.append(ArApBill.status.in_(["open", "partial", "settled"]))
            bills = list(
                (await session.execute(select(ArApBill).where(and_(*cond)).order_by(ArApBill.bill_date.desc(), ArApBill.id.desc()))).scalars().all()
            )
            cp_ids = {b.counterparty_id for b in bills}
            cps = (
                (await session.execute(select(Counterparty).where(Counterparty.id.in_(cp_ids)))).scalars().all()
                if cp_ids else []
            )
            cp_map = {c.id: c for c in cps}
            return [ArApRepository()._serialize_bill(b, cp_map) for b in bills]

    async def confirm_portal_bill(
        self,
        ledger_id: int,
        bill_id: int,
        user_id: int,
        counterparty_id: Optional[int] = None,
    ) -> dict:
        async with get_db() as session:
            cond = [
                ArApBill.ledger_id == ledger_id,
                ArApBill.id == int(bill_id),
                ArApBill.portal_visible == 1,
            ]
            if counterparty_id is not None:
                cond.append(ArApBill.counterparty_id == int(counterparty_id))
            bill = (await session.execute(select(ArApBill).where(and_(*cond)))).scalar_one_or_none()
            if bill is None:
                raise FileNotFoundError("账单不存在或无权查看")
            if bill.status in ("draft", "void"):
                raise PermissionError("草稿或已作废账单不可签认")
            bill.portal_confirmed_at = _now_iso()
            bill.portal_confirmed_by = int(user_id)
            await session.flush()
            cp = (await session.execute(select(Counterparty).where(Counterparty.id == bill.counterparty_id))).scalar_one_or_none()
            return ArApRepository()._serialize_bill(bill, {cp.id: cp} if cp else {})

    async def confirm_statement(
        self,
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
        st = str(status or "confirmed").strip().lower()
        if st not in VALID_CONFIRM_STATUSES:
            raise ValueError("签认状态须为 confirmed（确认无误）或 disputed（存在异议）")
        comment = str(client_comment or "").strip()
        if st == "disputed" and not comment:
            raise ValueError("提交对账异议时请说明具体异议内容")

        # 计算当前对账单期末余额（复用一期 ArApRepository，确保口径 100% 一致）
        stmt = await ArApRepository().get_statement(
            ledger_id, int(counterparty_id), bill_type=bill_type, start_date=start_date, end_date=end_date
        )

        linked_ticket_id = None
        if st == "disputed" and create_ticket_on_dispute:
            cp_name = stmt["counterparty"]["name"]
            ticket = await self.create_ticket(
                ledger_id=ledger_id,
                title=f"对账异议：{cp_name} ({stmt['start_date']} ~ {stmt['end_date']})",
                body=f"客户对期间 {stmt['start_date']} ~ {stmt['end_date']} 对账单（期末余额 ¥{stmt['closing_balance_fen']/100:,.2f}）提出异议：\n{comment}",
                created_by=user_id,
                created_by_name=user_name,
                sender_role="client_portal",
                counterparty_id=int(counterparty_id),
                category="reconciliation",
                priority="urgent",
            )
            linked_ticket_id = ticket["id"]

        now_str = _now_iso()
        async with get_db() as session:
            conf = StatementConfirmation(
                ledger_id=ledger_id,
                counterparty_id=int(counterparty_id),
                bill_type=bill_type,
                start_date=stmt["start_date"],
                end_date=stmt["end_date"],
                closing_balance_fen=int(stmt["closing_balance_fen"]),
                status=st,
                client_comment=comment,
                linked_ticket_id=linked_ticket_id,
                confirmed_by=int(user_id) if user_id else None,
                confirmed_by_name=str(user_name or ""),
                confirmed_at=now_str,
            )
            session.add(conf)

            # 若客户确认无误，同步给该期间内尚未签认的可见账单盖章
            if st == "confirmed":
                bills = (
                    await session.execute(
                        select(ArApBill).where(
                            and_(
                                ArApBill.ledger_id == ledger_id,
                                ArApBill.counterparty_id == int(counterparty_id),
                                ArApBill.bill_type == bill_type,
                                ArApBill.portal_visible == 1,
                                ArApBill.bill_date >= stmt["start_date"],
                                ArApBill.bill_date <= stmt["end_date"],
                                ArApBill.status.in_(["open", "partial", "settled"]),
                            )
                        )
                    )
                ).scalars().all()
                for b in bills:
                    if not b.portal_confirmed_at:
                        b.portal_confirmed_at = now_str
                        b.portal_confirmed_by = int(user_id) if user_id else None

            await session.flush()
            await session.refresh(conf)
            return {
                "id": conf.id,
                "ledger_id": conf.ledger_id,
                "counterparty_id": conf.counterparty_id,
                "counterparty_name": stmt["counterparty"]["name"],
                "bill_type": conf.bill_type,
                "start_date": conf.start_date,
                "end_date": conf.end_date,
                "closing_balance_fen": conf.closing_balance_fen,
                "status": conf.status,
                "client_comment": conf.client_comment,
                "linked_ticket_id": conf.linked_ticket_id,
                "confirmed_by_name": conf.confirmed_by_name,
                "confirmed_at": conf.confirmed_at,
            }

    async def list_statement_confirmations(
        self,
        ledger_id: int,
        counterparty_id: Optional[int] = None,
        limit: int = 50,
    ) -> list[dict]:
        async with get_db() as session:
            cond = [StatementConfirmation.ledger_id == ledger_id]
            if counterparty_id is not None:
                cond.append(StatementConfirmation.counterparty_id == int(counterparty_id))
            rows = list(
                (
                    await session.execute(
                        select(StatementConfirmation)
                        .where(and_(*cond))
                        .order_by(StatementConfirmation.id.desc())
                        .limit(limit)
                    )
                ).scalars().all()
            )
            cp_ids = {r.counterparty_id for r in rows}
            cps = (
                (await session.execute(select(Counterparty).where(Counterparty.id.in_(cp_ids)))).scalars().all()
                if cp_ids else []
            )
            cp_map = {c.id: c for c in cps}
            return [
                {
                    "id": r.id,
                    "ledger_id": r.ledger_id,
                    "counterparty_id": r.counterparty_id,
                    "counterparty_name": cp_map[r.counterparty_id].name if r.counterparty_id in cp_map else "",
                    "bill_type": r.bill_type,
                    "start_date": r.start_date,
                    "end_date": r.end_date,
                    "closing_balance_fen": r.closing_balance_fen,
                    "status": r.status,
                    "client_comment": r.client_comment or "",
                    "linked_ticket_id": r.linked_ticket_id,
                    "confirmed_by_name": r.confirmed_by_name or "",
                    "confirmed_at": r.confirmed_at,
                }
                for r in rows
            ]

    # ═══════════════════════════════════════
    #  4. 专属会计工单与对话消息流
    # ═══════════════════════════════════════

    async def _next_ticket_no(self, session, ledger_id: int) -> str:
        ym = date.today().strftime("%Y%m")
        prefix = f"TK{ym}"
        res = await session.execute(
            select(PortalTicket.ticket_no).where(
                and_(PortalTicket.ledger_id == ledger_id, PortalTicket.ticket_no.like(f"{prefix}%"))
            )
        )
        max_seq = 0
        for tno in res.scalars().all():
            tail = tno[len(prefix):]
            if tail.isdigit():
                max_seq = max(max_seq, int(tail))
        return f"{prefix}{max_seq + 1:04d}"

    async def create_ticket(
        self,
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
        t = str(title or "").strip()
        b = str(body or "").strip()
        if not t:
            raise ValueError("工单主题不能为空")
        if not b:
            raise ValueError("咨询内容不能为空")
        cat = str(category or "general").strip().lower()
        if cat not in VALID_TICKET_CATEGORIES:
            cat = "general"
        prio = str(priority or "normal").strip().lower()
        if prio not in VALID_TICKET_PRIORITIES:
            prio = "normal"

        async with get_db() as session:
            tno = await self._next_ticket_no(session, ledger_id)
            ticket = PortalTicket(
                ledger_id=ledger_id,
                counterparty_id=int(counterparty_id) if counterparty_id else None,
                ticket_no=tno,
                title=t,
                category=cat,
                priority=prio,
                status="open",
                related_bill_id=int(related_bill_id) if related_bill_id else None,
                related_document_id=int(related_document_id) if related_document_id else None,
                created_by=int(created_by) if created_by else None,
                created_by_name=str(created_by_name or ""),
            )
            session.add(ticket)
            await session.flush()

            msg = PortalMessage(
                ledger_id=ledger_id,
                ticket_id=ticket.id,
                sender_id=int(created_by) if created_by else None,
                sender_name=str(created_by_name or ""),
                sender_role=str(sender_role or "client_portal"),
                body=b,
                is_read=0,
            )
            session.add(msg)
            await session.flush()
            await session.refresh(ticket)
            return {
                "id": ticket.id,
                "ledger_id": ticket.ledger_id,
                "counterparty_id": ticket.counterparty_id,
                "ticket_no": ticket.ticket_no,
                "title": ticket.title,
                "category": ticket.category,
                "priority": ticket.priority,
                "status": ticket.status,
                "created_by_name": ticket.created_by_name,
                "created_at": ticket.created_at,
                "message_count": 1,
            }

    async def list_tickets(
        self,
        ledger_id: int,
        counterparty_id: Optional[int] = None,
        status: Optional[str] = None,
        limit: int = 100,
    ) -> list[dict]:
        async with get_db() as session:
            cond = [PortalTicket.ledger_id == ledger_id]
            if counterparty_id is not None:
                cond.append(PortalTicket.counterparty_id == int(counterparty_id))
            if status and status != "all":
                cond.append(PortalTicket.status == status)
            tickets = list(
                (
                    await session.execute(
                        select(PortalTicket)
                        .where(and_(*cond))
                        .order_by(PortalTicket.id.desc())
                        .limit(limit)
                    )
                ).scalars().all()
            )
            if not tickets:
                return []
            t_ids = [t.id for t in tickets]
            msgs = (
                await session.execute(
                    select(PortalMessage)
                    .where(PortalMessage.ticket_id.in_(t_ids))
                    .order_by(PortalMessage.id.asc())
                )
            ).scalars().all()
            msg_by_tid: dict[int, list[PortalMessage]] = {}
            for m in msgs:
                msg_by_tid.setdefault(m.ticket_id, []).append(m)

            cp_ids = {t.counterparty_id for t in tickets if t.counterparty_id}
            cps = (
                (await session.execute(select(Counterparty).where(Counterparty.id.in_(cp_ids)))).scalars().all()
                if cp_ids else []
            )
            cp_map = {c.id: c for c in cps}

            out = []
            for t in tickets:
                mlist = msg_by_tid.get(t.id, [])
                last_m = mlist[-1] if mlist else None
                cp = cp_map.get(t.counterparty_id)
                out.append({
                    "id": t.id,
                    "ledger_id": t.ledger_id,
                    "counterparty_id": t.counterparty_id,
                    "counterparty_name": cp.name if cp else "企业客户",
                    "ticket_no": t.ticket_no,
                    "title": t.title,
                    "category": t.category,
                    "priority": t.priority,
                    "status": t.status,
                    "created_by_name": t.created_by_name or "",
                    "created_at": t.created_at,
                    "closed_at": t.closed_at or "",
                    "message_count": len(mlist),
                    "last_message": (last_m.body[:80] if last_m else ""),
                    "last_sender_role": (last_m.sender_role if last_m else ""),
                })
            return out

    async def get_ticket_detail(
        self,
        ledger_id: int,
        ticket_id: int,
        counterparty_id: Optional[int] = None,
        viewer_role: Optional[str] = None,
    ) -> Optional[dict]:
        async with get_db() as session:
            cond = [PortalTicket.ledger_id == ledger_id, PortalTicket.id == int(ticket_id)]
            if counterparty_id is not None:
                cond.append(PortalTicket.counterparty_id == int(counterparty_id))
            ticket = (await session.execute(select(PortalTicket).where(and_(*cond)))).scalar_one_or_none()
            if ticket is None:
                return None

            msgs = list(
                (
                    await session.execute(
                        select(PortalMessage)
                        .where(PortalMessage.ticket_id == ticket.id)
                        .order_by(PortalMessage.id.asc())
                    )
                ).scalars().all()
            )
            if viewer_role:
                is_portal_viewer = viewer_role == "client_portal"
                for m in msgs:
                    if is_portal_viewer and m.sender_role != "client_portal" and not m.is_read:
                        m.is_read = 1
                    elif not is_portal_viewer and m.sender_role == "client_portal" and not m.is_read:
                        m.is_read = 1
                await session.flush()

            cp = (
                (await session.execute(select(Counterparty).where(Counterparty.id == ticket.counterparty_id))).scalar_one_or_none()
                if ticket.counterparty_id else None
            )
            return {
                "id": ticket.id,
                "ledger_id": ticket.ledger_id,
                "counterparty_id": ticket.counterparty_id,
                "counterparty_name": cp.name if cp else "企业客户",
                "ticket_no": ticket.ticket_no,
                "title": ticket.title,
                "category": ticket.category,
                "priority": ticket.priority,
                "status": ticket.status,
                "created_by_name": ticket.created_by_name or "",
                "created_at": ticket.created_at,
                "closed_at": ticket.closed_at or "",
                "messages": [
                    {
                        "id": m.id,
                        "sender_id": m.sender_id,
                        "sender_name": m.sender_name or "",
                        "sender_role": m.sender_role or "client_portal",
                        "body": m.body,
                        "attachment_path": m.attachment_path or "",
                        "attachment_name": self._display_attachment_name(m.attachment_path),
                        "is_read": bool(m.is_read),
                        "created_at": m.created_at,
                    }
                    for m in msgs
                ],
            }

    async def post_message(
        self,
        ledger_id: int,
        ticket_id: int,
        body: str,
        sender_id: Optional[int],
        sender_name: str,
        sender_role: str,
        counterparty_id: Optional[int] = None,
        attachment_path: Optional[str] = None,
    ) -> dict:
        text_body = str(body or "").strip()
        if not text_body:
            raise ValueError("回复内容不能为空")

        async with get_db() as session:
            cond = [PortalTicket.ledger_id == ledger_id, PortalTicket.id == int(ticket_id)]
            if counterparty_id is not None:
                cond.append(PortalTicket.counterparty_id == int(counterparty_id))
            ticket = (await session.execute(select(PortalTicket).where(and_(*cond)))).scalar_one_or_none()
            if ticket is None:
                raise FileNotFoundError("工单不存在或无权回复")
            if ticket.status == "closed":
                raise PermissionError("该工单已关闭，请发起新工单")

            # 状态自动流转
            if sender_role != "client_portal" and ticket.status == "open":
                ticket.status = "in_progress"
                if sender_id and not ticket.assigned_to:
                    ticket.assigned_to = int(sender_id)
            elif sender_role == "client_portal" and ticket.status == "resolved":
                ticket.status = "in_progress"

            msg = PortalMessage(
                ledger_id=ledger_id,
                ticket_id=ticket.id,
                sender_id=int(sender_id) if sender_id else None,
                sender_name=str(sender_name or ""),
                sender_role=str(sender_role or "client_portal"),
                body=text_body,
                attachment_path=attachment_path,
                is_read=0,
            )
            session.add(msg)
            await session.flush()
            await session.refresh(msg)
            return {
                "id": msg.id,
                "ticket_id": ticket.id,
                "ticket_status": ticket.status,
                "sender_name": msg.sender_name,
                "sender_role": msg.sender_role,
                "body": msg.body,
                "created_at": msg.created_at,
            }

    async def update_ticket_status(
        self,
        ledger_id: int,
        ticket_id: int,
        new_status: str,
        counterparty_id: Optional[int] = None,
    ) -> dict:
        st = str(new_status or "").strip().lower()
        if st not in VALID_TICKET_STATUSES:
            raise ValueError("工单状态须为 open / in_progress / resolved / closed")
        async with get_db() as session:
            cond = [PortalTicket.ledger_id == ledger_id, PortalTicket.id == int(ticket_id)]
            if counterparty_id is not None:
                cond.append(PortalTicket.counterparty_id == int(counterparty_id))
            ticket = (await session.execute(select(PortalTicket).where(and_(*cond)))).scalar_one_or_none()
            if ticket is None:
                raise FileNotFoundError("工单不存在")
            ticket.status = st
            if st in ("resolved", "closed"):
                ticket.closed_at = _now_iso()
            else:
                ticket.closed_at = None
            await session.flush()
            return {"id": ticket.id, "ticket_no": ticket.ticket_no, "status": ticket.status, "closed_at": ticket.closed_at}

    # ═══════════════════════════════════════
    #  5. 门户聚合统计（严格按 counterparty_id 隔离）
    # ═══════════════════════════════════════

    @staticmethod
    def _display_attachment_name(rel_path: Optional[str]) -> str:
        if not rel_path:
            return ""
        base = rel_path.replace("\\", "/").rsplit("/", 1)[-1]
        parts = base.split("_", 2)
        if len(parts) == 3 and len(parts[0]) == 8 and len(parts[1]) == 8:
            return parts[2]
        return base

    async def get_message_for_download(
        self,
        ledger_id: int,
        message_id: int,
        counterparty_id: Optional[int] = None,
    ) -> Optional[dict]:
        async with get_db() as session:
            msg = (
                await session.execute(
                    select(PortalMessage).where(
                        and_(PortalMessage.ledger_id == ledger_id, PortalMessage.id == int(message_id))
                    )
                )
            ).scalar_one_or_none()
            if msg is None or not msg.attachment_path:
                return None
            if counterparty_id is not None:
                tk = (
                    await session.execute(
                        select(PortalTicket).where(
                            and_(
                                PortalTicket.id == msg.ticket_id,
                                PortalTicket.ledger_id == ledger_id,
                                PortalTicket.counterparty_id == int(counterparty_id),
                            )
                        )
                    )
                ).scalar_one_or_none()
                if tk is None:
                    return None
            return {
                "id": msg.id,
                "ticket_id": msg.ticket_id,
                "attachment_path": msg.attachment_path,
                "attachment_name": self._display_attachment_name(msg.attachment_path),
            }

    async def get_notification_snapshot(self, ledger_id: int) -> dict:
        today_str = date.today().isoformat()
        async with get_db() as session:
            pending_docs = int(
                (
                    await session.execute(
                        select(func.count(Document.id)).where(
                            and_(Document.ledger_id == ledger_id, Document.review_status == "pending")
                        )
                    )
                ).scalar() or 0
            )
            open_tickets = int(
                (
                    await session.execute(
                        select(func.count(PortalTicket.id)).where(
                            and_(PortalTicket.ledger_id == ledger_id, PortalTicket.status.in_(["open", "in_progress"]))
                        )
                    )
                ).scalar() or 0
            )
            disputed_confs = int(
                (
                    await session.execute(
                        select(func.count(StatementConfirmation.id)).where(
                            and_(StatementConfirmation.ledger_id == ledger_id, StatementConfirmation.status == "disputed")
                        )
                    )
                ).scalar() or 0
            )
            overdue_bills = list(
                (
                    await session.execute(
                        select(ArApBill).where(
                            and_(
                                ArApBill.ledger_id == ledger_id,
                                ArApBill.bill_type == "receivable",
                                ArApBill.status.in_(["open", "partial"]),
                                ArApBill.remaining_amount_fen > 0,
                                ArApBill.due_date < today_str,
                            )
                        ).order_by(ArApBill.due_date.asc())
                    )
                ).scalars().all()
            )
            pending_regs = int(
                (
                    await session.execute(
                        select(func.count(PortalRegistrationRequest.id)).where(
                            and_(
                                PortalRegistrationRequest.ledger_id == ledger_id,
                                PortalRegistrationRequest.status == "pending",
                            )
                        )
                    )
                ).scalar() or 0
            )
            return {
                "pending_docs_count": pending_docs,
                "open_tickets_count": open_tickets,
                "disputed_statements_count": disputed_confs,
                "overdue_bills_count": len(overdue_bills),
                "overdue_amount_fen": sum(int(b.remaining_amount_fen or 0) for b in overdue_bills),
                "pending_registrations_count": pending_regs,
            }

    async def get_portal_counters(
        self,
        ledger_id: int,
        counterparty_id: Optional[int] = None,
    ) -> dict:
        today_str = date.today().isoformat()
        async with get_db() as session:
            # 票据审核统计
            d_cond = [Document.ledger_id == ledger_id]
            if counterparty_id is not None:
                d_cond.append(Document.counterparty_id == int(counterparty_id))
            docs = list((await session.execute(select(Document).where(and_(*d_cond)))).scalars().all())
            doc_stats = {
                "total": len(docs),
                "pending": sum(1 for d in docs if (d.review_status or "pending") == "pending"),
                "booked": sum(1 for d in docs if d.review_status == "booked"),
                "rejected": sum(1 for d in docs if d.review_status == "rejected"),
            }

            # 工单统计
            t_cond = [PortalTicket.ledger_id == ledger_id]
            if counterparty_id is not None:
                t_cond.append(PortalTicket.counterparty_id == int(counterparty_id))
            tks = list((await session.execute(select(PortalTicket).where(and_(*t_cond)))).scalars().all())
            ticket_stats = {
                "total": len(tks),
                "open": sum(1 for t in tks if t.status in ("open", "in_progress")),
                "resolved": sum(1 for t in tks if t.status in ("resolved", "closed")),
            }

            # 往来账单统计
            b_cond = [ArApBill.ledger_id == ledger_id, ArApBill.portal_visible == 1]
            if counterparty_id is not None:
                b_cond.append(ArApBill.counterparty_id == int(counterparty_id))
            bills = list((await session.execute(select(ArApBill).where(and_(*b_cond)))).scalars().all())
            open_bills = [b for b in bills if b.status in ("open", "partial")]
            bill_stats = {
                "open_count": len(open_bills),
                "unconfirmed_count": sum(1 for b in bills if b.status in ("open", "partial", "settled") and not b.portal_confirmed_at),
                "receivable_remaining_fen": sum(int(b.remaining_amount_fen or 0) for b in open_bills if b.bill_type == "receivable"),
                "payable_remaining_fen": sum(int(b.remaining_amount_fen or 0) for b in open_bills if b.bill_type == "payable"),
                "overdue_fen": sum(int(b.remaining_amount_fen or 0) for b in open_bills if (b.due_date or "") < today_str),
            }

            cp_info = None
            if counterparty_id is not None:
                cp = (
                    await session.execute(
                        select(Counterparty).where(and_(Counterparty.ledger_id == ledger_id, Counterparty.id == int(counterparty_id)))
                    )
                ).scalar_one_or_none()
                if cp:
                    cp_info = {
                        "id": cp.id,
                        "code": cp.code,
                        "name": cp.name,
                        "role_type": cp.role_type,
                        "tax_no": cp.tax_no or "",
                        "payment_term_days": cp.payment_term_days,
                        "credit_limit_fen": cp.credit_limit_fen,
                    }

            return {
                "counterparty": cp_info,
                "documents": doc_stats,
                "tickets": ticket_stats,
                "bills": bill_stats,
            }
