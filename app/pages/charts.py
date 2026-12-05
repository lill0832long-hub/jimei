"""图表分析 — 三Tab + KPI + 响应式ECharts（升级版）"""
from nicegui import ui
from app.components.ui_components import format_money_html
from app.components.state import state
from app.utils.period import generate_periods, period_labels
from app.services import LedgerService, ReportService
from app.utils.error_messages import friendly_error


# ── 图表排版：适配「瑞士私行 · 冷白 × 银灰 × 正红」主题 ──
_CHART_FONT = "'Inter', 'Noto Sans CJK SC', system-ui, -apple-system, sans-serif"
_CHART_TEXT = "#121721"
_CHART_TEXT_SUB = "#525E70"
_CHART_AXIS_LINE = "#D5DCE6"
_CHART_SPLIT_LINE = "#ECEFF4"
_CHART_TOOLTIP_BG = "rgba(255,255,255,0.97)"
_CHART_TOOLTIP_BORDER = "#D5DCE6"

_LIGHT_TO_DARK = {
    "#6b7280": _CHART_TEXT_SUB,
    "#374151": _CHART_TEXT,
    "#9ca3af": "#8C97A8",
    "#e5e7eb": _CHART_AXIS_LINE,
    "#f3f4f6": _CHART_SPLIT_LINE,
    "#dcfce7": "rgba(15,118,110,0.10)",
    "#fee2e2": "rgba(200,16,46,0.09)",
    "#fff": "#FFFFFF",
    "#ffffff": "#FFFFFF",
}

_COLOR_KEYS = frozenset(("color", "borderColor", "backgroundColor", "fillerColor"))


def _retheme_chart(node):
    """放大 fontSize，并把浅色主题色值换成深色主题等价色。"""
    if isinstance(node, dict):
        for key, val in list(node.items()):
            if key == "fontSize" and isinstance(val, (int, float)) and not isinstance(val, bool):
                node[key] = min(18, max(13, int(val) + 3))
            elif key in _COLOR_KEYS and isinstance(val, str):
                low = val.lower()
                if low in ("rgba(255,255,255,0.95)", "rgba(255, 255, 255, 0.95)"):
                    node[key] = _CHART_TOOLTIP_BG
                else:
                    node[key] = _LIGHT_TO_DARK.get(low, val)
            else:
                _retheme_chart(val)
    elif isinstance(node, list):
        for item in node:
            _retheme_chart(item)


def _chart_typography(option):
    """统一图表字体族、基础字号、轻量化无动画渲染与 tooltip 底色，返回可直接渲染的 option。"""
    _retheme_chart(option)
    option.setdefault("animation", False)
    option["textStyle"] = {"fontFamily": _CHART_FONT, "fontSize": 14, "color": _CHART_TEXT}
    for key in ("legend", "tooltip"):
        sub = option.get(key)
        if isinstance(sub, dict):
            ts = sub.setdefault("textStyle", {})
            if isinstance(ts, dict):
                ts.setdefault("color", _CHART_TEXT)
                ts.setdefault("fontFamily", _CHART_FONT)
    tp = option.get("tooltip")
    if isinstance(tp, dict):
        tp.setdefault("backgroundColor", _CHART_TOOLTIP_BG)
        tp.setdefault("borderColor", _CHART_TOOLTIP_BORDER)
    return option


def _chart_echart(option):
    """应用统一排版字体主题并创建 ECharts 图表组件。"""
    return ui.echart(_chart_typography(option))


# ── 注入图表页专用样式 ──
# NOTE: ui.add_head_html 只作用于「当前客户端页面」的 head，不是进程级全局样式。
# 用进程级布尔做缓存会导致第二个打开的页面 / 刷新后的页面丢失这段 CSS，
# Quasar .q-card 随即把图表容器压成内容宽，ECharts 画布宽度变成 0（有数据但看不见）。
# 因此改为按 client.id 记录，保证每个新页面都注入一次。
_CHART_CSS_CLIENTS = set()

def _inject_chart_css():
    """向当前客户端按需注入一次图表分析页专用响应式样式。"""
    from nicegui import context
    try:
        client_id = context.client.id
    except Exception:
        client_id = None
    if client_id is not None and client_id in _CHART_CSS_CLIENTS:
        return
    ui.add_head_html('''
    <style>
    /* 深色主题下的字体渲染：统一字体族 + 灰度抗锯齿，避免 canvas 外文字发虚 */
    .chart-card, .chart-kpi-card, .chart-tab-panel, .chart-tabs {
        font-family: var(--font-stack);
        -webkit-font-smoothing: antialiased;
        -moz-osx-font-smoothing: grayscale;
        text-rendering: optimizeLegibility;
    }
    .chart-card__body canvas { image-rendering: auto; }

    /* KPI 摘要行（桌面 5 列 / 平板 2–3 列 / 手机 1 列，含 Flexbox 兜底） */
    .chart-kpi-row {
        display: flex;
        flex-wrap: wrap;
        justify-content: space-between;
        margin-bottom: 16px;
        width: 100% !important;
        min-width: 0;
        box-sizing: border-box;
    }
    .chart-kpi-row > * {
        flex: 0 0 calc(20% - 10px);
        width: calc(20% - 10px);
        max-width: calc(20% - 10px);
        margin-bottom: 12px;
        min-width: 0;
        box-sizing: border-box;
    }
    @media (max-width: 1160px) {
        .chart-kpi-row > * {
            flex: 0 0 calc(33.3333% - 8px);
            width: calc(33.3333% - 8px);
            max-width: calc(33.3333% - 8px);
        }
    }
    @media (max-width: 900px) {
        .chart-kpi-row > * {
            flex: 0 0 calc(50% - 6px);
            width: calc(50% - 6px);
            max-width: calc(50% - 6px);
        }
    }
    @media (max-width: 600px) {
        .chart-kpi-row > * {
            flex: 0 0 100%;
            width: 100%;
            max-width: 100%;
            margin-bottom: 10px;
        }
    }
    @supports (display: grid) {
        .chart-kpi-row {
            display: grid;
            grid-template-columns: repeat(5, minmax(0, 1fr));
            gap: 12px;
        }
        .chart-kpi-row > * {
            flex: none;
            width: auto;
            max-width: 100%;
            margin-bottom: 0;
        }
        @media (max-width: 1160px) {
            .chart-kpi-row { grid-template-columns: repeat(3, minmax(0, 1fr)); }
        }
        @media (max-width: 900px) {
            .chart-kpi-row { grid-template-columns: repeat(2, minmax(0, 1fr)); }
        }
        @media (max-width: 600px) {
            .chart-kpi-row { grid-template-columns: 1fr; gap: 10px; }
        }
    }
    .chart-kpi-card {
        border-radius: 12px !important;
        border: 1px solid #DFE5EE !important;
        padding: 14px 16px !important;
        transition: transform 0.18s ease, box-shadow 0.2s ease, border-color 0.2s ease;
        min-height: 76px;
        display: flex !important;
        flex-direction: column !important;
        min-width: 0;
    }
    .chart-kpi-card > * { width: 100%; }
    .chart-kpi-card:hover {
        transform: translateY(-2px);
        box-shadow: 0 4px 16px rgba(0,0,0,0.08);
    }
    .chart-kpi-label {
        font-size: 13px; font-weight: 600; letter-spacing: 0.01em;
        color: var(--c-text-secondary);
    }
    .chart-kpi-value {
        font-size: 18px;
        font-size: clamp(16px, 1.4vw, 22px); font-weight: 700; color: var(--c-text-primary);
        line-height: 1.3; font-variant-numeric: tabular-nums; letter-spacing: -0.02em;
        white-space: nowrap;
    }
    .chart-kpi-sub { font-size: 12px; color: var(--c-text-secondary); }

    /* Tab 样式（窄屏横向平滑滚动，不折行错位，隔离 iOS 侧滑返回） */
    .chart-tabs .q-tabs__content { flex-wrap: nowrap; overflow-x: auto; overscroll-behavior-x: contain; -webkit-overflow-scrolling: touch; }
    .chart-tabs .q-tab { font-weight: 600; font-size: 14px; color: var(--c-text-secondary); flex-shrink: 0; white-space: nowrap; min-height: 44px; -webkit-tap-highlight-color: transparent; }
    .chart-tabs .q-tab:not(.q-tab--active) .q-tab__label { color: #5B6678; }
    .chart-tab-panels { background: transparent !important; }
    .chart-tab-panel {
        padding: 8px 0 !important;
        width: 100% !important;
        min-width: 0;
    }
    /* Quasar tab panel 是 flex column，普通 div 会按内容收缩，需显式撑满 */
    .chart-tab-panel > * { width: 100%; min-width: 0; box-sizing: border-box; }

    /* 图表卡片 */
    .chart-card {
        border-radius: 12px !important;
        overflow: hidden;
        padding: 0 !important;
        /* Quasar 的 .q-card 是 flex row 且 align-items:flex-start；
           不修正方向与拉伸方式会让图表容器塌缩到内容宽（实测 40px → 画布 0px） */
        display: flex !important;
        flex-direction: column !important;
        align-items: stretch !important;
        width: 100%;
        min-width: 0;
    }
    .chart-card__header {
        padding: 14px 20px;
        border-bottom: 1px solid var(--c-border-light);
        display: flex;
        align-items: center;
        flex-wrap: wrap;
        gap: 8px 10px;
        width: 100% !important;
        min-width: 0;
        box-sizing: border-box;
    }
    .chart-card__title { font-size: 16px; font-weight: 700; color: var(--c-text-primary); }
    .chart-card__subtitle {
        font-size: 13px; color: var(--c-text-secondary);
        background: rgba(255,255,255,0.07); padding: 3px 10px; border-radius: 8px;
    }
    .chart-card__body {
        padding: 12px 16px;
        min-height: 280px;
        width: 100% !important;
        min-width: 0;
        box-sizing: border-box;
    }
    /* ECharts 在初始化时按父容器内容宽度计算画布，必须显式撑满且保持明确非零高度 */
    .chart-card__body > * { width: 100% !important; min-width: 0; box-sizing: border-box; }
    .chart-card__body .echarts { width: 100% !important; min-height: 240px; }

    /* 空状态 */
    .chart-empty {
        display: flex;
        flex-direction: column;
        align-items: center;
        justify-content: center;
        padding: 40px 20px;
        gap: 12px;
        min-height: 240px;
    }
    .chart-empty-icon { color: var(--c-text-secondary); opacity: 0.55; }
    .chart-empty-text { font-size: 16px; font-weight: 600; color: var(--c-text-secondary); }
    .chart-empty-hint { font-size: 13px; color: var(--c-text-secondary); opacity: 0.8; }

    /* 图表网格（含 Flexbox 兜底） */
    .chart-grid-2 {
        display: flex;
        flex-wrap: wrap;
        justify-content: space-between;
        width: 100%;
    }
    .chart-grid-2 > * {
        flex: 0 0 calc(50% - 8px);
        width: calc(50% - 8px);
        max-width: calc(50% - 8px);
        margin-bottom: 16px;
        min-width: 0;
    }
    @media (max-width: 1024px) {
        .chart-grid-2 > * {
            flex: 0 0 100%;
            width: 100%;
            max-width: 100%;
        }
    }
    .chart-grid-3 {
        display: flex;
        flex-wrap: wrap;
        justify-content: space-between;
        width: 100%;
    }
    .chart-grid-3 > * {
        flex: 0 0 calc(33.3333% - 11px);
        width: calc(33.3333% - 11px);
        max-width: calc(33.3333% - 11px);
        margin-bottom: 16px;
        min-width: 0;
    }
    @media (max-width: 1200px) {
        .chart-grid-3 > * {
            flex: 0 0 calc(50% - 8px);
            width: calc(50% - 8px);
            max-width: calc(50% - 8px);
        }
    }
    @media (max-width: 768px) {
        .chart-grid-3 > * {
            flex: 0 0 100%;
            width: 100%;
            max-width: 100%;
        }
        .chart-card__header { padding: 12px 14px; }
        .chart-card__body { padding: 10px 12px; min-height: 240px; }
    }
    @supports (display: grid) {
        .chart-grid-2 {
            display: grid;
            grid-template-columns: repeat(2, minmax(0, 1fr));
            gap: 16px;
        }
        .chart-grid-2 > * { flex: none; width: auto; max-width: 100%; margin-bottom: 0; }
        @media (max-width: 1024px) {
            .chart-grid-2 { grid-template-columns: 1fr; }
        }
        .chart-grid-3 {
            display: grid;
            grid-template-columns: repeat(3, minmax(0, 1fr));
            gap: 16px;
        }
        .chart-grid-3 > * { flex: none; width: auto; max-width: 100%; margin-bottom: 0; }
        @media (max-width: 1200px) {
            .chart-grid-3 { grid-template-columns: repeat(2, minmax(0, 1fr)); }
        }
        @media (max-width: 768px) {
            .chart-grid-3 { grid-template-columns: 1fr; }
        }
    }

    /* 趋势指标小标签 */
    .trend-tag {
        display: inline-flex;
        align-items: center;
        gap: 3px;
        font-size: 12px;
        font-weight: 700;
        padding: 2px 7px;
        border-radius: 6px;
    }
    .trend-tag--up { color: #34D399; background: rgba(16,185,129,0.16); }
    .trend-tag--down { color: #F87171; background: rgba(239,68,68,0.16); }
    .trend-tag--flat { color: #7DD3FC; background: rgba(56,189,248,0.12); }

    @media (max-width: 1199px), (hover: none) {
        .chart-kpi-card,
        .chart-card {
            contain: layout style;
            transition: none;
            box-shadow: none;
        }
        .chart-kpi-card:hover {
            transform: none;
            box-shadow: none;
        }
        .chart-tabs .q-tab {
            touch-action: manipulation;
        }
    }
    </style>
    ''')
    if client_id is not None:
        # 长期运行避免无界累积（清空只会让新页面多注入一段相同 CSS，无副作用）
        if len(_CHART_CSS_CLIENTS) > 512:
            _CHART_CSS_CLIENTS.clear()
        _CHART_CSS_CLIENTS.add(client_id)


def render_charts():
    """图表分析主入口"""
    _inject_chart_css()

    if not state.selected_ledger_id:
        ledgers = LedgerService.get_all()
        if ledgers:
            state.selected_ledger_id = ledgers[0]["id"]
    lid = state.selected_ledger_id
    if not lid:
        with ui.card().classes("report-card"):
            with ui.column().classes("report-empty"):
                ui.label("📊").classes("report-empty__icon")
                ui.label("请先创建账套").classes("report-empty__text")
        return

    year, month = state.selected_year, state.selected_month

    # ── 获取当前期间数据 ──
    try:
        cur_inc = ReportService.get_income_statement(lid, year, month)
    except Exception:
        cur_inc = {"rows": [], "total_revenue": 0, "total_expense": 0, "net_profit": 0}
    try:
        cur_bs = ReportService.get_balance_sheet(lid, year, month)
    except Exception:
        cur_bs = {"total_assets": 0, "total_liab": 0}

    # 上月利润表：KPI 环比必须与当月 KPI 使用同一口径，不能混用趋势通道。
    prev_inc = None
    periods_for_kpi = generate_periods(year, month, 2)
    if len(periods_for_kpi) >= 2:
        prev_year, prev_month = periods_for_kpi[0]
        try:
            prev_inc = ReportService.get_income_statement(lid, prev_year, prev_month)
        except Exception:
            prev_inc = None

    # ── 生成近12个月趋势数据 ──
    periods = generate_periods(year, month, 12)
    labels = period_labels(periods)
    chart_error = None
    try:
        chart_series = ReportService.get_chart_series(lid, periods)
        revenue_data = chart_series["revenue"]
        expense_data = chart_series["expense"]
        profit_data = chart_series["profit"]
        cash_flow_data = chart_series["cash_flow"]
    except Exception as exc:
        chart_error = friendly_error(exc, "加载经营趋势数据")
        revenue_data = expense_data = profit_data = []
        cash_flow_data = []

    asset_data, liability_data, equity_data = [], [], []
    balance_error = None
    for py, pm in periods:
        try:
            if py == year and pm == month and isinstance(cur_bs, dict) and cur_bs:
                bs = cur_bs
            else:
                bs = ReportService.get_balance_sheet(lid, py, pm)
            asset_data.append(round(float(bs.get("total_assets") or 0), 2))
            liability_data.append(round(float(bs.get("total_liab") or 0), 2))
            equity_data.append(round(float(bs.get("total_equity") or 0), 2))
        except Exception as exc:
            balance_error = friendly_error(exc, "加载资产余额趋势")
            asset_data.append(None)
            liability_data.append(None)
            equity_data.append(None)

    if chart_error:
        with ui.card().classes("w-full mb-3"):
            ui.label(f"趋势数据加载失败：{chart_error}").classes("text-sm text-red-7")
    if balance_error:
        with ui.card().classes("w-full mb-3"):
            ui.label(f"资产负债趋势部分月份加载失败：{balance_error}").classes("text-sm text-orange-8")

    # ── KPI 摘要 ──
    _render_kpi_summary(cur_inc, cur_bs, prev_inc, asset_data)

    # ── Tab 切换（单活动面板按需懒渲染，切换时释放失活 ECharts 画布以压降平板 GPU/JS Heap） ──
    from app.pages.hubs import bind_lazy_tab_panels

    def _render_trend_tab():
        """按需渲染趋势分析页签的 3 张 ECharts 图表。"""
        with ui.element("div").classes("chart-grid-2"):
            _render_revenue_trend(labels, revenue_data, expense_data, profit_data)
            _render_asset_trend(labels, asset_data, liability_data, equity_data)
        with ui.element("div").classes("mt-4"):
            _render_profit_margin_trend(labels, revenue_data, profit_data)

    def _render_structure_tab():
        """按需渲染结构分析页签，单次查询收支结构供收入/费用双饼图复用。"""
        try:
            income_structure = ReportService.get_income_structure(lid, year, month)
            structure_error = None
        except Exception as exc:
            income_structure = None
            structure_error = friendly_error(exc, "加载收支结构数据")
        with ui.element("div").classes("chart-grid-2"):
            _render_pie_chart(
                "收入构成", "account_balance", lid, year, month, "revenue", "#ef4444",
                structure=income_structure, structure_error=structure_error,
            )
            _render_pie_chart(
                "费用构成", "payments", lid, year, month, "expense", "#16a34a",
                structure=income_structure, structure_error=structure_error,
            )
        with ui.element("div").classes("mt-4"):
            _render_asset_structure(lid, year, month)

    def _render_cashflow_tab():
        """按需渲染现金流页签图表。"""
        _render_cashflow_chart(lid, labels, cash_flow_data)

    with ui.tabs(value="trend").props("inline-label outside-arrows mobile-arrows align=left").classes("w-full chart-tabs") as chart_tabs:
        ui.tab("trend", label="趋势分析", icon="trending_up").props("no-caps")
        ui.tab("structure", label="结构分析", icon="pie_chart").props("no-caps")
        ui.tab("cashflow", label="现金流", icon="waterfall_chart").props("no-caps")

    bind_lazy_tab_panels(
        chart_tabs,
        "trend",
        {
            "trend": _render_trend_tab,
            "structure": _render_structure_tab,
            "cashflow": _render_cashflow_tab,
        },
        panels_classes="w-full chart-tab-panels",
        panel_classes="chart-tab-panel",
        resize_charts=True,
    )


# ──────────────────────────────────────
# KPI 摘要卡片
# ──────────────────────────────────────

def trend_tag(cur, prev, has_prev=True):
    """环比标签：无上月数据不臆造方向，上月为零时按本月正负判断增减。"""
    if not has_prev or (prev == 0 and cur == 0):
        return ""
    if prev == 0:
        return ('<span class="trend-tag trend-tag--up">↑ 新增</span>' if cur > 0
                else '<span class="trend-tag trend-tag--down">↓ 新增</span>')
    pct = ((cur - prev) / abs(prev)) * 100
    if abs(pct) < 1:
        return '<span class="trend-tag trend-tag--flat">→ 持平</span>'
    if pct > 0:
        return f'<span class="trend-tag trend-tag--up">↑ {pct:.1f}%</span>'
    return f'<span class="trend-tag trend-tag--down">↓ {abs(pct):.1f}%</span>'


def _render_kpi_summary(cur_inc, cur_bs, prev_inc, asset_data):
    """KPI 摘要 — 当月利润表口径 + 同源环比"""
    cur_rev = cur_inc.get("total_revenue", 0) if isinstance(cur_inc, dict) else 0
    cur_exp = cur_inc.get("total_expense", 0) if isinstance(cur_inc, dict) else 0
    cur_profit = cur_inc.get("net_profit", 0) if isinstance(cur_inc, dict) else 0
    cur_asset = cur_bs.get("total_assets", 0) if isinstance(cur_bs, dict) else 0
    cur_liab = cur_bs.get("total_liab", 0) if isinstance(cur_bs, dict) else 0

    # 环比与当月同取自利润表，避免和趋势通道（含投资收益）混算。
    has_prev = isinstance(prev_inc, dict)
    prev_rev = (prev_inc or {}).get("total_revenue", 0) or 0
    prev_exp = (prev_inc or {}).get("total_expense", 0) or 0
    prev_prof = (prev_inc or {}).get("net_profit", 0) or 0

    prev_assets = [v for v in asset_data[:-1] if v is not None] if asset_data else []
    prev_asset = prev_assets[-1] if prev_assets else 0
    has_prev_asset = bool(prev_assets)

    debt_ratio = (cur_liab / cur_asset * 100) if cur_asset and cur_asset > 0 else 0
    kpis = [
        ("当月收入", cur_rev, "trending_up", "#C8102E", trend_tag(cur_rev, prev_rev, has_prev)),
        ("当月费用", cur_exp, "trending_down", "#F87171", trend_tag(cur_exp, prev_exp, has_prev)),
        ("当月净利润", cur_profit, "account_balance", "#10B981", trend_tag(cur_profit, prev_prof, has_prev)),
        ("总资产", cur_asset, "analytics", "#818CF8", trend_tag(cur_asset, prev_asset, has_prev_asset)),
        ("资产负债率", debt_ratio, "balance", "#FBBF24", ""),
    ]

    with ui.element("div").classes("chart-kpi-row"):
        for label, value, icon, color, trend_html in kpis:
            with ui.card().classes("chart-kpi-card").style("--kpi-color: rgba(148, 163, 184, 0.24)"):
                with ui.row(wrap=False).classes("items-center justify-between w-full gap-2"):
                    ui.label(label).classes("chart-kpi-label")
                    if trend_html:
                        ui.html(trend_html)
                if label == "资产负债率":
                    ui.label(f"{value:.1f}%").classes("chart-kpi-value mt-1.5")
                else:
                    ui.html(format_money_html(value, size="compact"), sanitize=False).classes("mt-1.5")


# ──────────────────────────────────────
# 趋势分析
# ──────────────────────────────────────

def _render_revenue_trend(labels, revenue_data, expense_data, profit_data):
    """收入/费用/利润趋势折线图"""
    with ui.card().classes("chart-card"):
        with ui.row().classes("chart-card__header"):
            ui.icon("trending_up").style("color: #C8102E;")
            ui.label("收入 · 费用 · 利润趋势").classes("chart-card__title")
            ui.space()
            ui.label("近12月").classes("chart-card__subtitle")
        with ui.element("div").classes("chart-card__body"):
            has_data = any(v != 0 for v in revenue_data + expense_data + profit_data)
            if not has_data:
                _render_empty_chart("暂无收入费用数据", "请先录入记账凭证")
                return
            _chart_echart({
                "tooltip": {
                    "trigger": "axis",
                    "backgroundColor": "rgba(255,255,255,0.95)",
                    "borderColor": "#e5e7eb",
                    "textStyle": {"fontSize": 12, "color": "#374151"},
                    "axisPointer": {"type": "cross", "crossStyle": {"color": "#9ca3af"}},
                },
                "legend": {
                    "data": ["收入", "费用", "净利润"],
                    "top": 0, "textStyle": {"fontSize": 11},
                    "itemGap": 16,
                },
                "grid": {"left": "3%", "right": "4%", "bottom": "12%", "top": "14%", "containLabel": True},
                "dataZoom": [
                    {"type": "inside", "start": 0, "end": 100},
                    {"type": "slider", "start": 0, "end": 100, "height": 18, "bottom": 4,
                     "borderColor": "#D5DCE6", "fillerColor": "rgba(200,16,46,0.08)",
                     "handleStyle": {"color": "#C8102E"}},
                ],
                "xAxis": {
                    "type": "category", "data": labels,
                    "axisLabel": {"rotate": 45, "fontSize": 10, "color": "#6b7280"},
                    "axisLine": {"lineStyle": {"color": "#e5e7eb"}},
                },
                "yAxis": {
                    "type": "value",
                    "axisLabel": {"fontSize": 10, "color": "#6b7280",
                                  ":formatter": "function(v){return v>=10000?(v/10000)+'万':v}"},
                    "splitLine": {"lineStyle": {"color": "#f3f4f6", "type": "dashed"}},
                },
                "series": [
                    {
                        "name": "收入", "type": "bar", "data": revenue_data,
                        "itemStyle": {"color": "#ef4444", "borderRadius": [4, 4, 0, 0]},
                        "barMaxWidth": 24,
                    },
                    {
                        "name": "费用", "type": "bar", "data": expense_data,
                        "itemStyle": {"color": "#16a34a", "borderRadius": [4, 4, 0, 0]},
                        "barMaxWidth": 24,
                    },
                    {
                        "name": "净利润", "type": "line", "data": profit_data,
                        "smooth": True, "symbol": "circle", "symbolSize": 6,
                        "lineStyle": {"width": 2.5, "color": "#C8102E"},
                        "itemStyle": {"color": "#C8102E"},
                        "areaStyle": {"color": "rgba(99,102,241,0.10)"},
                    },
                ],
            }).classes("w-full h-80")


def _render_asset_trend(labels, asset_data, liability_data, equity_data):
    """资产负债趋势图"""
    with ui.card().classes("chart-card"):
        with ui.row().classes("chart-card__header"):
            ui.icon("account_balance").style("color: #475569;")
            ui.label("资产 · 负债 · 权益趋势").classes("chart-card__title")
            ui.space()
            ui.label("近12月").classes("chart-card__subtitle")
        with ui.element("div").classes("chart-card__body"):
            has_data = any((v or 0) != 0 for v in asset_data + liability_data)
            if not has_data:
                _render_empty_chart("暂无资产负债数据", "请先录入记账凭证")
                return
            _chart_echart({
                "tooltip": {
                    "trigger": "axis",
                    "backgroundColor": "rgba(255,255,255,0.95)",
                    "borderColor": "#e5e7eb",
                    "textStyle": {"fontSize": 12, "color": "#374151"},
                },
                "legend": {
                    "data": ["资产", "负债", "权益"],
                    "top": 0, "textStyle": {"fontSize": 11},
                },
                "grid": {"left": "3%", "right": "4%", "bottom": "12%", "top": "14%", "containLabel": True},
                "dataZoom": [
                    {"type": "inside", "start": 0, "end": 100},
                    {"type": "slider", "start": 0, "end": 100, "height": 18, "bottom": 4,
                     "borderColor": "#D5DCE6", "fillerColor": "rgba(71,85,105,0.10)",
                     "handleStyle": {"color": "#475569"}},
                ],
                "xAxis": {
                    "type": "category", "data": labels,
                    "axisLabel": {"rotate": 45, "fontSize": 10, "color": "#6b7280"},
                    "axisLine": {"lineStyle": {"color": "#e5e7eb"}},
                },
                "yAxis": {
                    "type": "value",
                    "axisLabel": {"fontSize": 10, "color": "#6b7280",
                                  ":formatter": "function(v){return v>=10000?(v/10000)+'万':v}"},
                    "splitLine": {"lineStyle": {"color": "#f3f4f6", "type": "dashed"}},
                },
                "series": [
                    {"name": "资产", "type": "line", "data": asset_data, "smooth": True,
                     "symbol": "circle", "symbolSize": 6,
                     "lineStyle": {"width": 2.5, "color": "#475569"},
                     "itemStyle": {"color": "#475569"},
                     "areaStyle": {"color": "rgba(139,92,246,0.08)"}},
                    {"name": "负债", "type": "line", "data": liability_data, "smooth": True,
                     "symbol": "circle", "symbolSize": 6,
                     "lineStyle": {"width": 2, "color": "#f59e0b", "type": "dashed"},
                     "itemStyle": {"color": "#f59e0b"}},
                    {"name": "权益", "type": "line", "data": equity_data, "smooth": True,
                     "symbol": "circle", "symbolSize": 6,
                     "lineStyle": {"width": 2, "color": "#22c55e"},
                     "itemStyle": {"color": "#22c55e"},
                     "areaStyle": {"color": "rgba(34,197,94,0.06)"}},
                ],
            }).classes("w-full h-80")


def _render_profit_margin_trend(labels, revenue_data, profit_data):
    """利润率趋势"""
    margins = []
    for r, p in zip(revenue_data, profit_data):
        if r and r > 0:
            margins.append(round(p / r * 100, 1))
        else:
            margins.append(0)

    has_data = any(m != 0 for m in margins)
    if not has_data:
        return

    with ui.card().classes("chart-card"):
        with ui.row().classes("chart-card__header"):
            ui.icon("percent").style("color: #0ea5e9;")
            ui.label("利润率趋势").classes("chart-card__title")
            ui.space()
            ui.label("净利润率 %").classes("chart-card__subtitle")
        with ui.element("div").classes("chart-card__body"):
            _chart_echart({
                "tooltip": {
                    "trigger": "axis",
                    ":formatter": "function(p){var d=p[0];return d.name+'<br/>利润率: '+d.value+'%'}",
                },
                "grid": {"left": "3%", "right": "52", "bottom": "12%", "top": "10%", "containLabel": True},
                "xAxis": {
                    "type": "category", "data": labels,
                    "axisLabel": {"rotate": 45, "fontSize": 10, "color": "#6b7280"},
                },
                "yAxis": {
                    "type": "value",
                    "axisLabel": {"fontSize": 10, "color": "#6b7280", "formatter": "{value}%"},
                    "splitLine": {"lineStyle": {"color": "#f3f4f6", "type": "dashed"}},
                },
                "series": [{
                    "type": "line", "data": margins, "smooth": True,
                    "symbol": "circle", "symbolSize": 8,
                    "lineStyle": {"width": 3, "color": "#0ea5e9"},
                    "itemStyle": {"color": "#0ea5e9", "borderWidth": 2, "borderColor": "#fff"},
                    "areaStyle": {"color": "rgba(14,165,233,0.12)"},
                    "markLine": {
                        "silent": True,
                        "data": [{"yAxis": 0, "lineStyle": {"color": "#ef4444", "type": "dashed", "width": 1},
                                  "label": {"formatter": "盈亏线", "position": "insideEndTop", "fontSize": 11, "color": "#ef4444"}}],
                    },
                }],
            }).classes("w-full h-56")


# ──────────────────────────────────────
# 结构分析
# ──────────────────────────────────────

def _render_pie_chart(
    title, icon_name, lid, year, month, structure_key, color,
    structure=None, structure_error=None,
):
    """饼图：按当前月末级科目展示收入/费用结构，支持复用外部查询结果避免重复查库。"""
    with ui.card().classes("chart-card"):
        with ui.row().classes("chart-card__header"):
            ui.icon(icon_name).style(f"color: {color};")
            ui.label(title).classes("chart-card__title")
            ui.space()
            ui.label(f"{year}-{month:02d}").classes("chart-card__subtitle")
        with ui.element("div").classes("chart-card__body"):
            try:
                if structure_error:
                    raise RuntimeError(structure_error)
                if structure is None:
                    structure = ReportService.get_income_structure(lid, year, month)
                pie_data = [
                    {"value": row["value"], "name": row["name"]}
                    for row in structure.get(structure_key, [])
                ]
                if pie_data:
                    _chart_echart({
                        "tooltip": {"trigger": "item", "formatter": "{b}: ¥{c} ({d}%)",
                                    "backgroundColor": "rgba(255,255,255,0.95)",
                                    "textStyle": {"fontSize": 12}},
                        "legend": {"orient": "horizontal", "bottom": 0, "left": "center", "type": "scroll",
                                   "textStyle": {"fontSize": 11}},
                        "series": [{
                            "type": "pie", "radius": ["32%", "62%"], "center": ["50%", "44%"],
                            "data": pie_data,
                            # 常驻扇区标签在小占比扇形上会叠成一团；改为悬停显示，
                            # 常驻信息交给图例与 tooltip。
                            "label": {"show": False, "fontSize": 10},
                            "labelLine": {"show": False},
                            "emphasis": {
                                "label": {"show": True, "formatter": "{b}\n{d}%",
                                          "fontSize": 10, "color": "#121721"},
                            },
                            "itemStyle": {"borderRadius": 6, "borderColor": "#fff", "borderWidth": 2},
                        }],
                    }).classes("w-full h-72")
                else:
                    _render_empty_chart(f"暂无{title}数据", "请先录入记账凭证")
            except Exception as e:
                _render_empty_chart("加载失败", friendly_error(e, "图表加载"))


def _render_structure_message(text, hint=""):
    """科目余额分布：无数据或加载异常时给出明确状态，而不是静默隐藏。"""
    with ui.card().classes("chart-card"):
        with ui.row().classes("chart-card__header"):
            ui.icon("donut_large").style("color: #f59e0b;")
            ui.label("科目余额分布").classes("chart-card__title")
        with ui.element("div").classes("chart-card__body"):
            _render_empty_chart(text, hint)


def _render_asset_structure(lid, year, month):
    """资产结构柱状图（按科目类别）"""
    try:
        balances = ReportService.get_account_balances(lid, year, month)
        if not balances:
            _render_structure_message("暂无科目余额数据", "请先录入记账凭证")
            return

        # 按类别汇总
        cat_map = {}
        for b in balances:
            cat = b.get("category", "其他")
            closing = abs(float(b.get("closing_balance", 0) or 0))
            if closing > 0.01:
                cat_map[cat] = cat_map.get(cat, 0) + closing

        if not cat_map:
            _render_structure_message("暂无非零科目余额", "请先录入并过账凭证")
            return

        sorted_cats = sorted(cat_map.items(), key=lambda x: -x[1])
        cat_names = [c[0] for c in sorted_cats]
        cat_values = [round(c[1], 2) for c in sorted_cats]
        cat_colors = {"资产": "#C8102E", "负债": "#64748B", "权益": "#0F766E",
                      "收入": "#ef4444", "费用": "#16a34a"}

        with ui.card().classes("chart-card"):
            with ui.row().classes("chart-card__header"):
                ui.icon("donut_large").style("color: #f59e0b;")
                ui.label("科目余额分布").classes("chart-card__title")
                ui.space()
                ui.label(f"{year}-{month:02d}").classes("chart-card__subtitle")
            with ui.element("div").classes("chart-card__body"):
                _chart_echart({
                    "tooltip": {"trigger": "axis",
                                ":formatter": "function(p){var d=p[0];return d.name+'<br/>¥'+d.value.toLocaleString()}"},
                    "grid": {"left": "3%", "right": "4%", "bottom": "3%", "top": "8%", "containLabel": True},
                    "xAxis": {
                        "type": "category", "data": cat_names,
                        "axisLabel": {"fontSize": 12, "fontWeight": 600, "color": "#374151"},
                        "axisLine": {"lineStyle": {"color": "#e5e7eb"}},
                    },
                    "yAxis": {
                        "type": "value",
                        "axisLabel": {"fontSize": 10, "color": "#6b7280"},
                        "splitLine": {"lineStyle": {"color": "#f3f4f6", "type": "dashed"}},
                    },
                    "series": [{
                        "type": "bar", "data": [
                            {"value": v, "itemStyle": {"color": cat_colors.get(n, "#6366f1"),
                                                       "borderRadius": [6, 6, 0, 0]}}
                            for n, v in zip(cat_names, cat_values)
                        ],
                        "barMaxWidth": 60,
                        "label": {"show": True, "position": "top", "fontSize": 11, "fontWeight": 600,
                                  ":formatter": "function(p){return '¥'+p.value.toLocaleString()}"},
                    }],
                }).classes("w-full h-56")
    except Exception as exc:
        _render_structure_message("科目余额分布加载失败", friendly_error(exc, "科目余额分布加载"))


# ──────────────────────────────────────
# 现金流分析
# ──────────────────────────────────────

def _render_cashflow_chart(lid, labels=None, cash_flow_data=None):
    """现金流柱状图：经营、投资、筹资活动及净增加额。"""
    with ui.card().classes("chart-card"):
        with ui.row().classes("chart-card__header"):
            ui.icon("waterfall_chart").style("color: #0ea5e9;")
            ui.label("现金流分析").classes("chart-card__title")
            ui.space()
            period_text = f"{labels[0]} 至 {labels[-1]}" if labels else "近12月"
            ui.label(period_text).classes("chart-card__subtitle")
        with ui.element("div").classes("chart-card__body"):
            if not labels or not cash_flow_data:
                _render_empty_chart("暂无现金流数据", "请先录入带现金流项目的凭证")
                return

            operating = [round(float(item.get("operating") or 0), 2) for item in cash_flow_data]
            investing = [round(float(item.get("investing") or 0), 2) for item in cash_flow_data]
            financing = [round(float(item.get("financing") or 0), 2) for item in cash_flow_data]
            net_cash = [round(float(item.get("net") or 0), 2) for item in cash_flow_data]
            if not any(value != 0 for value in operating + investing + financing + net_cash):
                _render_empty_chart("暂无现金流数据", "请先录入带现金流项目的凭证")
                return

            _chart_echart({
                "aria": {"enabled": True},
                "tooltip": {
                    "trigger": "axis",
                    "backgroundColor": "rgba(255,255,255,0.95)",
                    "borderColor": "#e5e7eb",
                    "textStyle": {"fontSize": 12, "color": "#374151"},
                },
                "legend": {"data": ["经营活动", "投资活动", "筹资活动", "净增加额"], "top": 0},
                "grid": {"left": "3%", "right": "4%", "bottom": "12%", "top": "14%", "containLabel": True},
                "xAxis": {"type": "category", "data": labels, "axisLabel": {"rotate": 45}},
                "yAxis": {"type": "value", "axisLabel": {":formatter": "function(v){return v>=10000?(v/10000)+'万':v}"}},
                "series": [
                    {"name": "经营活动", "type": "bar", "data": operating, "itemStyle": {"color": "#0ea5e9"}},
                    {"name": "投资活动", "type": "bar", "data": investing, "itemStyle": {"color": "#475569"}},
                    {"name": "筹资活动", "type": "bar", "data": financing, "itemStyle": {"color": "#f59e0b"}},
                    {"name": "净增加额", "type": "line", "data": net_cash, "smooth": True,
                     "lineStyle": {"width": 3, "color": "#ef4444"}, "itemStyle": {"color": "#ef4444"}},
                ],
            }).classes("w-full h-80")


# ──────────────────────────────────────
# 工具函数
# ──────────────────────────────────────

def _render_empty_chart(text, hint=""):
    """统一空状态"""
    with ui.column().classes("chart-empty"):
        ui.icon("bar_chart", size="48px").classes("chart-empty-icon")
        ui.label(text).classes("chart-empty-text")
        if hint:
            ui.label(hint).classes("chart-empty-hint")
