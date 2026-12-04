"""认证与审计仓储 — 管理用户账号、角色状态及系统操作审计日志。"""
from sqlalchemy import select, and_
from app.models.user import User
from app.models.audit_log import AuditLog
from app.models.base import get_db as _default_get_db, get_db, get_read_db
from .base import BaseRepository


def _read_db():
    """优先使用无提交只读会话；若单元测试重写了模块级 get_db 则自动兼容回退。"""
    return get_read_db() if get_db is _default_get_db else get_db()


class AuthRepository(BaseRepository):
    """用户账号认证与角色权限数据访问仓储。"""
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
        """查询全部用户或按账套 ID 筛选内部成员列表。"""
        async with _read_db() as session:
            stmt = select(User)
            if ledger_id is not None:
                stmt = stmt.where(User.ledger_id == ledger_id)
            result = await session.execute(stmt)
            return result.scalars().all()

    async def get_all_dicts(self, ledger_id: int = None) -> list[dict]:
        """以只读 Core 投影查询用户字典列表，跳过全量 ORM 转换。"""
        tbl = User.__table__
        async with _read_db() as session:
            stmt = select(tbl)
            if ledger_id is not None:
                stmt = stmt.where(tbl.c.ledger_id == ledger_id)
            res = await session.execute(stmt)
            return [dict(r) for r in res.mappings().all()]

    async def create(self, username: str, password_hash: str, role: str = "user", ledger_id: int = None, **kwargs):
        """持久化新建系统用户账号记录。"""
        async with get_db() as session:
            user = User(
                username=username, password_hash=password_hash,
                role=role, ledger_id=ledger_id, **kwargs
            )
            session.add(user)
            await session.flush()
            await session.refresh(user)
            return user

    async def update(self, user_id: int, **kwargs):
        """按用户 ID 更新角色、密码哈希、启停状态或 token_version。"""
        rehash_only = bool(kwargs.pop("_rehash_only", False))
        async with get_db() as session:
            user = await session.get(User, user_id)
            if user:
                bump_tv = False
                if not rehash_only:
                    if any(k in kwargs for k in ("password_hash", "role", "ledger_id")):
                        bump_tv = True
                    if "is_active" in kwargs and not kwargs["is_active"]:
                        bump_tv = True
                for k, v in kwargs.items():
                    setattr(user, k, v)
                if bump_tv and hasattr(user, "token_version"):
                    user.token_version = int(getattr(user, "token_version", None) or 1) + 1
            return user

    async def delete(self, user_id: int) -> bool:
        """按用户 ID 删除用户账号记录。"""
        async with get_db() as session:
            user = await session.get(User, user_id)
            if user:
                await session.delete(user)
                return True
            return False


class AuditRepository(BaseRepository):
    """系统操作审计日志数据访问仓储。"""
    model = AuditLog

    async def get_logs(self, ledger_id: int, limit: int = 50, module: str = None, action: str = None):
        """按账套、模块、动作与日期区间查询操作审计日志。"""
        async with _read_db() as session:
            stmt = select(AuditLog).where(AuditLog.ledger_id == ledger_id)
            if module:
                stmt = stmt.where(AuditLog.module == module)
            if action:
                stmt = stmt.where(AuditLog.action == action)
            stmt = stmt.order_by(AuditLog.created_at.desc()).limit(limit)
            result = await session.execute(stmt)
            return result.scalars().all()

    async def add_log(self, ledger_id: int, action: str, **kwargs):
        """向审计日志表写入一条业务操作追踪记录。"""
        async with get_db() as session:
            log = AuditLog(ledger_id=ledger_id, action=action, **kwargs)
            session.add(log)
            await session.flush()
            await session.refresh(log)
            return log
