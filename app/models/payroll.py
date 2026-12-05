"""员工与月度工资记录模型。"""
from sqlalchemy import Column, ForeignKey, Index, Integer, Text, UniqueConstraint

from .base import Base
from .mixins import TimestampMixin


class Employee(Base, TimestampMixin):
    """企业员工薪酬档案模型（表 `employees`，维护部门、基本工资、社保公积金与个税扣除基数）。"""
    __tablename__ = "employees"

    id = Column(Integer, primary_key=True, autoincrement=True)
    ledger_id = Column(Integer, ForeignKey("ledgers.id", ondelete="CASCADE"), nullable=False)
    employee_no = Column(Text, nullable=False)
    name = Column(Text, nullable=False)
    department = Column(Text, default="未分配部门")
    id_number_masked = Column(Text, default="")
    bank_account_masked = Column(Text, default="")
    status = Column(Text, default="active")

    __table_args__ = (
        UniqueConstraint("ledger_id", "employee_no", name="uq_employee_ledger_no"),
        Index("idx_employee_ledger", "ledger_id"),
    )


class PayrollRecord(Base, TimestampMixin):
    """月度工资核算与发放明细模型（表 `payroll_records`，记录应发、代扣社保个税与实发工资）。"""
    __tablename__ = "payroll_records"

    id = Column(Integer, primary_key=True, autoincrement=True)
    ledger_id = Column(Integer, ForeignKey("ledgers.id", ondelete="CASCADE"), nullable=False)
    employee_id = Column(Integer, ForeignKey("employees.id", ondelete="CASCADE"), nullable=False)
    period = Column(Text, nullable=False)
    gross_salary = Column(Integer, default=0)
    employee_deductions = Column(Integer, default=0)
    employer_contributions = Column(Integer, default=0)
    individual_income_tax = Column(Integer, default=0)
    net_salary = Column(Integer, default=0)
    employee_cost = Column(Integer, default=0)
    status = Column(Text, default="draft")
    voucher_no = Column(Text)

    __table_args__ = (
        UniqueConstraint("employee_id", "period", name="uq_payroll_employee_period"),
        Index("idx_payroll_ledger_period", "ledger_id", "period"),
    )
