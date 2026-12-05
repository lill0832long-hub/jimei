"""多公司集团总览驾驶舱 — 跨账套资金汇总、合并营收净利趋势、各公司经营对比排行与风险逾期集中预警。"""
from __future__ import annotations

import os
import tempfile

from nicegui import ui

from app.components import ui_helpers as _ui_helpers
from app.components.state import state
from app.components.ui_components import EmptyState, SectionHeader
from app.components.ui_helpers import format_amount, navigate, refresh_main, show_toast
from app.services import AuthService, GroupCockpitService
from app.utils.error_messages import friendly_error

_TONE_COLORS = {
    "danger": "negative",
    "warning": "amber-9",
    "success": "positive",
    "info": "primary",
}

_STATUS_TAG_COLORS = {
    "健康": "positive",
    "关注": "blue-8",
    "亏损": "amber-9",
    "预警": "negative",
}


def _go_settings_subtab(subtab: str):
    """安全跳转至系统设置指定子页签（如套餐与卡密或账套与企业）。"""
    if getattr(state, "_hub_tabs", None) is None:
        state._hub_tabs = {}
    state._hub_tabs["settings"] = subtab
    try:
        navigate("settings", subtab=subtab)
    except TypeError:
        navigate("settings")


def _switch_to_company(ledger_id: int, target_page: str = "dashboard", subtab: str | None = None):
    """一键安全切入目标子公司账套并跳转对应业务页面，严格校验多账套授权。"""
    switcher = getattr(_ui_helpers, "switch_to_ledger_and_navigate", None)
    if callable(switcher):
        try:
            switcher(int(ledger_id), target_page=target_page, subtab=subtab)
            return
        except TypeError:
            switcher(int(ledger_id), target_page)
            return

    actor = state.current_user if isinstance(state.current_user, dict) else None
    if not actor or not AuthService.can_access_ledger(actor, int(ledger_id)):
        show_toast("无权切换至该企业账套", "warning")
        return
    state.selected_ledger_id = int(ledger_id)
    state.selected_voucher_no = None
    state._dashboard_cache = None
    state._dashboard_cache_key = None
    sync_fn = getattr(_ui_helpers, "sync_shell_selectors", None)
    if callable(sync_fn):
        try:
            sync_fn()
        except Exception:
            pass
    try:
        if subtab is not None:
            navigate(target_page, subtab=subtab)
        else:
            navigate(target_page)
    except TypeError:
        navigate(target_page)


def _export_group_excel(actor: dict, year: int, month: int):
    """生成多公司集团汇总 Excel 至系统临时目录并触发浏览器下载（到期只读亦可用）。"""
    try:
        raw_bytes, filename = GroupCockpitService.export_group_excel_bytes(actor, year=year, month=month)
        export_dir = os.path.join(tempfile.gettempdir(), "nivo_exports")
        os.makedirs(export_dir, exist_ok=True)
        safe_name = os.path.basename(filename or f"集团经营汇总_{year}{month:02d}.xlsx")
        fpath = os.path.join(export_dir, safe_name)
        with open(fpath, "wb") as fp:
            fp.write(raw_bytes)
        try:
            ui.download(fpath, filename=safe_name)
        except RuntimeError:
            pass
        show_toast(f"集团经营汇总已导出：{safe_name}", "success")
    except Exception as exc:
        show_toast(friendly_error(exc, "导出集团汇总 Excel"), "error")


def _extract_event_arg(ev):
    """提取 Quasar 表格自定义行事件中的单值载荷。"""
    args = getattr(ev, "args", None)
    if isinstance(args, (list, tuple)) and len(args) == 1:
        return args[0]
    return args


def _render_single_ledger_guidance(actor: dict, companies: list[dict], entitlement: dict):
    """当当前账号仅授权 0 或 1 套账套时渲染友好的集团驾驶舱升级与建账引导卡。"""
    is_admin = actor.get("role") == "admin"
    is_multi = str(actor.get("account_mode") or "single") == "multi"
    can_add_ledger = is_admin or (
        is_multi and AuthService.check_permission(actor, "manage_own_ledgers")
    )
    can_billing = AuthService.check_permission(actor, "manage_settings")
    single_name = ""
    if companies:
        c0 = companies[0]
        single_name = str(c0.get("company") or c0.get("ledger_name") or "").strip()

    with ui.card().classes("w-full"):
        with ui.card_section().classes("py-6 px-5"):
            with ui.column().classes("items-center text-center gap-3 max-w-xl mx-auto"):
                ui.icon("corporate_fare", size="46px", color="primary")
                if not companies:
                    ui.label("尚未纳入企业账套").classes("text-lg font-bold")
                    ui.label(
                        "当前账号暂未绑定授权账套，请联系企业负责人为您分配账套或前往系统设置新建企业账套。"
                    ).classes("text-sm").style("color:var(--c-text-secondary)")
                else:
                    ui.label("多公司集团总览驾驶舱 · 仅需第 2 套账套即可激活").classes("text-lg font-bold")
                    if can_add_ledger:
                        ui.label(
                            f"当前名下已纳入 1 家公司（{single_name}）。在「系统设置 → 账套与企业」新增第 2 套公司账套后，"
                            "即可在此一键统筹查看全集团资金汇总、合并营收净利趋势、子公司经营排行与跨公司逾期预警。"
                        ).classes("text-sm").style("color:var(--c-text-secondary)")
                    else:
                        ui.label(
                            f"当前账号为单账套模式（{single_name}）。升级至「多公司集团版」或「财税代账机构版」并开通第 2 套账套后，"
                            "即可在一个驾驶舱统一监管 5–50 家公司经营与风控。"
                        ).classes("text-sm").style("color:var(--c-text-secondary)")

                with ui.row().classes("items-center justify-center gap-2 flex-wrap mt-1"):
                    if can_add_ledger:
                        ui.button(
                            "新增第 2 套公司账套",
                            icon="add_business",
                            color="primary",
                            on_click=lambda: _go_settings_subtab("ledger"),
                        ).props("unelevated no-caps")
                    if can_billing:
                        ui.button(
                            "查看套餐与卡密",
                            icon="workspace_premium",
                            color="secondary",
                            on_click=lambda: _go_settings_subtab("billing"),
                        ).props("outline no-caps")
                    if companies:
                        ui.button(
                            "进入当前公司首页",
                            icon="dashboard",
                            color="primary",
                            on_click=lambda: _switch_to_company(int(companies[0]["ledger_id"]), "dashboard"),
                        ).props("flat no-caps")


def render_group_cockpit(ledger_id=None, **kwargs):
    """渲染多公司集团总览驾驶舱主页面，严格仅聚合当前用户有权访问的企业账套。"""
    actor = state.current_user if isinstance(state.current_user, dict) else None
    if not actor or actor.get("role") == "client_portal":
        with ui.card().classes("w-full"):
            EmptyState(
                icon="lock",
                message="无权访问多公司集团总览驾驶舱",
                hint="请使用企业内部账号登录查看已授权公司汇总数据",
            )
        return

    year = int(state.selected_year)
    month = int(state.selected_month)

    try:
        overview = GroupCockpitService.get_group_overview(actor, year=year, month=month) or {}
    except Exception as exc:
        with ui.card().classes("w-full"):
            EmptyState(
                icon="error_outline",
                message="集团总览数据加载失败",
                hint=friendly_error(exc, "加载多公司集团总览"),
                action=refresh_main,
                action_label="重试",
            )
        return

    summary = overview.get("summary") or {}
    companies = list(overview.get("companies") or [])
    alerts = list(overview.get("alerts") or [])
    trend_6m = list(overview.get("trend_6m") or [])
    entitlement = overview.get("entitlement") or {}

    is_admin = actor.get("role") == "admin"
    can_billing = AuthService.check_permission(actor, "manage_settings")
    badge_label = str(entitlement.get("badge_label") or "")
    badge_color = _TONE_COLORS.get(str(entitlement.get("badge_tone") or "info"), "primary")
    period_label = str(summary.get("period_label") or f"{year}年{month}月")
    ledger_count = int(summary.get("ledger_count") or len(companies))

    # ── 顶部集团汇总工具栏 ──
    with ui.card().classes("w-full gc-toolbar-card mb-3"):
        with ui.card_section().classes("py-2.5 px-4"):
            with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                with ui.row().classes("items-center gap-2 flex-wrap"):
                    ui.icon("corporate_fare", size="24px", color="primary")
                    ui.label("多公司集团总览驾驶舱").classes("text-base font-bold")
                    ui.badge(f"已纳入 {ledger_count} 家授权公司 · {period_label}", color="primary").props("outline")
                    if badge_label and not is_admin:
                        plan_badge = ui.badge(badge_label, color=badge_color).classes("cursor-pointer" if can_billing else "")
                        if can_billing:
                            plan_badge.on("click", lambda: _go_settings_subtab("billing"))
                with ui.row().classes("items-center gap-2 flex-wrap"):
                    if companies:
                        ui.button(
                            "导出集团汇总 Excel",
                            icon="download",
                            color="primary",
                            on_click=lambda: _export_group_excel(actor, year, month),
                        ).props("dense outline no-caps")
                    ui.button(
                        "刷新",
                        icon="refresh",
                        color="secondary",
                        on_click=refresh_main,
                    ).props("dense flat no-caps")

    # ── 少于 2 套账套时展示友好引导卡（到期只读提示由全局壳层 .plan-expired-banner 单条呈现）──
    if len(companies) < 2:
        _render_single_ledger_guidance(actor, companies, entitlement)
        return

    # ── 4 张集团汇总核心指标卡 ──
    total_cash = float(summary.get("total_cash") or 0.0)
    total_rev = float(summary.get("total_revenue") or 0.0)
    ytd_rev = float(summary.get("ytd_revenue") or 0.0)
    total_profit = float(summary.get("total_profit") or 0.0)
    ytd_profit = float(summary.get("ytd_profit") or 0.0)
    margin = float(summary.get("group_profit_margin") or 0.0)
    total_ar = float(summary.get("total_ar") or 0.0)
    overdue_ar = float(summary.get("overdue_ar_amount") or 0.0)
    overdue_cnt = int(summary.get("overdue_ar_count") or 0)
    total_ap = float(summary.get("total_ap") or 0.0)
    total_vch = int(summary.get("total_vouchers") or 0)
    draft_cnt = int(summary.get("unposted_drafts") or 0)

    with ui.element("div").classes("gc-kpi-grid mb-3"):
        with ui.element("div").classes("gc-kpi-card gc-kpi-card__accent-blue"):
            with ui.element("div").classes("gc-kpi-card__label"):
                ui.label("集团总现金与银行存款")
                ui.icon("account_balance_wallet", size="18px", color="primary")
            ui.label(format_amount(total_cash)).classes("gc-kpi-card__val")
            ui.label(f"汇总 {ledger_count} 家授权公司 · 待过账草稿 {draft_cnt} 笔").classes("gc-kpi-card__sub")

        with ui.element("div").classes("gc-kpi-card gc-kpi-card__accent-green"):
            with ui.element("div").classes("gc-kpi-card__label"):
                ui.label("本月集团合计营收")
                ui.icon("trending_up", size="18px", color="positive")
            ui.label(format_amount(total_rev)).classes("gc-kpi-card__val")
            ui.label(f"本年累计营收 {format_amount(ytd_rev)} · 本月凭证 {total_vch} 笔").classes("gc-kpi-card__sub")

        with ui.element("div").classes("gc-kpi-card gc-kpi-card__accent-crimson"):
            with ui.element("div").classes("gc-kpi-card__label"):
                ui.label("本月集团净利润")
                ui.icon("insights", size="18px", color="positive" if total_profit >= 0 else "negative")
            ui.label(format_amount(total_profit)).classes("gc-kpi-card__val").style(
                "color:var(--c-success,#0F766E)" if total_profit >= 0 else "color:var(--c-danger,#C8102E)"
            )
            ui.label(f"集团净利率 {margin:.1f}% · 本年累计净利 {format_amount(ytd_profit)}").classes("gc-kpi-card__sub")

        with ui.element("div").classes("gc-kpi-card gc-kpi-card__accent-amber"):
            with ui.element("div").classes("gc-kpi-card__label"):
                ui.label("集团应收与逾期预警")
                ui.icon("warning_amber", size="18px", color="negative" if overdue_ar > 0 else "amber-9")
            ui.label(format_amount(total_ar)).classes("gc-kpi-card__val")
            ui.label(
                f"逾期应收 {format_amount(overdue_ar)}（{overdue_cnt} 笔） · 应付 {format_amount(total_ap)}"
            ).classes("gc-kpi-card__sub")

    # ── 2 幅响应式 ECharts 经营分析图 ──
    with ui.element("div").classes("gc-charts-grid mb-3"):
        with ui.card().classes("gc-chart-col"):
            with ui.card_section().classes("py-2.5 px-4 border-b").style("border-color:var(--c-border-light)"):
                SectionHeader("近 6 个月集团合并营收与净利润趋势", icon="show_chart")
            with ui.card_section().classes("p-3"):
                if trend_6m:
                    x_periods = [str(t.get("period") or "") for t in trend_6m]
                    rev_vals = [round(float(t.get("revenue") or 0.0), 2) for t in trend_6m]
                    exp_vals = [round(float(t.get("expense") or 0.0), 2) for t in trend_6m]
                    prof_vals = [round(float(t.get("profit") or 0.0), 2) for t in trend_6m]
                    trend_opt = {
                        "backgroundColor": "transparent",
                        "tooltip": {"trigger": "axis"},
                        "legend": {"bottom": 0, "left": "center", "textStyle": {"fontSize": 11}},
                        "grid": {"top": 18, "left": 12, "right": 24, "bottom": 34, "containLabel": True},
                        "xAxis": {"type": "category", "data": x_periods, "axisLabel": {"fontSize": 11, "hideOverlap": True}},
                        "yAxis": {"type": "value", "axisLabel": {"fontSize": 11}},
                        "series": [
                            {"name": "合并营收", "type": "bar", "barMaxWidth": 20, "data": rev_vals, "itemStyle": {"color": "#1E40AF", "borderRadius": [4, 4, 0, 0]}},
                            {"name": "合并支出", "type": "bar", "barMaxWidth": 20, "data": exp_vals, "itemStyle": {"color": "#94A3B8", "borderRadius": [4, 4, 0, 0]}},
                            {"name": "合并净利润", "type": "line", "smooth": True, "data": prof_vals, "itemStyle": {"color": "#C8102E"}, "lineStyle": {"width": 2.5}},
                        ],
                    }
                    ui.echart(trend_opt).classes("gc-echart-box")
                else:
                    EmptyState(icon="show_chart", message="暂无近 6 个月集团趋势数据")

        with ui.card().classes("gc-chart-col"):
            with ui.card_section().classes("py-2.5 px-4 border-b").style("border-color:var(--c-border-light)"):
                SectionHeader("各公司资金余额与本月净利润对比", icon="bar_chart")
            with ui.card_section().classes("p-3"):
                top_cos = sorted(companies, key=lambda c: float(c.get("cash") or 0.0) + abs(float(c.get("profit") or 0.0)), reverse=True)[:10]
                top_cos_rev = list(reversed(top_cos))
                co_labels = [str(c.get("company") or c.get("ledger_name") or f"账套#{c.get('ledger_id')}")[:12] for c in top_cos_rev]
                co_cash = [round(float(c.get("cash") or 0.0), 2) for c in top_cos_rev]
                co_profit = [round(float(c.get("profit") or 0.0), 2) for c in top_cos_rev]
                bar_opt = {
                    "backgroundColor": "transparent",
                    "tooltip": {"trigger": "axis", "axisPointer": {"type": "shadow"}},
                    "legend": {"bottom": 0, "left": "center", "textStyle": {"fontSize": 11}},
                    "grid": {"top": 12, "left": 12, "right": 38, "bottom": 34, "containLabel": True},
                    "xAxis": {"type": "value", "axisLabel": {"fontSize": 11, "hideOverlap": True}},
                    "yAxis": {"type": "category", "data": co_labels, "axisLabel": {"fontSize": 11}},
                    "series": [
                        {"name": "资金余额", "type": "bar", "barMaxWidth": 14, "data": co_cash, "itemStyle": {"color": "#0F766E", "borderRadius": [0, 4, 4, 0]}},
                        {"name": "本月净利润", "type": "bar", "barMaxWidth": 14, "data": co_profit, "itemStyle": {"color": "#C8102E", "borderRadius": [0, 4, 4, 0]}},
                    ],
                }
                ui.echart(bar_opt).classes("gc-echart-box")

    # ── 各公司经营对比排行榜（支持一键排序 + 进入该公司）──
    sort_state = {"key": "profit"}
    with ui.card().classes("w-full mb-3"):
        with ui.card_section().classes("py-2.5 px-4 border-b").style("border-color:var(--c-border-light)"):
            with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                SectionHeader("各公司经营对比排行榜", icon="leaderboard")
                sort_toggle = ui.toggle(
                    {
                        "profit": "净利润",
                        "revenue": "营业收入",
                        "cash": "资金余额",
                        "overdue_ar": "逾期应收",
                    },
                    value="profit",
                ).props("dense no-caps unelevated toggle-color=primary color=grey-2 text-color=grey-9")

        rank_box = ui.column().classes("w-full")

        def _render_ranking_table():
            """按当前排序维度重绘各授权公司经营对比排行榜与快捷切入按钮。"""
            rank_box.clear()
            skey = sort_state["key"]
            ordered = sorted(companies, key=lambda c: float(c.get(skey) or 0.0), reverse=True)
            cols = [
                {"name": "rank", "label": "排名", "field": "rank", "align": "center", "style": "width:54px"},
                {"name": "company_label", "label": "公司 / 账套", "field": "company_label", "align": "left"},
                {"name": "cash_txt", "label": "资金余额", "field": "cash_txt", "align": "right", "classes": "tabular-nums"},
                {"name": "rev_txt", "label": "本月营收", "field": "rev_txt", "align": "right", "classes": "tabular-nums"},
                {"name": "profit_txt", "label": "本月净利润", "field": "profit_txt", "align": "right", "classes": "tabular-nums"},
                {"name": "margin_txt", "label": "净利率", "field": "margin_txt", "align": "right", "classes": "tabular-nums"},
                {"name": "overdue_txt", "label": "逾期应收", "field": "overdue_txt", "align": "right", "classes": "tabular-nums"},
                {"name": "risk_score", "label": "健康分", "field": "risk_score", "align": "center"},
                {"name": "period_closed", "label": "结账", "field": "closed_lbl", "align": "center"},
                {"name": "status_tag", "label": "状态", "field": "status_tag", "align": "center"},
                {"name": "actions", "label": "操作", "field": "ledger_id", "align": "center", "style": "width:116px"},
            ]
            rows = []
            for idx, co in enumerate(ordered, 1):
                st_tag = str(co.get("status_tag") or "健康")
                r_score = int(co.get("risk_score") or 100)
                rows.append({
                    "ledger_id": int(co["ledger_id"]),
                    "rank": idx,
                    "company_label": f"{co.get('company') or co.get('ledger_name') or ''}" + (
                        f"（{co.get('ledger_name')}）"
                        if co.get("company") and co.get("ledger_name") and co.get("company") != co.get("ledger_name")
                        else ""
                    ),
                    "cash_txt": format_amount(co.get("cash") or 0),
                    "rev_txt": format_amount(co.get("revenue") or 0),
                    "profit_txt": format_amount(co.get("profit") or 0),
                    "profit_neg": float(co.get("profit") or 0) < 0,
                    "margin_txt": f"{float(co.get('profit_margin') or 0):.1f}%",
                    "overdue_txt": format_amount(co.get("overdue_ar") or 0),
                    "has_overdue": float(co.get("overdue_ar") or 0) > 0,
                    "risk_score": f"{r_score}分",
                    "risk_color": "positive" if r_score >= 85 else ("amber-9" if r_score >= 60 else "negative"),
                    "closed_lbl": "已结账" if co.get("period_closed") else "未结账",
                    "closed_color": "teal-8" if co.get("period_closed") else "grey-7",
                    "status_tag": st_tag,
                    "status_color": _STATUS_TAG_COLORS.get(st_tag, "grey-7"),
                })

            with rank_box:
                with ui.element("div").classes("gc-table-scroll"):
                    tbl = ui.table(
                        columns=cols,
                        rows=rows,
                        row_key="ledger_id",
                        pagination={"rowsPerPage": 15},
                    ).props("dense flat").classes("w-full text-sm")
                    tbl.add_slot("body-cell-profit_txt", r"""
                        <q-td key="profit_txt" :props="props" class="tabular-nums font-medium"
                              :class="props.row.profit_neg ? 'text-negative' : 'text-teal-9'">
                            {{ props.row.profit_txt }}
                        </q-td>
                    """)
                    tbl.add_slot("body-cell-overdue_txt", r"""
                        <q-td key="overdue_txt" :props="props" class="tabular-nums"
                              :class="props.row.has_overdue ? 'text-negative text-weight-bold' : ''">
                            {{ props.row.overdue_txt }}
                        </q-td>
                    """)
                    tbl.add_slot("body-cell-risk_score", r"""
                        <q-td key="risk_score" :props="props">
                            <q-badge :color="props.row.risk_color" :label="props.row.risk_score" outline />
                        </q-td>
                    """)
                    tbl.add_slot("body-cell-period_closed", r"""
                        <q-td key="period_closed" :props="props">
                            <q-badge :color="props.row.closed_color" :label="props.row.closed_lbl" outline />
                        </q-td>
                    """)
                    tbl.add_slot("body-cell-status_tag", r"""
                        <q-td key="status_tag" :props="props">
                            <q-badge :color="props.row.status_color" :label="props.row.status_tag" />
                        </q-td>
                    """)
                    tbl.add_slot("body-cell-actions", r"""
                        <q-td key="actions" :props="props">
                            <q-btn flat dense no-caps size="sm" color="primary" icon="login" label="进入该公司"
                                   @click="$parent.$emit('enter_company', props.row.ledger_id)" />
                        </q-td>
                    """)
                    tbl.on("enter_company", lambda ev: _switch_to_company(int(_extract_event_arg(ev)), "dashboard"))

        def _on_sort_change(e):
            """切换公司经营对比排行榜排序指标并重绘表格。"""
            sort_state["key"] = e.value or "profit"
            _render_ranking_table()

        sort_toggle.on_value_change(_on_sort_change)
        _render_ranking_table()

    # ── 跨公司风险与逾期集中预警面板 ──
    with ui.card().classes("w-full"):
        with ui.card_section().classes("py-2.5 px-4 border-b").style("border-color:var(--c-border-light)"):
            with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                SectionHeader("跨公司风险与逾期集中预警", icon="shield")
                high_cnt = sum(1 for a in alerts if a.get("severity") == "high")
                med_cnt = len(alerts) - high_cnt
                with ui.row().classes("items-center gap-1.5"):
                    if high_cnt:
                        ui.badge(f"高危 {high_cnt}", color="negative")
                    if med_cnt:
                        ui.badge(f"关注 {med_cnt}", color="amber-9")
                    if not alerts:
                        ui.badge("全集团无异常", color="positive")

        with ui.card_section().classes("p-3 gap-2"):
            if not alerts:
                with ui.row().classes("items-center gap-2 py-2 px-1"):
                    ui.icon("verified", size="20px", color="positive")
                    ui.label("全部已授权公司当前无高危或中危逾期、亏损及内控风险告警。").classes("text-sm text-teal-8 font-medium")
            else:
                sorted_alerts = sorted(alerts, key=lambda a: 0 if a.get("severity") == "high" else 1)
                for al in sorted_alerts[:30]:
                    is_high = al.get("severity") == "high"
                    a_lid = int(al.get("ledger_id") or 0)
                    a_page = str(al.get("target_page") or "dashboard")
                    a_comp = str(al.get("company") or al.get("ledger_name") or f"账套#{a_lid}")
                    item_cls = "gc-alert-item gc-alert-item--high" if is_high else "gc-alert-item gc-alert-item--medium"
                    with ui.element("div").classes(f"w-full {item_cls}"):
                        with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                            with ui.row().classes("items-center gap-1.5 flex-wrap min-w-0 flex-1"):
                                ui.badge("高危" if is_high else "关注", color="negative" if is_high else "amber-9")
                                ui.badge(a_comp, color="blue-grey-8").props("outline")
                                if al.get("category"):
                                    ui.badge(str(al["category"]), color="grey-7").props("outline")
                                ui.label(str(al.get("title") or "经营风险提示")).classes("text-sm font-bold")
                            if a_lid:
                                ui.button(
                                    "切入排查",
                                    icon="open_in_new",
                                    color="primary",
                                    on_click=lambda cid=a_lid, tp=a_page: _switch_to_company(cid, tp),
                                ).props("flat dense no-caps size=sm")
                        if al.get("detail"):
                            ui.label(str(al["detail"])).classes("text-xs mt-1").style("color:var(--c-text-secondary)")
