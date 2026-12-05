"""固定资产类别模型"""
from sqlalchemy import Column, Integer, Text, Float, ForeignKey
from .base import Base
from .mixins import CreatedAtMixin


class FaCategory(Base, CreatedAtMixin):
    """固定资产类别与折旧政策配置模型（表 `fa_categories`，定义默认使用年限、残值率与折旧科目）。"""
    __tablename__ = "fa_categories"

    id = Column(Integer, primary_key=True, autoincrement=True)
    ledger_id = Column(Integer, ForeignKey("ledgers.id", ondelete="CASCADE"), nullable=False)
    name = Column(Text, nullable=False)
    default_life_months = Column(Integer)
    default_residual_rate = Column(Float, default=0.05)
