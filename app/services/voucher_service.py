"""凭证服务层 — 使用 Repository 模式"""
import logging
import math
import re
import threading
import time
from datetime import datetime
from app.services._utils import run_async, to_dict
from app.services._cache import (
    begin_cache_read,
    get_ledger_cached,
    invalidate_ledger_cache,
    run_async_write,
    set_ledger_cached,
)
from app.repository import voucher_repository as _voucher_repo_mod
from app.repository.voucher_repository import (
    VoucherRepository, VoucherTemplateRepository,
    ScheduledVoucherRepository, InvoiceVoucherRepository,
)

logger = logging.getLogger(__name__)
_MAX_VOUCHER_AMOUNT = 1e12  # 单笔金额上限 1 万亿
_IDEMPOTENCY_TTL_SECONDS = 30.0
_SCHEDULED_DEDUP_TTL_SECONDS = 10.0

_IDEM_META_LOCK = threading.Lock()
_IDEM_KEY_LOCKS: dict[tuple, threading.Lock] = {}
_IDEM_RESULTS: dict[tuple, tuple[float, object]] = {}
_SCHEDULED_RUN_LOCK = threading.Lock()
_SCHEDULED_LAST_RUN: dict[tuple, tuple[float, str]] = {}


def _current_db_scope_key() -> str:
    """获取当前活动数据库引擎连接标识，防止隔离测试库与生产库共享幂等缓存键。"""
    try:
        from app.models import base as _models_base
        return f"{id(_models_base.engine)}:{_models_base.engine.url}"
    except Exception:
        return "default"


def _prune_idem_cache_locked(now: float) -> None:
    """在持有元数据锁的前提下清理过期的凭证创建幂等缓存条目。"""
    expired = [k for k, (exp, _) in _IDEM_RESULTS.items() if exp <= now]
    for k in expired:
        _IDEM_RESULTS.pop(k, None)
        _IDEM_KEY_LOCKS.pop(k, None)
    if len(_IDEM_RESULTS) > 512:
        _IDEM_RESULTS.clear()
        _IDEM_KEY_LOCKS.clear()


def _get_idem_lock(cache_key: tuple) -> threading.Lock:
    """按幂等复合键获取或创建对应的单飞互斥锁。"""
    with _IDEM_META_LOCK:
        _prune_idem_cache_locked(time.monotonic())
        lock = _IDEM_KEY_LOCKS.get(cache_key)
        if lock is None:
            lock = threading.Lock()
            _IDEM_KEY_LOCKS[cache_key] = lock
        return lock


_voucher_repo = VoucherRepository()
_template_repo = VoucherTemplateRepository()
_scheduled_repo = ScheduledVoucherRepository()
_invoice_voucher_repo = InvoiceVoucherRepository()
_VOUCHER_MODS = (_voucher_repo_mod,)


class VoucherService:
    """凭证管理"""

    @staticmethod
    def count(ledger_id, **filters):
        """按条件统计指定账套下的记账凭证总条数（按账套严格隔离缓存）。"""
        key = tuple(sorted((k, v) for k, v in filters.items()))
        hit, val = get_ledger_cached(ledger_id, "voucher_count", key, repo_modules=_VOUCHER_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        res = run_async(_voucher_repo.count(ledger_id, **filters))
        set_ledger_cached(ledger_id, "voucher_count", key, res, repo_modules=_VOUCHER_MODS, read_token=read_token)
        return res

    @staticmethod
    def _validate_date(date_str):
        """校验凭证日期必须为合法的 YYYY-MM-DD 格式。"""
        val = str(date_str or "").strip()
        if not val:
            raise ValueError("凭证日期不能为空")
        try:
            datetime.strptime(val, "%Y-%m-%d")
        except ValueError as exc:
            raise ValueError(f"凭证日期格式须为 YYYY-MM-DD: {val}") from exc
        return val

    @staticmethod
    def _parse_amount(raw, idx: int, side_label: str) -> float:
        """解析并校验单条分录借/贷方金额为有限非负数且不超安全上限。"""
        if isinstance(raw, bool):
            raise ValueError(f"第 {idx} 行{side_label}金额无效")
        try:
            val = float(0.0 if raw is None else raw)
        except OverflowError as exc:
            raise ValueError(f"第 {idx} 行{side_label}金额超出允许范围") from exc
        except (TypeError, ValueError) as exc:
            raise ValueError(f"第 {idx} 行{side_label}金额必须是有效数字") from exc
        if not math.isfinite(val):
            raise ValueError(f"第 {idx} 行{side_label}金额不能为 NaN 或无穷大")
        if val < 0:
            raise ValueError(f"第 {idx} 行借贷金额不能为负数")
        if val > _MAX_VOUCHER_AMOUNT:
            raise ValueError(f"第 {idx} 行{side_label}金额超出允许范围")
        return round(val, 2)

    @staticmethod
    def _validate_entries(entries):
        """校验凭证分录非空、至少两条、单行不同时有借贷且借贷平衡。"""
        if not entries or len(entries) == 0:
            raise ValueError("凭证明细不能为空")
        if len(entries) < 2:
            raise ValueError("凭证至少需要两条分录")
        total_debit_cents = 0
        total_credit_cents = 0
        for idx, entry in enumerate(entries, 1):
            is_dict = isinstance(entry, dict)
            acct_code = str(entry.get("account_code") or "" if is_dict else (getattr(entry, "account_code", "") or "")).strip()
            raw_debit = entry.get("debit") if is_dict else getattr(entry, "debit", None)
            raw_credit = entry.get("credit") if is_dict else getattr(entry, "credit", None)
            debit = VoucherService._parse_amount(raw_debit, idx, "借方")
            credit = VoucherService._parse_amount(raw_credit, idx, "贷方")
            if not acct_code:
                raise ValueError(f"第 {idx} 行缺少会计科目")
            if debit > 0 and credit > 0:
                raise ValueError(f"第 {idx} 行不能同时填写借方和贷方金额")
            total_debit_cents += int(round(debit * 100))
            total_credit_cents += int(round(credit * 100))
        total_debit = total_debit_cents / 100.0
        total_credit = total_credit_cents / 100.0
        if not (math.isfinite(total_debit) and math.isfinite(total_credit)):
            raise ValueError("凭证借贷金额合计必须为有效有限数字")
        if total_debit_cents <= 0 or total_credit_cents <= 0:
            raise ValueError("凭证借贷金额合计必须大于 0")
        if abs(total_debit_cents - total_credit_cents) > 1:
            logger.warning(
                f"Voucher imbalance: debit={total_debit}, credit={total_credit}, "
                f"diff={abs(total_debit - total_credit):.4f}"
            )
            raise ValueError(
                f"借贷不平衡: 借方合计 {total_debit:.2f}, 贷方合计 {total_credit:.2f}"
            )

    @staticmethod
    def _enforce_actor_permission(actor, ledger_id, permission: str, deny_msg: str) -> None:
        """当调用方传入 `actor` 时，强校验账套归属、套餐可写保护及细粒度业务权限。"""
        if actor is None:
            return
        from app.services.auth_service import AuthService
        from app.services.entitlement_service import EntitlementService

        if ledger_id is not None and not AuthService.can_access_ledger(actor, ledger_id):
            raise PermissionError("无权操作未授权的企业账套凭证")
        EntitlementService.assert_write_allowed(actor, ledger_id=ledger_id, action_label="记账凭证写入或审批操作")
        if not AuthService.check_permission(actor, permission, ledger_id=ledger_id):
            raise PermissionError(deny_msg)

    @staticmethod
    def _resolve_sod_flags(actor, ledger_id) -> tuple[int | None, bool]:
        """解析制单≠审核校验参数 `(enforce_sod_actor_id, allow_self_approval)`。"""
        if actor is None:
            return None, True
        from app.services.auth_service import AuthService, ROLE_ADMIN
        from app.services.ledger_service import LedgerService

        eff_role = AuthService.get_effective_role(actor, ledger_id=ledger_id)
        if eff_role == ROLE_ADMIN:
            return None, True
        allow_self = LedgerService.get_self_approval_mode(ledger_id) if ledger_id is not None else False
        actor_uid = actor.get("id")
        return (int(actor_uid) if actor_uid not in (None, "") else None), allow_self

    @staticmethod
    def create(
        ledger_id,
        date_str,
        description,
        entries,
        status="posted",
        voucher_no=None,
        user_id=None,
        operator_name=None,
        idempotency_key=None,
        actor=None,
    ):
        """创建凭证 — 校验权限、日期、结账期间硬锁、分录方向与借贷平衡，记录制单人 `created_by`，支持 `idempotency_key` 单飞防连点去重并失效账套缓存。"""
        if actor is not None:
            VoucherService._enforce_actor_permission(
                actor, ledger_id, "create_voucher", "当前角色为只读权限，禁止新建记账凭证"
            )
            if str(status or "").strip().lower() == "posted":
                VoucherService._enforce_actor_permission(
                    actor, ledger_id, "post_voucher", "当前角色无权直接过账凭证，请先保存草稿并提交财务主管审核"
                )
            if user_id is None:
                user_id = actor.get("id")
            if not operator_name:
                operator_name = actor.get("display_name") or actor.get("username")

        clean_date = VoucherService._validate_date(date_str)
        VoucherService._validate_entries(entries)

        idem = str(idempotency_key or "").strip()
        if idem:
            cache_key = (_current_db_scope_key(), int(ledger_id), idem)
            key_lock = _get_idem_lock(cache_key)
            with key_lock:
                now = time.monotonic()
                with _IDEM_META_LOCK:
                    cached = _IDEM_RESULTS.get(cache_key)
                if cached is not None and cached[0] > now:
                    logger.info(f"Idempotent voucher create replay hit: ledger={ledger_id}, key={idem}")
                    return cached[1]
                logger.info(f"Creating voucher for ledger={ledger_id}, date={clean_date}, entries={len(entries)}")
                created = run_async_write(
                    _voucher_repo.create_with_entries(
                        ledger_id=ledger_id, date=clean_date, description=description,
                        entries=entries, status=status, voucher_no=voucher_no,
                        user_id=user_id, operator_name=operator_name,
                    ),
                    ledger_id=ledger_id,
                )
                with _IDEM_META_LOCK:
                    _IDEM_RESULTS[cache_key] = (time.monotonic() + _IDEMPOTENCY_TTL_SECONDS, created)
                return created

        logger.info(f"Creating voucher for ledger={ledger_id}, date={clean_date}, entries={len(entries)}")
        return run_async_write(
            _voucher_repo.create_with_entries(
                ledger_id=ledger_id, date=clean_date, description=description,
                entries=entries, status=status, voucher_no=voucher_no,
                user_id=user_id, operator_name=operator_name,
            ),
            ledger_id=ledger_id,
        )

    @staticmethod
    def update(
        voucher_no,
        date_str=None,
        description=None,
        entries=None,
        user_id=None,
        operator_name=None,
        ledger_id=None,
        require_editable=True,
        actor=None,
    ):
        """更新凭证 — 默认强制仅草稿/已驳回状态可修改，传入 `actor` 时校验编辑权及会计·出纳本人草稿归属。"""
        owner_uid = None
        if actor is not None:
            from app.services.auth_service import AuthService, ROLE_ACCOUNTANT, ROLE_ACCOUNTANT_CASHIER

            VoucherService._enforce_actor_permission(
                actor, ledger_id, "edit_voucher", "当前角色无权修改记账凭证"
            )
            eff_role = AuthService.get_effective_role(actor, ledger_id=ledger_id)
            if eff_role in (ROLE_ACCOUNTANT_CASHIER, ROLE_ACCOUNTANT) and actor.get("id") not in (None, ""):
                owner_uid = int(actor["id"])
        if date_str is not None:
            date_str = VoucherService._validate_date(date_str)
        if entries is not None:
            VoucherService._validate_entries(entries)

        logger.info(f"Updating voucher {voucher_no}")
        return run_async_write(
            _voucher_repo.update(
                voucher_no, date=date_str, description=description,
                entries=entries, ledger_id=ledger_id,
                require_editable=bool(require_editable),
                owner_user_id=owner_uid,
            ),
            ledger_id=ledger_id,
        )

    @staticmethod
    def approve_and_post(ledger_id, voucher_no, user_id=None, operator_name=None, actor=None):
        """草稿/待审核凭证一步审核并过账（单事务 CAS + 传 `actor` 时强制权限与制单≠审核校验）。"""
        if actor is not None:
            VoucherService._enforce_actor_permission(
                actor, ledger_id, "approve_voucher", "当前角色无权审核记账凭证"
            )
            VoucherService._enforce_actor_permission(
                actor, ledger_id, "post_voucher", "当前角色无权过账记账凭证"
            )
            if user_id is None:
                user_id = actor.get("id")
        sod_uid, allow_self = VoucherService._resolve_sod_flags(actor, ledger_id)
        return run_async_write(
            _voucher_repo.transition_status(
                voucher_no=voucher_no,
                new_status="posted",
                expected_statuses=("draft", "pending_review", "rejected", "approved"),
                ledger_id=ledger_id,
                user_id=user_id,
                action="post",
                comment="",
                auto_approve_from=("draft", "pending_review", "rejected"),
                mismatch_message="凭证当前状态为 '{status}'，无法过账",
                enforce_sod_actor_id=sod_uid,
                allow_self_approval=allow_self,
            ),
            ledger_id=ledger_id,
        )

    @staticmethod
    def post(ledger_id, voucher_no=None, user_id=None, operator_name=None, actor=None):
        """过账 — 仅审核通过状态的凭证可过账（单事务 CAS + 传 `actor` 时强制过账权与制单≠审核校验）。"""
        if actor is not None:
            VoucherService._enforce_actor_permission(
                actor, ledger_id, "post_voucher", "当前角色无权过账记账凭证，请联系财务主管操作"
            )
            if user_id is None:
                user_id = actor.get("id")
        sod_uid, allow_self = VoucherService._resolve_sod_flags(actor, ledger_id)
        return run_async_write(
            _voucher_repo.transition_status(
                voucher_no=voucher_no,
                new_status="posted",
                expected_statuses=("approved",),
                ledger_id=ledger_id,
                user_id=user_id,
                action="post",
                comment="",
                mismatch_message="凭证当前状态为 '{status}'，只有审核通过状态的凭证才能过账",
                enforce_sod_actor_id=sod_uid,
                allow_self_approval=allow_self,
            ),
            ledger_id=ledger_id,
        )

    @staticmethod
    def submit_for_review(ledger_id, voucher_no, user_id=None, operator_name=None, actor=None):
        """提交审核 — 仅草稿/已驳回状态可提交（单事务 CAS + 可选 `actor` 权限校验）。"""
        if actor is not None:
            VoucherService._enforce_actor_permission(
                actor, ledger_id, "submit_review", "当前角色无权提交凭证审核"
            )
            if user_id is None:
                user_id = actor.get("id")
        return run_async_write(
            _voucher_repo.transition_status(
                voucher_no=voucher_no,
                new_status="pending_review",
                expected_statuses=("draft", "rejected"),
                ledger_id=ledger_id,
                user_id=user_id,
                action="submit",
                comment="",
                mismatch_message="凭证当前状态为 '{status}'，只有草稿或已驳回状态的凭证才能提交审核",
            ),
            ledger_id=ledger_id,
        )

    @staticmethod
    def approve(ledger_id, voucher_no, user_id=None, operator_name=None, actor=None):
        """审核凭证 — 仅待审核或草稿状态可审核（单事务 CAS + 传 `actor` 时强制审核权与制单≠审核校验）。"""
        if actor is not None:
            VoucherService._enforce_actor_permission(
                actor, ledger_id, "approve_voucher", "当前角色无权审核记账凭证，请联系财务主管审核"
            )
            if user_id is None:
                user_id = actor.get("id")
        sod_uid, allow_self = VoucherService._resolve_sod_flags(actor, ledger_id)
        logger.info(f"Approving voucher {voucher_no} by user={user_id}")
        return run_async_write(
            _voucher_repo.transition_status(
                voucher_no=voucher_no,
                new_status="approved",
                expected_statuses=("pending_review", "draft"),
                ledger_id=ledger_id,
                user_id=user_id,
                action="approve",
                comment="",
                mismatch_message="凭证当前状态为 '{status}'，只有待审核或草稿状态的凭证才能审核",
                enforce_sod_actor_id=sod_uid,
                allow_self_approval=allow_self,
            ),
            ledger_id=ledger_id,
        )

    @staticmethod
    def reject(ledger_id, voucher_no, reason="", user_id=None, operator_name=None, actor=None):
        """驳回 — 仅待审核状态的凭证可驳回（单事务 CAS + 可选 `actor` 权限校验）。"""
        if actor is not None:
            VoucherService._enforce_actor_permission(
                actor, ledger_id, "reject_voucher", "当前角色无权驳回记账凭证"
            )
            if user_id is None:
                user_id = actor.get("id")
        return run_async_write(
            _voucher_repo.transition_status(
                voucher_no=voucher_no,
                new_status="rejected",
                expected_statuses=("pending_review",),
                ledger_id=ledger_id,
                user_id=user_id,
                action="reject",
                comment=reason,
                mismatch_message="凭证当前状态为 '{status}'，只有待审核状态的凭证才能驳回",
            ),
            ledger_id=ledger_id,
        )

    @staticmethod
    def reverse(voucher_no, reason="", user_id=None, operator_name=None, ledger_id=None, actor=None):
        """冲销 — 仅未结账期间内已过账非结转凭证可冲销（单事务 CAS + 可选 `actor` 权限校验）。"""
        if actor is not None:
            VoucherService._enforce_actor_permission(
                actor, ledger_id, "reverse_voucher", "当前角色无权冲销记账凭证，请联系财务主管操作"
            )
            if user_id is None:
                user_id = actor.get("id")
        return run_async_write(
            _voucher_repo.transition_status(
                voucher_no=voucher_no,
                new_status="reversed",
                expected_statuses=("posted",),
                ledger_id=ledger_id,
                user_id=user_id,
                action="reverse",
                comment=reason,
                mismatch_message="凭证当前状态为 '{status}'，只有已过账状态的凭证才能冲销",
            ),
            ledger_id=ledger_id,
        )

    @staticmethod
    def delete(voucher_no, ledger_id=None, user_id=None, operator_name=None, only_draft=True, actor=None):
        """删除凭证 — 默认强制仅草稿状态可删除，传入 `actor` 时校验删除权及会计·出纳本人草稿归属。"""
        owner_uid = None
        if actor is not None:
            from app.services.auth_service import AuthService, ROLE_ACCOUNTANT, ROLE_ACCOUNTANT_CASHIER

            VoucherService._enforce_actor_permission(
                actor, ledger_id, "delete_voucher", "当前角色无权删除记账凭证"
            )
            eff_role = AuthService.get_effective_role(actor, ledger_id=ledger_id)
            if eff_role in (ROLE_ACCOUNTANT_CASHIER, ROLE_ACCOUNTANT) and actor.get("id") not in (None, ""):
                owner_uid = int(actor["id"])
        logger.info(f"Deleting voucher {voucher_no} by user={user_id}")
        return run_async_write(
            _voucher_repo.delete(
                voucher_no, ledger_id=ledger_id, only_draft=bool(only_draft), owner_user_id=owner_uid,
            ),
            ledger_id=ledger_id,
        )

    @staticmethod
    def get_all(ledger_id, year=None, month=None, status=None, limit=100):
        """按账套、期间与状态分页查询记账凭证列表（Core 投影直出 + 按账套隔离缓存）。"""
        key = (year, month, status, int(limit))
        hit, val = get_ledger_cached(ledger_id, "voucher_list", key, repo_modules=_VOUCHER_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        res = run_async(_voucher_repo.get_all_dicts(ledger_id, year=year, month=month, status=status, limit=limit))
        set_ledger_cached(ledger_id, "voucher_list", key, res, repo_modules=_VOUCHER_MODS, read_token=read_token)
        return res

    @staticmethod
    def get_detail(ledger_id, voucher_no):
        """查询单张凭证主表及其全部借贷分录明细字典（Core 投影 + 按账套隔离缓存）。"""
        key = (str(voucher_no),)
        hit, val = get_ledger_cached(ledger_id, "voucher_detail", key, repo_modules=_VOUCHER_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        d = run_async(_voucher_repo.get_detail_dict(ledger_id, voucher_no))
        set_ledger_cached(ledger_id, "voucher_detail", key, d, repo_modules=_VOUCHER_MODS, read_token=read_token)
        return d

    @staticmethod
    def search(ledger_id, **kwargs):
        """按摘要、凭证号、科目或日期条件检索凭证并返回字典列表。"""
        return to_dict(run_async(_voucher_repo.search(ledger_id, **kwargs)))

    @staticmethod
    def search_history(ledger_id, **kwargs):
        """检索历史凭证记录供 AI 助手与自动补全参考。"""
        return run_async(_voucher_repo.search(ledger_id, **kwargs))

    @staticmethod
    def get_workflow_history(ledger_id, voucher_no):
        """单次联表查询凭证的操作历史时间线（消除两次串行桥接与分录冗余加载）。"""
        return run_async(_voucher_repo.get_workflow_history_by_no(ledger_id, voucher_no))

    # ── 凭证模板 ──
    @staticmethod
    def get_templates(ledger_id, include_inactive=False):
        """查询指定账套的常用凭证模板列表（内置模板去重 + 按账套隔离缓存）。"""
        key = (bool(include_inactive),)
        hit, val = get_ledger_cached(ledger_id, "voucher_templates", key, repo_modules=_VOUCHER_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        res = run_async(_template_repo.get_all_dicts(ledger_id, include_inactive=include_inactive))
        set_ledger_cached(ledger_id, "voucher_templates", key, res, repo_modules=_VOUCHER_MODS, read_token=read_token)
        return res

    @staticmethod
    def create_template(ledger_id, name, description="", entries=None, category="general"):
        """创建新的常用记账凭证模板并失效该账套缓存。"""
        return to_dict(run_async_write(
            _template_repo.create(
                ledger_id=ledger_id, name=name, description=description,
                entries=entries or [], category=category,
            ),
            ledger_id=ledger_id,
        ))

    @staticmethod
    def update_template(template_id, ledger_id=None, **kwargs):
        """更新指定凭证模板的名称、说明或预置分录并失效缓存。"""
        return to_dict(run_async_write(
            _template_repo.update(template_id, ledger_id=ledger_id, **kwargs),
            ledger_id=ledger_id,
        ))

    @staticmethod
    def delete_template(template_id, ledger_id=None):
        """删除指定的记账凭证模板并失效缓存。"""
        return run_async_write(
            _template_repo.delete(template_id, ledger_id=ledger_id),
            ledger_id=ledger_id,
        )

    @staticmethod
    def save_template(ledger_id, name, entries, description="", voucher_type="记"):
        """保存当前分录结构为可复用的常用凭证模板并失效缓存。"""
        return to_dict(run_async_write(
            _template_repo.save(
                ledger_id=ledger_id, name=name, entries=entries,
                description=description, voucher_type=voucher_type,
            ),
            ledger_id=ledger_id,
        ))

    # ── 计划凭证 ──
    @staticmethod
    def get_scheduled(ledger_id):
        """查询指定账套配置的全部定时自动凭证规则（按账套严格隔离缓存）。"""
        hit, val = get_ledger_cached(ledger_id, "scheduled_vouchers", (), repo_modules=_VOUCHER_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        res = to_dict(run_async(_scheduled_repo.get_all(ledger_id)))
        set_ledger_cached(ledger_id, "scheduled_vouchers", (), res, repo_modules=_VOUCHER_MODS, read_token=read_token)
        return res

    @staticmethod
    def add_scheduled(ledger_id, **kwargs):
        """新增按周期自动生成记账凭证的定时任务规则并失效缓存。"""
        name = str(kwargs.get("name") or "").strip()
        if not name:
            raise ValueError("任务名称不能为空")
        cron = str(kwargs.get("cron_expression") or "").strip()
        parts = cron.split()
        if len(parts) != 5 or any(not re.fullmatch(r"[\d\*,/\-]+", p) for p in parts):
            raise ValueError("Cron 表达式必须为标准 5 段格式（分 时 日 月 周），如：0 0 1 * *")
        kwargs["name"] = name
        kwargs["cron_expression"] = " ".join(parts)
        return to_dict(run_async_write(
            _scheduled_repo.create(ledger_id=ledger_id, **kwargs),
            ledger_id=ledger_id,
        ))

    @staticmethod
    def run_scheduled(scheduled_id, ledger_id=None, run_date=None):
        """执行定时凭证任务 — 统一经 `VoucherService.create` 落库（强制已结账期间硬锁、MAX+1 发号与 10 秒防连点去重）。"""
        import json as _json
        from sqlalchemy import select
        from app.models.base import get_write_db
        from app.models.scheduled_voucher import ScheduledVoucher
        from app.models.voucher_template import VoucherTemplate

        sid = int(scheduled_id)
        today = VoucherService._validate_date(run_date) if run_date else datetime.now().strftime("%Y-%m-%d")
        dedup_key = (_current_db_scope_key(), sid, today)

        with _SCHEDULED_RUN_LOCK:
            now = time.monotonic()
            prev = _SCHEDULED_LAST_RUN.get(dedup_key)
            if prev is not None and prev[0] > now:
                return prev[1]

            async def _load_task_and_entries():
                """在单事务内读取定时任务与绑定模板分录。"""
                async with get_write_db() as session:
                    sv = (
                        await session.execute(
                            select(ScheduledVoucher).where(ScheduledVoucher.id == sid)
                        )
                    ).scalar_one_or_none()
                    if sv is None:
                        raise ValueError("定时任务不存在")
                    if ledger_id is not None and int(sv.ledger_id) != int(ledger_id):
                        raise PermissionError("无权执行其他账套的定时凭证任务")
                    if not sv.template_id:
                        raise ValueError("定时任务未关联凭证模板")
                    tpl = (
                        await session.execute(
                            select(VoucherTemplate).where(VoucherTemplate.id == sv.template_id)
                        )
                    ).scalar_one_or_none()
                    if tpl is None or not tpl.entries:
                        raise ValueError("凭证模板分录为空")
                    parsed_entries = _json.loads(tpl.entries)
                    if not parsed_entries:
                        raise ValueError("凭证模板分录为空")
                    return int(sv.ledger_id), str(sv.name or "定时凭证"), parsed_entries

            task_lid, task_name, entries = run_async(_load_task_and_entries())
            created = VoucherService.create(
                task_lid,
                today,
                f"[自动]{task_name}",
                entries,
                status="draft",
            )
            vno = getattr(created, "voucher_no", str(created))

            async def _mark_last_run():
                """回写定时任务最近执行时间戳。"""
                now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                async with get_write_db() as session:
                    sv = (
                        await session.execute(
                            select(ScheduledVoucher).where(ScheduledVoucher.id == sid)
                        )
                    ).scalar_one_or_none()
                    if sv is not None:
                        sv.last_run_at = now_str
                        sv.updated_at = now_str

            run_async_write(_mark_last_run(), ledger_id=task_lid)
            _SCHEDULED_LAST_RUN[dedup_key] = (time.monotonic() + _SCHEDULED_DEDUP_TTL_SECONDS, vno)
            return vno

    # ── 辅助方法 ──
    @staticmethod
    def import_from_excel(ledger_id, file_path, *, actor=None):
        """Excel 批量导入凭证：校验账套权限与到期只读保护，统一走 `VoucherService.create` 强执行已结账期硬锁、发号与缓存失效。"""
        import openpyxl

        lid = int(ledger_id)
        if actor is not None:
            from app.services.auth_service import AuthService
            from app.services.entitlement_service import EntitlementService

            if not AuthService.can_access_ledger(actor, lid):
                raise PermissionError("无权向未授权的企业账套批量导入凭证")
            EntitlementService.assert_write_allowed(actor, ledger_id=lid, action_label="批量导入记账凭证")
            if not (
                AuthService.check_permission(actor, "import_data", ledger_id=lid)
                or AuthService.check_permission(actor, "create_voucher", ledger_id=lid)
            ):
                raise PermissionError("当前角色无权批量导入记账凭证")

        actor_uid = int(actor["id"]) if isinstance(actor, dict) and actor.get("id") not in (None, "") else None
        result = {"total": 0, "imported": 0, "errors": [], "voucher_nos": []}
        current_voucher = None

        def _flush_voucher():
            """校验单张聚合凭证并通过 `VoucherService.create` 落库（强制结账锁、发号与审计归属）。"""
            nonlocal current_voucher
            if not current_voucher:
                return
            v_date = current_voucher["date"]
            v_desc = current_voucher["desc"]
            entries = current_voucher["entries"]
            if not entries:
                result["errors"].append(f"凭证 {v_date} {v_desc} 无分录")
                return
            total_dr = sum(e["debit"] for e in entries)
            total_cr = sum(e["credit"] for e in entries)
            if abs(total_dr - total_cr) > 0.01:
                result["errors"].append(
                    f"凭证 {v_date} {v_desc} 借贷不平(借{total_dr:.2f} 贷{total_cr:.2f})"
                )
                return
            try:
                created = VoucherService.create(
                    lid,
                    v_date,
                    v_desc,
                    entries,
                    status="draft",
                    user_id=actor_uid,
                    actor=actor,
                )
                vno = getattr(created, "voucher_no", str(created))
                result["imported"] += 1
                result["voucher_nos"].append(vno)
            except (ValueError, PermissionError) as exc:
                result["errors"].append(f"凭证 {v_date} {v_desc}: {exc}")

        wb = openpyxl.load_workbook(file_path, data_only=True)
        try:
            ws = wb.active
            rows = list(ws.iter_rows(min_row=2, values_only=True))
            for row_idx, row in enumerate(rows, start=2):
                if not row or all(v is None for v in row):
                    continue
                result["total"] += 1
                padded = list(row) + [None] * max(0, 6 - len(row))
                date_val, desc_raw, code_raw, name_raw, debit_raw, credit_raw = padded[:6]

                if isinstance(date_val, datetime):
                    date_str = date_val.strftime("%Y-%m-%d")
                elif date_val is None:
                    date_str = ""
                else:
                    date_str = str(date_val).strip()

                desc = str(desc_raw).strip() if desc_raw is not None else ""
                code = str(code_raw).strip() if code_raw is not None else ""
                if code.endswith(".0") and code[:-2].isdigit():
                    code = code[:-2]
                name = str(name_raw).strip() if name_raw is not None else ""
                try:
                    debit = float(debit_raw or 0)
                    credit = float(credit_raw or 0)
                except (TypeError, ValueError):
                    result["errors"].append(f"第 {row_idx} 行金额格式无效（借={debit_raw!r}, 贷={credit_raw!r}）")
                    continue

                if current_voucher is None or date_str != current_voucher["date"] or desc != current_voucher["desc"]:
                    _flush_voucher()
                    current_voucher = {"date": date_str, "desc": desc, "entries": []}

                if code:
                    current_voucher["entries"].append({
                        "account_code": code,
                        "account_name": name,
                        "debit": debit,
                        "credit": credit,
                        "summary": "",
                    })

            _flush_voucher()
        finally:
            try:
                wb.close()
            except Exception:
                pass
            invalidate_ledger_cache(lid)
        return result

    @staticmethod
    def generate_from_text(ledger_id, text):
        """AI文本生成凭证 — 涉及复杂规则引擎，完成后精准失效该账套缓存。"""
        from database.voucher import generate_voucher_from_text
        try:
            return generate_voucher_from_text(ledger_id, text)
        finally:
            invalidate_ledger_cache(ledger_id)

    @staticmethod
    def search_by_auxiliary(ledger_id, aux_filters):
        """多维度辅助核算查询 — 使用 Repository 模式"""
        from app.repository.account_repository import AuxiliaryRepository
        _aux_repo = AuxiliaryRepository()
        return run_async(_aux_repo.multi_aux_search(ledger_id, aux_filters))