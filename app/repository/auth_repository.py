"""认证与审计仓储 — 管理用户账号、多账套权限绑定、角色状态及系统操作审计日志。"""
from sqlalchemy import delete, or_, select
from sqlalchemy.exc import OperationalError
from app.models.audit_log import AuditLog
from app.models.base import get_db as _default_get_db, get_db, get_read_db, get_write_db
from app.models.user import User
from app.models.user_ledger import UserLedger
from .base import BaseRepository


def _read_db():
    """优先使用无提交只读会话；若单元测试重写了模块级 get_db 则自动兼容回退。"""
    return get_read_db() if get_db is _default_get_db else get_db()


def _write_db():
    """优先使用串行独占写事务；若单元测试重写了模块级 get_db 则自动兼容回退。"""
    return get_write_db() if get_db is _default_get_db else get_db()


def _normalize_bindings(bindings: list, fallback_role: str) -> list[dict]:
    """将多种形式的账套绑定输入标准化为去重后的 `{ledger_id, role_in_ledger, is_default}` 列表。"""
    seen: set[int] = set()
    normalized: list[dict] = []
    for item in bindings or []:
        if isinstance(item, dict):
            raw_lid = item.get("ledger_id")
            if raw_lid in (None, ""):
                continue
            lid = int(raw_lid)
            role_val = str(item.get("role_in_ledger") or fallback_role or "").strip() or None
            is_def = 1 if item.get("is_default") else 0
        else:
            if item in (None, ""):
                continue
            lid = int(item)
            role_val = str(fallback_role or "").strip() or None
            is_def = 0
        if lid <= 0 or lid in seen:
            continue
        seen.add(lid)
        normalized.append({"ledger_id": lid, "role_in_ledger": role_val, "is_default": is_def})

    if normalized and not any(b["is_default"] for b in normalized):
        normalized[0]["is_default"] = 1
    elif normalized:
        found_default = False
        for b in normalized:
            if b["is_default"] and not found_default:
                found_default = True
            else:
                b["is_default"] = 0
    return normalized


class AuthRepository(BaseRepository):
    """用户账号认证、多账套授权绑定与角色权限数据访问仓储。"""
    model = User

    async def get_by_username(self, username: str):
        """按用户名异步查询用户 ORM 记录。"""
        async with _read_db() as session:
            stmt = select(User).where(User.username == username)
            result = await session.execute(stmt)
            return result.scalar_one_or_none()

    async def get_by_id(self, user_id: int):
        """按用户 ID 异步查询用户 ORM 记录。"""
        async with _read_db() as session:
            return await session.get(User, user_id)

    async def get_all(self, ledger_id: int = None):
        """查询全部用户或按账套 ID（含多账套关联表）筛选内部成员列表。"""
        async with _read_db() as session:
            stmt = select(User)
            if ledger_id is not None:
                lid = int(ledger_id)
                subq = select(UserLedger.user_id).where(UserLedger.ledger_id == lid)
                stmt = stmt.where(or_(User.ledger_id == lid, User.id.in_(subq)))
            result = await session.execute(stmt)
            return result.scalars().all()

    async def get_all_dicts(self, ledger_id: int = None) -> list[dict]:
        """以只读 Core 投影查询用户字典列表（兼容多账套关联筛选），跳过全量 ORM 转换。"""
        tbl = User.__table__
        async with _read_db() as session:
            stmt = select(tbl)
            if ledger_id is not None:
                lid = int(ledger_id)
                subq = select(UserLedger.user_id).where(UserLedger.ledger_id == lid)
                stmt = stmt.where(or_(tbl.c.ledger_id == lid, tbl.c.id.in_(subq)))
            res = await session.execute(stmt)
            return [dict(r) for r in res.mappings().all()]

    async def get_users_by_ledger_ids(self, ledger_ids: list[int]) -> list[dict]:
        """批量查询归属于指定账套集合（主账套或 user_ledgers 绑定）的全部用户字典。"""
        clean_ids = sorted({int(x) for x in (ledger_ids or []) if x is not None and int(x) > 0})
        if not clean_ids:
            return []
        tbl = User.__table__
        async with _read_db() as session:
            subq = select(UserLedger.user_id).where(UserLedger.ledger_id.in_(clean_ids))
            stmt = select(tbl).where(or_(tbl.c.ledger_id.in_(clean_ids), tbl.c.id.in_(subq))).order_by(tbl.c.id.asc())
            res = await session.execute(stmt)
            return [dict(r) for r in res.mappings().all()]

    async def get_user_ledger_bindings(self, user_id: int) -> list[dict]:
        """查询指定用户在 `user_ledgers` 中的全部账套授权绑定（默认账套置顶；兼容未迁移旧库）。"""
        uid = int(user_id)
        if uid <= 0:
            return []
        try:
            async with _read_db() as session:
                stmt = (
                    select(UserLedger)
                    .where(UserLedger.user_id == uid)
                    .order_by(UserLedger.is_default.desc(), UserLedger.ledger_id.asc())
                )
                rows = (await session.execute(stmt)).scalars().all()
                return [
                    {
                        "id": r.id,
                        "user_id": r.user_id,
                        "ledger_id": r.ledger_id,
                        "role_in_ledger": r.role_in_ledger,
                        "is_default": bool(r.is_default),
                        "created_at": r.created_at,
                    }
                    for r in rows
                ]
        except OperationalError as exc:
            if "no such table" in str(exc).lower():
                return []
            raise

    async def get_bindings_map(self, user_ids: list[int] = None) -> dict[int, list[dict]]:
        """批量查询多个用户的多账套绑定映射 `{user_id: [bindings]}`，消除成员列表 N+1 查询（兼容未迁移旧库）。"""
        try:
            async with _read_db() as session:
                stmt = select(UserLedger).order_by(
                    UserLedger.user_id.asc(),
                    UserLedger.is_default.desc(),
                    UserLedger.ledger_id.asc(),
                )
                if user_ids is not None:
                    clean = sorted({int(uid) for uid in user_ids if uid is not None and int(uid) > 0})
                    if not clean:
                        return {}
                    stmt = stmt.where(UserLedger.user_id.in_(clean))
                rows = (await session.execute(stmt)).scalars().all()
                out: dict[int, list[dict]] = {}
                for r in rows:
                    out.setdefault(int(r.user_id), []).append({
                        "id": r.id,
                        "user_id": r.user_id,
                        "ledger_id": r.ledger_id,
                        "role_in_ledger": r.role_in_ledger,
                        "is_default": bool(r.is_default),
                        "created_at": r.created_at,
                    })
                return out
        except OperationalError as exc:
            if "no such table" in str(exc).lower():
                return {}
            raise

    async def create(
        self,
        username: str,
        password_hash: str,
        role: str = "user",
        ledger_id: int = None,
        account_mode: str = "single",
        ledger_bindings: list = None,
        **kwargs,
    ):
        """单事务持久化新建系统用户账号并同步写入多账套 `user_ledgers` 关联记录。"""
        mode = str(account_mode or "single").strip().lower()
        if mode not in ("single", "multi"):
            mode = "single"
        norm_bindings = _normalize_bindings(ledger_bindings or ([] if ledger_id is None else [ledger_id]), role)
        if len(norm_bindings) > 1:
            mode = "multi"
        default_lid = next((b["ledger_id"] for b in norm_bindings if b["is_default"]), ledger_id)

        async with _write_db() as session:
            user = User(
                username=username,
                password_hash=password_hash,
                role=role,
                ledger_id=default_lid,
                account_mode=mode,
                **kwargs,
            )
            session.add(user)
            await session.flush()
            for b in norm_bindings:
                session.add(
                    UserLedger(
                        user_id=user.id,
                        ledger_id=b["ledger_id"],
                        role_in_ledger=b["role_in_ledger"] or role,
                        is_default=b["is_default"],
                    )
                )
            await session.flush()
            await session.refresh(user)
            return user

    async def set_user_ledgers(
        self,
        user_id: int,
        bindings: list,
        *,
        fallback_role: str = None,
        bump_token_version: bool = True,
    ) -> list[dict]:
        """单事务原子替换用户的多账套绑定、同步主账套与账套模式并按需递增 token_version。"""
        uid = int(user_id)
        async with _write_db() as session:
            user = await session.get(User, uid)
            if user is None:
                raise FileNotFoundError("目标用户不存在")
            role_for_fill = fallback_role or user.role
            norm = _normalize_bindings(bindings, role_for_fill)

            await session.execute(delete(UserLedger).where(UserLedger.user_id == uid))
            for b in norm:
                session.add(
                    UserLedger(
                        user_id=uid,
                        ledger_id=b["ledger_id"],
                        role_in_ledger=b["role_in_ledger"] or role_for_fill,
                        is_default=b["is_default"],
                    )
                )
            default_lid = next((b["ledger_id"] for b in norm if b["is_default"]), None)
            user.ledger_id = default_lid
            if len(norm) > 1:
                user.account_mode = "multi"
            if bump_token_version and hasattr(user, "token_version"):
                user.token_version = int(getattr(user, "token_version", None) or 1) + 1
            await session.flush()

            stmt = (
                select(UserLedger)
                .where(UserLedger.user_id == uid)
                .order_by(UserLedger.is_default.desc(), UserLedger.ledger_id.asc())
            )
            rows = (await session.execute(stmt)).scalars().all()
            return [
                {
                    "id": r.id,
                    "user_id": r.user_id,
                    "ledger_id": r.ledger_id,
                    "role_in_ledger": r.role_in_ledger,
                    "is_default": bool(r.is_default),
                    "created_at": r.created_at,
                }
                for r in rows
            ]

    async def add_user_ledger_binding(
        self,
        user_id: int,
        ledger_id: int,
        role_in_ledger: str = None,
        is_default: bool = False,
    ) -> dict:
        """幂等向指定用户追加单条账套授权绑定记录（用于名下新建账套即时授权）。"""
        uid = int(user_id)
        lid = int(ledger_id)
        async with _write_db() as session:
            user = await session.get(User, uid)
            if user is None:
                raise FileNotFoundError("目标用户不存在")
            existing = (
                await session.execute(
                    select(UserLedger).where(
                        UserLedger.user_id == uid,
                        UserLedger.ledger_id == lid,
                    )
                )
            ).scalar_one_or_none()
            if existing is None:
                has_any = (
                    await session.execute(
                        select(UserLedger.id).where(UserLedger.user_id == uid).limit(1)
                    )
                ).scalar_one_or_none() is not None
                make_def = 1 if (is_default or not has_any) else 0
                existing = UserLedger(
                    user_id=uid,
                    ledger_id=lid,
                    role_in_ledger=role_in_ledger or user.role,
                    is_default=make_def,
                )
                session.add(existing)
                if user.ledger_id is None or make_def == 1:
                    user.ledger_id = lid
                await session.flush()
                await session.refresh(existing)
            return {
                "id": existing.id,
                "user_id": existing.user_id,
                "ledger_id": existing.ledger_id,
                "role_in_ledger": existing.role_in_ledger,
                "is_default": bool(existing.is_default),
                "created_at": existing.created_at,
            }

    async def update(self, user_id: int, **kwargs):
        """按用户 ID 更新角色、密码哈希、启停状态、账套模式或 token_version。"""
        rehash_only = bool(kwargs.pop("_rehash_only", False))
        async with _write_db() as session:
            user = await session.get(User, user_id)
            if user:
                bump_tv = False
                if not rehash_only:
                    if any(k in kwargs for k in ("password_hash", "role", "ledger_id", "account_mode")):
                        bump_tv = True
                    if "is_active" in kwargs and not kwargs["is_active"]:
                        bump_tv = True
                for k, v in kwargs.items():
                    setattr(user, k, v)
                if bump_tv and hasattr(user, "token_version"):
                    user.token_version = int(getattr(user, "token_version", None) or 1) + 1
            return user

    async def update_member_atomic(
        self,
        user_id: int,
        *,
        fields: dict,
        bindings: list = None,
        bump_token_version: bool = False,
    ):
        """单事务原子更新成员资料、角色、启停状态、重置密码与多账套绑定，并按需递增 token_version。"""
        uid = int(user_id)
        async with _write_db() as session:
            user = await session.get(User, uid)
            if user is None:
                raise FileNotFoundError("目标用户不存在")
            for k, v in (fields or {}).items():
                setattr(user, k, v)
            if bindings is not None:
                norm = _normalize_bindings(bindings, user.role)
                await session.execute(delete(UserLedger).where(UserLedger.user_id == uid))
                for b in norm:
                    session.add(
                        UserLedger(
                            user_id=uid,
                            ledger_id=b["ledger_id"],
                            role_in_ledger=b["role_in_ledger"] or user.role,
                            is_default=b["is_default"],
                        )
                    )
                user.ledger_id = next((b["ledger_id"] for b in norm if b["is_default"]), None)
                if len(norm) > 1:
                    user.account_mode = "multi"
            elif "role" in (fields or {}):
                # 同步刷新未显式覆盖的账套内角色，避免旧角色残留
                ul_rows = (
                    await session.execute(select(UserLedger).where(UserLedger.user_id == uid))
                ).scalars().all()
                for row in ul_rows:
                    row.role_in_ledger = user.role
            if bump_token_version and hasattr(user, "token_version"):
                user.token_version = int(getattr(user, "token_version", None) or 1) + 1
            await session.flush()
            await session.refresh(user)
            return user

    async def delete(self, user_id: int) -> bool:
        """按用户 ID 删除用户账号记录及其多账套关联。"""
        async with _write_db() as session:
            user = await session.get(User, user_id)
            if user:
                await session.execute(delete(UserLedger).where(UserLedger.user_id == user.id))
                await session.delete(user)
                return True
            return False


class AuditRepository(BaseRepository):
    """系统操作审计日志数据访问仓储。"""
    model = AuditLog

    async def get_logs(
        self,
        ledger_id: int,
        limit: int = 50,
        module: str = None,
        action: str = None,
        start_date: str = None,
        end_date: str = None,
    ):
        """按账套、模块、动作与日期区间查询操作审计日志。"""
        async with _read_db() as session:
            stmt = select(AuditLog).where(AuditLog.ledger_id == ledger_id)
            if module:
                stmt = stmt.where(AuditLog.module == module)
            if action:
                stmt = stmt.where(AuditLog.action == action)
            if start_date:
                stmt = stmt.where(AuditLog.created_at >= str(start_date))
            if end_date:
                stmt = stmt.where(AuditLog.created_at <= f"{str(end_date)[:10]} 23:59:59")
            stmt = stmt.order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(limit)
            result = await session.execute(stmt)
            return result.scalars().all()

    async def add_log(self, ledger_id: int, action: str, **kwargs):
        """向审计日志表写入一条业务操作追踪记录。"""
        async with _write_db() as session:
            log = AuditLog(ledger_id=ledger_id, action=action, **kwargs)
            session.add(log)
            await session.flush()
            await session.refresh(log)
            return log
