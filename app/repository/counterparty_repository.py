"""往来单位主档与应收应付（AR/AP）数据仓库（含辅助核算自动同步、业财生单、账龄与对账单）"""
from datetime import date, datetime, timedelta
from typing import Optional

from sqlalchemy import and_, func, or_, select

from app.models.account import Account
from app.models.auxiliary import AuxiliaryCategory, VoucherEntryAuxiliary
from app.models.base import get_db, get_read_db, get_write_db
from app.models.counterparty import ArApBill, ArApSettlement, Counterparty
from app.models.voucher import JournalEntry, Voucher
from app.repository.base import BaseRepository

VALID_ROLE_TYPES = {"customer", "supplier", "both"}
VALID_BILL_TYPES = {"receivable", "payable"}
VALID_PAY_METHODS = {"bank", "cash", "other"}


def _parse_iso_date(val: str, field_label: str = "日期") -> date:
    """解析 YYYY-MM-DD 格式日期字符串为 Python date 对象。"""
    raw = str(val or "").strip()
    if not raw:
        raise ValueError(f"{field_label}不能为空")
    try:
        return datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError as exc:
        raise ValueError(f"{field_label}格式须为 YYYY-MM-DD: {raw}") from exc


async def _resolve_account(session, preferred_code: Optional[str], fallbacks: list[tuple[str, str]]) -> tuple[str, str]:
    """按账套科目表解析最优会计科目（兼容小企业/企业会计准则）。"""
    candidates = []
    if preferred_code and str(preferred_code).strip():
        candidates.append(str(preferred_code).strip())
    for code, _ in fallbacks:
        if code not in candidates:
            candidates.append(code)
    stmt = select(Account).where(Account.code.in_(candidates))
    res = await session.execute(stmt)
    found = {a.code: a.name for a in res.scalars().all()}
    for code in candidates:
        if code in found:
            return code, found[code]
    if preferred_code and str(preferred_code).strip():
        return str(preferred_code).strip(), str(preferred_code).strip()
    return fallbacks[0]


async def _next_voucher_no(session, ledger_id: int) -> str:
    """在当前数据库事务内生成指定账套的下一个连续凭证号。"""
    prefix = f"PZ{ledger_id:02d}"
    stmt = select(Voucher.voucher_no).where(
        and_(Voucher.ledger_id == ledger_id, Voucher.voucher_no.like(f"{prefix}%"))
    )
    res = await session.execute(stmt)
    max_seq = 0
    for vno in res.scalars().all():
        tail = vno[len(prefix):]
        if tail.isdigit():
            max_seq = max(max_seq, int(tail))
    return f"{prefix}{max_seq + 1:06d}"


async def _create_linked_voucher(
    session,
    ledger_id: int,
    voucher_date: str,
    description: str,
    entries: list[dict],
    status: str = "draft",
) -> Voucher:
    """在当前事务中原子校验已结账期间硬锁并创建凭证、分录与辅助核算关联。"""
    from app.repository.voucher_repository import _is_period_closed_in_session

    closed, period_str = await _is_period_closed_in_session(session, ledger_id, voucher_date)
    if closed:
        raise PermissionError(f"会计期间 {period_str} 已结账，禁止由往来单据生成凭证，请先执行反结账")

    total_dr = round(sum(float(e.get("debit", 0) or 0) for e in entries), 2)
    total_cr = round(sum(float(e.get("credit", 0) or 0) for e in entries), 2)
    if total_dr <= 0 or abs(total_dr - total_cr) > 0.01:
        raise ValueError(f"业财生单借贷不平衡：借 {total_dr:.2f} / 贷 {total_cr:.2f}")

    vno = await _next_voucher_no(session, ledger_id)
    voucher = Voucher(
        ledger_id=ledger_id,
        voucher_no=vno,
        date=voucher_date,
        description=description,
        total_debit=total_dr,
        total_credit=total_cr,
        status=status,
    )
    session.add(voucher)
    await session.flush()

    for e in entries:
        je = JournalEntry(
            ledger_id=ledger_id,
            voucher_id=voucher.id,
            account_code=e["account_code"],
            account_name=e["account_name"],
            debit=round(float(e.get("debit", 0) or 0), 2),
            credit=round(float(e.get("credit", 0) or 0), 2),
            summary=e.get("summary", description),
        )
        session.add(je)
        await session.flush()

        aux_id = e.get("aux_id")
        aux_type = e.get("aux_type")
        aux_name = e.get("aux_name")
        if aux_id and aux_type:
            session.add(
                VoucherEntryAuxiliary(
                    entry_id=je.id,
                    aux_type=aux_type,
                    aux_id=int(aux_id),
                    aux_name=aux_name or "",
                )
            )

    await session.flush()
    return voucher


class CounterpartyRepository(BaseRepository):
    """往来单位主档与辅助核算联动数据访问仓储。"""
    model = Counterparty

    async def _sync_aux_for_role(self, session, cp: Counterparty, aux_type_cn: str, current_aux_id: Optional[int]) -> int:
        """同步或新建对应的 auxiliary_categories 记录，确保辅助核算一致。"""
        aux_row = None
        if current_aux_id:
            res = await session.execute(
                select(AuxiliaryCategory).where(
                    and_(AuxiliaryCategory.id == current_aux_id, AuxiliaryCategory.ledger_id == cp.ledger_id)
                )
            )
            aux_row = res.scalar_one_or_none()
        if aux_row is None:
            res = await session.execute(
                select(AuxiliaryCategory).where(
                    and_(
                        AuxiliaryCategory.ledger_id == cp.ledger_id,
                        AuxiliaryCategory.aux_type == aux_type_cn,
                        AuxiliaryCategory.code == cp.code,
                    )
                )
            )
            aux_row = res.scalar_one_or_none()

        if aux_row is not None:
            aux_row.code = cp.code
            aux_row.name = cp.name
            aux_row.is_active = 1 if cp.status == "active" else 0
            await session.flush()
            return aux_row.id

        new_aux = AuxiliaryCategory(
            ledger_id=cp.ledger_id,
            aux_type=aux_type_cn,
            code=cp.code,
            name=cp.name,
            is_active=1 if cp.status == "active" else 0,
        )
        session.add(new_aux)
        await session.flush()
        return new_aux.id

    async def list_by_ledger(
        self,
        ledger_id: int,
        role_type: Optional[str] = None,
        keyword: Optional[str] = None,
        active_only: bool = True,
    ) -> list[dict]:
        """按角色类型、关键词与状态查询账套下往来单位列表。"""
        tbl = Counterparty.__table__
        async with get_read_db() as session:
            stmt = select(tbl).where(tbl.c.ledger_id == ledger_id)
            if active_only:
                stmt = stmt.where(tbl.c.is_active == 1)
            if role_type in ("customer", "supplier"):
                stmt = stmt.where(tbl.c.role_type.in_([role_type, "both"]))
            elif role_type == "both":
                stmt = stmt.where(tbl.c.role_type == "both")
            if keyword and keyword.strip():
                kw = f"%{keyword.strip()}%"
                stmt = stmt.where(
                    or_(
                        tbl.c.code.ilike(kw),
                        tbl.c.name.ilike(kw),
                        tbl.c.tax_no.ilike(kw),
                        tbl.c.contact_name.ilike(kw),
                    )
                )
            stmt = stmt.order_by(tbl.c.code.asc(), tbl.c.id.asc())
            res = await session.execute(stmt)
            return [dict(r) for r in res.mappings().all()]

    async def get_for_ledger(self, ledger_id: int, counterparty_id: int) -> Optional[Counterparty]:
        """在账套隔离条件下查询单个往来单位记录。"""
        async with get_read_db() as session:
            res = await session.execute(
                select(Counterparty).where(
                    and_(Counterparty.ledger_id == ledger_id, Counterparty.id == counterparty_id)
                )
            )
            return res.scalar_one_or_none()

    async def create_with_aux_sync(self, ledger_id: int, **data) -> Counterparty:
        """在单事务内新建往来单位并同步写入对应辅助核算档案。"""
        code = str(data.get("code") or "").strip()
        name = str(data.get("name") or "").strip()
        role_type = str(data.get("role_type") or "customer").strip().lower()
        if not code or not name:
            raise ValueError("往来单位编码和名称不能为空")
        if role_type not in VALID_ROLE_TYPES:
            raise ValueError("往来角色须为 customer / supplier / both")
        credit_fen = int(data.get("credit_limit_fen") or 0)
        term_days = int(data.get("payment_term_days") if data.get("payment_term_days") is not None else 30)
        if credit_fen < 0:
            raise ValueError("信用额度不能为负数")
        if term_days < 0:
            raise ValueError("账期天数不能为负数")

        async with get_db() as session:
            dup = await session.execute(
                select(Counterparty.id).where(
                    and_(Counterparty.ledger_id == ledger_id, Counterparty.code == code)
                )
            )
            if dup.scalar_one_or_none() is not None:
                raise ValueError(f"往来编码 '{code}' 在当前账套已存在")

            cp = Counterparty(
                ledger_id=ledger_id,
                code=code,
                name=name,
                short_name=str(data.get("short_name") or "").strip(),
                role_type=role_type,
                tax_no=str(data.get("tax_no") or "").strip(),
                invoice_title=str(data.get("invoice_title") or name).strip(),
                bank_name=str(data.get("bank_name") or "").strip(),
                bank_account=str(data.get("bank_account") or "").strip(),
                contact_name=str(data.get("contact_name") or "").strip(),
                contact_phone=str(data.get("contact_phone") or "").strip(),
                contact_email=str(data.get("contact_email") or "").strip(),
                address=str(data.get("address") or "").strip(),
                credit_limit_fen=credit_fen,
                payment_term_days=term_days,
                status=str(data.get("status") or "active").strip(),
                remark=str(data.get("remark") or "").strip(),
                is_active=1,
            )
            session.add(cp)
            await session.flush()

            if role_type in ("customer", "both"):
                cp.aux_customer_id = await self._sync_aux_for_role(session, cp, "客户", cp.aux_customer_id)
            if role_type in ("supplier", "both"):
                cp.aux_supplier_id = await self._sync_aux_for_role(session, cp, "供应商", cp.aux_supplier_id)

            await session.flush()
            await session.refresh(cp)
            return cp

    async def update_with_aux_sync(self, ledger_id: int, counterparty_id: int, **data) -> Counterparty:
        """在单事务内更新往来单位并同步修改关联辅助核算名称。"""
        async with get_db() as session:
            res = await session.execute(
                select(Counterparty).where(
                    and_(Counterparty.ledger_id == ledger_id, Counterparty.id == counterparty_id)
                )
            )
            cp = res.scalar_one_or_none()
            if cp is None:
                raise FileNotFoundError("往来单位不存在")

            if "code" in data and data["code"] is not None:
                new_code = str(data["code"]).strip()
                if not new_code:
                    raise ValueError("往来编码不能为空")
                if new_code != cp.code:
                    dup = await session.execute(
                        select(Counterparty.id).where(
                            and_(
                                Counterparty.ledger_id == ledger_id,
                                Counterparty.code == new_code,
                                Counterparty.id != counterparty_id,
                            )
                        )
                    )
                    if dup.scalar_one_or_none() is not None:
                        raise ValueError(f"往来编码 '{new_code}' 已存在")
                    cp.code = new_code

            if "name" in data and data["name"] is not None:
                new_name = str(data["name"]).strip()
                if not new_name:
                    raise ValueError("往来单位名称不能为空")
                cp.name = new_name

            if "role_type" in data and data["role_type"] is not None:
                rt = str(data["role_type"]).strip().lower()
                if rt not in VALID_ROLE_TYPES:
                    raise ValueError("往来角色须为 customer / supplier / both")
                cp.role_type = rt

            if "credit_limit_fen" in data and data["credit_limit_fen"] is not None:
                val = int(data["credit_limit_fen"])
                if val < 0:
                    raise ValueError("信用额度不能为负数")
                cp.credit_limit_fen = val

            if "payment_term_days" in data and data["payment_term_days"] is not None:
                days = int(data["payment_term_days"])
                if days < 0:
                    raise ValueError("账期天数不能为负数")
                cp.payment_term_days = days

            for text_field in (
                "short_name", "tax_no", "invoice_title", "bank_name", "bank_account",
                "contact_name", "contact_phone", "contact_email", "address", "status", "remark",
            ):
                if text_field in data and data[text_field] is not None:
                    setattr(cp, text_field, str(data[text_field]).strip())

            if cp.role_type in ("customer", "both"):
                cp.aux_customer_id = await self._sync_aux_for_role(session, cp, "客户", cp.aux_customer_id)
            if cp.role_type in ("supplier", "both"):
                cp.aux_supplier_id = await self._sync_aux_for_role(session, cp, "供应商", cp.aux_supplier_id)

            await session.flush()
            await session.refresh(cp)
            return cp

    async def soft_delete(self, ledger_id: int, counterparty_id: int) -> bool:
        """校验无未清应收应付余额后软删除往来单位。"""
        async with get_db() as session:
            res = await session.execute(
                select(Counterparty).where(
                    and_(Counterparty.ledger_id == ledger_id, Counterparty.id == counterparty_id)
                )
            )
            cp = res.scalar_one_or_none()
            if cp is None:
                raise FileNotFoundError("往来单位不存在")

            open_cnt_res = await session.execute(
                select(func.count(ArApBill.id)).where(
                    and_(
                        ArApBill.ledger_id == ledger_id,
                        ArApBill.counterparty_id == counterparty_id,
                        ArApBill.status.in_(["open", "partial"]),
                    )
                )
            )
            if (open_cnt_res.scalar() or 0) > 0:
                raise PermissionError("该往来单位存在未结清应收/应付单，无法删除")

            cp.is_active = 0
            cp.status = "inactive"
            await session.flush()
            return True


class ArApRepository(BaseRepository):
    """应收应付单据与核销流水数据访问仓储。"""
    model = ArApBill

    async def _next_bill_no(self, session, ledger_id: int, bill_type: str, bill_date: str) -> str:
        """生成账套内唯一的应收/应付单据编号。"""
        prefix_tag = "AR" if bill_type == "receivable" else "AP"
        ym = bill_date.replace("-", "")[:6]
        prefix = f"{prefix_tag}{ym}"
        res = await session.execute(
            select(ArApBill.bill_no).where(
                and_(ArApBill.ledger_id == ledger_id, ArApBill.bill_no.like(f"{prefix}%"))
            )
        )
        max_seq = 0
        for bno in res.scalars().all():
            tail = bno[len(prefix):]
            if tail.isdigit():
                max_seq = max(max_seq, int(tail))
        return f"{prefix}{max_seq + 1:04d}"

    async def _next_settlement_no(self, session, ledger_id: int, settle_date: str) -> str:
        """生成账套内唯一的收款/付款核销单编号。"""
        ym = settle_date.replace("-", "")[:6]
        prefix = f"STL{ym}"
        res = await session.execute(
            select(ArApSettlement.settlement_no).where(
                and_(ArApSettlement.ledger_id == ledger_id, ArApSettlement.settlement_no.like(f"{prefix}%"))
            )
        )
        max_seq = 0
        for sno in res.scalars().all():
            tail = sno[len(prefix):]
            if tail.isdigit():
                max_seq = max(max_seq, int(tail))
        return f"{prefix}{max_seq + 1:04d}"

    def _serialize_bill(self, bill: ArApBill, cp_map: dict) -> dict:
        """将应收/应付单据 ORM 实例序列化为含元/分金额的响应字典。"""
        cp = cp_map.get(bill.counterparty_id)
        return {
            "id": bill.id,
            "ledger_id": bill.ledger_id,
            "bill_no": bill.bill_no,
            "bill_type": bill.bill_type,
            "counterparty_id": bill.counterparty_id,
            "counterparty_code": cp.code if cp else "",
            "counterparty_name": cp.name if cp else "",
            "contract_no": bill.contract_no or "",
            "invoice_id": bill.invoice_id,
            "bill_date": bill.bill_date,
            "due_date": bill.due_date,
            "total_amount_fen": bill.total_amount_fen,
            "settled_amount_fen": bill.settled_amount_fen,
            "remaining_amount_fen": bill.remaining_amount_fen,
            "status": bill.status,
            "voucher_no": bill.voucher_no,
            "subject_code": bill.subject_code or "",
            "ar_ap_subject_code": bill.ar_ap_subject_code or "",
            "summary": bill.summary or "",
            "portal_visible": bool(bill.portal_visible),
            "portal_confirmed_at": bill.portal_confirmed_at,
            "created_at": bill.created_at,
        }

    async def list_bills(
        self,
        ledger_id: int,
        bill_type: Optional[str] = None,
        counterparty_id: Optional[int] = None,
        status: Optional[str] = None,
        limit: int = 200,
    ) -> list[dict]:
        """按类型、往来单位、状态与门户可见性查询应收/应付单据。"""
        tbl = ArApBill.__table__
        async with get_read_db() as session:
            stmt = select(tbl).where(tbl.c.ledger_id == ledger_id)
            if bill_type in VALID_BILL_TYPES:
                stmt = stmt.where(tbl.c.bill_type == bill_type)
            if counterparty_id:
                stmt = stmt.where(tbl.c.counterparty_id == int(counterparty_id))
            if status and status != "all":
                stmt = stmt.where(tbl.c.status == status)
            stmt = stmt.order_by(tbl.c.bill_date.desc(), tbl.c.id.desc()).limit(limit)
            bills = list((await session.execute(stmt)).mappings().all())
            if not bills:
                return []
            cp_ids = {b["counterparty_id"] for b in bills}
            cp_rows = (
                await session.execute(
                    select(Counterparty.id, Counterparty.code, Counterparty.name).where(Counterparty.id.in_(cp_ids))
                )
            ).all()
            cp_map = {cid: (code, name) for cid, code, name in cp_rows}
            out = []
            for b in bills:
                code, name = cp_map.get(b["counterparty_id"], ("", ""))
                out.append({
                    "id": b["id"],
                    "ledger_id": b["ledger_id"],
                    "bill_no": b["bill_no"],
                    "bill_type": b["bill_type"],
                    "counterparty_id": b["counterparty_id"],
                    "counterparty_code": code,
                    "counterparty_name": name,
                    "contract_no": b["contract_no"] or "",
                    "invoice_id": b["invoice_id"],
                    "bill_date": b["bill_date"],
                    "due_date": b["due_date"],
                    "total_amount_fen": b["total_amount_fen"],
                    "settled_amount_fen": b["settled_amount_fen"],
                    "remaining_amount_fen": b["remaining_amount_fen"],
                    "status": b["status"],
                    "voucher_no": b["voucher_no"],
                    "subject_code": b["subject_code"] or "",
                    "ar_ap_subject_code": b["ar_ap_subject_code"] or "",
                    "summary": b["summary"] or "",
                    "portal_visible": bool(b["portal_visible"]),
                    "portal_confirmed_at": b["portal_confirmed_at"],
                    "created_at": b["created_at"],
                })
            return out

    async def get_bill_detail(self, ledger_id: int, bill_id: int) -> Optional[dict]:
        """查询单笔应收/应付单据详情及其关联核销记录列表。"""
        async with get_read_db() as session:
            res = await session.execute(
                select(ArApBill).where(and_(ArApBill.ledger_id == ledger_id, ArApBill.id == bill_id))
            )
            bill = res.scalar_one_or_none()
            if bill is None:
                return None
            cp = (
                await session.execute(select(Counterparty).where(Counterparty.id == bill.counterparty_id))
            ).scalar_one_or_none()
            stls = (
                await session.execute(
                    select(ArApSettlement)
                    .where(ArApSettlement.bill_id == bill.id)
                    .order_by(ArApSettlement.settlement_date.asc(), ArApSettlement.id.asc())
                )
            ).scalars().all()
            data = self._serialize_bill(bill, {cp.id: cp} if cp else {})
            data["settlements"] = [
                {
                    "id": s.id,
                    "settlement_no": s.settlement_no,
                    "settlement_date": s.settlement_date,
                    "amount_fen": s.amount_fen,
                    "payment_method": s.payment_method,
                    "bank_account_id": s.bank_account_id,
                    "voucher_no": s.voucher_no,
                    "remark": s.remark or "",
                    "created_at": s.created_at,
                }
                for s in stls
            ]
            return data

    async def create_bill(self, ledger_id: int, **data) -> dict:
        """创建新的应收或应付单据并初始化未核销余额。"""
        bill_type = str(data.get("bill_type") or "receivable").strip().lower()
        if bill_type not in VALID_BILL_TYPES:
            raise ValueError("单据类型须为 receivable（应收）或 payable（应付）")
        cp_id = data.get("counterparty_id")
        if not cp_id:
            raise ValueError("请选择往来单位")
        total_fen = int(data.get("total_amount_fen") or 0)
        if total_fen <= 0:
            raise ValueError("单据金额必须大于 0")
        b_date = _parse_iso_date(data.get("bill_date"), "业务日期")

        async with get_write_db() as session:
            cp = (
                await session.execute(
                    select(Counterparty).where(
                        and_(Counterparty.ledger_id == ledger_id, Counterparty.id == int(cp_id), Counterparty.is_active == 1)
                    )
                )
            ).scalar_one_or_none()
            if cp is None:
                raise FileNotFoundError("往来单位不存在或已停用")

            due_raw = str(data.get("due_date") or "").strip()
            if due_raw:
                d_date = _parse_iso_date(due_raw, "到期日")
            else:
                d_date = b_date + timedelta(days=int(cp.payment_term_days or 30))
            if d_date < b_date:
                raise ValueError("到期日不能早于业务日期")

            bill_no = await self._next_bill_no(session, ledger_id, bill_type, b_date.isoformat())
            default_ar_ap = "1122" if bill_type == "receivable" else "2202"
            bill = ArApBill(
                ledger_id=ledger_id,
                bill_no=bill_no,
                bill_type=bill_type,
                counterparty_id=cp.id,
                contract_no=str(data.get("contract_no") or "").strip(),
                invoice_id=int(data["invoice_id"]) if data.get("invoice_id") else None,
                bill_date=b_date.isoformat(),
                due_date=d_date.isoformat(),
                total_amount_fen=total_fen,
                settled_amount_fen=0,
                remaining_amount_fen=total_fen,
                status="draft",
                subject_code=str(data.get("subject_code") or "").strip(),
                ar_ap_subject_code=str(data.get("ar_ap_subject_code") or default_ar_ap).strip(),
                summary=str(data.get("summary") or f"{'应收' if bill_type == 'receivable' else '应付'}-{cp.name}").strip(),
                created_by=data.get("created_by"),
                portal_visible=1 if data.get("portal_visible", True) else 0,
            )
            session.add(bill)
            await session.flush()
            await session.refresh(bill)
            return self._serialize_bill(bill, {cp.id: cp})

    async def confirm_bill(
        self,
        ledger_id: int,
        bill_id: int,
        auto_voucher: bool = True,
        direct_post: bool = False,
        user_id: Optional[int] = None,
    ) -> dict:
        """确认单据状态并在同一事务内按需自动生成关联记账凭证。"""
        async with get_write_db() as session:
            bill = (
                await session.execute(
                    select(ArApBill).where(and_(ArApBill.ledger_id == ledger_id, ArApBill.id == bill_id))
                )
            ).scalar_one_or_none()
            if bill is None:
                raise FileNotFoundError("应收/应付单不存在")
            if bill.status != "draft":
                raise PermissionError(f"单据当前状态为 '{bill.status}'，仅草稿单据可执行确认")

            cp = (
                await session.execute(select(Counterparty).where(Counterparty.id == bill.counterparty_id))
            ).scalar_one_or_none()
            if cp is None:
                raise FileNotFoundError("关联往来单位不存在")

            bill.status = "open"

            if auto_voucher and not bill.voucher_no:
                amount_yuan = round(bill.total_amount_fen / 100.0, 2)
                if bill.bill_type == "receivable":
                    ar_code, ar_name = await _resolve_account(
                        session, bill.ar_ap_subject_code, [("1122", "应收账款")]
                    )
                    rev_code, rev_name = await _resolve_account(
                        session, bill.subject_code, [("5001", "主营业务收入"), ("6001", "主营业务收入")]
                    )
                    entries = [
                        {
                            "account_code": ar_code,
                            "account_name": ar_name,
                            "debit": amount_yuan,
                            "credit": 0.0,
                            "summary": bill.summary or f"确认应收-{cp.name}",
                            "aux_type": "客户",
                            "aux_id": cp.aux_customer_id,
                            "aux_name": cp.name,
                        },
                        {
                            "account_code": rev_code,
                            "account_name": rev_name,
                            "debit": 0.0,
                            "credit": amount_yuan,
                            "summary": bill.summary or f"确认收入-{cp.name}",
                        },
                    ]
                else:
                    ap_code, ap_name = await _resolve_account(
                        session, bill.ar_ap_subject_code, [("2202", "应付账款")]
                    )
                    exp_code, exp_name = await _resolve_account(
                        session, bill.subject_code, [("5602", "管理费用"), ("6602", "管理费用"), ("5401", "主营业务成本")]
                    )
                    entries = [
                        {
                            "account_code": exp_code,
                            "account_name": exp_name,
                            "debit": amount_yuan,
                            "credit": 0.0,
                            "summary": bill.summary or f"确认费用-{cp.name}",
                        },
                        {
                            "account_code": ap_code,
                            "account_name": ap_name,
                            "debit": 0.0,
                            "credit": amount_yuan,
                            "summary": bill.summary or f"确认应付-{cp.name}",
                            "aux_type": "供应商",
                            "aux_id": cp.aux_supplier_id,
                            "aux_name": cp.name,
                        },
                    ]

                voucher = await _create_linked_voucher(
                    session,
                    ledger_id=ledger_id,
                    voucher_date=bill.bill_date,
                    description=f"[{bill.bill_no}] {bill.summary or cp.name}",
                    entries=entries,
                    status="posted" if direct_post else "draft",
                )
                bill.voucher_no = voucher.voucher_no

            await session.flush()
            await session.refresh(bill)
            return self._serialize_bill(bill, {cp.id: cp})

    async def settle_bill(
        self,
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
    ) -> dict:
        """校验核销金额上限后登记收付款核销记录并同步生成资金凭证。"""
        method = str(payment_method or "bank").strip().lower()
        if method not in VALID_PAY_METHODS:
            raise ValueError("结算方式须为 bank / cash / other")
        s_date = _parse_iso_date(settlement_date, "核销日期").isoformat()
        amt_fen = int(amount_fen or 0)
        if amt_fen <= 0:
            raise ValueError("核销金额必须大于 0")
        idem = str(idempotency_key).strip() if idempotency_key else None

        async with get_write_db() as session:
            # 幂等防重：同一 idempotency_key 直接返回已创建记录
            if idem:
                dup_stl = (
                    await session.execute(
                        select(ArApSettlement).where(
                            and_(
                                ArApSettlement.ledger_id == ledger_id,
                                ArApSettlement.idempotency_key == idem,
                            )
                        )
                    )
                ).scalar_one_or_none()
                if dup_stl is not None:
                    bill = (
                        await session.execute(select(ArApBill).where(ArApBill.id == dup_stl.bill_id))
                    ).scalar_one_or_none()
                    cp = (
                        await session.execute(select(Counterparty).where(Counterparty.id == dup_stl.counterparty_id))
                    ).scalar_one_or_none()
                    return {
                        "idempotent_replay": True,
                        "settlement": {
                            "id": dup_stl.id,
                            "settlement_no": dup_stl.settlement_no,
                            "bill_id": dup_stl.bill_id,
                            "settlement_date": dup_stl.settlement_date,
                            "amount_fen": dup_stl.amount_fen,
                            "payment_method": dup_stl.payment_method,
                            "voucher_no": dup_stl.voucher_no,
                        },
                        "bill": self._serialize_bill(bill, {cp.id: cp} if cp else {}) if bill else None,
                    }

            bill = (
                await session.execute(
                    select(ArApBill).where(and_(ArApBill.ledger_id == ledger_id, ArApBill.id == bill_id))
                )
            ).scalar_one_or_none()
            if bill is None:
                raise FileNotFoundError("应收/应付单不存在")
            if bill.status not in ("open", "partial"):
                raise PermissionError(f"单据当前状态为 '{bill.status}'，仅待核销或部分核销状态可收付款")
            if amt_fen > bill.remaining_amount_fen:
                raise ValueError(
                    f"核销金额 ¥{amt_fen/100:,.2f} 超出未核销余额 ¥{bill.remaining_amount_fen/100:,.2f}"
                )

            cp = (
                await session.execute(select(Counterparty).where(Counterparty.id == bill.counterparty_id))
            ).scalar_one_or_none()

            stl_no = await self._next_settlement_no(session, ledger_id, s_date)
            voucher_no = None

            if auto_voucher:
                amount_yuan = round(amt_fen / 100.0, 2)
                cash_pref = "1001" if method == "cash" else "1002"
                cash_code, cash_name = await _resolve_account(
                    session, cash_pref, [("1002", "银行存款"), ("1001", "库存现金")]
                )
                if bill.bill_type == "receivable":
                    ar_code, ar_name = await _resolve_account(
                        session, bill.ar_ap_subject_code, [("1122", "应收账款")]
                    )
                    entries = [
                        {
                            "account_code": cash_code,
                            "account_name": cash_name,
                            "debit": amount_yuan,
                            "credit": 0.0,
                            "summary": f"收款核销-{cp.name if cp else ''}",
                        },
                        {
                            "account_code": ar_code,
                            "account_name": ar_name,
                            "debit": 0.0,
                            "credit": amount_yuan,
                            "summary": f"核销应收 {bill.bill_no}",
                            "aux_type": "客户",
                            "aux_id": cp.aux_customer_id if cp else None,
                            "aux_name": cp.name if cp else "",
                        },
                    ]
                else:
                    ap_code, ap_name = await _resolve_account(
                        session, bill.ar_ap_subject_code, [("2202", "应付账款")]
                    )
                    entries = [
                        {
                            "account_code": ap_code,
                            "account_name": ap_name,
                            "debit": amount_yuan,
                            "credit": 0.0,
                            "summary": f"核销应付 {bill.bill_no}",
                            "aux_type": "供应商",
                            "aux_id": cp.aux_supplier_id if cp else None,
                            "aux_name": cp.name if cp else "",
                        },
                        {
                            "account_code": cash_code,
                            "account_name": cash_name,
                            "debit": 0.0,
                            "credit": amount_yuan,
                            "summary": f"付款核销-{cp.name if cp else ''}",
                        },
                    ]
                voucher = await _create_linked_voucher(
                    session,
                    ledger_id=ledger_id,
                    voucher_date=s_date,
                    description=f"[{stl_no}] {'收款' if bill.bill_type == 'receivable' else '付款'}核销 {bill.bill_no}",
                    entries=entries,
                    status="posted" if direct_post else "draft",
                )
                voucher_no = voucher.voucher_no

            stl = ArApSettlement(
                ledger_id=ledger_id,
                settlement_no=stl_no,
                bill_id=bill.id,
                counterparty_id=bill.counterparty_id,
                settlement_date=s_date,
                amount_fen=amt_fen,
                payment_method=method,
                bank_account_id=int(bank_account_id) if bank_account_id else None,
                voucher_no=voucher_no,
                idempotency_key=idem,
                remark=(remark or "").strip(),
                created_by=user_id,
            )
            session.add(stl)

            bill.settled_amount_fen += amt_fen
            bill.remaining_amount_fen = max(0, bill.total_amount_fen - bill.settled_amount_fen)
            bill.status = "settled" if bill.remaining_amount_fen == 0 else "partial"

            await session.flush()
            await session.refresh(stl)
            await session.refresh(bill)
            return {
                "idempotent_replay": False,
                "settlement": {
                    "id": stl.id,
                    "settlement_no": stl.settlement_no,
                    "bill_id": stl.bill_id,
                    "settlement_date": stl.settlement_date,
                    "amount_fen": stl.amount_fen,
                    "payment_method": stl.payment_method,
                    "voucher_no": stl.voucher_no,
                },
                "bill": self._serialize_bill(bill, {cp.id: cp} if cp else {}),
            }

    async def void_bill(self, ledger_id: int, bill_id: int) -> dict:
        """在串行写事务内校验未发生核销后将单据标记为作废状态。"""
        async with get_write_db() as session:
            bill = (
                await session.execute(
                    select(ArApBill).where(and_(ArApBill.ledger_id == ledger_id, ArApBill.id == bill_id))
                )
            ).scalar_one_or_none()
            if bill is None:
                raise FileNotFoundError("应收/应付单不存在")
            if bill.settled_amount_fen > 0:
                raise PermissionError("已存在核销记录的单据不可作废")
            if bill.status == "void":
                raise ValueError("单据已处于作废状态")
            bill.status = "void"
            bill.remaining_amount_fen = 0
            await session.flush()
            cp = (
                await session.execute(select(Counterparty).where(Counterparty.id == bill.counterparty_id))
            ).scalar_one_or_none()
            return self._serialize_bill(bill, {cp.id: cp} if cp else {})

    async def set_portal_visibility(self, ledger_id: int, bill_id: int, visible: bool) -> dict:
        """更新单笔应收/应付单据对客户自助门户的可见性开关。"""
        async with get_db() as session:
            bill = (
                await session.execute(
                    select(ArApBill).where(and_(ArApBill.ledger_id == ledger_id, ArApBill.id == int(bill_id)))
                )
            ).scalar_one_or_none()
            if bill is None:
                raise FileNotFoundError("应收/应付单不存在")
            bill.portal_visible = 1 if visible else 0
            await session.flush()
            cp = (
                await session.execute(select(Counterparty).where(Counterparty.id == bill.counterparty_id))
            ).scalar_one_or_none()
            return self._serialize_bill(bill, {cp.id: cp} if cp else {})

    async def get_aging_report(
        self,
        ledger_id: int,
        bill_type: str = "receivable",
        as_of_date: Optional[str] = None,
    ) -> dict:
        """按六档账龄区间统计未清应收/应付余额与超授信预警。"""
        if bill_type not in VALID_BILL_TYPES:
            raise ValueError("账龄类型须为 receivable 或 payable")
        ref_date = _parse_iso_date(as_of_date, "截止日期") if as_of_date else date.today()

        async with get_read_db() as session:
            bill_rows = (
                await session.execute(
                    select(
                        ArApBill.counterparty_id,
                        ArApBill.due_date,
                        ArApBill.remaining_amount_fen,
                    ).where(
                        and_(
                            ArApBill.ledger_id == ledger_id,
                            ArApBill.bill_type == bill_type,
                            ArApBill.status.in_(["open", "partial"]),
                            ArApBill.remaining_amount_fen > 0,
                        )
                    )
                )
            ).all()
            cp_ids = {r[0] for r in bill_rows}
            cp_rows = (
                (
                    await session.execute(
                        select(
                            Counterparty.id,
                            Counterparty.code,
                            Counterparty.name,
                            Counterparty.credit_limit_fen,
                        ).where(Counterparty.id.in_(cp_ids))
                    )
                ).all()
                if cp_ids else []
            )
            cp_map = {cid: (code, name, credit_lim) for cid, code, name, credit_lim in cp_rows}
            due_cache: dict[str, date] = {}

            buckets_by_cp: dict[int, dict] = {}
            for cp_id, due_str, rem_raw in bill_rows:
                cp_code, cp_name, cp_credit = cp_map.get(cp_id, ("", "", 0))
                row = buckets_by_cp.setdefault(
                    cp_id,
                    {
                        "counterparty_id": cp_id,
                        "counterparty_code": cp_code,
                        "counterparty_name": cp_name,
                        "credit_limit_fen": cp_credit,
                        "bill_count": 0,
                        "not_due_fen": 0,
                        "d1_30_fen": 0,
                        "d31_60_fen": 0,
                        "d61_90_fen": 0,
                        "d91_180_fen": 0,
                        "d180_plus_fen": 0,
                        "overdue_fen": 0,
                        "total_remaining_fen": 0,
                        "over_credit": False,
                    },
                )
                due = due_cache.get(due_str)
                if due is None:
                    due = _parse_iso_date(due_str, "到期日")
                    due_cache[due_str] = due
                overdue_days = (ref_date - due).days
                rem = int(rem_raw or 0)
                row["bill_count"] += 1
                row["total_remaining_fen"] += rem
                if overdue_days <= 0:
                    row["not_due_fen"] += rem
                else:
                    row["overdue_fen"] += rem
                    if overdue_days <= 30:
                        row["d1_30_fen"] += rem
                    elif overdue_days <= 60:
                        row["d31_60_fen"] += rem
                    elif overdue_days <= 90:
                        row["d61_90_fen"] += rem
                    elif overdue_days <= 180:
                        row["d91_180_fen"] += rem
                    else:
                        row["d180_plus_fen"] += rem

            rows = sorted(buckets_by_cp.values(), key=lambda r: r["total_remaining_fen"], reverse=True)
            for r in rows:
                r["over_credit"] = bool(r["credit_limit_fen"] > 0 and r["total_remaining_fen"] > r["credit_limit_fen"])

            total_rem = sum(r["total_remaining_fen"] for r in rows)
            total_overdue = sum(r["overdue_fen"] for r in rows)
            over_credit_count = sum(1 for r in rows if r["over_credit"])
            return {
                "as_of_date": ref_date.isoformat(),
                "bill_type": bill_type,
                "summary": {
                    "counterparty_count": len(rows),
                    "total_remaining_fen": total_rem,
                    "not_due_fen": sum(r["not_due_fen"] for r in rows),
                    "overdue_fen": total_overdue,
                    "overdue_ratio": round((total_overdue / total_rem * 100.0), 2) if total_rem > 0 else 0.0,
                    "over_credit_count": over_credit_count,
                },
                "rows": rows,
            }

    async def get_statement(
        self,
        ledger_id: int,
        counterparty_id: int,
        bill_type: str = "receivable",
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> dict:
        """按日期区间汇总指定往来单位的期初、本期发生与期末对账明细。"""
        if bill_type not in VALID_BILL_TYPES:
            raise ValueError("对账类型须为 receivable 或 payable")
        today = date.today()
        s_date = _parse_iso_date(start_date, "开始日期").isoformat() if start_date else today.replace(day=1).isoformat()
        e_date = _parse_iso_date(end_date, "结束日期").isoformat() if end_date else today.isoformat()
        if s_date > e_date:
            raise ValueError("开始日期不能晚于结束日期")

        async with get_read_db() as session:
            cp = (
                await session.execute(
                    select(Counterparty).where(
                        and_(Counterparty.ledger_id == ledger_id, Counterparty.id == int(counterparty_id))
                    )
                )
            ).scalar_one_or_none()
            if cp is None:
                raise FileNotFoundError("往来单位不存在")

            bills = (
                await session.execute(
                    select(ArApBill).where(
                        and_(
                            ArApBill.ledger_id == ledger_id,
                            ArApBill.counterparty_id == cp.id,
                            ArApBill.bill_type == bill_type,
                            ArApBill.status.in_(["open", "partial", "settled"]),
                        )
                    )
                )
            ).scalars().all()
            bill_ids = [b.id for b in bills]
            stls = (
                (
                    await session.execute(
                        select(ArApSettlement).where(ArApSettlement.bill_id.in_(bill_ids))
                    )
                ).scalars().all()
                if bill_ids else []
            )
            bill_map = {b.id: b for b in bills}

            opening_billed = sum(b.total_amount_fen for b in bills if b.bill_date < s_date)
            opening_settled = sum(s.amount_fen for s in stls if s.settlement_date < s_date)
            opening_balance_fen = opening_billed - opening_settled

            events = []
            for b in bills:
                if s_date <= b.bill_date <= e_date:
                    events.append({
                        "date": b.bill_date,
                        "sort_rank": 0,
                        "event_id": b.id,
                        "doc_type": "应收单" if bill_type == "receivable" else "应付单",
                        "doc_no": b.bill_no,
                        "contract_no": b.contract_no or "",
                        "summary": b.summary or "",
                        "voucher_no": b.voucher_no or "",
                        "billed_fen": b.total_amount_fen,
                        "settled_fen": 0,
                    })
            for s in stls:
                if s_date <= s.settlement_date <= e_date:
                    pb = bill_map.get(s.bill_id)
                    events.append({
                        "date": s.settlement_date,
                        "sort_rank": 1,
                        "event_id": s.id,
                        "doc_type": "收款核销" if bill_type == "receivable" else "付款核销",
                        "doc_no": s.settlement_no,
                        "contract_no": pb.contract_no if pb else "",
                        "summary": s.remark or f"核销 {pb.bill_no if pb else ''}",
                        "voucher_no": s.voucher_no or "",
                        "billed_fen": 0,
                        "settled_fen": s.amount_fen,
                    })

            events.sort(key=lambda x: (x["date"], x["sort_rank"], x["event_id"]))
            running = opening_balance_fen
            lines = []
            for ev in events:
                running = running + ev["billed_fen"] - ev["settled_fen"]
                lines.append({
                    "date": ev["date"],
                    "doc_type": ev["doc_type"],
                    "doc_no": ev["doc_no"],
                    "contract_no": ev["contract_no"],
                    "summary": ev["summary"],
                    "voucher_no": ev["voucher_no"],
                    "billed_fen": ev["billed_fen"],
                    "settled_fen": ev["settled_fen"],
                    "balance_fen": running,
                })

            period_billed = sum(l["billed_fen"] for l in lines)
            period_settled = sum(l["settled_fen"] for l in lines)
            return {
                "counterparty": {
                    "id": cp.id,
                    "code": cp.code,
                    "name": cp.name,
                    "tax_no": cp.tax_no or "",
                    "contact_name": cp.contact_name or "",
                    "contact_phone": cp.contact_phone or "",
                    "credit_limit_fen": cp.credit_limit_fen,
                    "payment_term_days": cp.payment_term_days,
                },
                "bill_type": bill_type,
                "start_date": s_date,
                "end_date": e_date,
                "opening_balance_fen": opening_balance_fen,
                "period_billed_fen": period_billed,
                "period_settled_fen": period_settled,
                "closing_balance_fen": running,
                "lines": lines,
            }
