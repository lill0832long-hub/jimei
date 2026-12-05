"""账套服务层 — 使用 Repository 模式"""
import json
from app.services._utils import run_async, to_dict
from app.services._cache import (
    begin_cache_read,
    get_global_cached,
    get_ledger_cached,
    run_async_write,
    set_global_cached,
    set_ledger_cached,
)
from app.repository import (
    ledger_repository as _ledger_repo_mod,
    period_repository as _period_repo_mod,
)
from app.repository.ledger_repository import LedgerRepository
from app.repository.period_repository import PeriodRepository
from app.services.account_service import AccountService

_ledger_repo = LedgerRepository()
_period_repo = PeriodRepository()
_LEDGER_MODS = (_ledger_repo_mod,)
_PERIOD_MODS = (_period_repo_mod,)


def _parse_ledger_settings(raw) -> dict:
    """将账套 `settings` JSON 字段安全解析为配置字典。"""
    if isinstance(raw, dict):
        return dict(raw)
    if not raw:
        return {}
    try:
        parsed = json.loads(str(raw))
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


class LedgerService:
    """账套管理"""

    @staticmethod
    def create(name, company="默认公司", currency="CNY", fiscal_start=None, fiscal_end=None, settings=None):
        """新建独立核算账套并初始化会计年度与本位币设置，同时刷新全局账套缓存。"""
        kwargs = {}
        if fiscal_start is not None:
            kwargs["fiscal_year_start"] = fiscal_start
        if fiscal_end is not None:
            kwargs["fiscal_year_end"] = fiscal_end
        if settings is not None:
            kwargs["settings"] = settings
        ledger = run_async_write(
            _ledger_repo.create(name=name, company=company, currency=currency, **kwargs),
            ledger_id=None,
            invalidate_global=True,
        )
        return ledger.id if ledger is not None else None

    @staticmethod
    def get_all():
        """获取系统内全部核算账套列表（只读 Core 投影 + 全局元数据缓存）。"""
        hit, val = get_global_cached("ledgers_all", (), repo_modules=_LEDGER_MODS)
        if hit:
            return val
        read_token = begin_cache_read()
        res = run_async(_ledger_repo.get_all_dicts())
        set_global_cached("ledgers_all", (), res, repo_modules=_LEDGER_MODS, read_token=read_token)
        return res

    @staticmethod
    def get_by_id(ledger_id):
        """按账套 ID 查询单个账套的完整配置信息（按账套隔离缓存）。"""
        hit, val = get_ledger_cached(ledger_id, "ledger_by_id", (), repo_modules=_LEDGER_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        res = to_dict(run_async(_ledger_repo.get_by_id(ledger_id)))
        set_ledger_cached(ledger_id, "ledger_by_id", (), res, repo_modules=_LEDGER_MODS, read_token=read_token)
        return res

    @staticmethod
    def update(ledger_id, **kwargs):
        """更新指定账套的名称、公司抬头或会计配置字段并失效对应缓存。"""
        return run_async_write(
            _ledger_repo.update(ledger_id, **kwargs),
            ledger_id=ledger_id,
            invalidate_global=True,
        )

    @staticmethod
    def delete(ledger_id):
        """删除指定账套及其关联数据并失效对应缓存。"""
        return run_async_write(
            _ledger_repo.delete(ledger_id),
            ledger_id=ledger_id,
            invalidate_global=True,
        )

    @staticmethod
    def set_opening_balance(ledger_id, account_code, year, month, balance):
        """设置指定账套、科目及会计期间的期初余额并精准失效该账套缓存。"""
        return run_async_write(
            _period_repo.set_opening_balance(ledger_id, account_code, year, month, balance),
            ledger_id=ledger_id,
        )

    @staticmethod
    def get_opening_balance(ledger_id, account_code, year, month):
        """查询指定账套、科目及会计期间的期初余额（按账套隔离缓存）。"""
        key = (str(account_code), int(year), int(month))
        hit, val = get_ledger_cached(ledger_id, "opening_balance", key, repo_modules=_PERIOD_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        res = run_async(_period_repo.get_opening_balance(ledger_id, account_code, year, month))
        set_ledger_cached(ledger_id, "opening_balance", key, res, repo_modules=_PERIOD_MODS, read_token=read_token)
        return res

    # ── 期间管理 ──
    @staticmethod
    def get_period_status(ledger_id, year, month):
        """查询指定账套会计期间的结账/未结账状态（按账套隔离缓存）。"""
        key = (int(year), int(month))
        hit, val = get_ledger_cached(ledger_id, "period_status", key, repo_modules=_PERIOD_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        res = run_async(_period_repo.get_period_status(ledger_id, year, month))
        set_ledger_cached(ledger_id, "period_status", key, res, repo_modules=_PERIOD_MODS, read_token=read_token)
        return res

    @staticmethod
    def get_self_approval_mode(ledger_id) -> bool:
        """查询指定账套是否开启「小微单人自审模式」（允许制单人审核/过账本人凭证，默认关闭）。"""
        if ledger_id in (None, ""):
            return False
        ledger = LedgerService.get_by_id(int(ledger_id))
        if not ledger:
            return False
        cfg = _parse_ledger_settings(ledger.get("settings"))
        return bool(cfg.get("allow_self_approval", False))

    @staticmethod
    def set_self_approval_mode(actor, ledger_id, enabled: bool) -> dict:
        """由超级管理员、老板或全能企业主开关本账套「小微单人自审模式」，并留存审计日志。"""
        from app.services.auth_service import AuthService

        if not actor or not isinstance(actor, dict):
            raise PermissionError("请先登录")
        lid = int(ledger_id)
        if not AuthService.can_access_ledger(actor, lid):
            raise PermissionError("无权操作未授权的企业账套设置")
        if not AuthService.check_permission(actor, "manage_self_approval", ledger_id=lid):
            raise PermissionError("仅超级管理员、老板或全能企业主可切换「小微单人自审模式」")

        ledger = LedgerService.get_by_id(lid)
        if not ledger:
            raise FileNotFoundError("目标账套不存在")
        cfg = _parse_ledger_settings(ledger.get("settings"))
        old_val = bool(cfg.get("allow_self_approval", False))
        new_val = bool(enabled)
        cfg["allow_self_approval"] = new_val

        LedgerService.update(lid, settings=json.dumps(cfg, ensure_ascii=False))
        try:
            AuthService.log_audit(
                lid,
                action="set_self_approval_mode",
                module="settings",
                detail=f"{'开启' if new_val else '关闭'}「小微单人自审模式」",
                user_id=actor.get("id"),
                operator_name=actor.get("username"),
                target_table="ledgers",
                target_id=lid,
                old_value=json.dumps({"allow_self_approval": old_val}),
                new_value=json.dumps({"allow_self_approval": new_val}),
            )
        except Exception:
            pass
        return {"ledger_id": lid, "allow_self_approval": new_val}

    @staticmethod
    def close_period(ledger_id, year, month, user_id=None, actor=None):
        """执行期末结账锁定指定会计期间（传 actor 时强校验结账权限、套餐可写与账套归属），完成后精准失效该账套缓存。"""
        if actor is not None:
            from app.services.auth_service import AuthService
            from app.services.entitlement_service import EntitlementService
            if not AuthService.can_access_ledger(actor, ledger_id):
                raise PermissionError("无权操作未授权的企业账套")
            EntitlementService.assert_write_allowed(actor, ledger_id=ledger_id, action_label="执行期末结账")
            if not AuthService.check_permission(actor, "manage_period", ledger_id=ledger_id):
                raise PermissionError("当前角色无权执行期末结账，请联系财务主管或企业管理员")
        return run_async_write(
            _period_repo.close_period(ledger_id, year, month),
            ledger_id=ledger_id,
        )

    @staticmethod
    def reverse_close_period(ledger_id, year, month, actor=None):
        """执行反结账以重新开放指定会计期间（传 actor 时强校验结账权限、套餐可写与账套归属），完成后精准失效该账套缓存。"""
        if actor is not None:
            from app.services.auth_service import AuthService
            from app.services.entitlement_service import EntitlementService
            if not AuthService.can_access_ledger(actor, ledger_id):
                raise PermissionError("无权操作未授权的企业账套")
            EntitlementService.assert_write_allowed(actor, ledger_id=ledger_id, action_label="执行反结账")
            if not AuthService.check_permission(actor, "manage_period", ledger_id=ledger_id):
                raise PermissionError("当前角色无权执行反结账，请联系财务主管或企业管理员")
        return run_async_write(
            _period_repo.reverse_close_period(ledger_id, year, month),
            ledger_id=ledger_id,
        )

    # ── 科目初始化（委托给 AccountService） ──
    @staticmethod
    def get_default_accounts():
        """获取系统内置标准会计科目表默认定义。"""
        return AccountService.get_defaults()

    @staticmethod
    def import_accounts_from_template(ledger_id, template_name):
        """从标准会计准则模板批量导入初始科目至目标账套。"""
        return AccountService.import_from_template(ledger_id, template_name)
