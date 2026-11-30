"""凭证服务层 — 使用 Repository 模式"""
import logging
import re
from datetime import datetime
from app.services._utils import run_async, to_dict
from app.repository.voucher_repository import (
    VoucherRepository, VoucherTemplateRepository,
    ScheduledVoucherRepository, InvoiceVoucherRepository,
)

logger = logging.getLogger(__name__)


_voucher_repo = VoucherRepository()
_template_repo = VoucherTemplateRepository()
_scheduled_repo = ScheduledVoucherRepository()
_invoice_voucher_repo = InvoiceVoucherRepository()


class VoucherService:
    """凭证管理"""

    @staticmethod
    def count(ledger_id, **filters):
        return run_async(_voucher_repo.count(ledger_id, **filters))

    @staticmethod
    def _validate_date(date_str):
        val = str(date_str or "").strip()
        if not val:
            raise ValueError("凭证日期不能为空")
        try:
            datetime.strptime(val, "%Y-%m-%d")
        except ValueError as exc:
            raise ValueError(f"凭证日期格式须为 YYYY-MM-DD: {val}") from exc
        return val

    @staticmethod
    def _validate_entries(entries):
        if not entries or len(entries) == 0:
            raise ValueError("凭证明细不能为空")
        if len(entries) < 2:
            raise ValueError("凭证至少需要两条分录")
        total_debit = 0.0
        total_credit = 0.0
        for idx, entry in enumerate(entries, 1):
            is_dict = isinstance(entry, dict)
            acct_code = str(entry.get("account_code") or "" if is_dict else (getattr(entry, "account_code", "") or "")).strip()
            debit = float(entry.get("debit") or 0 if is_dict else (getattr(entry, "debit", None) or 0))
            credit = float(entry.get("credit") or 0 if is_dict else (getattr(entry, "credit", None) or 0))
            if not acct_code:
                raise ValueError(f"第 {idx} 行缺少会计科目")
            if debit < 0 or credit < 0:
                raise ValueError(f"第 {idx} 行借贷金额不能为负数")
            if debit > 0 and credit > 0:
                raise ValueError(f"第 {idx} 行不能同时填写借方和贷方金额")
            total_debit += debit
            total_credit += credit
        if total_debit <= 0 or total_credit <= 0:
            raise ValueError("凭证借贷金额合计必须大于 0")
        if abs(total_debit - total_credit) > 0.01:
            logger.warning(
                f"Voucher imbalance: debit={total_debit}, credit={total_credit}, "
                f"diff={abs(total_debit - total_credit):.4f}"
            )
            raise ValueError(
                f"借贷不平衡: 借方合计 {total_debit:.2f}, 贷方合计 {total_credit:.2f}"
            )

    @staticmethod
    def create(ledger_id, date_str, description, entries, status="posted", voucher_no=None, user_id=None, operator_name=None):
        """创建凭证 — 自动校验日期、分录方向、正额与借贷平衡"""
        clean_date = VoucherService._validate_date(date_str)
        VoucherService._validate_entries(entries)

        logger.info(f"Creating voucher for ledger={ledger_id}, date={clean_date}, entries={len(entries)}")
        return run_async(_voucher_repo.create_with_entries(
            ledger_id=ledger_id, date=clean_date, description=description,
            entries=entries, status=status, voucher_no=voucher_no,
        ))

    @staticmethod
    def update(voucher_no, date_str=None, description=None, entries=None, user_id=None, operator_name=None, ledger_id=None):
        """更新凭证 — 仅草稿/已驳回状态可修改，如修改明细则重新校验借贷平衡"""
        if ledger_id:
            voucher = to_dict(run_async(_voucher_repo.get_with_entries(ledger_id, voucher_no)))
            if voucher:
                current_status = voucher.get("status") if isinstance(voucher, dict) else getattr(voucher, "status", None)
                if current_status not in ("draft", "rejected"):
                    raise PermissionError(f"凭证当前状态为 '{current_status}'，只有草稿或已驳回状态的凭证才能修改")

        if date_str is not None:
            date_str = VoucherService._validate_date(date_str)
        if entries is not None:
            VoucherService._validate_entries(entries)

        logger.info(f"Updating voucher {voucher_no}")
        return run_async(_voucher_repo.update(
            voucher_no, date=date_str, description=description,
            entries=entries,
        ))

    @staticmethod
    def approve_and_post(ledger_id, voucher_no, user_id=None, operator_name=None):
        """草稿/待审核凭证一步审核并过账"""
        voucher = to_dict(run_async(_voucher_repo.get_with_entries(ledger_id, voucher_no)))
        if not voucher:
            raise FileNotFoundError(f"凭证 {voucher_no} 不存在")
        current_status = voucher.get("status") if isinstance(voucher, dict) else getattr(voucher, "status", None)
        if current_status in ("draft", "pending_review", "rejected"):
            run_async(_voucher_repo.update_status(
                voucher_no=voucher_no, new_status="approved",
                user_id=user_id, action="approve", comment="直接过账自动审核",
            ))
        elif current_status != "approved":
            raise PermissionError(f"凭证当前状态为 '{current_status}'，无法过账")
        return run_async(_voucher_repo.update_status(
            voucher_no=voucher_no, new_status="posted",
            user_id=user_id, action="post", comment="",
        ))

    @staticmethod
    def post(ledger_id, voucher_no=None, user_id=None, operator_name=None):
        """过账 — 仅审核通过状态的凭证可过账"""
        voucher = to_dict(run_async(_voucher_repo.get_with_entries(ledger_id, voucher_no)))
        if not voucher:
            raise FileNotFoundError(f"凭证 {voucher_no} 不存在")
        current_status = voucher.get("status") if isinstance(voucher, dict) else getattr(voucher, "status", None)
        if current_status != "approved":
            raise PermissionError(f"凭证当前状态为 '{current_status}'，只有审核通过状态的凭证才能过账")
        return run_async(_voucher_repo.update_status(
            voucher_no=voucher_no, new_status="posted",
            user_id=user_id, action="post", comment="",
        ))

    @staticmethod
    def submit_for_review(ledger_id, voucher_no, user_id=None, operator_name=None):
        return run_async(_voucher_repo.update_status(
            voucher_no=voucher_no, new_status="pending_review",
            user_id=user_id, action="submit", comment="",
        ))

    @staticmethod
    def approve(ledger_id, voucher_no, user_id=None, operator_name=None):
        """审核凭证 — 仅待审核状态的凭证可审核"""
        # 查询凭证当前状态
        voucher = to_dict(run_async(_voucher_repo.get_with_entries(ledger_id, voucher_no)))
        if not voucher:
            raise FileNotFoundError(f"凭证 {voucher_no} 不存在")

        current_status = voucher.get("status") if isinstance(voucher, dict) else getattr(voucher, "status", None)
        if current_status not in ("pending_review", "draft"):
            raise PermissionError(
                f"凭证当前状态为 '{current_status}'，只有待审核或草稿状态的凭证才能审核"
            )

        logger.info(f"Approving voucher {voucher_no} by user={user_id}")
        return run_async(_voucher_repo.update_status(
            voucher_no=voucher_no, new_status="approved",
            user_id=user_id, action="approve", comment="",
        ))

    @staticmethod
    def reject(ledger_id, voucher_no, reason="", user_id=None, operator_name=None):
        """驳回 — 仅待审核状态的凭证可驳回"""
        voucher = to_dict(run_async(_voucher_repo.get_with_entries(ledger_id, voucher_no)))
        if not voucher:
            raise FileNotFoundError(f"凭证 {voucher_no} 不存在")
        current_status = voucher.get("status") if isinstance(voucher, dict) else getattr(voucher, "status", None)
        if current_status != "pending_review":
            raise PermissionError(f"凭证当前状态为 '{current_status}'，只有待审核状态的凭证才能驳回")
        return run_async(_voucher_repo.update_status(
            voucher_no=voucher_no, new_status="rejected",
            user_id=user_id, action="reject", comment=reason,
        ))

    @staticmethod
    def reverse(voucher_no, reason="", user_id=None, operator_name=None):
        """冲销 — 仅已过账状态的凭证可冲销"""
        from app.services.ledger_service import LedgerService

        # 需要ledger_id来查询，尝试从所有ledger中查找
        voucher = None
        ledgers = LedgerService.get_all()
        for ledger in ledgers:
            lid = ledger.get("id") if isinstance(ledger, dict) else getattr(ledger, "id", None)
            v = to_dict(run_async(_voucher_repo.get_with_entries(lid, voucher_no)))
            if v:
                voucher = v
                break
        if not voucher:
            raise FileNotFoundError(f"凭证 {voucher_no} 不存在")
        current_status = voucher.get("status") if isinstance(voucher, dict) else getattr(voucher, "status", None)
        if current_status != "posted":
            raise PermissionError(f"凭证当前状态为 '{current_status}'，只有已过账状态的凭证才能冲销")
        return run_async(_voucher_repo.update_status(
            voucher_no=voucher_no, new_status="reversed",
            user_id=user_id, action="reverse", comment=reason,
        ))

    @staticmethod
    def delete(voucher_no, ledger_id=None, user_id=None, operator_name=None):
        """删除凭证 — 仅草稿状态的凭证可删除"""
        # 查询凭证当前状态
        voucher = to_dict(run_async(_voucher_repo.get_with_entries(ledger_id, voucher_no))) if ledger_id else None
        if voucher:
            current_status = voucher.get("status") if isinstance(voucher, dict) else getattr(voucher, "status", None)
            if current_status and current_status != "draft":
                raise PermissionError(
                    f"凭证当前状态为 '{current_status}'，只有草稿状态的凭证才能删除"
                )

        logger.info(f"Deleting voucher {voucher_no} by user={user_id}")
        return run_async(_voucher_repo.delete(voucher_no))

    @staticmethod
    def get_all(ledger_id, year=None, month=None, status=None, limit=100):
        return to_dict(run_async(_voucher_repo.get_all(ledger_id, year=year, month=month, status=status, limit=limit)))

    @staticmethod
    def get_detail(ledger_id, voucher_no):
        voucher = run_async(_voucher_repo.get_with_entries(ledger_id, voucher_no))
        if not voucher:
            return None
        # to_dict only serializes __table__ columns, not relationships.
        # Manually build the dict including journal_entries.
        d = to_dict(voucher)
        if d:
            d["entries"] = [to_dict(e) for e in voucher.journal_entries]
        return d

    @staticmethod
    def search(ledger_id, **kwargs):
        return to_dict(run_async(_voucher_repo.search(ledger_id, **kwargs)))

    @staticmethod
    def search_history(ledger_id, **kwargs):
        return run_async(_voucher_repo.search(ledger_id, **kwargs))

    @staticmethod
    def get_workflow_history(ledger_id, voucher_no):
        """获取凭证的操作历史时间线"""
        voucher = run_async(_voucher_repo.get_with_entries(ledger_id, voucher_no))
        if not voucher:
            return []
        voucher_id = voucher.id if hasattr(voucher, "id") else voucher.get("id")
        if not voucher_id:
            return []
        return to_dict(run_async(_voucher_repo.get_workflow_history(voucher_id)))

    # ── 凭证模板 ──
    @staticmethod
    def get_templates(ledger_id, include_inactive=False):
        return to_dict(run_async(_template_repo.get_all(ledger_id, include_inactive=include_inactive)))

    @staticmethod
    def create_template(ledger_id, name, description="", entries=None, category="general"):
        return to_dict(run_async(_template_repo.create(
            ledger_id=ledger_id, name=name, description=description,
            entries=entries or [], category=category,
        )))

    @staticmethod
    def update_template(template_id, ledger_id=None, **kwargs):
        return to_dict(run_async(_template_repo.update(template_id, ledger_id=ledger_id, **kwargs)))

    @staticmethod
    def delete_template(template_id, ledger_id=None):
        return run_async(_template_repo.delete(template_id, ledger_id=ledger_id))

    @staticmethod
    def save_template(ledger_id, name, entries, description="", voucher_type="记"):
        return to_dict(run_async(_template_repo.save(
            ledger_id=ledger_id, name=name, entries=entries,
            description=description, voucher_type=voucher_type,
        )))

    # ── 计划凭证 ──
    @staticmethod
    def get_scheduled(ledger_id):
        return to_dict(run_async(_scheduled_repo.get_all(ledger_id)))

    @staticmethod
    def add_scheduled(ledger_id, **kwargs):
        name = str(kwargs.get("name") or "").strip()
        if not name:
            raise ValueError("任务名称不能为空")
        cron = str(kwargs.get("cron_expression") or "").strip()
        parts = cron.split()
        if len(parts) != 5 or any(not re.fullmatch(r"[\d\*,/\-]+", p) for p in parts):
            raise ValueError("Cron 表达式必须为标准 5 段格式（分 时 日 月 周），如：0 0 1 * *")
        kwargs["name"] = name
        kwargs["cron_expression"] = " ".join(parts)
        return to_dict(run_async(_scheduled_repo.create(ledger_id=ledger_id, **kwargs)))

    @staticmethod
    def run_scheduled(scheduled_id):
        """执行定时凭证 — 涉及模板解析和凭证创建，保留旧实现"""
        from database.voucher import run_scheduled_voucher
        return run_scheduled_voucher(scheduled_id)

    # ── 辅助方法 ──
    @staticmethod
    def import_from_excel(ledger_id, file_path):
        """Excel导入 — 涉及文件解析和批量凭证创建，保留旧实现"""
        from database.voucher import import_vouchers_from_excel
        return import_vouchers_from_excel(ledger_id, file_path)

    @staticmethod
    def generate_from_text(ledger_id, text):
        """AI文本生成凭证 — 涉及复杂规则引擎，保留旧实现"""
        from database.voucher import generate_voucher_from_text
        return generate_voucher_from_text(ledger_id, text)

    @staticmethod
    def search_by_auxiliary(ledger_id, aux_filters):
        """多维度辅助核算查询 — 使用 Repository 模式"""
        from app.repository.account_repository import AuxiliaryRepository
        _aux_repo = AuxiliaryRepository()
        return run_async(_aux_repo.multi_aux_search(ledger_id, aux_filters))