"""二期外部客户自助门户数据仓库 — 传票审核、经营简报、在线对账签认、工单沟通与门户账号管理"""
from datetime import date, datetime
from typing import Optional

from sqlalchemy import and_, func, select, text

from app.models.base import get_db as _default_get_db, get_db, get_read_db, get_write_db


def _read_db():
    """优先使用无提交只读会话；若单元测试重写了模块级 get_db 则自动兼容回退。"""
    return get_read_db() if get_db is _default_get_db else get_db()
from app.models.counterparty import ArApBill, Counterparty
from app.models.document import Document
from app.models.portal import PortalMessage, PortalTicket, StatementConfirmation
from app.models.registration import PortalRegistrationRequest
from app.models.user import User
from app.repository.base import BaseRepository
from app.repository._dialect import not_closing_sql
from app.repository.counterparty_repository import ArApRepository

VALID_DOC_CATEGORIES = {"invoice", "bank_slip", "contract", "other"}
VALID_REVIEW_ACTIONS = {"booked", "rejected"}
VALID_TICKET_CATEGORIES = {"billing", "tax", "document", "reconciliation", "general"}
VALID_TICKET_PRIORITIES = {"normal", "urgent"}
VALID_TICKET_STATUSES = {"open", "in_progress", "resolved", "closed"}
VALID_CONFIRM_STATUSES = {"confirmed", "disputed"}


def _now_iso() -> str:
    """返回当前本地时间的标准 YYYY-MM-DD HH:MM:SS 时间戳字符串。"""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class PortalRepository(BaseRepository):
    """外部客户自助门户账号、票据流转、对账确认与协同工单数据访问仓储。"""
    model = PortalTicket

    # ═══════════════════════════════════════
    #  1. 客户门户账号开通与管理
    # ═══════════════════════════════════════

    async def list_portal_accounts(self, ledger_id: int) -> list[dict]:
        """查询账套下全部外部客户门户账号及其绑定往来单位信息。"""
        async with get_read_db() as session:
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
        """在账套内新建外部客户门户账号（角色强制为 client_portal）。"""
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

            now_s = _now_iso()
            user = User(
                username=uname,
                password_hash=password_hash,
                role="client_portal",
                ledger_id=ledger_id,
                counterparty_id=cp.id if cp else None,
                display_name=(display_name or (cp.name if cp else uname)).strip(),
                phone=(phone or "").strip(),
                is_active=1,
                created_at=now_s,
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
                "created_at": user.created_at or now_s,
            }

    async def toggle_portal_account(self, ledger_id: int, user_id: int, is_active: bool) -> dict:
        """启用或停用指定外部客户门户账号。"""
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
        """重置客户门户账号密码哈希并递增 token_version 失效旧会话。"""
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
        """按用户 ID 查询包含密码哈希的账号记录（供自助改密核验）。"""
        async with _read_db() as session:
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
        """更新用户密码哈希并递增 token_version。"""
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
        """将客户上传票据 ORM 实例序列化为接口标准字典。"""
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
        """落库一条客户上传的发票/回单票据审核记录。"""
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
                created_at=_now_iso(),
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
        """在账套与往来单位行级隔离下查询客户上传票据列表。"""
        async with get_read_db() as session:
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
        """按隔离边界查询单条客户上传票据详情。"""
        async with get_read_db() as session:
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
        """更新客户票据的会计审核状态、审核备注及关联凭证号。"""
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
        """查询对外部客户门户可见的应收/应付账单列表（只读会话）。"""
        async with _read_db() as session:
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
        """记录客户在门户对单笔账单的在线确认状态与时间。"""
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
        """保存客户对账单签认/异议记录，异议时自动创建协同工单。"""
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
                created_at=now_str,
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
        """查询历史往来对账单签认记录列表（只读会话）。"""
        async with _read_db() as session:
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
        """生成账套内唯一的客户协同工单编号。"""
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
        """创建客户协同工单并写入首条对话消息。"""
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

        async with get_write_db() as session:
            tno = await self._next_ticket_no(session, ledger_id)
            now_s = _now_iso()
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
                created_at=now_s,
                updated_at=now_s,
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
                created_at=now_s,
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
                "created_at": ticket.created_at or now_s,
                "message_count": 1,
            }

    async def list_tickets(
        self,
        ledger_id: int,
        counterparty_id: Optional[int] = None,
        status: Optional[str] = None,
        limit: int = 100,
    ) -> list[dict]:
        """按隔离边界与工单状态查询协同工单列表。"""
        async with get_read_db() as session:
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
            msg_rows = (
                await session.execute(
                    select(
                        PortalMessage.ticket_id,
                        PortalMessage.body,
                        PortalMessage.sender_role,
                    )
                    .where(PortalMessage.ticket_id.in_(t_ids))
                    .order_by(PortalMessage.ticket_id.asc(), PortalMessage.id.asc())
                )
            ).all()
            msg_count_by_tid: dict[int, int] = {}
            last_msg_by_tid: dict[int, tuple[str, str]] = {}
            for tid, body, sender_role in msg_rows:
                msg_count_by_tid[tid] = msg_count_by_tid.get(tid, 0) + 1
                last_msg_by_tid[tid] = (body or "", sender_role or "")

            cp_ids = {t.counterparty_id for t in tickets if t.counterparty_id}
            cp_name_map = (
                dict(
                    (
                        await session.execute(
                            select(Counterparty.id, Counterparty.name).where(Counterparty.id.in_(cp_ids))
                        )
                    ).all()
                )
                if cp_ids else {}
            )

            out = []
            for t in tickets:
                last_body, last_role = last_msg_by_tid.get(t.id, ("", ""))
                out.append({
                    "id": t.id,
                    "ledger_id": t.ledger_id,
                    "counterparty_id": t.counterparty_id,
                    "counterparty_name": cp_name_map.get(t.counterparty_id, "企业客户"),
                    "ticket_no": t.ticket_no,
                    "title": t.title,
                    "category": t.category,
                    "priority": t.priority,
                    "status": t.status,
                    "created_by_name": t.created_by_name or "",
                    "created_at": t.created_at or "",
                    "closed_at": t.closed_at or "",
                    "message_count": msg_count_by_tid.get(t.id, 0),
                    "last_message": last_body[:80],
                    "last_sender_role": last_role,
                })
            return out

    async def get_ticket_detail(
        self,
        ledger_id: int,
        ticket_id: int,
        counterparty_id: Optional[int] = None,
        viewer_role: Optional[str] = None,
    ) -> Optional[dict]:
        """查询工单详情及全部消息列表，并同步清零阅读方未读数。"""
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
                "created_at": ticket.created_at or "",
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
                        "created_at": m.created_at or "",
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
        """向指定协同工单追加一条回复消息（支持附带附件元数据）。"""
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

            now_s = _now_iso()
            ticket.updated_at = now_s
            msg = PortalMessage(
                ledger_id=ledger_id,
                ticket_id=ticket.id,
                sender_id=int(sender_id) if sender_id else None,
                sender_name=str(sender_name or ""),
                sender_role=str(sender_role or "client_portal"),
                body=text_body,
                attachment_path=attachment_path,
                is_read=0,
                created_at=now_s,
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
                "created_at": msg.created_at or now_s,
            }

    async def update_ticket_status(
        self,
        ledger_id: int,
        ticket_id: int,
        new_status: str,
        counterparty_id: Optional[int] = None,
    ) -> dict:
        """流转更新协同工单的处理状态。"""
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
        """提取并格式化消息附件的展示文件名。"""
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
        """按行级隔离权限查询工单消息附件下载所需路径与文件名（只读会话）。"""
        async with _read_db() as session:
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
        """单会话单 SQL 聚合全部 6 项通知待办 + 超授信客户数（全程索引命中，零 TEMP B-TREE 分组）。"""
        today_str = date.today().isoformat()
        lid = int(ledger_id)
        async with get_read_db() as session:
            row = (
                await session.execute(
                    text(
                        """
                        SELECT
                            (SELECT COUNT(id) FROM documents
                             WHERE ledger_id = :lid AND review_status = 'pending') AS pending_docs_count,
                            (SELECT COUNT(id) FROM portal_tickets
                             WHERE ledger_id = :lid AND status IN ('open', 'in_progress')) AS open_tickets_count,
                            (SELECT COUNT(id) FROM portal_statement_confirmations
                             WHERE ledger_id = :lid AND status = 'disputed') AS disputed_statements_count,
                            (SELECT COUNT(id) FROM ar_ap_bills
                             WHERE ledger_id = :lid AND bill_type = 'receivable'
                               AND status IN ('open', 'partial') AND remaining_amount_fen > 0
                               AND due_date < :today) AS overdue_bills_count,
                            (SELECT COALESCE(SUM(remaining_amount_fen), 0) FROM ar_ap_bills
                             WHERE ledger_id = :lid AND bill_type = 'receivable'
                               AND status IN ('open', 'partial') AND remaining_amount_fen > 0
                               AND due_date < :today) AS overdue_amount_fen,
                            (SELECT COUNT(id) FROM portal_registration_requests
                             WHERE ledger_id = :lid AND status = 'pending') AS pending_registrations_count,
                            (SELECT COUNT(c.id)
                             FROM counterparties c
                             WHERE c.ledger_id = :lid
                               AND c.credit_limit_fen > 0
                               AND (
                                   SELECT COALESCE(SUM(b.remaining_amount_fen), 0)
                                   FROM ar_ap_bills b
                                   WHERE b.ledger_id = :lid
                                     AND b.counterparty_id = c.id
                                     AND b.bill_type = 'receivable'
                                     AND b.status IN ('open', 'partial')
                                     AND b.remaining_amount_fen > 0
                               ) > c.credit_limit_fen
                            ) AS over_credit_count
                        """
                    ),
                    {"lid": lid, "today": today_str},
                )
            ).mappings().one()
            return {
                "pending_docs_count": int(row["pending_docs_count"] or 0),
                "open_tickets_count": int(row["open_tickets_count"] or 0),
                "disputed_statements_count": int(row["disputed_statements_count"] or 0),
                "overdue_bills_count": int(row["overdue_bills_count"] or 0),
                "overdue_amount_fen": int(row["overdue_amount_fen"] or 0),
                "pending_registrations_count": int(row["pending_registrations_count"] or 0),
                "over_credit_count": int(row["over_credit_count"] or 0),
            }

    async def get_summary_consolidated(
        self,
        ledger_id: int,
        counterparty_id: Optional[int],
        year: int,
        month: int,
    ) -> dict:
        """单会话合并查询门户首页概览（从 20 SQL / 5 次桥接收敛为 2~3 条索引聚合 SQL / 1 次桥接）。"""
        today_str = date.today().isoformat()
        lid = int(ledger_id)
        cp_id = int(counterparty_id) if counterparty_id is not None else None
        yr = int(year)
        mn = int(month)

        async with get_read_db() as session:
            # 1) 单条 SQL 聚合：账套信息 + 票据统计 + 工单统计 + 往来账单统计
            if cp_id is not None:
                agg = (
                    await session.execute(
                        text(
                            """
                            SELECT
                                (SELECT name FROM ledgers WHERE id = :lid) AS ledger_name,
                                (SELECT company FROM ledgers WHERE id = :lid) AS company_name,
                                (SELECT COUNT(id) FROM documents WHERE ledger_id = :lid AND counterparty_id = :cpid) AS doc_total,
                                (SELECT COUNT(id) FROM documents WHERE ledger_id = :lid AND counterparty_id = :cpid AND COALESCE(review_status, 'pending') = 'pending') AS doc_pending,
                                (SELECT COUNT(id) FROM documents WHERE ledger_id = :lid AND counterparty_id = :cpid AND review_status = 'booked') AS doc_booked,
                                (SELECT COUNT(id) FROM documents WHERE ledger_id = :lid AND counterparty_id = :cpid AND review_status = 'rejected') AS doc_rejected,
                                (SELECT COUNT(id) FROM portal_tickets WHERE ledger_id = :lid AND counterparty_id = :cpid) AS tk_total,
                                (SELECT COUNT(id) FROM portal_tickets WHERE ledger_id = :lid AND counterparty_id = :cpid AND status IN ('open', 'in_progress')) AS tk_open,
                                (SELECT COUNT(id) FROM portal_tickets WHERE ledger_id = :lid AND counterparty_id = :cpid AND status IN ('resolved', 'closed')) AS tk_resolved,
                                (SELECT COUNT(id) FROM ar_ap_bills WHERE ledger_id = :lid AND portal_visible = 1 AND counterparty_id = :cpid AND status IN ('open', 'partial')) AS bill_open_cnt,
                                (SELECT COUNT(id) FROM ar_ap_bills WHERE ledger_id = :lid AND portal_visible = 1 AND counterparty_id = :cpid AND status IN ('open', 'partial', 'settled') AND (portal_confirmed_at IS NULL OR portal_confirmed_at = '')) AS bill_unconf_cnt,
                                (SELECT COALESCE(SUM(remaining_amount_fen), 0) FROM ar_ap_bills WHERE ledger_id = :lid AND portal_visible = 1 AND counterparty_id = :cpid AND status IN ('open', 'partial') AND bill_type = 'receivable') AS bill_ar_fen,
                                (SELECT COALESCE(SUM(remaining_amount_fen), 0) FROM ar_ap_bills WHERE ledger_id = :lid AND portal_visible = 1 AND counterparty_id = :cpid AND status IN ('open', 'partial') AND bill_type = 'payable') AS bill_ap_fen,
                                (SELECT COALESCE(SUM(remaining_amount_fen), 0) FROM ar_ap_bills WHERE ledger_id = :lid AND portal_visible = 1 AND counterparty_id = :cpid AND status IN ('open', 'partial') AND COALESCE(due_date, '') < :today) AS bill_overdue_fen
                            """
                        ),
                        {"lid": lid, "cpid": cp_id, "today": today_str},
                    )
                ).mappings().one()
            else:
                agg = (
                    await session.execute(
                        text(
                            """
                            SELECT
                                (SELECT name FROM ledgers WHERE id = :lid) AS ledger_name,
                                (SELECT company FROM ledgers WHERE id = :lid) AS company_name,
                                (SELECT COUNT(id) FROM documents WHERE ledger_id = :lid) AS doc_total,
                                (SELECT COUNT(id) FROM documents WHERE ledger_id = :lid AND COALESCE(review_status, 'pending') = 'pending') AS doc_pending,
                                (SELECT COUNT(id) FROM documents WHERE ledger_id = :lid AND review_status = 'booked') AS doc_booked,
                                (SELECT COUNT(id) FROM documents WHERE ledger_id = :lid AND review_status = 'rejected') AS doc_rejected,
                                (SELECT COUNT(id) FROM portal_tickets WHERE ledger_id = :lid) AS tk_total,
                                (SELECT COUNT(id) FROM portal_tickets WHERE ledger_id = :lid AND status IN ('open', 'in_progress')) AS tk_open,
                                (SELECT COUNT(id) FROM portal_tickets WHERE ledger_id = :lid AND status IN ('resolved', 'closed')) AS tk_resolved,
                                (SELECT COUNT(id) FROM ar_ap_bills WHERE ledger_id = :lid AND portal_visible = 1 AND status IN ('open', 'partial')) AS bill_open_cnt,
                                (SELECT COUNT(id) FROM ar_ap_bills WHERE ledger_id = :lid AND portal_visible = 1 AND status IN ('open', 'partial', 'settled') AND (portal_confirmed_at IS NULL OR portal_confirmed_at = '')) AS bill_unconf_cnt,
                                (SELECT COALESCE(SUM(remaining_amount_fen), 0) FROM ar_ap_bills WHERE ledger_id = :lid AND portal_visible = 1 AND status IN ('open', 'partial') AND bill_type = 'receivable') AS bill_ar_fen,
                                (SELECT COALESCE(SUM(remaining_amount_fen), 0) FROM ar_ap_bills WHERE ledger_id = :lid AND portal_visible = 1 AND status IN ('open', 'partial') AND bill_type = 'payable') AS bill_ap_fen,
                                (SELECT COALESCE(SUM(remaining_amount_fen), 0) FROM ar_ap_bills WHERE ledger_id = :lid AND portal_visible = 1 AND status IN ('open', 'partial') AND COALESCE(due_date, '') < :today) AS bill_overdue_fen
                            """
                        ),
                        {"lid": lid, "today": today_str},
                    )
                ).mappings().one()

            ledger_name = agg["ledger_name"] or ""
            company_name = agg["company_name"] or ledger_name
            doc_stats = {
                "total": int(agg["doc_total"] or 0),
                "pending": int(agg["doc_pending"] or 0),
                "booked": int(agg["doc_booked"] or 0),
                "rejected": int(agg["doc_rejected"] or 0),
            }
            ticket_stats = {
                "total": int(agg["tk_total"] or 0),
                "open": int(agg["tk_open"] or 0),
                "resolved": int(agg["tk_resolved"] or 0),
            }
            bill_stats = {
                "open_count": int(agg["bill_open_cnt"] or 0),
                "unconfirmed_count": int(agg["bill_unconf_cnt"] or 0),
                "receivable_remaining_fen": int(agg["bill_ar_fen"] or 0),
                "payable_remaining_fen": int(agg["bill_ap_fen"] or 0),
                "overdue_fen": int(agg["bill_overdue_fen"] or 0),
            }

            if cp_id is not None:
                cp = (
                    await session.execute(
                        select(Counterparty).where(
                            and_(Counterparty.ledger_id == lid, Counterparty.id == cp_id)
                        )
                    )
                ).scalar_one_or_none()
                cp_info = (
                    {
                        "id": cp.id,
                        "code": cp.code,
                        "name": cp.name,
                        "role_type": cp.role_type,
                        "tax_no": cp.tax_no or "",
                        "payment_term_days": cp.payment_term_days,
                        "credit_limit_fen": cp.credit_limit_fen,
                    }
                    if cp
                    else None
                )
                return {
                    "mode": "counterparty",
                    "ledger_name": ledger_name,
                    "company_name": company_name,
                    "period": f"{yr}-{mn:02d}",
                    "counterparty": cp_info,
                    "bills": bill_stats,
                    "documents": doc_stats,
                    "tickets": ticket_stats,
                    "briefing": None,
                }

            # 2) 企业老板视角：1 条 SQL 算出当月营收/成本费用/预估增值税 + 本年银行现金发生额
            year_start = f"{yr:04d}-01-01"
            month_start = f"{yr:04d}-{mn:02d}-01"
            month_end = f"{yr:04d}-{mn:02d}-31"
            not_closing_cond = not_closing_sql("v", session=session)
            fin = (
                await session.execute(
                    text(
                        f"""
                        SELECT
                            COALESCE(SUM(CASE
                                WHEN v.date >= :mstart AND a.category = '收入'
                                     AND {not_closing_cond}
                                THEN COALESCE(je.credit, 0) - COALESCE(je.debit, 0)
                                ELSE 0 END), 0) AS revenue,
                            COALESCE(SUM(CASE
                                WHEN v.date >= :mstart AND a.category = '费用'
                                     AND {not_closing_cond}
                                THEN COALESCE(je.debit, 0) - COALESCE(je.credit, 0)
                                ELSE 0 END), 0) AS expense,
                            COALESCE(SUM(CASE
                                WHEN je.account_code LIKE '1001%' OR je.account_code LIKE '1002%'
                                THEN COALESCE(je.debit, 0) - COALESCE(je.credit, 0)
                                ELSE 0 END), 0) AS cash_ytd_delta,
                            COALESCE(SUM(CASE
                                WHEN v.date >= :mstart AND (
                                    je.tax_type = 'input'
                                    OR (je.tax_type IS NULL AND (je.account_code LIKE '222101%' OR je.account_name LIKE '%进项税%'))
                                )
                                THEN CASE WHEN COALESCE(je.tax_amount, 0) > 0 THEN je.tax_amount ELSE COALESCE(je.debit, 0) - COALESCE(je.credit, 0) END
                                ELSE 0 END), 0) AS vat_input,
                            COALESCE(SUM(CASE
                                WHEN v.date >= :mstart AND (
                                    je.tax_type = 'output'
                                    OR (je.tax_type IS NULL AND (je.account_code LIKE '222102%' OR je.account_name LIKE '%销项税%'))
                                )
                                THEN CASE WHEN COALESCE(je.tax_amount, 0) > 0 THEN je.tax_amount ELSE COALESCE(je.credit, 0) - COALESCE(je.debit, 0) END
                                ELSE 0 END), 0) AS vat_output
                        FROM journal_entries je
                        JOIN vouchers v ON v.id = je.voucher_id
                        LEFT JOIN accounts a ON a.code = je.account_code AND a.is_active = 1
                        WHERE je.ledger_id = :lid
                          AND v.ledger_id = :lid
                          AND v.status = 'posted'
                          AND v.date >= :ystart
                          AND v.date <= :mend
                        """
                    ),
                    {"lid": lid, "ystart": year_start, "mstart": month_start, "mend": month_end},
                )
            ).mappings().one()

            # 3) 资金科目（1001/1002）期初余额（命中 idx_ob_ledger_year_code_month 索引，去重父子期初）
            ob_rows = (
                await session.execute(
                    text(
                        """
                        SELECT account_code, balance, month
                        FROM opening_balances
                        WHERE ledger_id = :lid
                          AND year = :yr
                          AND month <= :mn
                          AND (account_code LIKE '1001%' OR account_code LIKE '1002%')
                        """
                    ),
                    {"lid": lid, "yr": yr, "mn": mn},
                )
            ).all()

            def _dedup_prefix_ob(prefix: str) -> float:
                """按科目编码前缀汇总截至目标月份的最新期初余额（优先使用一级科目期初）。"""
                latest_by_code: dict[str, tuple[int, float]] = {}
                for r in ob_rows:
                    code = str(r[0] or "")
                    if not code.startswith(prefix):
                        continue
                    bal = float(r[1] or 0)
                    m_val = int(r[2] or 0)
                    prev = latest_by_code.get(code)
                    if prev is None or m_val > prev[0]:
                        latest_by_code[code] = (m_val, bal)
                if prefix in latest_by_code and abs(latest_by_code[prefix][1]) > 1e-9:
                    return latest_by_code[prefix][1]
                return sum(val for k, (_, val) in latest_by_code.items() if k != prefix)

            cash_open = _dedup_prefix_ob("1001") + _dedup_prefix_ob("1002")
            revenue = round(float(fin["revenue"] or 0), 2)
            expense = round(float(fin["expense"] or 0), 2)
            net_profit = round(revenue - expense, 2)
            cash_balance = round(cash_open + float(fin["cash_ytd_delta"] or 0), 2)
            est_vat_payable = round(float(fin["vat_output"] or 0) - float(fin["vat_input"] or 0), 2)

            return {
                "mode": "enterprise",
                "ledger_name": ledger_name,
                "company_name": company_name,
                "period": f"{yr}-{mn:02d}",
                "counterparty": None,
                "bills": bill_stats,
                "documents": doc_stats,
                "tickets": ticket_stats,
                "briefing": {
                    "revenue": revenue,
                    "expense": expense,
                    "net_profit": net_profit,
                    "cash_balance": cash_balance,
                    "est_vat_payable": est_vat_payable,
                },
            }

    async def get_portal_counters(
        self,
        ledger_id: int,
        counterparty_id: Optional[int] = None,
    ) -> dict:
        """单条索引聚合 SQL 汇总客户门户待审票据、未读工单与待确认账单计数。"""
        today_str = date.today().isoformat()
        lid = int(ledger_id)
        cp_id = int(counterparty_id) if counterparty_id is not None else None
        async with _read_db() as session:
            if cp_id is not None:
                agg = (
                    await session.execute(
                        text(
                            """
                            SELECT
                                (SELECT COUNT(id) FROM documents WHERE ledger_id = :lid AND counterparty_id = :cpid) AS doc_total,
                                (SELECT COUNT(id) FROM documents WHERE ledger_id = :lid AND counterparty_id = :cpid AND COALESCE(review_status, 'pending') = 'pending') AS doc_pending,
                                (SELECT COUNT(id) FROM documents WHERE ledger_id = :lid AND counterparty_id = :cpid AND review_status = 'booked') AS doc_booked,
                                (SELECT COUNT(id) FROM documents WHERE ledger_id = :lid AND counterparty_id = :cpid AND review_status = 'rejected') AS doc_rejected,
                                (SELECT COUNT(id) FROM portal_tickets WHERE ledger_id = :lid AND counterparty_id = :cpid) AS tk_total,
                                (SELECT COUNT(id) FROM portal_tickets WHERE ledger_id = :lid AND counterparty_id = :cpid AND status IN ('open', 'in_progress')) AS tk_open,
                                (SELECT COUNT(id) FROM portal_tickets WHERE ledger_id = :lid AND counterparty_id = :cpid AND status IN ('resolved', 'closed')) AS tk_resolved,
                                (SELECT COUNT(id) FROM ar_ap_bills WHERE ledger_id = :lid AND portal_visible = 1 AND counterparty_id = :cpid AND status IN ('open', 'partial')) AS bill_open_cnt,
                                (SELECT COUNT(id) FROM ar_ap_bills WHERE ledger_id = :lid AND portal_visible = 1 AND counterparty_id = :cpid AND status IN ('open', 'partial', 'settled') AND (portal_confirmed_at IS NULL OR portal_confirmed_at = '')) AS bill_unconf_cnt,
                                (SELECT COALESCE(SUM(remaining_amount_fen), 0) FROM ar_ap_bills WHERE ledger_id = :lid AND portal_visible = 1 AND counterparty_id = :cpid AND status IN ('open', 'partial') AND bill_type = 'receivable') AS bill_ar_fen,
                                (SELECT COALESCE(SUM(remaining_amount_fen), 0) FROM ar_ap_bills WHERE ledger_id = :lid AND portal_visible = 1 AND counterparty_id = :cpid AND status IN ('open', 'partial') AND bill_type = 'payable') AS bill_ap_fen,
                                (SELECT COALESCE(SUM(remaining_amount_fen), 0) FROM ar_ap_bills WHERE ledger_id = :lid AND portal_visible = 1 AND counterparty_id = :cpid AND status IN ('open', 'partial') AND COALESCE(due_date, '') < :today) AS bill_overdue_fen
                            """
                        ),
                        {"lid": lid, "cpid": cp_id, "today": today_str},
                    )
                ).mappings().one()
            else:
                agg = (
                    await session.execute(
                        text(
                            """
                            SELECT
                                (SELECT COUNT(id) FROM documents WHERE ledger_id = :lid) AS doc_total,
                                (SELECT COUNT(id) FROM documents WHERE ledger_id = :lid AND COALESCE(review_status, 'pending') = 'pending') AS doc_pending,
                                (SELECT COUNT(id) FROM documents WHERE ledger_id = :lid AND review_status = 'booked') AS doc_booked,
                                (SELECT COUNT(id) FROM documents WHERE ledger_id = :lid AND review_status = 'rejected') AS doc_rejected,
                                (SELECT COUNT(id) FROM portal_tickets WHERE ledger_id = :lid) AS tk_total,
                                (SELECT COUNT(id) FROM portal_tickets WHERE ledger_id = :lid AND status IN ('open', 'in_progress')) AS tk_open,
                                (SELECT COUNT(id) FROM portal_tickets WHERE ledger_id = :lid AND status IN ('resolved', 'closed')) AS tk_resolved,
                                (SELECT COUNT(id) FROM ar_ap_bills WHERE ledger_id = :lid AND portal_visible = 1 AND status IN ('open', 'partial')) AS bill_open_cnt,
                                (SELECT COUNT(id) FROM ar_ap_bills WHERE ledger_id = :lid AND portal_visible = 1 AND status IN ('open', 'partial', 'settled') AND (portal_confirmed_at IS NULL OR portal_confirmed_at = '')) AS bill_unconf_cnt,
                                (SELECT COALESCE(SUM(remaining_amount_fen), 0) FROM ar_ap_bills WHERE ledger_id = :lid AND portal_visible = 1 AND status IN ('open', 'partial') AND bill_type = 'receivable') AS bill_ar_fen,
                                (SELECT COALESCE(SUM(remaining_amount_fen), 0) FROM ar_ap_bills WHERE ledger_id = :lid AND portal_visible = 1 AND status IN ('open', 'partial') AND bill_type = 'payable') AS bill_ap_fen,
                                (SELECT COALESCE(SUM(remaining_amount_fen), 0) FROM ar_ap_bills WHERE ledger_id = :lid AND portal_visible = 1 AND status IN ('open', 'partial') AND COALESCE(due_date, '') < :today) AS bill_overdue_fen
                            """
                        ),
                        {"lid": lid, "today": today_str},
                    )
                ).mappings().one()

            cp_info = None
            if cp_id is not None:
                cp = (
                    await session.execute(
                        select(Counterparty).where(and_(Counterparty.ledger_id == lid, Counterparty.id == cp_id))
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
                "documents": {
                    "total": int(agg["doc_total"] or 0),
                    "pending": int(agg["doc_pending"] or 0),
                    "booked": int(agg["doc_booked"] or 0),
                    "rejected": int(agg["doc_rejected"] or 0),
                },
                "tickets": {
                    "total": int(agg["tk_total"] or 0),
                    "open": int(agg["tk_open"] or 0),
                    "resolved": int(agg["tk_resolved"] or 0),
                },
                "bills": {
                    "open_count": int(agg["bill_open_cnt"] or 0),
                    "unconfirmed_count": int(agg["bill_unconf_cnt"] or 0),
                    "receivable_remaining_fen": int(agg["bill_ar_fen"] or 0),
                    "payable_remaining_fen": int(agg["bill_ap_fen"] or 0),
                    "overdue_fen": int(agg["bill_overdue_fen"] or 0),
                },
            }
