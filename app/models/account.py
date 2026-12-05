"""科目模型"""
from sqlalchemy import Column, Integer, Text
from .base import Base
from .mixins import CreatedAtMixin, SoftDeleteMixin


class Account(Base, CreatedAtMixin, SoftDeleteMixin):
    """会计科目主档模型（表 `accounts`，维护科目编码、名称、类别与层级关系）。"""
    __tablename__ = "accounts"

    id = Column(Integer, primary_key=True, autoincrement=True)
    code = Column(Text, unique=True, nullable=False)
    name = Column(Text, nullable=False)
    category = Column(Text, nullable=False)
    sub_category = Column(Text)
    parent_code = Column(Text)
