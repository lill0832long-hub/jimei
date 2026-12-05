"""定时自动凭证 P2-7"""
from nicegui import ui
from app.components.ui_components import SectionHeader, EmptyState
from app.components.state import state
from app.components.ui_helpers import show_toast, refresh_main, resolve_active_ledger_id
from app.services import AuthService, VoucherService, AccountService
from app.utils.error_messages import friendly_error


def render_scheduled_tasks_panel(lid: int):
    """独立渲染定时自动凭证 + 快速模板区域（按 RBAC 权限控制写操作）"""
    can_manage_tpl = AuthService.check_permission(state.current_user, "manage_voucher_template", ledger_id=lid)
    with ui.card().classes("w-full mt-3"):
        with ui.card_section().classes("py-2 px-3 border-b").style("border-color:var(--c-border-light)"):
            SectionHeader(
                "定时自动凭证任务",
                icon="schedule",
                action=(lambda: _show_schedule_dialog(lid)) if can_manage_tpl else None,
                action_icon="新建任务" if can_manage_tpl else None,
                action_color="primary",
            )

        schedules = VoucherService.get_scheduled(lid)
        if schedules:
            cols = [
                {"name": "name", "label": "任务名称", "field": "name", "align": "left", "headerClasses": "table-header-cell text-uppercase"},
                {"name": "template", "label": "关联模板", "field": "template_name", "align": "left", "headerClasses": "table-header-cell text-uppercase"},
                {"name": "cron", "label": "Cron表达式", "field": "cron_expression", "align": "center", "headerClasses": "table-header-cell text-uppercase", "style": "width:140px"},
                {"name": "next_run", "label": "下次执行", "field": "next_run_at", "align": "center", "headerClasses": "table-header-cell text-uppercase", "style": "width:140px"},
                {"name": "last_run", "label": "上次执行", "field": "last_run_at", "align": "center", "headerClasses": "table-header-cell text-uppercase", "style": "width:140px"},
            ]
            rows = [
                {
                    "id": s["id"],
                    "name": s["name"],
                    "template": s.get("template_name", "—") or "—",
                    "cron": s["cron_expression"],
                    "next_run": s.get("next_run_at", "—") or "—",
                    "last_run": s.get("last_run_at", "—") or "—",
                }
                for s in schedules
            ]
            ui.table(columns=cols, rows=rows, row_key="id",
                     pagination={"rowsPerPage": 10}).classes("w-full text-sm")
        else:
            EmptyState(
                message="暂无定时任务",
                hint="点击右上角「新建任务」关联凭证模板自动生单" if can_manage_tpl else "当前账套暂无定时自动凭证任务",
            )

    # ── 快速模板：租金摊销/工资计提/折旧计提（仅具模板管理权限可见）──
    if can_manage_tpl:
        with ui.card().classes("w-full mt-3"):
            with ui.card_section().classes("py-2 px-3 border-b").style("border-color:var(--c-border-light)"):
                SectionHeader("快速创建常用模板", icon="bolt")
            with ui.card_section().classes("py-2 px-3"):
                with ui.row().classes("gap-2 flex-wrap"):
                    ui.button("租金摊销", icon="home_work", on_click=lambda: _quick_template(lid, "rent")).props("outline dense no-caps")
                    ui.button("工资计提", icon="payments", on_click=lambda: _quick_template(lid, "salary")).props("outline dense no-caps")
                    ui.button("折旧计提", icon="inventory_2", on_click=lambda: _quick_template(lid, "depreciation")).props("outline dense no-caps")


def render_scheduled_vouchers():
    """定时自动凭证主页面（合并展示完整模板管理 + 定时任务，避免双份重复模板表）"""
    lid = resolve_active_ledger_id()
    if not lid:
        return

    from app.pages.voucher_template import render_voucher_template
    render_voucher_template()
    render_scheduled_tasks_panel(lid)


def _show_template_dialog(ledger_id: int):
    """新建凭证模板对话框"""
    d = ui.dialog()
    accounts = AccountService.get_all()
    acct_options = {f"{a['code']} {a['name']}": a for a in accounts}
    entry_rows = []

    with d, ui.card().classes("w-[600px] max-w-[95vw] max-h-[90vh] overflow-y-auto"):
        with ui.card_section():
            ui.label("📋 新建凭证模板").classes("text-lg font-bold")
        with ui.card_section().classes("gap-2"):
            name_input = ui.input("模板名称", placeholder="如：每月租金摊销").props("outlined dense").classes("w-full")
            type_select = ui.select(options=["记","收","付"], value="记", label="凭证类型").props("outlined dense").classes("w-full")
            desc_input = ui.input("说明", placeholder="选填").props("outlined dense").classes("w-full")

            ui.label("分录模板").classes("text-sm font-semibold mt-2")
            entries_container = ui.column().classes("gap-2 w-full")

            def _add_entry_row():
                """向定期凭证模板弹窗动态追加一行分录输入控件。"""
                with entries_container:
                    with ui.row().classes("gap-2 items-center"):
                        acct_sel = ui.select(options=list(acct_options.keys()), label="科目").props("outlined dense").classes("flex-1")
                        debit_input = ui.number(label="借方", value=0, format="%.2f").props("outlined dense").classes("w-32")
                        credit_input = ui.number(label="贷方", value=0, format="%.2f").props("outlined dense").classes("w-32")
                        summary_input = ui.input("摘要").props("outlined dense").classes("flex-1")
                        entry_rows.append({"acct": acct_sel, "debit": debit_input, "credit": credit_input, "summary": summary_input})

            ui.button("添加分录行", icon="add", on_click=_add_entry_row).props("outline dense no-caps")
            _add_entry_row()
            _add_entry_row()

        with ui.card_section():
            with ui.row().classes("justify-end gap-2"):
                ui.button("取消", on_click=d.close).props("flat no-caps")
                ui.button("保存", icon="save", color="primary", on_click=lambda: _do_save_template(
                    d, ledger_id, name_input.value, type_select.value,
                    desc_input.value or "", entry_rows, acct_options
                )).props("no-caps")
    d.open()


def _do_save_template(d, ledger_id, name, vtype, desc, rows, acct_options):
    """校验模板名称与借贷分录后保存定期凭证模板。"""
    if not name:
        show_toast("请输入模板名称", "warning")
        return
    entries = []
    for r in rows:
        if not r["acct"].value:
            continue
        acct = acct_options.get(r["acct"].value, {})
        dr = float(r["debit"].value or 0)
        cr = float(r["credit"].value or 0)
        if dr == 0 and cr == 0:
            continue
        entries.append({
            "account_code": acct.get("code",""),
            "account_name": acct.get("name",""),
            "debit": dr, "credit": cr,
            "summary": r["summary"].value or "",
        })
    if not entries:
        show_toast("请至少填写一条有效分录", "warning")
        return
    try:
        VoucherService.save_template(ledger_id, name, entries, desc, vtype)
        show_toast(f"✅ 模板「{name}」保存成功", "success")
        d.close()
        refresh_main()
    except Exception as e:
        show_toast(friendly_error(e, "保存定期凭证模板"), "error")


def _show_schedule_dialog(ledger_id: int):
    """新建定时任务对话框"""
    from app.pages.journal_form_v2 import _dedupe_templates
    d = ui.dialog()
    templates = _dedupe_templates(VoucherService.get_templates(ledger_id=ledger_id))
    tpl_options = {t["id"]: t["name"] for t in templates}

    with d, ui.card().classes("w-[480px] max-w-[95vw] max-h-[90vh] overflow-y-auto"):
        with ui.card_section():
            ui.label("⏰ 新建定时任务").classes("text-lg font-bold")
        with ui.card_section().classes("gap-2"):
            name_input = ui.input("任务名称", placeholder="如：每月租金摊销").props("outlined dense").classes("w-full")
            tpl_select = ui.select(options=tpl_options, label="关联凭证模板").props("outlined dense").classes("w-full")
            cron_input = ui.input("Cron表达式", value="0 0 1 * *", placeholder="分 时 日 月 周").props("outlined dense").classes("w-full")
            ui.label("常用：每月1日=0 0 1 * * | 每月15日=0 0 15 * * | 每周一=0 0 * * 1").classes("text-xs").style("color:var(--c-text-muted)")
            next_run = ui.input("下次执行时间", placeholder="YYYY-MM-DD HH:MM（留空自动计算）").props("outlined dense").classes("w-full")
        sched_busy = {"active": False}
        with ui.card_section():
            with ui.row().classes("justify-end gap-2"):
                ui.button("取消", on_click=d.close).props("flat no-caps")
                create_btn = ui.button("创建", icon="add", color="primary").props("no-caps")

                def _on_create():
                    """以防连点锁提交新增定时生成凭证任务。"""
                    if sched_busy["active"]:
                        return
                    sched_busy["active"] = True
                    create_btn.disable()
                    ok = False
                    try:
                        ok = _do_add_schedule(
                            d, ledger_id, name_input.value,
                            int(tpl_select.value) if tpl_select.value else None,
                            cron_input.value or "0 0 1 * *",
                            next_run.value or None,
                        )
                    finally:
                        if not ok:
                            sched_busy["active"] = False
                            if not getattr(create_btn, "is_deleted", False):
                                create_btn.enable()

                create_btn.on_click(_on_create)
    d.open()


def _do_add_schedule(d, ledger_id, name, template_id, cron, next_run):
    """校验计划名称与调度规则后新增定时生成凭证任务，返回是否成功。"""
    if not name:
        show_toast("请输入任务名称", "warning")
        return False
    if not template_id:
        show_toast("请选择凭证模板", "warning")
        return False
    try:
        VoucherService.add_scheduled(
            ledger_id,
            name=name,
            cron_expression=cron,
            template_id=template_id,
            next_run_at=next_run,
        )
        show_toast(f"✅ 定时任务「{name}」创建成功", "success")
        d.close()
        refresh_main()
        return True
    except Exception as e:
        show_toast(friendly_error(e, "新增定期凭证任务"), "error")
        return False


def _quick_template(ledger_id: int, template_type: str):
    """快速创建常用模板"""
    templates = {
        "rent": {
            "name": "每月租金摊销",
            "description": "房租/办公室租金按月摊销",
            "entries": [
                {"account_code":"6602","account_name":"管理费用-租金","debit":0,"credit":0,"summary":"租金摊销"},
                {"account_code":"1123","account_name":"预付账款","debit":0,"credit":0,"summary":"租金摊销"},
            ],
        },
        "salary": {
            "name": "每月工资计提",
            "description": "月度工资计提",
            "entries": [
                {"account_code":"6601","account_name":"管理费用-工资","debit":0,"credit":0,"summary":"工资计提"},
                {"account_code":"2211","account_name":"应付职工薪酬","debit":0,"credit":0,"summary":"工资计提"},
            ],
        },
        "depreciation": {
            "name": "每月折旧计提",
            "description": "固定资产折旧计提",
            "entries": [
                {"account_code":"6602","account_name":"管理费用-折旧","debit":0,"credit":0,"summary":"折旧计提"},
                {"account_code":"1602","account_name":"累计折旧","debit":0,"credit":0,"summary":"折旧计提"},
            ],
        },
    }
    t = templates.get(template_type)
    if not t:
        return
    try:
        VoucherService.save_template(ledger_id, t["name"], t["entries"], t["description"])
        show_toast(f"✅ 模板「{t['name']}」创建成功", "success")
        refresh_main()
    except Exception as e:
        show_toast(friendly_error(e, "应用快捷模板"), "error")
