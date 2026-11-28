"""统一 UI 组件库 — 财务系统标准化视觉组件

提供高复用、精致美观的 UI 组件：
- SectionHeader: 分组标题栏（带图标 + 可选操作按钮）
- KpiCard: KPI 指标卡片（大数字 + 趋势 + 点击跳转）
- EmptyState: 空状态展示
- StatusBadge: 状态标签
- DataTable: 标准化数据表格
- MoneyCell: 金额单元格
- FormSection: 表单分组容器
- PageHeader: 页面标题区
- MetricRow: 指标行（标签 + 值 + 趋势）
- TimelineItem: 时间线条目
"""
from nicegui import ui


# ─── 颜色映射 ───────────────────────────────────────────────────

_KPI_COLORS = {
    "blue":   ("#334155", "rgba(51, 65, 85, 0.10)",  "71, 85, 105"),
    "red":    ("#C8102E", "rgba(200, 16, 46, 0.09)", "200, 16, 46"),
    "green":  ("#0F766E", "rgba(15, 118, 110, 0.10)","15, 118, 110"),
    "purple": ("#475569", "rgba(71, 85, 105, 0.10)", "71, 85, 105"),
    "orange": ("#B45309", "rgba(180, 83, 9, 0.10)",  "180, 83, 9"),
    "indigo": ("#334155", "rgba(51, 65, 85, 0.10)",  "51, 65, 85"),
    "cyan":   ("#475569", "rgba(71, 85, 105, 0.10)", "71, 85, 105"),
    "teal":   ("#0F766E", "rgba(15, 118, 110, 0.10)","15, 118, 110"),
}

_STATUS_COLORS = {
    "success":  ("var(--c-success)",   "var(--c-success-light)",  "✓"),
    "error":    ("var(--c-danger)",    "var(--c-danger-light)",   "✗"),
    "warning":  ("var(--c-warning)",   "var(--c-warning-light)",  "⚠"),
    "info":     ("var(--c-primary)",   "var(--c-primary-light)",  "ℹ"),
    "draft":    ("var(--c-text-muted)","var(--c-border-light)",   "📝"),
    "pending":  ("#ea580c",           "#fff7ed",                 "⏳"),
    "approved": ("var(--c-success)",   "var(--c-success-light)",  "✓"),
    "rejected": ("var(--c-danger)",    "var(--c-danger-light)",   "✗"),
    "posted":   ("var(--c-success)",   "var(--c-success-light)",  "✓"),
    "reversed": ("var(--c-text-muted)","var(--c-border-light)",   "↩"),
}


# ─── SectionHeader ───────────────────────────────────────────────

def SectionHeader(title, icon=None, action=None, action_icon="add", action_color="primary"):
    """分组标题栏 — 精致的分区头，带图标和可选操作按钮

    用法:
        SectionHeader("凭证列表", icon="receipt", action=on_add, action_icon="add")
    """
    with ui.row().classes("w-full items-center justify-between mb-2"):
        with ui.row().classes("items-center gap-2"):
            if icon:
                ui.icon(icon).classes("text-base").style("color:var(--c-primary)")
            ui.label(title).classes("section-title text-sm font-bold").style("color:var(--c-text-primary)")
        if action:
            _icon_labels = {
                "add": ("新增", "add"),
                "play_arrow": ("初始化", "play_arrow"),
                "refresh": ("刷新", "refresh"),
                "edit": ("编辑", "edit"),
            }
            if action_icon in _icon_labels:
                _lbl, _ic = _icon_labels[action_icon]
                btn = ui.button(_lbl, icon=_ic, on_click=action)
            elif action_icon and all(c.isascii() and (c.isalnum() or c == "_") for c in action_icon):
                btn = ui.button(icon=action_icon, on_click=action)
            else:
                btn = ui.button(action_icon, on_click=action)
            btn.props(f"flat dense no-caps color={action_color}").classes("text-xs").style(
                "background: rgba(200, 16, 46, 0.07); border: 1px solid rgba(200, 16, 46, 0.24); "
                "padding: 2px 10px; border-radius: 6px; color: #C8102E !important; font-weight: 600;"
            )


# ─── 金融三段式降阶金额排版（¥ / 钛白整数 / 降阶小数）────────────

def format_money_html(value, size="hero", show_currency=True):
    """生成三段式金融降阶 HTML：缩小淡化币种 ¥ + 纯净钛白整数 + 柔和降阶小数 .00"""
    import html as _html
    import re as _re

    if isinstance(value, (int, float)):
        num = float(value or 0)
        is_neg = num < 0
        formatted = f"{abs(num):,.2f}"
        int_part, dec_part = formatted.split(".")
        sym = "¥" if show_currency else ""
        neg_cls = " fin-money--neg" if is_neg else ""
        sign_html = '<span class="fin-money__sign">−</span>' if is_neg else ""
        sym_html = f'<span class="fin-money__sym">{sym}</span>' if sym else ""
        raw_title = f"{'-' if is_neg else ''}{sym}{formatted}"
        return (
            f'<span class="fin-money fin-money--{size}{neg_cls}" title="{_html.escape(raw_title)}">'
            f'{sign_html}'
            f'{sym_html}'
            f'<span class="fin-money__int">{int_part}</span>'
            f'<span class="fin-money__dec">.{dec_part}</span>'
            f'</span>'
        )

    raw = str(value or "0")
    m = _re.match(r"^\s*([\-−]?)\s*(¥?)\s*(\(?)\s*([\d,]+)(?:\.(\d+))?\s*(\)?)\s*$", raw)
    if m:
        sign_c, sym_c, lparen, int_p, dec_p, rparen = m.groups()
        is_neg = bool(sign_c) or (lparen == "(" and rparen == ")")
        sym = sym_c or ("¥" if show_currency and "¥" in raw else "")
        neg_cls = " fin-money--neg" if is_neg else ""
        sign_html = '<span class="fin-money__sign">−</span>' if is_neg else ""
        sym_html = f'<span class="fin-money__sym">{sym}</span>' if sym else ""
        dec_html = f'<span class="fin-money__dec">.{dec_p}</span>' if dec_p is not None else ""
        return (
            f'<span class="fin-money fin-money--{size}{neg_cls}" title="{_html.escape(raw)}">'
            f'{sign_html}'
            f'{sym_html}'
            f'<span class="fin-money__int">{int_p}</span>'
            f'{dec_html}'
            f'</span>'
        )
    return f'<span class="fin-money fin-money--{size}" title="{_html.escape(raw)}"><span class="fin-money__int">{_html.escape(raw)}</span></span>'


def render_sparkline_svg(values, color="#C8102E", uid="sp"):
    """生成零依赖 60fps 极简金融走势 Sparkline 内联 SVG（平滑贝塞尔 + 柔和渐隐面积 + 终点微光）"""
    pts_raw = []
    for v in (values or []):
        if isinstance(v, dict):
            v = v.get("net", v.get("value", 0))
        try:
            pts_raw.append(float(v or 0))
        except (TypeError, ValueError):
            pts_raw.append(0.0)
    if len(pts_raw) < 2:
        pts_raw = [0.0, 0.0]

    w, h = 128.0, 28.0
    pad_x, pad_top, pad_bot = 3.0, 4.0, 4.0
    vmin, vmax = min(pts_raw), max(pts_raw)
    span = vmax - vmin
    n = len(pts_raw)
    coords = []
    for i, v in enumerate(pts_raw):
        x = pad_x + (w - 2 * pad_x) * (i / (n - 1))
        if span < 1e-6:
            y = h * 0.56
        else:
            norm = (v - vmin) / span
            y = pad_top + (h - pad_top - pad_bot) * (1.0 - norm)
        coords.append((x, y))

    # 平滑三次贝塞尔曲线路径
    line_parts = [f"M {coords[0][0]:.1f} {coords[0][1]:.1f}"]
    for i in range(1, n):
        x0, y0 = coords[i - 1]
        x1, y1 = coords[i]
        cx = (x0 + x1) / 2.0
        line_parts.append(f"C {cx:.1f} {y0:.1f}, {cx:.1f} {y1:.1f}, {x1:.1f} {y1:.1f}")
    line_d = " ".join(line_parts)
    area_d = f"{line_d} L {coords[-1][0]:.1f} {h:.1f} L {coords[0][0]:.1f} {h:.1f} Z"
    lx, ly = coords[-1]
    gid = f"spg_{uid}"

    return (
        f'<svg class="kpi-sparkline" viewBox="0 0 {int(w)} {int(h)}" preserveAspectRatio="none" aria-hidden="true">'
        f'<defs><linearGradient id="{gid}" x1="0" y1="0" x2="0" y2="1">'
        f'<stop offset="0%" stop-color="{color}" stop-opacity="0.28"/>'
        f'<stop offset="100%" stop-color="{color}" stop-opacity="0.0"/>'
        f'</linearGradient></defs>'
        f'<path d="{area_d}" fill="url(#{gid})"/>'
        f'<path d="{line_d}" fill="none" stroke="{color}" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"/>'
        f'<circle cx="{lx:.1f}" cy="{ly:.1f}" r="2.4" fill="{color}"/>'
        f'<circle cx="{lx:.1f}" cy="{ly:.1f}" r="5" fill="{color}" fill-opacity="0.24"/>'
        f'</svg>'
    )


def HeroKpiCard(title, value, trend=None, subtitle=None, sparkline_values=None,
                sparkline_color="#C8102E", sparkline_uid="hero",
                on_click=None, featured=False, accent_rgb="200, 16, 46"):
    """第一层主指标卡（90/8/2 纯钛白克制美学 + 三段降阶金额 + 迷你走势 Sparkline + 可选低奢 Border Beam）"""
    if trend:
        is_up = "↑" in trend
        is_down = "↓" in trend
        t_cls = "kpi-hero-trend--up" if is_up else ("kpi-hero-trend--down" if is_down else "kpi-hero-trend--flat")
    else:
        t_cls = None

    feat_cls = " kpi-card--featured" if featured else ""
    card = ui.card().classes(f"kpi-hero-card{feat_cls}").style(f"--kpi-accent-rgb: {accent_rgb};")
    if on_click:
        card.style("cursor: pointer;")
        card.on("click", on_click)
    with card:
        if featured:
            ui.html('<div class="kpi-beam" aria-hidden="true"></div>')
        with ui.card_section().classes("kpi-hero-body"):
            # 顶行：微软雅黑加粗标签 + 克制涨跌微胶囊
            with ui.row(wrap=False).classes("w-full items-center justify-between gap-2"):
                ui.label(title).classes("kpi-hero-label")
                if trend and t_cls:
                    ui.label(trend).classes(f"kpi-hero-trend {t_cls}")
            # 中行：纯净钛白三段降阶金融数字
            ui.html(format_money_html(value, size="hero"), sanitize=False)
            # 底行：走势 Sparkline + 辅助口径说明
            with ui.row(wrap=False).classes("w-full items-end justify-between gap-2 mt-2"):
                if subtitle:
                    ui.label(subtitle).classes("kpi-hero-sub")
                else:
                    ui.element("div")
                if sparkline_values is not None:
                    ui.html(render_sparkline_svg(sparkline_values, color=sparkline_color, uid=sparkline_uid), sanitize=False)


def TickerKpiStrip(items):
    """第二层紧凑金融行情带（6 项次级指标单行细竖线分隔，高密度钛白降阶排版）

    items: list of dict(title, value, trend=None, on_click=None)
    """
    with ui.element("div").classes("kpi-ticker-strip"):
        for item in items:
            cell = ui.element("div").classes("kpi-ticker-cell")
            if item.get("on_click"):
                cell.classes("kpi-ticker-cell--clickable")
                cell.on("click", item["on_click"])
            with cell:
                with ui.row(wrap=False).classes("w-full items-center justify-between gap-1"):
                    ui.label(item["title"]).classes("kpi-ticker-label")
                    tr = item.get("trend")
                    if tr:
                        tr_cls = "kpi-ticker-delta--up" if "↑" in tr else ("kpi-ticker-delta--down" if "↓" in tr else "")
                        ui.label(tr).classes(f"kpi-ticker-delta {tr_cls}")
                ui.html(format_money_html(item["value"], size="strip"), sanitize=False)


# ─── KpiCard（兼容其余子页，升级为 90/8/2 纯钛白三段降阶风格） ──────

def KpiCard(title, value, icon="analytics", color="blue", trend=None, trend_label=None,
            subtitle=None, on_click=None, col_classes="flex-1 min-w-0", featured=False):
    """KPI 指标卡片 — 纯钛白三段降阶大数字 + 克制语义徽标 + 可点击跳转"""
    hex_c, bg_c, rgb_c = _KPI_COLORS.get(color, _KPI_COLORS["blue"])
    if trend:
        trend_color = ("var(--c-success)", "var(--c-success-light)") if "↑" in trend else \
                      ("var(--c-danger)", "var(--c-danger-light)") if "↓" in trend else \
                      ("var(--c-text-muted)", "var(--c-border-light)")
    else:
        trend_color = None

    feat_cls = " kpi-card--featured" if featured else ""
    card = ui.card().classes(f"kpi-card{feat_cls} {col_classes}").props(f"data-color={color}").style(
        f"--kpi-accent-rgb: {rgb_c};"
    )
    if on_click:
        card.style("cursor:pointer;")
        card.on("click", on_click)
    with card:
        if featured:
            ui.html('<div class="kpi-beam" aria-hidden="true"></div>')
        with ui.card_section().classes("kpi-card-body py-3 px-3.5"):
            with ui.row(wrap=False).classes("items-center justify-between gap-2 w-full"):
                ui.label(title).classes("kpi-title text-xs font-bold truncate").style("color:var(--c-text-secondary);font-family:var(--font-display);")
                if trend and trend_color:
                    tc, tb = trend_color
                    ui.label(trend + (f" {trend_label}" if trend_label else "")).classes("kpi-trend").style(
                        f"color:{tc}; background:{tb};"
                    )
            ui.html(format_money_html(value, size="compact"), sanitize=False).classes("mt-1.5")
            if subtitle:
                ui.label(subtitle).classes("text-xs truncate mt-1").style("color:var(--c-text-muted)")


# ─── EmptyState ─────────────────────────────────────────────────

def EmptyState(icon="inbox", message="暂无数据", hint=None, action=None, action_label="去添加"):
    """标准空状态 — 居中图标 + 提示文字 + 可选操作按钮

    用法:
        EmptyState(message="暂无凭证", hint="点击下方按钮创建第一张凭证", action=on_add, action_label="创建凭证")
    """
    with ui.column().classes("items-center justify-center py-10 gap-2"):
        ui.icon(icon).classes("text-4xl").style("color:var(--c-text-muted)")
        ui.label(message).classes("text-sm font-medium").style("color:var(--c-text-secondary)")
        if hint:
            ui.label(hint).classes("text-xs").style("color:var(--c-text-muted)")
        if action:
            ui.button(action_label, on_click=action).props("flat dense no-caps color=primary").classes("mt-1 text-xs")


# ─── StatusBadge ────────────────────────────────────────────────

def StatusBadge(text, status="info"):
    """标准状态标签 — 统一颜色语义 + 图标

    用法:
        StatusBadge("已审核", "approved")
        StatusBadge("草稿", "draft")
    """
    color, bg, icon = _STATUS_COLORS.get(status, _STATUS_COLORS["info"])
    with ui.element("div").classes("inline-flex items-center gap-1 px-2 py-0.5 rounded").style(
        f"color:{color}; background:{bg};"
    ):
        ui.label(icon).classes("text-xs")
        ui.label(text).classes("text-xs font-medium")


# ─── DataTable ──────────────────────────────────────────────────

def DataTable(columns, rows, table_classes="w-full text-sm", row_key=None, on_row_click=None):
    """标准化数据表格 — 统一样式 + 自动空状态 + 可选行点击

    用法:
        DataTable(
            columns=[{"name":"no","label":"凭证号","field":"voucher_no"}, {"name":"amt","label":"金额","field":"amount","align":"right"}],
            rows=[{"voucher_no":"PZ001","amount":"¥1,000"}],
            on_row_click=lambda e: show_detail(e.args["row"]["voucher_no"])
        )
    """
    if not rows:
        EmptyState(message="暂无数据")
        return None

    cols = [{"name": c["name"], "label": c["label"],
             "field": c.get("field", c["name"]),
             "align": c.get("align", "left"),
             "headerClasses": c.get("headerClasses", ""),
             "classes": c.get("classes", "")}
            for c in columns]

    rk = row_key or (columns[0]["name"] if columns else "id")
    table = ui.table(columns=cols, rows=rows, row_key=rk).classes(table_classes)
    table.props("separator=cell")
    if on_row_click:
        table.on("rowClick", on_row_click)
    return table


# ─── MoneyCell ───────────────────────────────────────────────────

def MoneyCell(value, color_positive=True, prefix="", classes=""):
    """金额单元格 — 统一格式化 + 正负颜色

    用法:
        MoneyCell(1234.5)       → 绿色 ¥1,234.50
        MoneyCell(-500)         → 红色 -¥500.00
        MoneyCell(0)            → 灰色 ¥0.00
    """
    from app.components.ui_helpers import format_amount
    text = prefix + format_amount(value)
    if value is None or value == 0:
        ui.label(text).classes(f"tabular-nums {classes}").style("color:var(--c-text-secondary)")
    elif value > 0:
        color = "var(--c-success)" if color_positive else "var(--c-text-primary)"
        ui.label(text).classes(f"tabular-nums font-medium {classes}").style(f"color:{color}")
    else:
        ui.label(text).classes(f"tabular-nums font-medium {classes}").style("color:var(--c-danger)")


# ─── FormSection ────────────────────────────────────────────────

def FormSection(title, icon=None):
    """表单分组容器 — 带标题的分组区域

    用法:
        with FormSection("基本信息", icon="info"):
            ui.input("名称")
    """
    with ui.card().classes("w-full"):
        with ui.card_section().classes("py-2 px-4 border-b border-grey-1"):
            with ui.row().classes("items-center gap-2"):
                if icon:
                    ui.icon(icon).classes("text-sm").style("color:var(--c-primary)")
                ui.label(title).classes("section-title text-sm font-bold").style("color:var(--c-text-primary)")
        container = ui.card_section().classes("p-4")
        return container


# ─── PageHeader ─────────────────────────────────────────────────

def PageHeader(title, subtitle=None, icon=None):
    """标准页面标题区 — 大标题 + 副标题 + 图标

    用法:
        PageHeader("凭证管理", subtitle="共 128 张凭证", icon="receipt_long")
    """
    with ui.row().classes("items-center gap-3 mb-4"):
        if icon:
            ui.icon(icon).classes("text-2xl").style("color:var(--c-primary)")
        with ui.column().classes("gap-0"):
            ui.label(title).classes("text-lg font-bold").style("color:var(--c-text-primary)")
            if subtitle:
                ui.label(subtitle).classes("text-sm").style("color:var(--c-text-secondary)")


# ─── MetricRow ──────────────────────────────────────────────────

def MetricRow(label, value, trend=None, icon=None, value_color=None):
    """指标行 — 标签 + 值 + 可选趋势，用于详情页指标展示

    用法:
        MetricRow("营业收入", "¥123,456", trend="↑ 12%", icon="trending_up")
    """
    with ui.row().classes("items-center justify-between py-1.5"):
        with ui.row().classes("items-center gap-2"):
            if icon:
                ui.icon(icon).classes("text-sm").style("color:var(--c-text-muted)")
            ui.label(label).classes("text-sm").style("color:var(--c-text-secondary)")
        with ui.row().classes("items-center gap-2"):
            ui.label(str(value)).classes("text-sm font-semibold").style(
                f"color:{value_color or 'var(--c-text-primary)'}"
            )
            if trend:
                tc = "var(--c-success)" if "↑" in trend else "var(--c-danger)" if "↓" in trend else "var(--c-text-muted)"
                ui.label(trend).classes("text-xs").style(f"color:{tc}")


# ─── TimelineItem ───────────────────────────────────────────────

def TimelineItem(title, subtitle, time, icon="circle", color="var(--c-primary)", is_last=False):
    """时间线条目 — 用于审计日志、操作记录等

    用法:
        TimelineItem("创建凭证", "PZ-001 办公用品采购", "2025-01-15 14:30", icon="receipt")
    """
    with ui.row().classes("gap-3"):
        with ui.column().classes("items-center"):
            ui.icon(icon).classes("text-sm").style(f"color:{color}")
            if not is_last:
                ui.element("div").classes("w-px flex-1 mt-1").style("background:var(--c-border)")
        with ui.column().classes("gap-0.5 pb-3"):
            ui.label(title).classes("text-sm font-medium").style("color:var(--c-text-primary)")
            ui.label(subtitle).classes("text-xs").style("color:var(--c-text-secondary)")
            ui.label(time).classes("text-xs").style("color:var(--c-text-muted)")


# LoadingSpinner
def LoadingSpinner(message="加载中..."):
    """标准加载状态"""
    with ui.column().classes("items-center justify-center py-8 gap-2"):
        ui.spinner(size="md")
        ui.label(message).classes("text-sm").style("color:var(--c-text-muted)")


# ConfirmDialog
def ConfirmDialog(title, message, on_confirm, on_cancel=None):
    """标准确认对话框"""
    with ui.dialog() as dialog, ui.card():
        ui.label(title).classes("text-lg font-semibold mb-2")
        ui.label(message).classes("text-sm mb-4").style("color:var(--c-text-secondary)")
        with ui.row().classes("w-full justify-end gap-2"):
            ui.button("取消", on_click=lambda: (dialog.close(), on_cancel() if on_cancel else None)).props("flat")
            ui.button("确认", color="primary", on_click=lambda: (dialog.close(), on_confirm())).props("unelevated")
    dialog.open()
    return dialog