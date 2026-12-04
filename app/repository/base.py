"""异步通用仓储基类 — 提供统一的 SQLAlchemy CRUD 数据访问封装。"""
from sqlalchemy import select, delete, update, func
from sqlalchemy.ext.asyncio import AsyncSession
from app.models.base import get_db as _default_get_db, get_db, get_read_db
from app.models import Base


def _read_db():
    """优先使用无提交只读会话；若单元测试重写了模块级 get_db 则自动兼容回退。"""
    return get_read_db() if get_db is _default_get_db else get_db()


class BaseRepository:
    """异步通用 CRUD 数据访问仓储基类。"""

    model = None  # Override in subclass

    def __init__(self, session: AsyncSession = None):
        """绑定目标 SQLAlchemy 模型类并初始化通用仓储实例。"""
        self._session = session
        self._owns_session = session is None

    @property
    def session(self) -> AsyncSession:
        """提供带事务管理的异步数据库会话上下文管理器。"""
        return self._session

    async def _get_session(self) -> AsyncSession:
        """返回当前仓储所使用的异步数据库会话上下文。"""
        if self._session is not None:
            return self._session
        # Return the context manager's session
        return get_db()

    async def get_by_id(self, id: int):
        """按主键 ID 异步查询单条 ORM 实体记录。"""
        async with _read_db() as session:
            return await session.get(self.model, id)

    async def get_all(self, *, ledger_id: int = None, limit: int = 100, offset: int = 0):
        """查询当前模型的全部或分页 ORM 记录列表。"""
        async with _read_db() as session:
            stmt = select(self.model)
            if ledger_id is not None and hasattr(self.model, 'ledger_id'):
                stmt = stmt.where(self.model.ledger_id == ledger_id)
            stmt = stmt.limit(limit).offset(offset)
            result = await session.execute(stmt)
            return result.scalars().all()

    async def create(self, **kwargs):
        """创建并持久化一条新的 ORM 实体记录。"""
        async with get_db() as session:
            obj = self.model(**kwargs)
            session.add(obj)
            await session.flush()
            await session.refresh(obj)
            return obj

    async def update(self, id: int, **kwargs):
        """按主键 ID 局部更新已有 ORM 实体的指定字段。"""
        async with get_db() as session:
            obj = await session.get(self.model, id)
            if obj:
                for k, v in kwargs.items():
                    setattr(obj, k, v)
                await session.flush()
            return obj

    async def delete(self, id: int) -> bool:
        """按主键 ID 删除指定 ORM 实体记录。"""
        async with get_db() as session:
            obj = await session.get(self.model, id)
            if obj:
                await session.delete(obj)
                return True
            return False

    async def count(self, *, ledger_id: int = None):
        """按可选过滤条件统计模型表中的记录总数。"""
        async with _read_db() as session:
            stmt = select(func.count()).select_from(self.model)
            if ledger_id is not None and hasattr(self.model, 'ledger_id'):
                stmt = stmt.where(self.model.ledger_id == ledger_id)
            result = await session.execute(stmt)
            return result.scalar()
