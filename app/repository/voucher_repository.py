"""记账凭证仓储 — 管理记账凭证、借贷分录、附件及审核过账流转。"""
import math
import re
from sqlalchemy import select, and_, or_, func, update, text
from app.models.voucher import Voucher, JournalEntry
from app.models.voucher_workflow import VoucherWorkflow
from app.models.voucher_template import VoucherTemplate
from app.models.scheduled_voucher import ScheduledVoucher
from app.models.invoice import InvoiceVoucher
from app.models.base import get_db as _default_get_db, get_db, get_read_db, get_write_db
from .base import BaseRepository

_CLOSING_VNO_RE = re.compile(r"^(?:PZ-\d{6}-CLOSE|JZ\d{12})$")
_DATE_YM_RE = re.compile(r"^(\d{4})-(\d{1,2})")


async def next_voucher_no_in_session(session, ledger_id: int) -> str:
    """在当前写事务内基于最大序号 + 1 原子生成全局唯一的连续记账凭证号（防删号/跳号碰撞）。"""
    lid = int(ledger_id)
    prefix = f"PZ{lid:02d}"
    stmt = select(Voucher.voucher_no).where(Voucher.voucher_no.like(f"{prefix}%"))
    res = await session.execute(stmt)
    existing: set[str] = set()
    max_seq = 0
    prefix_len = len(prefix)
    for vno in res.scalars().all():
        if not vno:
            continue
        vno_s = str(vno)
        existing.add(vno_s)
        tail = vno_s[prefix_len:]
        if tail.isdigit():
            max_seq = max(max_seq, int(tail))
    seq = max_seq + 1
    candidate = f"{prefix}{seq:06d}"
    while candidate in existing:
        seq += 1
        candidate = f"{prefix}{seq:06d}"
    return candidate


def _extract_year_month(date_str: str) -> tuple[int, int] | None:
    """从 YYYY-MM-DD 日期字符串提取 `(year, month)` 整型元组。"""
    m = _DATE_YM_RE.match(str(date_str or "").strip())
    if not m:
        return None
    yr, mn = int(m.group(1)), int(m.group(2))
    if not (1 <= mn <= 12):
        return None
    return yr, mn


async def _is_period_closed_in_session(session, ledger_id: int, date_str: str) -> tuple[bool, str]:
    """在当前写事务会话内原子校验目标账套及日期所属会计期间是否已结账。"""
    ym = _extract_year_month(date_str)
    if ym is None:
        return False, ""
    year, month = ym
    period_str = f"{year:04d}-{month:02d}"
    month_start = f"{period_str}-01"
    month_end = f"{period_str}-31"
    close_vno = f"PZ-{year:04d}{month:02d}-CLOSE"

    ce_row = (
        await session.execute(
            text(
                "SELECT 1 FROM closing_entries "
                "WHERE ledger_id = :lid AND period = :period AND status = 'completed' "
                "LIMIT 1"
            ),
            {"lid": int(ledger_id), "period": period_str},
        )
    ).fetchone()
    if ce_row is not None:
        return True, period_str

    v_row = (
        await session.execute(
            text(
                "SELECT 1 FROM vouchers "
                "WHERE ledger_id = :lid AND status = 'posted' "
                "AND (voucher_no = :cvno OR (date >= :mstart AND date <= :mend "
                "     AND (description LIKE :pat1 OR description LIKE :pat2))) "
                "LIMIT 1"
            ),
            {
                "lid": int(ledger_id),
                "cvno": close_vno,
                "mstart": month_start,
                "mend": month_end,
                "pat1": f"%结转{year}年{month}月损益%",
                "pat2": f"%结转{year}年{month:02d}月损益%",
            },
        )
    ).fetchone()
    return (v_row is not None), period_str


async def _is_closing_voucher_in_session(session, voucher: Voucher) -> bool:
    """判断凭证是否为系统期末损益结转凭证（严格匹配编号/摘要/结账关联表）。"""
    vno = str(voucher.voucher_no or "").strip()
    desc = str(voucher.description or "")
    if _CLOSING_VNO_RE.match(vno):
        return True
    if "结转" in desc and "损益" in desc:
        return True
    ce_row = (
        await session.execute(
            text(
                "SELECT 1 FROM closing_entries "
                "WHERE ledger_id = :lid AND voucher_id = :vid AND status = 'completed' "
                "LIMIT 1"
            ),
            {"lid": int(voucher.ledger_id), "vid": int(voucher.id)},
        )
    ).fetchone()
    return ce_row is not None


def _read_db():
    """优先使用无提交只读会话；若单元测试重写了模块级 get_db 则自动兼容回退。"""
    return get_read_db() if get_db is _default_get_db else get_db()


def _date_bounds(year: int | None, month: int | None) -> tuple[str | None, str | None]:
    """将年月参数转换为可命中日期索引的范围边界 `(start_date, end_date)`。"""
    if year is None:
        return None, None
    yr = int(year)
    if month is not None:
        mn = int(month)
        return f"{yr:04d}-{mn:02d}-01", f"{yr:04d}-{mn:02d}-31"
    return f"{yr:04d}-01-01", f"{yr:04d}-12-31"

_MAX_VOUCHER_AMOUNT = 1e12  # 单笔金额上限 1 万亿，防止精度溢出与非有限值落库


def _parse_finite_amount(raw, field_name: str = "金额") -> float:
    """解析并校验凭证分录金额为有限非负数值，阻断 NaN/Inf 与超大数溢出。"""
    if isinstance(raw, bool):
        raise ValueError(f"{field_name}不能为布尔值")
    try:
        val = float(0.0 if raw is None else raw)
    except OverflowError as exc:
        raise ValueError(f"{field_name}超出允许范围") from exc
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name}必须是有效数字") from exc
    if not math.isfinite(val):
        raise ValueError(f"{field_name}不能为 NaN 或 Infinity")
    if val < 0:
        raise ValueError(f"{field_name}不能为负数")
    if val > _MAX_VOUCHER_AMOUNT:
        raise ValueError(f"{field_name}超出允许范围")
    return round(val, 2)


class VoucherRepository(BaseRepository):
    """记账凭证、会计分录与辅助核算数据访问仓储。"""
    model = Voucher

    async def count(self, ledger_id: int, **filters):
        """按条件统计指定账套下的记账凭证数量（只读会话 + 范围日期索引）。"""
        async with _read_db() as session:
            stmt = select(func.count(Voucher.id)).where(Voucher.ledger_id == ledger_id)
            if filters.get("status"):
                stmt = stmt.where(Voucher.status == filters["status"])
            if filters.get("year") is not None:
                start_d, end_d = _date_bounds(filters.get("year"), filters.get("month"))
                stmt = stmt.where(Voucher.date >= start_d, Voucher.date <= end_d)
            result = await session.execute(stmt)
            return result.scalar() or 0

    async def get_by_no(self, ledger_id: int, voucher_no: str):
        """按账套 ID 与凭证号查询单张凭证主表记录。"""
        async with _read_db() as session:
            stmt = select(Voucher).where(
                and_(Voucher.ledger_id == ledger_id, Voucher.voucher_no == voucher_no)
            )
            result = await session.execute(stmt)
            return result.scalar_one_or_none()

    async def get_with_entries(self, ledger_id: int, voucher_no: str):
        """按凭证号联表查询凭证主表及其全部借贷分录明细。"""
        async with _read_db() as session:
            stmt = select(Voucher).where(
                and_(Voucher.ledger_id == ledger_id, Voucher.voucher_no == voucher_no)
            )
            result = await session.execute(stmt)
            voucher = result.scalar_one_or_none()
            if voucher:
                await session.refresh(voucher, ["journal_entries"])
            return voucher

    async def get_detail_dict(self, ledger_id: int, voucher_no: str):
        """以只读 Core 投影单会话查询凭证主表及其全部分录明细字典。"""
        v_tbl = Voucher.__table__
        je_tbl = JournalEntry.__table__
        async with _read_db() as session:
            v_row = (
                await session.execute(
                    select(v_tbl).where(
                        and_(v_tbl.c.ledger_id == ledger_id, v_tbl.c.voucher_no == voucher_no)
                    )
                )
            ).mappings().first()
            if v_row is None:
                return None
            v_dict = dict(v_row)
            entries = (
                await session.execute(
                    select(je_tbl)
                    .where(and_(je_tbl.c.ledger_id == ledger_id, je_tbl.c.voucher_id == v_dict["id"]))
                    .order_by(je_tbl.c.id.asc())
                )
            ).mappings().all()
            v_dict["entries"] = [dict(e) for e in entries]
            return v_dict

    async def get_all(self, ledger_id: int, year: int = None, month: int = None, status: str = None, limit: int = 100):
        """按账套、年月与状态分页查询记账凭证 ORM 列表（范围日期索引）。"""
        async with _read_db() as session:
            stmt = select(Voucher).where(Voucher.ledger_id == ledger_id)
            if year is not None:
                start_d, end_d = _date_bounds(year, month)
                stmt = stmt.where(Voucher.date >= start_d, Voucher.date <= end_d)
            if status:
                stmt = stmt.where(Voucher.status == status)
            stmt = stmt.order_by(Voucher.date.desc(), Voucher.voucher_no.desc()).limit(limit)
            result = await session.execute(stmt)
            return result.scalars().all()

    async def get_all_dicts(self, ledger_id: int, year: int = None, month: int = None, status: str = None, limit: int = 100) -> list[dict]:
        """以只读 Core 投影分页查询记账凭证字典列表，跳过 ORM 对象实例化与 to_dict 转换。"""
        tbl = Voucher.__table__
        async with _read_db() as session:
            stmt = select(tbl).where(tbl.c.ledger_id == ledger_id)
            if year is not None:
                start_d, end_d = _date_bounds(year, month)
                stmt = stmt.where(tbl.c.date >= start_d, tbl.c.date <= end_d)
            if status:
                stmt = stmt.where(tbl.c.status == status)
            stmt = stmt.order_by(tbl.c.date.desc(), tbl.c.voucher_no.desc()).limit(limit)
            res = await session.execute(stmt)
            return [dict(r) for r in res.mappings().all()]

    async def create_with_entries(
        self,
        ledger_id: int,
        date: str,
        description: str,
        entries: list,
        status: str = "draft",
        voucher_no: str = None,
        user_id: int = None,
        operator_name: str = None,
    ):
        """在原子事务内校验借贷平衡后创建凭证主表与分录明细（同时记录制单人 `created_by`）。"""
        if not entries or len(entries) < 2:
            raise ValueError("凭证至少需要两条分录")
        normalized_entries = []
        total_debit_cents = 0
        total_credit_cents = 0
        for idx, e in enumerate(entries, 1):
            d_val = _parse_finite_amount(e.get("debit", 0), f"第 {idx} 行借方金额")
            c_val = _parse_finite_amount(e.get("credit", 0), f"第 {idx} 行贷方金额")
            if d_val > 0 and c_val > 0:
                raise ValueError(f"第 {idx} 行不能同时填写借方和贷方金额")
            total_debit_cents += int(round(d_val * 100))
            total_credit_cents += int(round(c_val * 100))
            normalized_entries.append({
                "account_code": str(e["account_code"]).strip(),
                "account_name": str(e.get("account_name") or ""),
                "debit": d_val,
                "credit": c_val,
                "summary": e.get("summary", ""),
            })
        total_debit = round(total_debit_cents / 100.0, 2)
        total_credit = round(total_credit_cents / 100.0, 2)
        if total_debit_cents <= 0 or total_credit_cents <= 0:
            raise ValueError("凭证借贷金额合计必须大于 0")
        if abs(total_debit_cents - total_credit_cents) > 1:
            raise ValueError(f"借贷不平衡：借方 {total_debit:.2f} ≠ 贷方 {total_credit:.2f}")

        async with get_write_db() as session:
            # 原子校验目标会计期间未结账，杜绝向已结账期间补录或过账凭证
            closed, period_str = await _is_period_closed_in_session(session, ledger_id, date)
            if closed:
                raise PermissionError(f"会计期间 {period_str} 已结账，禁止新增凭证，请先执行反结账")

            # Generate voucher number if not provided
            if not voucher_no:
                voucher_no = await self._generate_voucher_no(session, ledger_id, date)

            voucher = Voucher(
                ledger_id=ledger_id,
                voucher_no=voucher_no,
                date=date,
                description=description,
                total_debit=total_debit,
                total_credit=total_credit,
                status=status,
                accountant=str(operator_name or "").strip(),
                created_by=int(user_id) if user_id not in (None, "") else None,
            )
            session.add(voucher)
            await session.flush()

            for entry_data in normalized_entries:
                entry = JournalEntry(
                    ledger_id=ledger_id,
                    voucher_id=voucher.id,
                    account_code=entry_data["account_code"],
                    account_name=entry_data["account_name"],
                    debit=entry_data["debit"],
                    credit=entry_data["credit"],
                    summary=entry_data["summary"],
                )
                session.add(entry)

            await session.flush()
            await session.refresh(voucher)
            return voucher

    async def _generate_voucher_no(self, session, ledger_id: int, date: str) -> str:
        """在当前事务内基于最大序号 + 1 生成指定账套的下一个全局唯一凭证号。"""
        return await next_voucher_no_in_session(session, ledger_id)

    async def update(
        self,
        voucher_no: str,
        date: str = None,
        description: str = None,
        entries: list = None,
        ledger_id: int = None,
        require_editable: bool = False,
        owner_user_id: int = None,
    ):
        """在校验未过账、期间未结账及可选制单人归属后更新凭证主表及全部借贷分录。"""
        normalized_entries = None
        total_debit = None
        total_credit = None
        if entries is not None:
            normalized_entries = []
            d_cents = 0
            c_cents = 0
            for idx, e in enumerate(entries, 1):
                d_val = _parse_finite_amount(e.get("debit", 0), f"第 {idx} 行借方金额")
                c_val = _parse_finite_amount(e.get("credit", 0), f"第 {idx} 行贷方金额")
                if d_val > 0 and c_val > 0:
                    raise ValueError(f"第 {idx} 行不能同时填写借方和贷方金额")
                d_cents += int(round(d_val * 100))
                c_cents += int(round(c_val * 100))
                normalized_entries.append({
                    "account_code": str(e["account_code"]).strip(),
                    "account_name": str(e.get("account_name") or ""),
                    "debit": d_val,
                    "credit": c_val,
                    "summary": e.get("summary", ""),
                })
            if d_cents <= 0 or c_cents <= 0:
                raise ValueError("凭证借贷金额合计必须大于 0")
            if abs(d_cents - c_cents) > 1:
                raise ValueError(f"借贷不平衡：借方 {d_cents/100:.2f} ≠ 贷方 {c_cents/100:.2f}")
            total_debit = round(d_cents / 100.0, 2)
            total_credit = round(c_cents / 100.0, 2)

        async with get_write_db() as session:
            stmt = select(Voucher).where(Voucher.voucher_no == voucher_no)
            if ledger_id is not None:
                stmt = stmt.where(Voucher.ledger_id == ledger_id)
            result = await session.execute(stmt)
            voucher = result.scalar_one_or_none()
            if voucher:
                if await _is_closing_voucher_in_session(session, voucher):
                    raise PermissionError(f"凭证 {voucher.voucher_no} 为期末损益结转凭证，禁止直接修改，请前往「期末结账」执行反结账")
                old_closed, old_period = await _is_period_closed_in_session(session, voucher.ledger_id, voucher.date)
                if old_closed:
                    raise PermissionError(f"会计期间 {old_period} 已结账，禁止修改凭证，请先执行反结账")
                if date is not None:
                    new_closed, new_period = await _is_period_closed_in_session(session, voucher.ledger_id, date)
                    if new_closed:
                        raise PermissionError(f"目标会计期间 {new_period} 已结账，禁止将凭证移入已结账期间，请先执行反结账")
                if require_editable and voucher.status not in ("draft", "rejected"):
                    raise PermissionError(f"凭证当前状态为 '{voucher.status}'，只有草稿或已驳回状态的凭证才能修改")
                if owner_user_id is not None and voucher.created_by is not None and int(voucher.created_by) != int(owner_user_id):
                    raise PermissionError("当前角色仅可修改本人制单的草稿凭证")
                if date is not None:
                    voucher.date = date
                if description is not None:
                    voucher.description = description
                if normalized_entries is not None:
                    await session.refresh(voucher, ["journal_entries"])
                    for old_entry in list(voucher.journal_entries):
                        await session.delete(old_entry)
                    for entry_data in normalized_entries:
                        entry = JournalEntry(
                            ledger_id=voucher.ledger_id,
                            voucher_id=voucher.id,
                            account_code=entry_data["account_code"],
                            account_name=entry_data["account_name"],
                            debit=entry_data["debit"],
                            credit=entry_data["credit"],
                            summary=entry_data["summary"],
                        )
                        session.add(entry)
                    voucher.total_debit = total_debit
                    voucher.total_credit = total_credit
            return voucher

    async def delete(
        self,
        voucher_no: str,
        ledger_id: int = None,
        only_draft: bool = False,
        owner_user_id: int = None,
    ) -> bool:
        """删除未过账草稿凭证及其关联分录明细（支持可选制单人本人校验）。"""
        async with get_write_db() as session:
            stmt = select(Voucher).where(Voucher.voucher_no == voucher_no)
            if ledger_id is not None:
                stmt = stmt.where(Voucher.ledger_id == ledger_id)
            result = await session.execute(stmt)
            voucher = result.scalar_one_or_none()
            if voucher:
                if await _is_closing_voucher_in_session(session, voucher):
                    raise PermissionError(f"凭证 {voucher.voucher_no} 为期末损益结转凭证，禁止直接删除，请前往「期末结账」执行反结账")
                closed, period_str = await _is_period_closed_in_session(session, voucher.ledger_id, voucher.date)
                if closed:
                    raise PermissionError(f"会计期间 {period_str} 已结账，禁止删除凭证，请先执行反结账")
                if only_draft and voucher.status != "draft":
                    raise PermissionError(f"凭证当前状态为 '{voucher.status}'，只有草稿状态的凭证才能删除")
                if owner_user_id is not None and voucher.created_by is not None and int(voucher.created_by) != int(owner_user_id):
                    raise PermissionError("当前角色仅可删除本人制单的草稿凭证")
                await session.delete(voucher)
                return True
            return False

    async def search(self, ledger_id: int, keyword: str = None, **kwargs):
        """按摘要与凭证号关键词及可选字段等值条件检索记账凭证（按日期倒序最多返回 50 条）。"""
        async with _read_db() as session:
            stmt = select(Voucher).where(Voucher.ledger_id == ledger_id)
            if keyword:
                stmt = stmt.where(
                    or_(
                        Voucher.description.contains(keyword),
                        Voucher.voucher_no.contains(keyword),
                    )
                )
            for k, v in kwargs.items():
                if hasattr(Voucher, k) and v is not None:
                    stmt = stmt.where(getattr(Voucher, k) == v)
            stmt = stmt.order_by(Voucher.date.desc()).limit(50)
            result = await session.execute(stmt)
            return result.scalars().all()

    # -- Workflow operations --

    async def add_workflow(self, voucher_id: int, ledger_id: int, action: str, to_status: str, from_status: str = None, user_id: int = None, comment: str = ""):
        """向凭证审批流历史表追加一条审核/驳回/过账轨迹记录。"""
        async with get_db() as session:
            wf = VoucherWorkflow(
                voucher_id=voucher_id,
                ledger_id=ledger_id,
                action=action,
                from_status=from_status,
                to_status=to_status,
                user_id=user_id,
                comment=comment,
            )
            session.add(wf)
            await session.flush()
            return wf

    async def transition_status(
        self,
        voucher_no: str,
        new_status: str,
        expected_statuses=None,
        ledger_id: int = None,
        user_id: int = None,
        action: str = None,
        comment: str = "",
        auto_approve_from=None,
        mismatch_message: str = "凭证当前状态为 '{status}'，无法执行该操作",
        enforce_sod_actor_id: int = None,
        allow_self_approval: bool = False,
    ):
        """单事务条件原子状态流转（CAS + 制单≠审核内控校验 + 同事务写工作流日志），杜绝并发重复过账/冲销/审核。"""
        async with get_write_db() as session:
            stmt = select(Voucher).where(Voucher.voucher_no == voucher_no)
            if ledger_id is not None:
                stmt = stmt.where(Voucher.ledger_id == ledger_id)
            result = await session.execute(stmt)
            voucher = result.scalar_one_or_none()
            if voucher is None:
                raise FileNotFoundError(f"凭证 {voucher_no} 不存在")

            if await _is_closing_voucher_in_session(session, voucher):
                raise PermissionError(
                    f"凭证 {voucher.voucher_no} 为期末损益结转凭证，禁止直接执行该操作，请前往「期末结账」执行反结账"
                )
            closed, period_str = await _is_period_closed_in_session(session, voucher.ledger_id, voucher.date)
            if closed:
                raise PermissionError(
                    f"会计期间 {period_str} 已结账，禁止对已结账期间凭证执行状态变更或冲销，请先执行反结账"
                )

            # 制单≠审核内控红线校验（非 admin 且账套未开启「小微单人自审模式」时强拦截）
            if enforce_sod_actor_id is not None and not allow_self_approval:
                maker_id = getattr(voucher, "created_by", None)
                if maker_id is None:
                    maker_wf = (
                        await session.execute(
                            select(VoucherWorkflow.user_id)
                            .where(
                                VoucherWorkflow.voucher_id == voucher.id,
                                VoucherWorkflow.action.in_(("create", "submit")),
                                VoucherWorkflow.user_id.isnot(None),
                            )
                            .order_by(VoucherWorkflow.id.asc())
                            .limit(1)
                        )
                    ).scalar_one_or_none()
                    maker_id = maker_wf
                if maker_id is not None and int(maker_id) == int(enforce_sod_actor_id):
                    raise PermissionError(
                        "内控红线拦截：制单人与审核/过账人不能为同一人；如需小微单人操作，请由老板在「系统设置 → 账套与企业」开启「小微单人自审模式」"
                    )

            old_status = voucher.status
            if expected_statuses is not None and old_status not in expected_statuses:
                raise PermissionError(mismatch_message.format(status=old_status))

            upd_res = await session.execute(
                update(Voucher)
                .where(Voucher.id == voucher.id)
                .where(Voucher.status == old_status)
                .values(status=new_status)
            )
            if int(getattr(upd_res, "rowcount", 0) or 0) != 1:
                raise PermissionError("凭证状态已由并发操作变更，请刷新后重试")

            voucher.status = new_status
            if auto_approve_from and old_status in auto_approve_from:
                session.add(
                    VoucherWorkflow(
                        voucher_id=voucher.id,
                        ledger_id=voucher.ledger_id,
                        action="approve",
                        from_status=old_status,
                        to_status="approved",
                        user_id=user_id,
                        comment="直接过账自动审核",
                    )
                )
                post_from = "approved"
            else:
                post_from = old_status

            if action:
                session.add(
                    VoucherWorkflow(
                        voucher_id=voucher.id,
                        ledger_id=voucher.ledger_id,
                        action=action,
                        from_status=post_from,
                        to_status=new_status,
                        user_id=user_id,
                        comment=comment,
                    )
                )
            await session.flush()
            return voucher

    async def update_status(self, voucher_no: str, new_status: str, user_id: int = None, action: str = None, comment: str = "", ledger_id: int = None, expected_statuses=None):
        """以原子条件更新凭证流转状态（草稿/审核/过账/冲销）。"""
        try:
            return await self.transition_status(
                voucher_no=voucher_no,
                new_status=new_status,
                expected_statuses=expected_statuses,
                ledger_id=ledger_id,
                user_id=user_id,
                action=action,
                comment=comment,
            )
        except FileNotFoundError:
            return None

    async def get_entries(self, voucher_id: int):
        """按凭证 ID 查询对应的全部分录明细列表。"""
        async with _read_db() as session:
            stmt = select(JournalEntry).where(JournalEntry.voucher_id == voucher_id)
            result = await session.execute(stmt)
            return result.scalars().all()

    async def get_workflow_history(self, voucher_id: int):
        """获取凭证的操作历史记录"""
        async with _read_db() as session:
            stmt = select(VoucherWorkflow).where(
                VoucherWorkflow.voucher_id == voucher_id
            ).order_by(VoucherWorkflow.created_at.asc())
            result = await session.execute(stmt)
            return result.scalars().all()

    async def get_workflow_history_by_no(self, ledger_id: int, voucher_no: str) -> list[dict]:
        """单次只读联表查询指定凭证号的全部审批流历史（替代两次串行桥接与多余分录加载）。"""
        wf_tbl = VoucherWorkflow.__table__
        v_tbl = Voucher.__table__
        async with _read_db() as session:
            stmt = (
                select(wf_tbl)
                .join(v_tbl, wf_tbl.c.voucher_id == v_tbl.c.id)
                .where(
                    and_(
                        v_tbl.c.ledger_id == ledger_id,
                        v_tbl.c.voucher_no == voucher_no,
                    )
                )
                .order_by(wf_tbl.c.created_at.asc())
            )
            res = await session.execute(stmt)
            return [dict(r) for r in res.mappings().all()]


class VoucherTemplateRepository(BaseRepository):
    """凭证模板管理"""

    model = VoucherTemplate

    async def get_all(self, ledger_id: int, include_inactive: bool = False):
        """查询账套配置的常用记账凭证模板列表（内置系统模板按名称去重，保留全部自定义模板）。"""
        async with _read_db() as session:
            base_cond = [VoucherTemplate.ledger_id == ledger_id]
            if not include_inactive:
                base_cond.append(VoucherTemplate.is_active == 1)
            dedup_sys_ids = (
                select(func.min(VoucherTemplate.id))
                .where(and_(*base_cond, VoucherTemplate.is_system == 1))
                .group_by(VoucherTemplate.name)
            )
            stmt = (
                select(VoucherTemplate)
                .where(
                    and_(
                        *base_cond,
                        or_(
                            VoucherTemplate.is_system == 0,
                            VoucherTemplate.is_system.is_(None),
                            VoucherTemplate.id.in_(dedup_sys_ids),
                        ),
                    )
                )
                .order_by(VoucherTemplate.name, VoucherTemplate.id)
            )
            result = await session.execute(stmt)
            return result.scalars().all()

    async def get_all_dicts(self, ledger_id: int, include_inactive: bool = False) -> list[dict]:
        """以只读 Core 投影查询账套凭证模板字典列表（自动去重历史重复内置系统模板）。"""
        tbl = VoucherTemplate.__table__
        async with _read_db() as session:
            base_cond = [tbl.c.ledger_id == ledger_id]
            if not include_inactive:
                base_cond.append(tbl.c.is_active == 1)
            dedup_sys_ids = (
                select(func.min(tbl.c.id))
                .where(and_(*base_cond, tbl.c.is_system == 1))
                .group_by(tbl.c.name)
            )
            stmt = (
                select(tbl)
                .where(
                    and_(
                        *base_cond,
                        or_(
                            tbl.c.is_system == 0,
                            tbl.c.is_system.is_(None),
                            tbl.c.id.in_(dedup_sys_ids),
                        ),
                    )
                )
                .order_by(tbl.c.name, tbl.c.id)
            )
            res = await session.execute(stmt)
            return [dict(r) for r in res.mappings().all()]

    async def create(self, ledger_id: int, name: str, description: str, entries: list,
                     category: str = "general", is_system: int = 0):
        """持久化新建常用凭证模板记录。"""
        async with get_db() as session:
            import json as _json
            tpl = VoucherTemplate(
                ledger_id=ledger_id,
                name=name,
                description=description,
                category=category,
                entries=_json.dumps(entries, ensure_ascii=False),
                is_system=is_system,
            )
            session.add(tpl)
            await session.flush()
            await session.refresh(tpl)
            return tpl

    async def update(self, template_id: int, ledger_id: int, **kwargs):
        """更新指定常用凭证模板的名称、说明与分录 JSON。"""
        async with get_db() as session:
            stmt = select(VoucherTemplate).where(
                and_(VoucherTemplate.id == template_id, VoucherTemplate.ledger_id == ledger_id)
            )
            result = await session.execute(stmt)
            tpl = result.scalar_one_or_none()
            if tpl:
                import json as _json
                if "entries" in kwargs and kwargs["entries"] is not None:
                    kwargs["entries"] = _json.dumps(kwargs["entries"], ensure_ascii=False)
                if "is_active" in kwargs:
                    kwargs["is_active"] = 1 if kwargs["is_active"] else 0
                for k, v in kwargs.items():
                    if v is not None:
                        setattr(tpl, k, v)
            return tpl

    async def delete(self, template_id: int, ledger_id: int) -> bool:
        """删除指定 ID 的常用凭证模板。"""
        async with get_db() as session:
            stmt = select(VoucherTemplate).where(
                and_(
                    VoucherTemplate.id == template_id,
                    VoucherTemplate.ledger_id == ledger_id,
                    VoucherTemplate.is_system == 0,
                )
            )
            result = await session.execute(stmt)
            tpl = result.scalar_one_or_none()
            if tpl:
                await session.delete(tpl)
                return True
            return False

    async def save(self, ledger_id: int, name: str, entries: list,
                   description: str = "", voucher_type: str = "记"):
        """保存凭证模板（简化版创建）"""
        async with get_db() as session:
            import json as _json
            tpl = VoucherTemplate(
                ledger_id=ledger_id,
                name=name,
                description=description,
                voucher_type=voucher_type,
                entries=_json.dumps(entries, ensure_ascii=False),
            )
            session.add(tpl)
            await session.flush()
            await session.refresh(tpl)
            return tpl


class ScheduledVoucherRepository(BaseRepository):
    """定时凭证任务管理"""

    model = ScheduledVoucher

    async def get_all(self, ledger_id: int):
        """查询账套配置的全部定时凭证规则列表。"""
        async with _read_db() as session:
            stmt = select(ScheduledVoucher).where(
                and_(ScheduledVoucher.ledger_id == ledger_id, ScheduledVoucher.is_active == 1)
            ).order_by(ScheduledVoucher.next_run_at)
            result = await session.execute(stmt)
            return result.scalars().all()

    async def create(self, ledger_id: int, name: str, cron_expression: str,
                     template_id: int = None, next_run_at: str = None):
        """持久化新建一条定时自动记账凭证规则。"""
        async with get_db() as session:
            sv = ScheduledVoucher(
                ledger_id=ledger_id,
                template_id=template_id,
                name=name,
                cron_expression=cron_expression,
                next_run_at=next_run_at,
            )
            session.add(sv)
            await session.flush()
            await session.refresh(sv)
            return sv


class InvoiceVoucherRepository(BaseRepository):
    """发票-凭证关联"""

    async def link(self, invoice_id: int, voucher_id: int, ledger_id: int):
        """写入发票与记账凭证的关联映射记录。"""
        async with get_db() as session:
            link = InvoiceVoucher(
                invoice_id=invoice_id,
                voucher_id=voucher_id,
                ledger_id=ledger_id,
            )
            session.add(link)
            await session.flush()
            return link

    async def get_vouchers(self, invoice_id: int):
        """查询指定发票关联的全部记账凭证摘要列表。"""
        async with _read_db() as session:
            from app.models.voucher import Voucher
            stmt = select(Voucher).join(
                InvoiceVoucher, InvoiceVoucher.voucher_id == Voucher.id
            ).where(
                InvoiceVoucher.invoice_id == invoice_id
            ).order_by(Voucher.date.desc())
            result = await session.execute(stmt)
            return result.scalars().all()
