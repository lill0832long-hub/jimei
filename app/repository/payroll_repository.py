"""工资仓库：员工、月度记录和部门统计。"""
from sqlalchemy import case, func, select

from app.models.base import get_db as _default_get_db, get_db, get_read_db
from app.models.payroll import Employee, PayrollRecord


def _read_db():
    """优先使用无提交只读会话；若单元测试重写了模块级 get_db 则自动兼容回退。"""
    return get_read_db() if get_db is _default_get_db else get_db()


class PayrollRepository:
    """员工档案与月度工资发放明细数据访问仓储。"""
    async def get_employees(self, ledger_id: int, active_only: bool = True):
        """按账套查询员工档案列表（支持仅返回在职员工）。"""
        async with _read_db() as session:
            stmt = select(Employee).where(Employee.ledger_id == ledger_id)
            if active_only:
                stmt = stmt.where(Employee.status == "active")
            stmt = stmt.order_by(Employee.department, Employee.employee_no)
            return (await session.execute(stmt)).scalars().all()

    async def create_employee(self, ledger_id: int, **fields):
        """在账套下创建新的员工薪资档案。"""
        async with get_db() as session:
            employee = Employee(ledger_id=ledger_id, **fields)
            session.add(employee)
            await session.flush()
            await session.refresh(employee)
            return employee

    async def save_record(self, ledger_id: int, employee_id: int, period: str, **amounts):
        """创建或更新员工单月工资发放与社保个税明细记录。"""
        async with get_db() as session:
            employee = await session.get(Employee, employee_id)
            if employee is None or employee.ledger_id != ledger_id:
                raise ValueError("员工不属于当前账套")
            existing = await session.execute(
                select(PayrollRecord).where(
                    PayrollRecord.employee_id == employee_id,
                    PayrollRecord.period == period,
                )
            )
            record = existing.scalar_one_or_none()
            normalized = {
                field: int(amounts.get(field) or 0)
                for field in (
                    "gross_salary",
                    "employee_deductions",
                    "employer_contributions",
                    "individual_income_tax",
                    "net_salary",
                    "employee_cost",
                )
            }
            if record is None:
                record = PayrollRecord(
                    ledger_id=ledger_id,
                    employee_id=employee_id,
                    period=period,
                    **normalized,
                )
                session.add(record)
            else:
                for field, value in normalized.items():
                    setattr(record, field, value)
            await session.flush()
            await session.refresh(record)
            return record

    async def get_department_summary(
        self,
        ledger_id: int,
        start_period: str,
        end_period: str,
    ) -> list:
        """按期间区间统计各部门应发、实发与企业承担成本汇总。"""
        async with _read_db() as session:
            department = func.coalesce(func.nullif(Employee.department, ""), "未分配部门")
            stmt = (
                select(
                    department.label("department"),
                    func.count(func.distinct(PayrollRecord.employee_id)).label("employee_count"),
                    func.coalesce(func.sum(PayrollRecord.gross_salary), 0).label("gross_salary"),
                    func.coalesce(func.sum(PayrollRecord.employee_deductions), 0).label("employee_deductions"),
                    func.coalesce(func.sum(PayrollRecord.employer_contributions), 0).label("employer_contributions"),
                    func.coalesce(func.sum(PayrollRecord.individual_income_tax), 0).label("individual_income_tax"),
                    func.coalesce(func.sum(PayrollRecord.net_salary), 0).label("net_salary"),
                    func.coalesce(func.sum(PayrollRecord.employee_cost), 0).label("employee_cost"),
                )
                .select_from(PayrollRecord)
                .join(Employee, Employee.id == PayrollRecord.employee_id)
                .where(
                    PayrollRecord.ledger_id == ledger_id,
                    Employee.ledger_id == ledger_id,
                    PayrollRecord.period >= start_period,
                    PayrollRecord.period <= end_period,
                )
                .group_by(department)
                .order_by(department)
            )
            result = await session.execute(stmt)
            return [{
                "department": row.department,
                "employee_count": int(row.employee_count or 0),
                "gross_salary": int(row.gross_salary or 0),
                "employee_deductions": int(row.employee_deductions or 0),
                "employer_contributions": int(row.employer_contributions or 0),
                "individual_income_tax": int(row.individual_income_tax or 0),
                "net_salary": int(row.net_salary or 0),
                "employee_cost": int(row.employee_cost or 0),
            } for row in result]

    async def get_periods(self, ledger_id: int) -> list:
        """查询账套下已存在工资记录的全部 YYYYMM 期间列表。"""
        async with _read_db() as session:
            stmt = (
                select(PayrollRecord.period)
                .where(PayrollRecord.ledger_id == ledger_id)
                .distinct()
                .order_by(PayrollRecord.period.desc())
            )
            return [row[0] for row in (await session.execute(stmt)).all()]
