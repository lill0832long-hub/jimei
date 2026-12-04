"""工资服务层。金额统一以分存储。"""
import re

from app.repository.payroll_repository import PayrollRepository
from app.services._cache import run_async_write
from app.services._utils import run_async, to_dict


_payroll_repo = PayrollRepository()


class PayrollService:
    """工资核算与员工薪酬档案服务层（金额统一按分存储）。"""
    @staticmethod
    def _validate_period(period: str) -> str:
        """校验工资期间格式必须为合法的 6 位 YYYYMM 字符串。"""
        value = str(period or "").strip()
        if not re.fullmatch(r"\d{6}", value) or not 1 <= int(value[-2:]) <= 12:
            raise ValueError("工资期间必须使用 YYYYMM 格式")
        return value

    @staticmethod
    def get_employees(ledger_id, active_only=True):
        """查询指定账套的员工档案列表（支持仅返回在职员工）。"""
        return to_dict(run_async(_payroll_repo.get_employees(ledger_id, active_only=active_only)))

    @staticmethod
    def create_employee(ledger_id, employee_no, name, department="未分配部门"):
        """在账套内新建员工档案并校验工号与姓名必填。"""
        employee_no = str(employee_no or "").strip()
        name = str(name or "").strip()
        if not employee_no or not name:
            raise ValueError("员工编号和姓名不能为空")
        return to_dict(run_async_write(
            _payroll_repo.create_employee(
                ledger_id,
                employee_no=employee_no,
                name=name,
                department=str(department or "未分配部门").strip(),
            ),
            ledger_id=ledger_id,
        ))

    @staticmethod
    def save_record(
        ledger_id,
        employee_id,
        period,
        gross_salary,
        employee_deductions=0,
        employer_contributions=0,
        individual_income_tax=0,
    ):
        """保存或更新员工单月应发工资、扣款、社保与个税记录。"""
        period = PayrollService._validate_period(period)
        gross_salary = int(gross_salary or 0)
        employee_deductions = int(employee_deductions or 0)
        employer_contributions = int(employer_contributions or 0)
        individual_income_tax = int(individual_income_tax or 0)
        for amount in (
            gross_salary,
            employee_deductions,
            employer_contributions,
            individual_income_tax,
        ):
            if amount < 0:
                raise ValueError("工资金额不能为负数")
        net_salary = gross_salary - employee_deductions - individual_income_tax
        if net_salary < 0:
            raise ValueError("实发工资不能为负数")
        employee_cost = gross_salary + employer_contributions
        return to_dict(run_async_write(
            _payroll_repo.save_record(
                ledger_id,
                employee_id,
                period,
                gross_salary=gross_salary,
                employee_deductions=employee_deductions,
                employer_contributions=employer_contributions,
                individual_income_tax=individual_income_tax,
                net_salary=net_salary,
                employee_cost=employee_cost,
            ),
            ledger_id=ledger_id,
        ))

    @staticmethod
    def get_department_summary(ledger_id, start_period, end_period):
        """按期间区间汇总各部门人工成本与薪资构成统计。"""
        start_period = PayrollService._validate_period(start_period)
        end_period = PayrollService._validate_period(end_period)
        if start_period > end_period:
            raise ValueError("开始期间不能晚于结束期间")
        return run_async(_payroll_repo.get_department_summary(
            ledger_id,
            start_period,
            end_period,
        ))

    @staticmethod
    def get_periods(ledger_id):
        """查询指定账套下已录入工资记录的全部会计期间列表。"""
        return run_async(_payroll_repo.get_periods(ledger_id))
