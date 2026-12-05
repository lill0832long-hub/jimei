"""工资统计表。"""
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from nicegui import ui

from app.components.state import state
from app.components.ui_components import EmptyState, SectionHeader
from app.components.ui_helpers import refresh_main, resolve_active_ledger_id
from app.services import AuthService, PayrollService
from app.utils.error_messages import friendly_error


def _yuan(value):
    """将薪资整型分金额格式化为人民币元文本。"""
    return f"¥{int(value or 0) / 100:,.2f}"


def render_payroll():
    """渲染薪酬管理主页面，按 RBAC 控制员工与工资录入按钮，展示月度薪资汇总。"""
    ledger_id = resolve_active_ledger_id()
    if not ledger_id:
        return
    can_manage_payroll = AuthService.check_permission(state.current_user, "manage_payroll", ledger_id=ledger_id)

    current_period = f"{date.today().year}{date.today().month:02d}"
    periods = PayrollService.get_periods(ledger_id)
    start_default = min(periods) if periods else f"{date.today().year}01"
    end_default = max(periods) if periods else current_period

    with ui.card().classes("w-full report-card"):
        with ui.card_section().classes("py-2.5 px-4 border-b border-grey-2"):
            with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                SectionHeader("工资统计表", icon="payments")
                if can_manage_payroll:
                    ui.button("员工与工资录入", icon="person_add", on_click=lambda: _show_entry_dialog(ledger_id)).props("dense no-caps color=primary")
                else:
                    ui.badge("只读查阅模式", color="blue-grey-7").props("outline")

        with ui.card_section().classes("py-2 px-4"):
            with ui.row().classes("items-center gap-2 flex-wrap"):
                start_period = ui.input("开始期间", value=start_default).props("outlined dense mask=######").classes("w-36")
                end_period = ui.input("结束期间", value=end_default).props("outlined dense mask=######").classes("w-36")
                ui.button("查询", icon="search", on_click=lambda: _refresh_summary(
                    ledger_id,
                    start_period.value,
                    end_period.value,
                    table,
                )).props("dense color=primary")

        columns = [
            {"name": "department", "label": "部门", "field": "department", "align": "left"},
            {"name": "employee_count", "label": "人数", "field": "employee_count", "align": "right"},
            {"name": "gross_salary", "label": "应发工资", "field": "gross_salary", "align": "right"},
            {"name": "employee_deductions", "label": "代扣个人款项", "field": "employee_deductions", "align": "right"},
            {"name": "employer_contributions", "label": "公司承担款项", "field": "employer_contributions", "align": "right"},
            {"name": "individual_income_tax", "label": "个税", "field": "individual_income_tax", "align": "right"},
            {"name": "net_salary", "label": "实发工资", "field": "net_salary", "align": "right"},
            {"name": "employee_cost", "label": "员工成本", "field": "employee_cost", "align": "right"},
        ]
        rows = _summary_rows(ledger_id, start_default, end_default)
        table = ui.table(columns=columns, rows=rows, row_key="department", pagination={"rowsPerPage": 20}).classes("w-full")
        if not rows:
            EmptyState(icon="payments", message="暂无工资记录", hint="录入员工和月度工资后将自动形成部门统计")


def _summary_rows(ledger_id, start_period, end_period):
    """查询并格式化指定起止期间的部门薪资汇总行数据。"""
    return [{
        **row,
        "gross_salary": _yuan(row["gross_salary"]),
        "employee_deductions": _yuan(row["employee_deductions"]),
        "employer_contributions": _yuan(row["employer_contributions"]),
        "individual_income_tax": _yuan(row["individual_income_tax"]),
        "net_salary": _yuan(row["net_salary"]),
        "employee_cost": _yuan(row["employee_cost"]),
    } for row in PayrollService.get_department_summary(ledger_id, start_period, end_period)]


def _refresh_summary(ledger_id, start_period, end_period, table):
    """按所选期间刷新薪资统计汇总表格并提示更新完成。"""
    try:
        table.rows = _summary_rows(ledger_id, start_period, end_period)
        table.update()
        ui.notify("工资统计已更新", type="positive")
    except Exception as exc:
        ui.notify(friendly_error(exc, "刷新薪资统计"), type="negative")


def _show_entry_dialog(ledger_id):
    """弹出员工月度薪资录入与实发试算对话框。"""
    employees = PayrollService.get_employees(ledger_id)
    options = {
        employee["id"]: f"{employee['employee_no']} {employee['name']} · {employee.get('department') or '未分配部门'}"
        for employee in employees
    }
    dialog = ui.dialog()
    with dialog, ui.card().classes("w-[600px] max-w-[95vw] max-h-[90vh] overflow-y-auto"):
        with ui.card_section():
            ui.label("员工与工资录入").classes("text-lg font-bold")
        with ui.tabs().props("inline-label outside-arrows mobile-arrows align=left").classes("w-full") as tabs:
            ui.tab("月度工资")
            ui.tab("新增员工")
        with ui.tab_panels(tabs, value="月度工资"):
            with ui.tab_panel("月度工资"):
                employee = ui.select(options=options, label="员工").props("outlined dense").classes("w-full")
                period = ui.input("工资期间 (YYYYMM)", value=f"{state.selected_year}{state.selected_month:02d}").props("outlined dense mask=######").classes("w-full")
                preview_lbl = ui.label("预计实发：¥0.00  |  公司人力成本：¥0.00").classes("text-xs font-mono my-1").style("color:var(--c-primary)")

                def _update_preview(_e=None):
                    """根据应发工资、个人扣除与个税实时更新实发与用工成本预览。"""
                    g = float(gross.value or 0)
                    d_val = float(deductions.value or 0)
                    emp_val = float(employer.value or 0)
                    t_val = float(tax.value or 0)
                    net_val = g - d_val - t_val
                    cost_val = g + emp_val
                    preview_lbl.text = f"预计实发：¥{net_val:,.2f}  |  公司人力成本：¥{cost_val:,.2f}"
                    preview_lbl.style(f"color:{'var(--c-danger)' if net_val < 0 else 'var(--c-success)'}")

                gross = ui.number("应发工资（元）", value=0, min=0, format="%.2f", on_change=_update_preview).props("outlined dense").classes("w-full")
                deductions = ui.number("个人扣款及社保（元）", value=0, min=0, format="%.2f", on_change=_update_preview).props("outlined dense").classes("w-full")
                employer = ui.number("公司承担社保公积金（元）", value=0, min=0, format="%.2f", on_change=_update_preview).props("outlined dense").classes("w-full")
                tax = ui.number("个人所得税（元）", value=0, min=0, format="%.2f", on_change=_update_preview).props("outlined dense").classes("w-full")
                ui.button("保存工资记录", color="primary", on_click=lambda: _save_record(
                    dialog,
                    ledger_id,
                    employee.value,
                    period.value,
                    gross.value,
                    deductions.value,
                    employer.value,
                    tax.value,
                )).classes("mt-2")
            with ui.tab_panel("新增员工"):
                employee_no = ui.input("员工编号 *").props("outlined dense").classes("w-full")
                employee_name = ui.input("姓名 *").props("outlined dense").classes("w-full")
                department = ui.input("部门", value="未分配部门").props("outlined dense").classes("w-full")
                ui.button("保存员工", color="primary", on_click=lambda: _save_employee(
                    dialog,
                    ledger_id,
                    employee_no.value,
                    employee_name.value,
                    department.value,
                )).classes("mt-2")
        with ui.card_section().classes("row justify-end"):
            ui.button("关闭", on_click=dialog.close).props("flat")
    dialog.open()


def _to_cents(value):
    """使用四舍五入高精度将元金额转换为整型分。"""
    amount = Decimal(str(value or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return int(amount * 100)


def _save_record(dialog, ledger_id, employee_id, period, gross, deductions, employer, tax):
    """校验员工与金额字段后保存月度薪资发放记录。"""
    try:
        if not employee_id:
            raise ValueError("请选择员工")
        PayrollService.save_record(
            ledger_id,
            employee_id,
            period,
            _to_cents(gross),
            _to_cents(deductions),
            _to_cents(employer),
            _to_cents(tax),
        )
        ui.notify("工资记录已保存", type="positive")
        dialog.close()
        refresh_main()
    except Exception as exc:
        ui.notify(friendly_error(exc, "保存薪资记录"), type="negative")


def _save_employee(dialog, ledger_id, employee_no, employee_name, department):
    """校验并创建新的员工档案记录。"""
    try:
        PayrollService.create_employee(ledger_id, employee_no, employee_name, department)
        ui.notify("员工已创建", type="positive")
        dialog.close()
        refresh_main()
    except Exception as exc:
        ui.notify(friendly_error(exc, "创建员工档案"), type="negative")
