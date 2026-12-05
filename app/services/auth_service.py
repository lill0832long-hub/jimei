"""认证与多层 RBAC 权限服务层 — 支持老板/财务主管/会计出纳一体/多账套 `user_ledgers` 与强隔离审计。"""
from datetime import date
import hashlib
import hmac
import json
import bcrypt

from app.repository import auth_repository as _auth_repo_mod
from app.repository.auth_repository import AuditRepository, AuthRepository
from app.services._cache import (
    begin_cache_read,
    get_global_cached,
    get_ledger_cached,
    invalidate_all_cache,
    run_async_write,
    set_global_cached,
    set_ledger_cached,
)
from app.services._utils import run_async, to_dict

_auth_repo = AuthRepository()
_audit_repo = AuditRepository()
_AUTH_MODS = (_auth_repo_mod,)

# ── 4 层角色体系常量（完全向后兼容旧角色名与既有测试） ──
ROLE_ADMIN = "admin"                           # L0 平台超级管理员
ROLE_BOSS = "boss"                             # L1 老板 / 企业负责人（经营只读+审计日志+管人+多账套管理）
ROLE_TENANT_ADMIN = "tenant_admin"             # L1/L2 老板兼全能财务（小微单人全权，100% 兼容老单测）
ROLE_FINANCE_MANAGER = "finance_manager"       # L2-A 财务主管 / 主办会计（全盘做账+审过红冲+结账+AI规则+审计）
ROLE_ACCOUNTANT_CASHIER = "accountant_cashier" # L2-B 记账会计·出纳一体（制单/票据/银行对账/往来/固资/税务）
ROLE_ACCOUNTANT = "accountant"                 # 兼容旧角色：与 accountant_cashier 同享一体化日常权
ROLE_REVIEWER = "reviewer"                     # 兼容旧测试：凭证审核专项角色
ROLE_POSTER = "poster"                         # 兼容旧测试：凭证过账专项角色
ROLE_VIEWER = "viewer"                         # 只读审计 / 外部顾问
ROLE_CLIENT_PORTAL = "client_portal"           # L3 外部客户自助门户

ROLE_LABELS = {
    ROLE_ADMIN: "超级管理员",
    ROLE_BOSS: "老板",
    ROLE_TENANT_ADMIN: "全能企业主",
    ROLE_FINANCE_MANAGER: "财务主管",
    ROLE_ACCOUNTANT_CASHIER: "会计·出纳",
    ROLE_ACCOUNTANT: "会计·出纳",
    ROLE_REVIEWER: "审核员",
    ROLE_POSTER: "过账员",
    ROLE_VIEWER: "只读顾问",
    ROLE_CLIENT_PORTAL: "客户门户",
}

ROLE_DESCRIPTIONS = {
    ROLE_ADMIN: "平台超级运维，拥有全部企业账套、全局科目模板、初始化向导与全库备份恢复权限",
    ROLE_BOSS: "经营驾驶舱与全报表账簿只读导出、必看本企业审计日志、AI 经营参谋只读体检、成员管理与多账套管理（禁直接录账审账结账）",
    ROLE_TENANT_ADMIN: "小微单人老板兼全能财务，拥有名下已授权账套的经营管理、成员管理与全盘记账审结权限",
    ROLE_FINANCE_MANAGER: "已授权账套全盘做账、审核/驳回/过账/红冲、期末结账/反结账、门户审批、AI 规则知识库与审计日志",
    ROLE_ACCOUNTANT_CASHIER: "日常制单改删本人草稿与提审、数电票/红章 OCR、银行账户与扫描流水导入、对账核销、往来/固资/税务及报表查询（禁审过结账/系统设置/审计日志）",
    ROLE_ACCOUNTANT: "记账会计与出纳一体化日常业务操作（与「会计·出纳」同权）",
    ROLE_REVIEWER: "凭证审核与驳回专项角色",
    ROLE_POSTER: "凭证过账与红冲专项角色",
    ROLE_VIEWER: "仅可查阅并导出已授权账套的财务报表、账簿与 AI 只读分析",
    ROLE_CLIENT_PORTAL: "外部客户自助查账、上传票据、在线签认对账单与工单协同",
}

ACCOUNT_MODE_LABELS = {
    "single": "单账套",
    "multi": "多账套",
}

# 允许公开企业注册选择的身份白名单（严格禁止 admin / client_portal 自注册提权）
SELF_REGISTER_ROLES = (
    ROLE_BOSS,
    ROLE_TENANT_ADMIN,
    ROLE_FINANCE_MANAGER,
    ROLE_ACCOUNTANT_CASHIER,
)

# 老板 / 全能企业主可向名下授权账套分配的团队成员角色集合（严禁授予 admin / boss / tenant_admin）
MANAGED_MEMBER_ROLES = {
    ROLE_FINANCE_MANAGER,
    ROLE_ACCOUNTANT_CASHIER,
    ROLE_ACCOUNTANT,
    ROLE_REVIEWER,
    ROLE_POSTER,
    ROLE_VIEWER,
}

# 超级管理员可创建的全部内部账号角色集合
ALL_INTERNAL_CREATABLE_ROLES = MANAGED_MEMBER_ROLES | {
    ROLE_ADMIN,
    ROLE_BOSS,
    ROLE_TENANT_ADMIN,
}

_ALL_INTERNAL = {
    ROLE_ADMIN, ROLE_BOSS, ROLE_TENANT_ADMIN, ROLE_FINANCE_MANAGER,
    ROLE_ACCOUNTANT_CASHIER, ROLE_ACCOUNTANT, ROLE_REVIEWER, ROLE_POSTER, ROLE_VIEWER,
}
_BOOKKEEPING = {
    ROLE_ADMIN, ROLE_TENANT_ADMIN, ROLE_FINANCE_MANAGER,
    ROLE_ACCOUNTANT_CASHIER, ROLE_ACCOUNTANT,
}
_MANAGERS = {ROLE_ADMIN, ROLE_TENANT_ADMIN, ROLE_FINANCE_MANAGER}
_OWNERS = {ROLE_ADMIN, ROLE_BOSS, ROLE_TENANT_ADMIN}

# ── 细粒度业务操作权限矩阵 ──
PERMISSIONS = {
    # 凭证制单与流转
    "create_voucher": set(_BOOKKEEPING),
    "edit_voucher": set(_BOOKKEEPING),
    "delete_voucher": set(_BOOKKEEPING),
    "submit_review": set(_BOOKKEEPING),
    "approve_voucher": {ROLE_ADMIN, ROLE_TENANT_ADMIN, ROLE_FINANCE_MANAGER, ROLE_REVIEWER},
    "reject_voucher": {ROLE_ADMIN, ROLE_TENANT_ADMIN, ROLE_FINANCE_MANAGER, ROLE_REVIEWER},
    "post_voucher": {ROLE_ADMIN, ROLE_TENANT_ADMIN, ROLE_FINANCE_MANAGER, ROLE_POSTER},
    "reverse_voucher": {ROLE_ADMIN, ROLE_TENANT_ADMIN, ROLE_FINANCE_MANAGER, ROLE_POSTER},
    # 期末结账与反结账
    "manage_period": set(_MANAGERS),
    "close_period": set(_MANAGERS),
    # 记账会计 · 出纳一体日常业务
    "manage_voucher_template": set(_BOOKKEEPING),
    "manage_invoice": set(_BOOKKEEPING),
    "manage_bank_account": set(_BOOKKEEPING),
    "manage_cash_flow": set(_BOOKKEEPING),
    "manage_counterparty": set(_BOOKKEEPING),
    "manage_arap": set(_BOOKKEEPING),
    "manage_fixed_asset": set(_BOOKKEEPING),
    "manage_auxiliary": set(_BOOKKEEPING),
    "manage_tax": set(_BOOKKEEPING),
    "manage_budget": set(_BOOKKEEPING),
    "manage_payroll": set(_BOOKKEEPING),
    "manage_multi_currency": set(_BOOKKEEPING),
    "import_data": set(_BOOKKEEPING),
    # 客户门户审批与转凭证
    "review_portal": set(_MANAGERS),
    # 报表、账簿、资金、往来查阅与导出
    "view_reports": set(_ALL_INTERNAL),
    "view_arap": set(_ALL_INTERNAL),
    "export_data": {
        ROLE_ADMIN, ROLE_BOSS, ROLE_TENANT_ADMIN, ROLE_FINANCE_MANAGER,
        ROLE_ACCOUNTANT_CASHIER, ROLE_ACCOUNTANT, ROLE_VIEWER,
    },
    # AI 财务副驾驶（区分只读经营参谋 vs 允许生成凭证草稿 / 管规则）
    "ai_chat": set(_ALL_INTERNAL),
    "ai_write_voucher": set(_BOOKKEEPING),
    "manage_ai_rules": set(_MANAGERS),
    # 审计日志与成员/账套/系统设置
    "view_audit_log": {ROLE_ADMIN, ROLE_BOSS, ROLE_TENANT_ADMIN, ROLE_FINANCE_MANAGER},
    "manage_users": set(_OWNERS),
    "manage_settings": {ROLE_ADMIN, ROLE_BOSS, ROLE_TENANT_ADMIN, ROLE_FINANCE_MANAGER},
    "manage_self_approval": set(_OWNERS),
    "manage_own_ledgers": {ROLE_ADMIN, ROLE_BOSS, ROLE_TENANT_ADMIN, ROLE_FINANCE_MANAGER},
    "manage_accounts": set(_MANAGERS),
    # 平台级超级管理权限（严禁非 admin 越权）
    "manage_ledger": {ROLE_ADMIN},
    "manage_global_accounts": {ROLE_ADMIN},
    "backup_restore": {ROLE_ADMIN},
    "portal_access": {ROLE_ADMIN, ROLE_CLIENT_PORTAL},
}


def _normalize_account_mode(raw) -> str:
    """将账套模式规范化为 'single' 或 'multi'。"""
    val = str(raw or "single").strip().lower()
    return "multi" if val == "multi" else "single"


def _normalize_ledger_ids(raw_ids) -> list[int]:
    """清洗并去重保序返回正整数账套 ID 列表。"""
    seen: set[int] = set()
    out: list[int] = []
    for x in raw_ids or []:
        if x in (None, ""):
            continue
        lid = int(x)
        if lid > 0 and lid not in seen:
            seen.add(lid)
            out.append(lid)
    return out


class AuthService:
    """用户认证、多层 RBAC 细粒度鉴权与多账套权限管理服务。"""

    @staticmethod
    def hash_password(password):
        """使用 bcrypt 哈希密码。"""
        return bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=12)).decode()

    @staticmethod
    def verify_password(password, password_hash):
        """验证密码 — 支持 bcrypt 和旧版 SHA-256/SHA-1。"""
        if password_hash.startswith("$2"):
            return bcrypt.checkpw(password.encode(), password_hash.encode())
        if len(password_hash) == 64:
            return hmac.compare_digest(hashlib.sha256(password.encode()).hexdigest(), password_hash)
        return hmac.compare_digest(hashlib.sha1(password.encode()).hexdigest(), password_hash)

    @staticmethod
    def get_role_label(role: str) -> str:
        """返回角色编码对应的标准中文展示名称。"""
        return ROLE_LABELS.get(str(role or "").strip(), str(role or "成员"))

    @staticmethod
    def _build_user_dict(user, authorized_ids: list[int]) -> dict:
        """将 User ORM 记录与已授权账套 ID 列表组装为标准用户字典（剔除密码哈希）。"""
        role = str(getattr(user, "role", None) or ROLE_VIEWER)
        mode = _normalize_account_mode(getattr(user, "account_mode", "single"))
        if len(authorized_ids) > 1:
            mode = "multi"
        return {
            "id": user.id,
            "username": user.username,
            "role": role,
            "role_label": AuthService.get_role_label(role),
            "ledger_id": user.ledger_id,
            "account_mode": mode,
            "authorized_ledger_ids": list(authorized_ids),
            "counterparty_id": getattr(user, "counterparty_id", None),
            "display_name": getattr(user, "display_name", None),
            "phone": getattr(user, "phone", None),
            "token_version": int(getattr(user, "token_version", None) or 1),
            "is_active": user.is_active if hasattr(user, "is_active") else 1,
            "created_at": user.created_at if hasattr(user, "created_at") else None,
        }

    # ── 多账套绑定与鉴权查询 ──

    @staticmethod
    def get_user_ledger_bindings(user_id) -> list[dict]:
        """查询指定用户在 `user_ledgers` 中的全部账套授权绑定（带全局缓存与失效联动）。"""
        if user_id in (None, ""):
            return []
        uid = int(user_id)
        if uid <= 0:
            return []
        hit, val = get_global_cached("user_ledger_bindings", (uid,), repo_modules=_AUTH_MODS)
        if hit:
            return list(val)
        read_token = begin_cache_read()
        res = run_async(_auth_repo.get_user_ledger_bindings(uid))
        set_global_cached("user_ledger_bindings", (uid,), res, repo_modules=_AUTH_MODS, read_token=read_token)
        return list(res)

    @staticmethod
    def get_authorized_ledger_ids(user) -> list[int]:
        """返回当前用户有权访问的全部账套 ID 列表（admin 返回全平台账套，非 admin 严守 user_ledgers 隔离）。"""
        if not user or not isinstance(user, dict):
            return []
        role = str(user.get("role") or ROLE_VIEWER).strip()
        if role == ROLE_ADMIN:
            from app.services.ledger_service import LedgerService
            return [int(l["id"]) for l in (LedgerService.get_all() or []) if l.get("id") is not None]
        if role == ROLE_CLIENT_PORTAL:
            lid = user.get("ledger_id")
            return [int(lid)] if lid not in (None, "") else []

        uid = int(user.get("id") or 0)
        if uid > 0:
            bindings = AuthService.get_user_ledger_bindings(uid)
            if bindings:
                return _normalize_ledger_ids([b["ledger_id"] for b in bindings])
            # 无 user_ledgers 记录时查库核验，防止已被解除授权的旧字典凭残留 ledger_id 越权
            try:
                db_user = run_async(_auth_repo.get_by_id(uid))
                if db_user is not None:
                    return [int(db_user.ledger_id)] if db_user.ledger_id is not None else []
            except Exception as exc:
                err_l = str(exc).lower()
                if "no such table" not in err_l and "no such column" not in err_l:
                    raise
        # 兼容内存中合成的测试用户字典（无持久化 DB 记录）
        fallback_ids = _normalize_ledger_ids(user.get("authorized_ledger_ids") or [])
        if fallback_ids:
            return fallback_ids
        lid = user.get("ledger_id")
        return [int(lid)] if lid not in (None, "") else []

    @staticmethod
    def get_authorized_ledgers(user) -> list[dict]:
        """返回当前用户有权访问的全部账套完整字典列表（附带 `role_in_ledger` 与 `is_default` 标记）。"""
        if not user or not isinstance(user, dict):
            return []
        from app.services.ledger_service import LedgerService

        all_ledgers = LedgerService.get_all() or []
        role = str(user.get("role") or ROLE_VIEWER).strip()
        if role == ROLE_ADMIN:
            default_lid = user.get("ledger_id")
            return [
                {
                    **l,
                    "role_in_ledger": ROLE_ADMIN,
                    "is_default": (default_lid is not None and int(l["id"]) == int(default_lid)),
                }
                for l in all_ledgers
            ]

        auth_ids = AuthService.get_authorized_ledger_ids(user)
        if not auth_ids:
            return []
        ledger_map = {int(l["id"]): l for l in all_ledgers if l.get("id") is not None}
        uid = int(user.get("id") or 0)
        bind_map = {int(b["ledger_id"]): b for b in (AuthService.get_user_ledger_bindings(uid) if uid > 0 else [])}
        out = []
        for idx, lid in enumerate(auth_ids):
            l_obj = ledger_map.get(int(lid))
            if not l_obj:
                continue
            b = bind_map.get(int(lid))
            out.append({
                **l_obj,
                "role_in_ledger": (b.get("role_in_ledger") if b and b.get("role_in_ledger") else role),
                "is_default": (bool(b.get("is_default")) if b else (idx == 0)),
            })
        return out

    @staticmethod
    def can_access_ledger(user, ledger_id) -> bool:
        """强校验用户是否有权访问目标账套（admin 放行全账套，非 admin 必须位于已授权账套集合中）。"""
        if not user or not isinstance(user, dict) or ledger_id in (None, ""):
            return False
        lid = int(ledger_id)
        if lid <= 0:
            return False
        role = str(user.get("role") or ROLE_VIEWER).strip()
        if role == ROLE_ADMIN:
            return True
        return lid in set(AuthService.get_authorized_ledger_ids(user))

    @staticmethod
    def get_effective_role(user, ledger_id=None) -> str:
        """解析用户在指定账套下的生效角色（优先 `user_ledgers.role_in_ledger`，否则回退主角色）。"""
        if not user or not isinstance(user, dict):
            return ""
        base_role = str(user.get("role") or ROLE_VIEWER).strip()
        if base_role in (ROLE_ADMIN, ROLE_CLIENT_PORTAL):
            return base_role
        if ledger_id not in (None, ""):
            uid = int(user.get("id") or 0)
            if uid > 0:
                target_lid = int(ledger_id)
                for b in AuthService.get_user_ledger_bindings(uid):
                    if int(b["ledger_id"]) == target_lid:
                        if b.get("role_in_ledger"):
                            return str(b["role_in_ledger"]).strip()
                        break
        return base_role

    @staticmethod
    def check_permission(user, permission, ledger_id=None) -> bool:
        """依据 4 层 RBAC 权限矩阵与当前账套生效角色判断用户是否具备指定操作权限。"""
        if not user or not isinstance(user, dict):
            return False
        eff_role = AuthService.get_effective_role(user, ledger_id=ledger_id)
        if eff_role == ROLE_ADMIN:
            return True
        return eff_role in PERMISSIONS.get(permission, set())

    # ── 账号创建、认证与多账套成员管理 ──

    @staticmethod
    def create(
        username,
        password,
        role="user",
        ledger_id=None,
        account_mode="single",
        ledger_ids=None,
        ledger_bindings=None,
        **kwargs,
    ):
        """创建系统用户账号、执行 bcrypt 安全哈希并同步写入多账套 `user_ledgers` 关联记录。"""
        password_hash = AuthService.hash_password(password)
        bindings = ledger_bindings if ledger_bindings is not None else ledger_ids
        if bindings is None and ledger_id is not None:
            bindings = [int(ledger_id)]
        res = run_async_write(
            _auth_repo.create(
                username=username,
                password_hash=password_hash,
                role=role,
                ledger_id=ledger_id,
                account_mode=_normalize_account_mode(account_mode),
                ledger_bindings=bindings,
                **kwargs,
            ),
            ledger_id=ledger_id,
            invalidate_global=True,
        )
        return res

    @staticmethod
    def authorize_user_creation(actor, target_role: str, target_ledger_id=None) -> tuple[str, int | None]:
        """校验操作者是否有权创建指定角色与账套归属的内部用户（防止低权限提权或跨未授权账套建号）。"""
        if not actor or not AuthService.check_permission(actor, "manage_users"):
            raise PermissionError("无权创建用户：仅超级管理员、老板或全能企业主可执行此操作")

        actor_role = str(actor.get("role") or ROLE_VIEWER).strip()
        clean_role = str(target_role or "").strip()

        if clean_role not in ALL_INTERNAL_CREATABLE_ROLES:
            raise ValueError(f"不支持的用户角色: {clean_role}")

        if actor_role == ROLE_ADMIN:
            lid = int(target_ledger_id) if target_ledger_id not in (None, "") else None
            return clean_role, lid

        # boss / tenant_admin 仅可在自身已授权账套内创建下级成员，严禁授予 admin / boss / tenant_admin
        actor_lids = AuthService.get_authorized_ledger_ids(actor)
        if not actor_lids:
            raise PermissionError("当前账号未绑定任何账套，无权创建成员")
        if clean_role not in MANAGED_MEMBER_ROLES:
            raise PermissionError("无权授予管理员或老板角色：仅可创建财务主管、会计·出纳或只读顾问等下级成员")
        if target_ledger_id not in (None, ""):
            req_lid = int(target_ledger_id)
            if req_lid not in set(actor_lids):
                raise PermissionError("无权为未授权的其他企业账套创建用户")
            return clean_role, req_lid
        return clean_role, int(actor_lids[0])

    @staticmethod
    def create_for_actor(
        actor,
        username,
        password,
        role="accountant_cashier",
        ledger_id=None,
        ledger_ids=None,
        account_mode="single",
        **kwargs,
    ):
        """带执行者权限与多账套边界强校验的团队成员创建入口（自动写入 user_ledgers 与审计日志）。"""
        req_lids = _normalize_ledger_ids(ledger_ids or ([] if ledger_id is None else [ledger_id]))
        first_lid = req_lids[0] if req_lids else ledger_id
        safe_role, safe_primary_lid = AuthService.authorize_user_creation(actor, role, first_lid)
        from app.services.entitlement_service import EntitlementService
        EntitlementService.assert_can_create_member(actor, ledger_id=safe_primary_lid)

        actor_role = str(actor.get("role") or ROLE_VIEWER).strip()
        if req_lids:
            if actor_role != ROLE_ADMIN:
                actor_set = set(AuthService.get_authorized_ledger_ids(actor))
                if any(lid not in actor_set for lid in req_lids):
                    raise PermissionError("无权为未授权的账套分配团队成员")
            final_lids = req_lids
        else:
            final_lids = [safe_primary_lid] if safe_primary_lid is not None else []

        final_mode = "multi" if len(final_lids) > 1 else _normalize_account_mode(account_mode)
        created = AuthService.create(
            username,
            password,
            role=safe_role,
            ledger_id=final_lids[0] if final_lids else None,
            account_mode=final_mode,
            ledger_ids=final_lids,
            **kwargs,
        )
        if final_lids:
            try:
                AuthService.log_audit(
                    final_lids[0],
                    action="create_member",
                    module="users",
                    detail=f"创建成员 {username}（角色：{AuthService.get_role_label(safe_role)}，授权账套：{final_lids}）",
                    user_id=actor.get("id"),
                    operator_name=actor.get("username"),
                    target_table="users",
                    target_id=getattr(created, "id", None),
                )
            except Exception:
                pass
        return created

    @staticmethod
    def _assert_actor_can_manage_target(actor, target_user) -> list[int]:
        """校验操作者对目标成员的管理权限边界并返回操作者已授权账套集合。"""
        if not actor or not AuthService.check_permission(actor, "manage_users"):
            raise PermissionError("无权管理成员账号：仅管理员、老板或全能企业主可执行此操作")
        if target_user is None:
            raise FileNotFoundError("目标成员账号不存在")
        actor_role = str(actor.get("role") or ROLE_VIEWER).strip()
        if actor_role == ROLE_ADMIN:
            return AuthService.get_authorized_ledger_ids(actor)

        target_role = str(getattr(target_user, "role", "") or "").strip()
        if target_role in (ROLE_ADMIN, ROLE_BOSS, ROLE_TENANT_ADMIN):
            raise PermissionError("无权修改管理员、老板或同级企业主账号")

        actor_lids = AuthService.get_authorized_ledger_ids(actor)
        actor_set = set(actor_lids)
        if not actor_set:
            raise PermissionError("当前账号未绑定任何账套，无权管理成员")
        target_lids = AuthService.get_authorized_ledger_ids({
            "id": target_user.id,
            "role": target_role,
            "ledger_id": target_user.ledger_id,
        })
        if not target_lids or not set(target_lids).issubset(actor_set):
            raise PermissionError("无权管理未绑定账套或跨其他企业账套的成员账号")
        return actor_lids

    @staticmethod
    def set_user_ledgers(actor, target_user_id, bindings) -> list[dict]:
        """按执行者多账套边界原子重置目标成员的授权账套列表，并递增 token_version 促使其重新鉴权。"""
        uid = int(target_user_id)
        target_user = run_async(_auth_repo.get_by_id(uid))
        actor_lids = AuthService._assert_actor_can_manage_target(actor, target_user)
        actor_role = str(actor.get("role") or ROLE_VIEWER).strip()
        actor_set = set(actor_lids)

        clean_bindings = []
        for item in bindings or []:
            if isinstance(item, dict):
                lid = int(item.get("ledger_id") or 0)
                r_in = str(item.get("role_in_ledger") or target_user.role or "").strip()
                is_def = bool(item.get("is_default"))
            else:
                lid = int(item or 0)
                r_in = str(target_user.role or "").strip()
                is_def = False
            if lid <= 0:
                continue
            if actor_role != ROLE_ADMIN:
                if lid not in actor_set:
                    raise PermissionError(f"无权授予未授权账套（ID={lid}）给团队成员")
                if r_in not in MANAGED_MEMBER_ROLES:
                    raise PermissionError("无权在账套中授予管理员或老板角色")
            clean_bindings.append({"ledger_id": lid, "role_in_ledger": r_in, "is_default": is_def})

        if actor_role != ROLE_ADMIN and not clean_bindings:
            raise ValueError("至少须保留 1 个授权账套；如需撤销访问请停用成员账号")

        updated = run_async_write(
            _auth_repo.set_user_ledgers(uid, clean_bindings, fallback_role=target_user.role, bump_token_version=True),
            ledger_id=None,
            invalidate_global=True,
        )
        from app.security import invalidate_user_auth_cache
        invalidate_user_auth_cache(uid)
        audit_lid = clean_bindings[0]["ledger_id"] if clean_bindings else (actor_lids[0] if actor_lids else None)
        if audit_lid:
            try:
                AuthService.log_audit(
                    audit_lid,
                    action="set_user_ledgers",
                    module="users",
                    detail=f"调整成员 {target_user.username} 多账套授权 -> {[b['ledger_id'] for b in clean_bindings]}",
                    user_id=actor.get("id"),
                    operator_name=actor.get("username"),
                    target_table="user_ledgers",
                    target_id=uid,
                )
            except Exception:
                pass
        return updated

    @staticmethod
    def create_own_ledger(
        actor,
        name: str,
        company: str = "",
        tax_id: str = "",
        accounting_standard: str = "small_enterprise",
    ) -> dict:
        """为超级管理员或多账套模式（`account_mode=='multi'`）下的老板/企业主/财务主管创建名下新账套并自动绑定。"""
        if not actor or not isinstance(actor, dict):
            raise PermissionError("请先登录")
        actor_role = str(actor.get("role") or ROLE_VIEWER).strip()
        if not AuthService.check_permission(actor, "manage_own_ledgers"):
            raise PermissionError("当前角色无权新增企业账套")

        uid = int(actor.get("id") or 0)
        db_user = run_async(_auth_repo.get_by_id(uid)) if uid > 0 else None
        effective_mode = _normalize_account_mode(
            getattr(db_user, "account_mode", None) if db_user is not None else actor.get("account_mode", "single")
        )
        if actor_role != ROLE_ADMIN and effective_mode != "multi":
            raise PermissionError("当前账号为单一账套模式，无权新增账套；请使用多账套模式账号操作")
        from app.services.entitlement_service import EntitlementService
        EntitlementService.assert_can_create_ledger(actor)

        clean_name = str(name or "").strip()
        clean_company = str(company or clean_name).strip()
        if len(clean_name) < 2:
            raise ValueError("请填写至少 2 个字符的账套名称")

        std_raw = str(accounting_standard or "small_enterprise").strip().lower()
        tpl_std = "enterprise" if std_raw == "enterprise" else "small_business"
        settings_payload = {}
        clean_tax = str(tax_id or "").strip()
        if clean_tax:
            settings_payload["tax_id"] = clean_tax
        settings_payload["accounting_standard"] = std_raw

        today = date.today()
        from app.services.account_service import AccountService
        from app.services.ledger_service import LedgerService

        new_lid = LedgerService.create(
            name=clean_name,
            company=clean_company,
            currency="CNY",
            fiscal_start=f"{today.year}-01-01",
            fiscal_end=f"{today.year}-12-31",
            settings=json.dumps(settings_payload, ensure_ascii=False),
        )
        if not new_lid:
            raise RuntimeError("账套创建失败，请稍后重试")

        if db_user is not None:
            run_async_write(
                _auth_repo.add_user_ledger_binding(
                    uid, int(new_lid), role_in_ledger=actor_role, is_default=False
                ),
                ledger_id=int(new_lid),
                invalidate_global=True,
            )
            from app.security import invalidate_user_auth_cache
            invalidate_user_auth_cache(uid)

        try:
            existing_accs = AccountService.get_all(int(new_lid)) or []
            if len(existing_accs) < 10:
                AccountService.import_from_template(int(new_lid), tpl_std)
        except Exception:
            pass
        try:
            from database.connection import init_system_templates
            init_system_templates(int(new_lid))
        except Exception:
            pass
        invalidate_all_cache()

        try:
            AuthService.log_audit(
                int(new_lid),
                action="create_own_ledger",
                module="ledger",
                detail=f"新增名下账套「{clean_name}」（企业：{clean_company}，准则：{tpl_std}）",
                user_id=actor.get("id"),
                operator_name=actor.get("username"),
                target_table="ledgers",
                target_id=int(new_lid),
            )
        except Exception:
            pass

        return {
            "id": int(new_lid),
            "name": clean_name,
            "company": clean_company,
            "tax_id": clean_tax,
            "accounting_standard": tpl_std,
        }

    @staticmethod
    def update_user_member(
        actor,
        target_user_id,
        *,
        role=None,
        ledger_ids=None,
        is_active=None,
        reset_password=None,
        display_name=None,
        phone=None,
        account_mode=None,
    ) -> dict:
        """统一团队成员编辑入口（角色调整/多账套授权/启停/重置密码），敏感变更即刻递增 token_version 踢下线并记审计日志。"""
        uid = int(target_user_id)
        target_user = run_async(_auth_repo.get_by_id(uid))
        actor_lids = AuthService._assert_actor_can_manage_target(actor, target_user)
        actor_role = str(actor.get("role") or ROLE_VIEWER).strip()
        actor_set = set(actor_lids)

        if int(actor.get("id") or 0) == uid and is_active is not None and not bool(is_active):
            raise PermissionError("不能停用当前正在登录的本人账号")

        fields = {}
        bump_tv = False
        changes = []

        if role is not None:
            clean_role = str(role).strip()
            if clean_role not in ALL_INTERNAL_CREATABLE_ROLES:
                raise ValueError(f"不支持的用户角色: {clean_role}")
            if actor_role != ROLE_ADMIN and clean_role not in MANAGED_MEMBER_ROLES:
                raise PermissionError("无权将成员提权为管理员或老板")
            if clean_role != target_user.role:
                fields["role"] = clean_role
                bump_tv = True
                changes.append(f"角色:{target_user.role}->{clean_role}")

        if is_active is not None:
            new_active = 1 if bool(is_active) else 0
            if int(getattr(target_user, "is_active", 1) or 0) != new_active:
                fields["is_active"] = new_active
                if new_active == 0:
                    bump_tv = True
                changes.append("停用账号" if new_active == 0 else "启用账号")

        if reset_password is not None and str(reset_password) != "":
            from app.services.sms_service import validate_password_strength
            validate_password_strength(str(reset_password))
            fields["password_hash"] = AuthService.hash_password(str(reset_password))
            bump_tv = True
            changes.append("重置密码")

        if display_name is not None:
            fields["display_name"] = str(display_name).strip()
        if phone is not None:
            fields["phone"] = str(phone).strip()
        if account_mode is not None:
            fields["account_mode"] = _normalize_account_mode(account_mode)

        clean_bindings = None
        if ledger_ids is not None:
            norm_lids = _normalize_ledger_ids(ledger_ids)
            if actor_role != ROLE_ADMIN:
                if not norm_lids:
                    raise ValueError("至少须保留 1 个授权账套；如需撤销访问请停用成员账号")
                if any(lid not in actor_set for lid in norm_lids):
                    raise PermissionError("无权授予未授权的企业账套")
            eff_role_for_bind = fields.get("role", target_user.role)
            clean_bindings = [
                {"ledger_id": lid, "role_in_ledger": eff_role_for_bind, "is_default": (idx == 0)}
                for idx, lid in enumerate(norm_lids)
            ]
            bump_tv = True
            changes.append(f"授权账套:{norm_lids}")

        run_async_write(
            _auth_repo.update_member_atomic(
                uid,
                fields=fields,
                bindings=clean_bindings,
                bump_token_version=bump_tv,
            ),
            ledger_id=None,
            invalidate_global=True,
        )
        from app.security import invalidate_user_auth_cache
        invalidate_user_auth_cache(uid)

        audit_lid = None
        if clean_bindings:
            audit_lid = clean_bindings[0]["ledger_id"]
        elif target_user.ledger_id:
            audit_lid = int(target_user.ledger_id)
        elif actor_lids:
            audit_lid = int(actor_lids[0])
        if audit_lid and changes:
            try:
                AuthService.log_audit(
                    audit_lid,
                    action="update_member",
                    module="users",
                    detail=f"更新成员 {target_user.username}（{', '.join(changes)}）",
                    user_id=actor.get("id"),
                    operator_name=actor.get("username"),
                    target_table="users",
                    target_id=uid,
                )
            except Exception:
                pass
        return AuthService.get_by_id(uid)

    @staticmethod
    def get_members_for_actor(actor, ledger_id=None, include_portal: bool = False) -> list[dict]:
        """按执行者账套权限范围批量查询可见成员列表（含多账套绑定明细，零 N+1 查询）。"""
        if not actor or not isinstance(actor, dict):
            return []
        actor_role = str(actor.get("role") or ROLE_VIEWER).strip()
        if actor_role == ROLE_ADMIN:
            raw_users = AuthService.get_all(ledger_id=ledger_id) or []
        else:
            actor_lids = AuthService.get_authorized_ledger_ids(actor)
            if not actor_lids:
                return []
            if ledger_id is not None:
                if int(ledger_id) not in set(actor_lids):
                    raise PermissionError("无权查看未授权账套的成员列表")
                target_lids = [int(ledger_id)]
            else:
                target_lids = actor_lids
            raw_users = run_async(_auth_repo.get_users_by_ledger_ids(target_lids)) or []

        filtered = []
        for u in raw_users:
            r = str(u.get("role") or ROLE_VIEWER)
            if not include_portal and r == ROLE_CLIENT_PORTAL:
                continue
            filtered.append(u)

        uids = [int(u["id"]) for u in filtered if u.get("id") is not None]
        bmap = run_async(_auth_repo.get_bindings_map(uids)) if uids else {}

        out = []
        for u in filtered:
            uid = int(u["id"])
            bindings = bmap.get(uid, [])
            auth_lids = _normalize_ledger_ids(
                [b["ledger_id"] for b in bindings] if bindings else ([u["ledger_id"]] if u.get("ledger_id") else [])
            )
            mode = "multi" if len(auth_lids) > 1 else _normalize_account_mode(u.get("account_mode", "single"))
            role = str(u.get("role") or ROLE_VIEWER)
            out.append({
                "id": uid,
                "username": u.get("username", ""),
                "role": role,
                "role_label": AuthService.get_role_label(role),
                "ledger_id": u.get("ledger_id"),
                "account_mode": mode,
                "authorized_ledger_ids": auth_lids,
                "ledger_bindings": bindings,
                "display_name": u.get("display_name") or "",
                "phone": u.get("phone") or "",
                "is_active": int(u.get("is_active", 1) or 0),
                "token_version": int(u.get("token_version", 1) or 1),
                "created_at": u.get("created_at"),
            })
        return out

    @staticmethod
    def get_by_id(user_id):
        """按用户 ID 查询账号完整基础信息字典（含 `account_mode` 与 `authorized_ledger_ids`，剔除密码哈希）。"""
        user = run_async(_auth_repo.get_by_id(int(user_id)))
        if user is None:
            return None
        bindings = AuthService.get_user_ledger_bindings(user.id)
        auth_ids = _normalize_ledger_ids(
            [b["ledger_id"] for b in bindings] if bindings else ([user.ledger_id] if user.ledger_id is not None else [])
        )
        return AuthService._build_user_dict(user, auth_ids)

    @staticmethod
    def authenticate(username, password):
        """校验用户名密码与启用状态，自动升级遗留 SHA-256 哈希为 bcrypt，并返回含多账套信息的标准用户字典。"""
        user = run_async(_auth_repo.get_by_username(username=username))
        if user is None:
            return None
        if hasattr(user, "is_active") and not user.is_active:
            return None
        if AuthService.verify_password(password, user.password_hash):
            if not str(user.password_hash or "").startswith("$2"):
                try:
                    upgraded_hash = AuthService.hash_password(password)
                    run_async(_auth_repo.update(user.id, password_hash=upgraded_hash, _rehash_only=True))
                except Exception:
                    pass
            bindings = AuthService.get_user_ledger_bindings(user.id)
            auth_ids = _normalize_ledger_ids(
                [b["ledger_id"] for b in bindings] if bindings else ([user.ledger_id] if user.ledger_id is not None else [])
            )
            return AuthService._build_user_dict(user, auth_ids)
        return None

    @staticmethod
    def get_all(ledger_id=None):
        """查询全部用户或指定账套下的内部成员账号列表（Core 投影 + 隔离缓存）。"""
        if ledger_id is None:
            hit, val = get_global_cached("users_all", (), repo_modules=_AUTH_MODS)
            if hit:
                return val
            read_token = begin_cache_read()
            res = run_async(_auth_repo.get_all_dicts(ledger_id=None))
            set_global_cached("users_all", (), res, repo_modules=_AUTH_MODS, read_token=read_token)
            return res
        hit, val = get_ledger_cached(ledger_id, "users_ledger", (), repo_modules=_AUTH_MODS)
        if hit:
            return val
        read_token = begin_cache_read(ledger_id)
        res = run_async(_auth_repo.get_all_dicts(ledger_id=ledger_id))
        set_ledger_cached(ledger_id, "users_ledger", (), res, repo_modules=_AUTH_MODS, read_token=read_token)
        return res

    @staticmethod
    def update(user_id, **kwargs):
        """更新用户资料、角色或启停状态，并立即失效其进程内认证与只读缓存。"""
        res = to_dict(run_async_write(_auth_repo.update(user_id, **kwargs), ledger_id=None, invalidate_global=True))
        from app.security import invalidate_user_auth_cache
        invalidate_user_auth_cache(user_id)
        return res

    @staticmethod
    def delete(user_id):
        """删除指定用户账号并立即失效其进程内认证与只读缓存。"""
        res = to_dict(run_async_write(_auth_repo.delete(user_id), ledger_id=None, invalidate_global=True))
        from app.security import invalidate_user_auth_cache
        invalidate_user_auth_cache(user_id)
        return res

    @staticmethod
    def change_password(user_id, new_password):
        """修改用户登录密码、递增 token_version 使历史会话即时失效并刷新缓存。"""
        password_hash = AuthService.hash_password(new_password)
        res = to_dict(run_async_write(_auth_repo.update(user_id, password_hash=password_hash), ledger_id=None, invalidate_global=True))
        from app.security import invalidate_user_auth_cache
        invalidate_user_auth_cache(user_id)
        return res

    @staticmethod
    def change_own_password(actor: dict, old_password: str, new_password: str) -> dict:
        """已登录用户自助修改本人登录密码：校验旧密码与新密码强度、原子递增 `token_version` 作废旧设备并记录审计日志。"""
        if not actor or not isinstance(actor, dict):
            raise PermissionError("请先登录")
        uid = int(actor.get("id") or 0)
        if uid <= 0:
            raise PermissionError("无效的当前登录身份")

        db_user = run_async(_auth_repo.get_by_id(uid))
        if db_user is None or (hasattr(db_user, "is_active") and not db_user.is_active):
            raise PermissionError("当前账号不存在或已被停用")

        old_pwd = str(old_password or "")
        if not old_pwd or not AuthService.verify_password(old_pwd, db_user.password_hash):
            raise ValueError("当前密码不正确")

        from app.services.sms_service import validate_password_strength
        new_pwd = validate_password_strength(new_password)
        if new_pwd == old_pwd:
            raise ValueError("新密码不能与当前密码相同")

        password_hash = AuthService.hash_password(new_pwd)
        run_async_write(
            _auth_repo.update(uid, password_hash=password_hash),
            ledger_id=None,
            invalidate_global=True,
        )
        from app.security import invalidate_user_auth_cache
        invalidate_user_auth_cache(uid)

        updated_user = AuthService.get_by_id(uid)
        if updated_user is None:
            raise RuntimeError("密码已更新，但重新读取账号信息失败")

        audit_lid = updated_user.get("ledger_id")
        if not audit_lid:
            auth_lids = updated_user.get("authorized_ledger_ids") or []
            audit_lid = auth_lids[0] if auth_lids else None
        if audit_lid:
            try:
                AuthService.log_audit(
                    int(audit_lid),
                    action="change_own_password",
                    module="auth",
                    detail=f"用户 {updated_user['username']} 自助修改登录密码并作废历史设备令牌",
                    user_id=uid,
                    operator_name=updated_user["username"],
                    target_table="users",
                    target_id=uid,
                )
            except Exception:
                pass

        return {
            "user": updated_user,
            "token_version": int(updated_user.get("token_version") or 1),
            "message": "密码修改成功，其他设备的旧登录态已即时失效",
        }

    @staticmethod
    def log_audit(ledger_id, action, **kwargs):
        """向指定账套写入一条操作审计日志记录。"""
        if ledger_id is None:
            return None
        return to_dict(
            run_async_write(
                _audit_repo.add_log(int(ledger_id), action=str(action), **kwargs),
                ledger_id=int(ledger_id),
            )
        )

    @staticmethod
    def get_audit_logs(ledger_id, limit=50, module=None, action=None, start_date=None, end_date=None):
        """按模块、动作与日期区间分页查询指定账套的操作审计日志。"""
        return to_dict(
            run_async(
                _audit_repo.get_logs(
                    ledger_id,
                    limit=limit,
                    module=module,
                    action=action,
                    start_date=start_date,
                    end_date=end_date,
                )
            )
        )
