"""认证服务层 — 使用 Repository 模式"""
from app.services._utils import run_async, to_dict
from app.services._cache import (
    begin_cache_read,
    get_global_cached,
    get_ledger_cached,
    run_async_write,
    set_global_cached,
    set_ledger_cached,
)
import bcrypt
import hashlib
import hmac
from app.repository import auth_repository as _auth_repo_mod
from app.repository.auth_repository import AuthRepository, AuditRepository

_auth_repo = AuthRepository()
_audit_repo = AuditRepository()
_AUTH_MODS = (_auth_repo_mod,)

# ── 角色与权限常量 ──
ROLE_ADMIN = "admin"
ROLE_TENANT_ADMIN = "tenant_admin"  # SaaS 自助注册企业管理员：本账套全权限，严禁跨账套
ROLE_ACCOUNTANT = "accountant"
ROLE_REVIEWER = "reviewer"
ROLE_POSTER = "poster"
ROLE_VIEWER = "viewer"
ROLE_CLIENT_PORTAL = "client_portal"

PERMISSIONS = {
    "create_voucher": {ROLE_ADMIN, ROLE_TENANT_ADMIN, ROLE_ACCOUNTANT},
    "edit_voucher": {ROLE_ADMIN, ROLE_TENANT_ADMIN, ROLE_ACCOUNTANT},
    "delete_voucher": {ROLE_ADMIN, ROLE_TENANT_ADMIN, ROLE_ACCOUNTANT},
    "submit_review": {ROLE_ADMIN, ROLE_TENANT_ADMIN, ROLE_ACCOUNTANT},
    "approve_voucher": {ROLE_ADMIN, ROLE_TENANT_ADMIN, ROLE_REVIEWER},
    "reject_voucher": {ROLE_ADMIN, ROLE_TENANT_ADMIN, ROLE_REVIEWER},
    "post_voucher": {ROLE_ADMIN, ROLE_TENANT_ADMIN, ROLE_POSTER},
    "reverse_voucher": {ROLE_ADMIN, ROLE_TENANT_ADMIN, ROLE_POSTER},
    "manage_users": {ROLE_ADMIN, ROLE_TENANT_ADMIN},
    "manage_settings": {ROLE_ADMIN, ROLE_TENANT_ADMIN},
    "view_reports": {ROLE_ADMIN, ROLE_TENANT_ADMIN, ROLE_ACCOUNTANT, ROLE_REVIEWER, ROLE_POSTER, ROLE_VIEWER},
    "export_data": {ROLE_ADMIN, ROLE_TENANT_ADMIN, ROLE_ACCOUNTANT},
    "manage_ledger": {ROLE_ADMIN},
    "manage_global_accounts": {ROLE_ADMIN},
    "manage_budget": {ROLE_ADMIN, ROLE_TENANT_ADMIN, ROLE_ACCOUNTANT},
    "manage_tax": {ROLE_ADMIN, ROLE_TENANT_ADMIN, ROLE_ACCOUNTANT},
    "manage_period": {ROLE_ADMIN, ROLE_TENANT_ADMIN, ROLE_ACCOUNTANT},
    "manage_fixed_asset": {ROLE_ADMIN, ROLE_TENANT_ADMIN, ROLE_ACCOUNTANT},
    "manage_invoice": {ROLE_ADMIN, ROLE_TENANT_ADMIN, ROLE_ACCOUNTANT},
    "manage_cash_flow": {ROLE_ADMIN, ROLE_TENANT_ADMIN, ROLE_ACCOUNTANT},
    "manage_auxiliary": {ROLE_ADMIN, ROLE_TENANT_ADMIN, ROLE_ACCOUNTANT},
    "manage_bank_account": {ROLE_ADMIN, ROLE_TENANT_ADMIN, ROLE_ACCOUNTANT},
    "manage_counterparty": {ROLE_ADMIN, ROLE_TENANT_ADMIN, ROLE_ACCOUNTANT},
    "manage_arap": {ROLE_ADMIN, ROLE_TENANT_ADMIN, ROLE_ACCOUNTANT},
    "view_arap": {ROLE_ADMIN, ROLE_TENANT_ADMIN, ROLE_ACCOUNTANT, ROLE_REVIEWER, ROLE_POSTER, ROLE_VIEWER},
    "portal_access": {ROLE_ADMIN, ROLE_CLIENT_PORTAL},
    "manage_ai_rules": {ROLE_ADMIN, ROLE_TENANT_ADMIN},
    "view_audit_log": {ROLE_ADMIN, ROLE_TENANT_ADMIN},
    "backup_restore": {ROLE_ADMIN},
}


class AuthService:
    """用户认证与权限管理"""

    @staticmethod
    def hash_password(password):
        """使用 bcrypt 哈希密码"""
        return bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=12)).decode()

    @staticmethod
    def verify_password(password, password_hash):
        """验证密码 — 支持 bcrypt 和旧版 SHA-256/SHA-1"""
        # bcrypt hashes start with $2b$/$2a$/$2y$
        if password_hash.startswith("$2"):
            return bcrypt.checkpw(password.encode(), password_hash.encode())
        # legacy SHA-256 hash (64 hex chars)
        if len(password_hash) == 64:
            return hmac.compare_digest(hashlib.sha256(password.encode()).hexdigest(), password_hash)
        # legacy SHA-1 hash (40 hex chars)
        return hmac.compare_digest(hashlib.sha1(password.encode()).hexdigest(), password_hash)

    @staticmethod
    def create(username, password, role="user", ledger_id=None, **kwargs):
        """创建系统用户账号并对密码执行 bcrypt 安全哈希后入库，同时失效用户缓存。"""
        password_hash = AuthService.hash_password(password)
        return run_async_write(
            _auth_repo.create(
                username=username, password_hash=password_hash,
                role=role, ledger_id=ledger_id, **kwargs,
            ),
            ledger_id=ledger_id,
            invalidate_global=True,
        )

    @staticmethod
    def authorize_user_creation(actor, target_role: str, target_ledger_id=None) -> tuple[str, int | None]:
        """校验操作者是否有权创建指定角色与账套归属的内部用户（防止低权限提权为全局 admin 或跨账套建号）。"""
        if not actor or not AuthService.check_permission(actor, "manage_users"):
            raise PermissionError("无权创建用户：仅管理员或企业管理员可执行此操作")

        actor_role = str(actor.get("role") or ROLE_VIEWER).strip()
        clean_role = str(target_role or "").strip()
        allowed_all = {ROLE_ADMIN, ROLE_TENANT_ADMIN, ROLE_ACCOUNTANT, ROLE_REVIEWER, ROLE_POSTER, ROLE_VIEWER}
        allowed_tenant = {ROLE_ACCOUNTANT, ROLE_REVIEWER, ROLE_POSTER, ROLE_VIEWER}

        if clean_role not in allowed_all:
            raise ValueError(f"不支持的用户角色: {clean_role}")

        if actor_role == ROLE_ADMIN:
            lid = int(target_ledger_id) if target_ledger_id not in (None, "") else None
            return clean_role, lid

        # tenant_admin 仅可在自身绑定账套内创建普通内部成员，严禁授予 admin / tenant_admin 或跨账套创建
        actor_lid = actor.get("ledger_id")
        if actor_lid in (None, ""):
            raise PermissionError("当前账号未绑定账套，无权创建成员")
        if clean_role not in allowed_tenant:
            raise PermissionError("无权授予管理员角色：仅全局管理员可创建管理员账号")
        if target_ledger_id not in (None, "") and int(target_ledger_id) != int(actor_lid):
            raise PermissionError("无权为其他账套创建用户")
        return clean_role, int(actor_lid)

    @staticmethod
    def create_for_actor(actor, username, password, role="accountant", ledger_id=None, **kwargs):
        """带执行者权限与账套归属强校验的用户创建入口。"""
        safe_role, safe_lid = AuthService.authorize_user_creation(actor, role, ledger_id)
        return AuthService.create(username, password, role=safe_role, ledger_id=safe_lid, **kwargs)

    @staticmethod
    def get_by_id(user_id):
        """按用户 ID 查询账号基础信息字典（剔除密码哈希敏感字段）。"""
        user = run_async(_auth_repo.get_by_id(int(user_id)))
        if user is None:
            return None
        return {
            "id": user.id,
            "username": user.username,
            "role": user.role,
            "ledger_id": user.ledger_id,
            "counterparty_id": getattr(user, "counterparty_id", None),
            "display_name": getattr(user, "display_name", None),
            "phone": getattr(user, "phone", None),
            "token_version": int(getattr(user, "token_version", None) or 1),
            "is_active": user.is_active if hasattr(user, "is_active") else 1,
            "created_at": user.created_at if hasattr(user, "created_at") else None,
        }

    @staticmethod
    def authenticate(username, password):
        """校验用户名密码与启用状态，并在命中遗留 SHA-256 哈希时自动升级为 bcrypt。"""
        user = run_async(_auth_repo.get_by_username(username=username))
        if user is None:
            return None
        # 检查用户是否激活
        if hasattr(user, 'is_active') and not user.is_active:
            return None
        if AuthService.verify_password(password, user.password_hash):
            # 透明升级遗留 SHA-256 / SHA-1 密码哈希至 bcrypt（不增加 token_version）
            if not str(user.password_hash or "").startswith("$2"):
                try:
                    upgraded_hash = AuthService.hash_password(password)
                    run_async(_auth_repo.update(user.id, password_hash=upgraded_hash, _rehash_only=True))
                except Exception:
                    pass
            return {
                "id": user.id,
                "username": user.username,
                "role": user.role,
                "ledger_id": user.ledger_id,
                "counterparty_id": getattr(user, "counterparty_id", None),
                "display_name": getattr(user, "display_name", None),
                "token_version": int(getattr(user, "token_version", None) or 1),
                "is_active": user.is_active if hasattr(user, 'is_active') else 1,
                "created_at": user.created_at if hasattr(user, 'created_at') else None,
            }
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
    def check_permission(user, permission):
        """依据角色权限矩阵判断当前用户是否具备指定业务操作权限。"""
        if not user:
            return False
        role = user.get("role", ROLE_VIEWER)
        if role == ROLE_ADMIN:
            return True
        return role in PERMISSIONS.get(permission, set())

    @staticmethod
    def get_audit_logs(ledger_id, limit=50, module=None, action=None, start_date=None, end_date=None):
        """按模块、动作与日期区间分页查询指定账套的操作审计日志。"""
        return to_dict(run_async(_audit_repo.get_logs(ledger_id, limit=limit, module=module, action=action)))
