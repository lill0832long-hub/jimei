"""对比分析"""
from nicegui import ui
from app.components.ui_components import SectionHeader
from app.components.state import state
from app.components.ui_helpers import refresh_main
from app.utils.period import generate_periods
from app.services import LedgerService, ReportService

def render_compare():
    """渲染多期间财务对比分析页面，支持期间选择与指标对比展示。"""
    if not state.selected_ledger_id:
        ledgers = LedgerService.get_all()
        if ledgers:
            state.selected_ledger_id = ledgers[0]["id"]
    lid = state.selected_ledger_id
    if not lid:
        return

    # 期间选择器
    with ui.card().classes("w-full"):
        SectionHeader("多期间对比分析", icon="compare_arrows")
        with ui.card_section().classes("py-2 px-3"):
            with ui.row().classes("items-center gap-2 flex-wrap"):
                ui.label("基准年：").classes("text-sm")
                ui.select(list(range(2024,2031)), value=state.selected_year,
                    on_change=lambda e: [setattr(state,'selected_year',e.value), refresh_main()]
                ).props("dense outlined").classes("w-28").style("min-width: 108px;")
                ui.label("对比月数：").classes("text-sm")
                ui.select([3,6,12], value=state.compare_months,
                    on_change=lambda e: [setattr(state,'compare_months',e.value), refresh_main()]
                ).props("dense outlined").classes("w-24").style("min-width: 88px;")

    # 生成对比期间列表
    periods = generate_periods(state.selected_year, state.selected_month, state.compare_months)

    # 利润对比
    with ui.card().classes("w-full"):
        SectionHeader("利润对比", icon="trending_up")

        try:
            inc_data = ReportService.get_period_compare_income(
                lid, state.selected_year, state.selected_month, months=state.compare_months
            )
        except Exception:
            inc_data = {"periods": [], "items": [], "summary": {"total_revenue": [], "total_expense": [], "net_profit": []}}
        # 防御：确保数据结构完整
        inc_data.setdefault("periods", [])
        inc_data.setdefault("items", [])
        inc_data.setdefault("summary", {})
        inc_data["summary"].setdefault("total_revenue", [])
        inc_data["summary"].setdefault("total_expense", [])
        inc_data["summary"].setdefault("net_profit", [])
        if inc_data["items"] or any(v != 0 for v in inc_data["summary"]["total_revenue"]):
            # 汇总表头
            cols = [{"name":"item","label":"项目","field":"item","align":"left","headerClasses":"table-header-cell"}]
            for i, p in enumerate(inc_data["periods"]):
                cols.append({"name":f"p{i}","label":p,"field":f"p{i}","align":"right","classes":"tabular-nums text-sm","headerClasses":"table-header-cell"})
            if len(inc_data["periods"]) >= 2:
                cols.append({"name":"change","label":"环比","field":"change","align":"right","classes":"tabular-nums text-sm","headerClasses":"table-header-cell"})

            rows = []
            # 收入小计
            rev_vals = inc_data["summary"]["total_revenue"]
            row = {"item": "➕ 营业收入合计"}
            for i, v in enumerate(rev_vals):
                row[f"p{i}"] = f"¥{v:,.0f}"
            if len(rev_vals) >= 2 and rev_vals[-2] != 0:
                row["change"] = f"{(rev_vals[-1]-rev_vals[-2])/rev_vals[-2]*100:+.1f}%"
            rows.append(row)

            # 各收入项
            for item in inc_data["items"]:
                if item.get("type") != "revenue":
                    continue
                if all(v == 0 for v in item.get("values", [])):
                    continue
                row = {"item": f"    {item.get('name', '')}"}
                for i, v in enumerate(item.get("values", [])):
                    row[f"p{i}"] = f"¥{v:,.0f}" if v else "-"
                _changes = item.get("changes", [])
                if _changes and _changes[-1] is not None:
                    row["change"] = f"{_changes[-1]:+.1f}%"
                rows.append(row)

            # 费用小计
            exp_vals = inc_data["summary"]["total_expense"]
            row = {"item": "➖ 费用合计"}
            for i, v in enumerate(exp_vals):
                row[f"p{i}"] = f"¥{v:,.0f}" if v else "-"
            if len(exp_vals) >= 2 and exp_vals[-2] != 0:
                row["change"] = f"{(exp_vals[-1]-exp_vals[-2])/exp_vals[-2]*100:+.1f}%"
            rows.append(row)

            # 各费用项
            for item in inc_data["items"]:
                if item.get("type") != "expense":
                    continue
                if all(v == 0 for v in item.get("values", [])):
                    continue
                row = {"item": f"    {item.get('name', '')}"}
                for i, v in enumerate(item.get("values", [])):
                    row[f"p{i}"] = f"¥{v:,.0f}" if v else "-"
                _changes = item.get("changes", [])
                if _changes and _changes[-1] is not None:
                    row["change"] = f"{_changes[-1]:+.1f}%"
                rows.append(row)

            # 净利润
            np_vals = inc_data["summary"]["net_profit"]
            row = {"item": "💰 净利润", "bold": True}
            for i, v in enumerate(np_vals):
                row[f"p{i}"] = f"¥{v:,.0f}" if v else "-"
            if len(np_vals) >= 2 and np_vals[-2] != 0:
                row["change"] = f"{(np_vals[-1]-np_vals[-2])/np_vals[-2]*100:+.1f}%"
            rows.append(row)

            ui.table(columns=cols, rows=rows, row_key="item", pagination=False).classes("w-full text-sm")
        else:
            with ui.card_section():
                ui.label("暂无数据").classes("text-sm").style("color:var(--c-text-muted)")

    # 资产负债对比
    with ui.card().classes("w-full mt-3"):
        SectionHeader("资产负债对比", icon="account_balance")

        try:
            bs_data = ReportService.get_period_compare_balance(
                lid, state.selected_year, state.selected_month, months=state.compare_months
            )
        except Exception:
            bs_data = {"periods": [], "summary": {"assets": [], "liabilities": [], "equity": []}}
        bs_data.setdefault("periods", [])
        bs_data.setdefault("summary", {})
        for _k in ("assets", "liabilities", "equity"):
            bs_data["summary"].setdefault(_k, [])
        if bs_data["periods"]:
            cols = [{"name":"item","label":"项目","field":"item","align":"left","headerClasses":"table-header-cell"}]
            for i, p in enumerate(bs_data["periods"]):
                cols.append({"name":f"p{i}","label":p,"field":f"p{i}","align":"right","classes":"tabular-nums text-sm","headerClasses":"table-header-cell"})
            if len(bs_data["periods"]) >= 2:
                cols.append({"name":"change","label":"环比","field":"change","align":"right","classes":"tabular-nums text-sm","headerClasses":"table-header-cell"})

            rows = []
            for label, key in [("资产总计","assets"),("负债总计","liabilities"),("所有者权益","equity")]:
                vals = bs_data["summary"][key]
                row = {"item": label, "bold": True}
                for i, v in enumerate(vals):
                    row[f"p{i}"] = f"¥{v:,.0f}"
                if len(vals) >= 2 and vals[-2] != 0:
                    row["change"] = f"{(vals[-1]-vals[-2])/vals[-2]*100:+.1f}%"
                rows.append(row)

            ui.table(columns=cols, rows=rows, row_key="item", pagination=False).classes("w-full text-sm")
        else:
            with ui.card_section():
                ui.label("暂无数据").classes("text-sm").style("color:var(--c-text-muted)")
