"""Voucher repository."""
import json
import math
from sqlalchemy import select, and_, or_, func, update
from app.models.voucher import Voucher, JournalEntry
from app.models.voucher_workflow import VoucherWorkflow
from app.models.voucher_template import VoucherTemplate
from app.models.scheduled_voucher import ScheduledVoucher
from app.models.invoice import InvoiceVoucher
from app.models.base import get_db, get_write_db
from .base import BaseRepository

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
    model = Voucher

    async def count(self, ledger_id: int, **filters):
        """按条件统计指定账套下的记账凭证数量。"""
        async with get_db() as session:
            stmt = select(func.count(Voucher.id)).where(Voucher.ledger_id == ledger_id)
            if filters.get("status"):
                stmt = stmt.where(Voucher.status == filters["status"])
            if filters.get("year") and filters.get("month"):
                period_prefix = f"{filters['year']}-{filters['month']:02d}"
                stmt = stmt.where(Voucher.date.like(f"{period_prefix}%"))
            result = await session.execute(stmt)
            return result.scalar() or 0

    async def get_by_no(self, ledger_id: int, voucher_no: str):
        """按账套 ID 与凭证号查询单张凭证主表记录。"""
        async with get_db() as session:
            stmt = select(Voucher).where(
                and_(Voucher.ledger_id == ledger_id, Voucher.voucher_no == voucher_no)
            )
            result = await session.execute(stmt)
            return result.scalar_one_or_none()

    async def get_with_entries(self, ledger_id: int, voucher_no: str):
        """按凭证号联表查询凭证主表及其全部借贷分录明细。"""
        async with get_db() as session:
            stmt = select(Voucher).where(
                and_(Voucher.ledger_id == ledger_id, Voucher.voucher_no == voucher_no)
            )
            result = await session.execute(stmt)
            voucher = result.scalar_one_or_none()
            if voucher:
                await session.refresh(voucher, ["journal_entries"])
            return voucher

    async def get_all(self, ledger_id: int, year: int = None, month: int = None, status: str = None, limit: int = 100):
        """按账套、年月与状态分页查询记账凭证列表。"""
        async with get_db() as session:
            stmt = select(Voucher).where(Voucher.ledger_id == ledger_id)
            if year is not None:
                date_prefix = f"{year:04d}"
                if month is not None:
                    date_prefix = f"{year:04d}-{month:02d}"
                stmt = stmt.where(Voucher.date.like(f"{date_prefix}%"))
            if status:
                stmt = stmt.where(Voucher.status == status)
            stmt = stmt.order_by(Voucher.date.desc(), Voucher.voucher_no.desc()).limit(limit)
            result = await session.execute(stmt)
            return result.scalars().all()

    async def create_with_entries(self, ledger_id: int, date: str, description: str, entries: list, status: str = "draft", voucher_no: str = None):
        """在原子事务内校验借贷平衡后创建凭证主表与分录明细。"""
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
        """在当前事务内生成指定账套的下一个连续凭证号。"""
        stmt = select(func.count(Voucher.id)).where(Voucher.ledger_id == ledger_id)
        result = await session.execute(stmt)
        count = result.scalar() or 0
        seq = count + 1
        return f"PZ{ledger_id:02d}{seq:06d}"

    async def update(
        self,
        voucher_no: str,
        date: str = None,
        description: str = None,
        entries: list = None,
        ledger_id: int = None,
        require_editable: bool = False,
    ):
        """在校验未过账与期间未结账后更新凭证主表及全部借贷分录。"""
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
                if require_editable and voucher.status not in ("draft", "rejected"):
                    raise PermissionError(f"凭证当前状态为 '{voucher.status}'，只有草稿或已驳回状态的凭证才能修改")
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

    async def delete(self, voucher_no: str, ledger_id: int = None, only_draft: bool = False) -> bool:
        """删除未过账草稿凭证及其关联分录明细。"""
        async with get_write_db() as session:
            stmt = select(Voucher).where(Voucher.voucher_no == voucher_no)
            if ledger_id is not None:
                stmt = stmt.where(Voucher.ledger_id == ledger_id)
            result = await session.execute(stmt)
            voucher = result.scalar_one_or_none()
            if voucher:
                if only_draft and voucher.status != "draft":
                    raise PermissionError(f"凭证当前状态为 '{voucher.status}'，只有草稿状态的凭证才能删除")
                await session.delete(voucher)
                return True
            return False

    async def search(self, ledger_id: int, keyword: str = None, **kwargs):
        """按摘要与凭证号关键词及可选字段等值条件检索记账凭证（按日期倒序最多返回 50 条）。"""
        async with get_db() as session:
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
    ):
        """单事务条件原子状态流转（CAS + 同事务写工作流日志），杜绝并发重复过账/冲销/审核。"""
        async with get_write_db() as session:
            stmt = select(Voucher).where(Voucher.voucher_no == voucher_no)
            if ledger_id is not None:
                stmt = stmt.where(Voucher.ledger_id == ledger_id)
            result = await session.execute(stmt)
            voucher = result.scalar_one_or_none()
            if voucher is None:
                raise FileNotFoundError(f"凭证 {voucher_no} 不存在")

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
        async with get_db() as session:
            stmt = select(JournalEntry).where(JournalEntry.voucher_id == voucher_id)
            result = await session.execute(stmt)
            return result.scalars().all()

    async def get_workflow_history(self, voucher_id: int):
        """获取凭证的操作历史记录"""
        async with get_db() as session:
            stmt = select(VoucherWorkflow).where(
                VoucherWorkflow.voucher_id == voucher_id
            ).order_by(VoucherWorkflow.created_at.asc())
            result = await session.execute(stmt)
            return result.scalars().all()


class VoucherTemplateRepository(BaseRepository):
    """凭证模板管理"""

    model = VoucherTemplate

    async def get_all(self, ledger_id: int, include_inactive: bool = False):
        """查询账套配置的常用记账凭证模板列表。"""
        async with get_db() as session:
            stmt = select(VoucherTemplate).where(VoucherTemplate.ledger_id == ledger_id)
            if not include_inactive:
                stmt = stmt.where(VoucherTemplate.is_active == 1)
            stmt = stmt.order_by(VoucherTemplate.name)
            result = await session.execute(stmt)
            return result.scalars().all()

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
        async with get_db() as session:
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
        async with get_db() as session:
            from app.models.voucher import Voucher
            stmt = select(Voucher).join(
                InvoiceVoucher, InvoiceVoucher.voucher_id == Voucher.id
            ).where(
                InvoiceVoucher.invoice_id == invoice_id
            ).order_by(Voucher.date.desc())
            result = await session.execute(stmt)
            return result.scalars().all()
