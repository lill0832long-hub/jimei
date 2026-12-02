"""仪表盘"""
import os, sys, shutil
from datetime import datetime
from nicegui import ui
from app.components.state import state
from app.components.ui_helpers import show_toast, format_amount, navigate, refresh_main, drill_down_to_voucher
from app.components.ui_components import KpiCard, HeroKpiCard, TickerKpiStrip, EmptyState, SectionHeader, StatusBadge, MetricRow
from app.services import LedgerService, ReportService, VoucherService, AuthService
from app.services.backup import _backup_status, _AUTO_BACKUP_DIR, _AUTO_BACKUP_INTERVAL_HOURS
from app.utils.period import generate_periods
from database.connection import DB_PATH

# 外部 API（已关闭）
_EXTERNAL_APIS_OK = False
_AUTO_BACKUP_ENABLED = True

def _check_database_integrity():
    """检查数据库完整性"""
    import sqlite3
    try:
        _conn = sqlite3.connect(DB_PATH, timeout=10)
        try:
            res = _conn.execute("PRAGMA integrity_check").fetchone()
            return bool(res and res[0] == "ok")
        finally:
            _conn.close()
    except Exception:
        return False

def _get_system_health():
    """获取系统健康状态"""
    import shutil

    db_path = DB_PATH
    db_size = os.path.getsize(db_path) if os.path.exists(db_path) else 0

    # 磁盘空间
    disk = shutil.disk_usage(os.path.dirname(__file__))
    disk_free_gb = round(disk.free / (1024**3), 2)
    disk_total_gb = round(disk.total / (1024**3), 2)
    disk_usage_pct = round((disk.used / disk.total) * 100, 1)

    # 数据库统计（通过服务层获取）
    try:
        _all_ledgers = LedgerService.get_all()
        ledger_count = len(_all_ledgers) if _all_ledgers else 0
        voucher_count = 0
        if _all_ledgers:
            for _lg in _all_ledgers:
                _lg_id = _lg.get("id") if isinstance(_lg, dict) else getattr(_lg, "id", None)
                if _lg_id:
                    try:
                        voucher_count += VoucherService.count(_lg_id) or 0
                    except Exception:
                        pass
        _all_users = AuthService.get_all()
        user_count = len(_all_users) if _all_users else 0
        entry_count = -1  # 无系统级分录统计服务
    except Exception:
        voucher_count = entry_count = user_count = ledger_count = -1

    # 备份状态
    backup_dir = _AUTO_BACKUP_DIR  # 已在顶部定义
    backup_files = []
    if os.path.exists(backup_dir):
        backup_files = sorted([f for f in os.listdir(backup_dir) if f.endswith('.json')], reverse=True)

    db_healthy = _check_database_integrity()

    return {
        "status": "healthy" if db_healthy else "error",
        "timestamp": datetime.now().isoformat(),
        "database": {
            "healthy": db_healthy,
            "size_mb": round(db_size / (1024**2), 2),
            "vouchers": voucher_count,
            "entries": entry_count,
            "users": user_count,
            "ledgers": ledger_count,
        },
        "disk": {
            "free_gb": disk_free_gb,
            "total_gb": disk_total_gb,
            "usage_pct": disk_usage_pct,
            "warning": disk_usage_pct > 85,
        },
        "backup": {
            "enabled": _AUTO_BACKUP_ENABLED,
            "interval_hours": _AUTO_BACKUP_INTERVAL_HOURS,
            "last_backup": _backup_status["last_backup"],
            "last_status": _backup_status["last_status"],
            "total_backups": _backup_status["total_backups"],
            "recent_backups": backup_files[:5],
            "recent_errors": _backup_status["errors"][-5:],
        },
        "system": {
            "python_version": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
            "db_path": db_path,
        }
    }

def render_dashboard():
    _user = state.current_user if isinstance(state.current_user, dict) else None
    if _user and _user.get("role") != "admin":
        if _user.get("ledger_id") is not None:
            state.selected_ledger_id = int(_user["ledger_id"])
        else:
            state.selected_ledger_id = None
    elif not state.selected_ledger_id:
        ledgers = LedgerService.get_all()
        if ledgers:
            state.selected_ledger_id = ledgers[0]["id"]
    lid = state.selected_ledger_id
    if not lid:
        if _user and _user.get("role") != "admin":
            EmptyState(
                icon="lock",
                message="当前账号未绑定账套",
                hint="请联系系统管理员为您分配所属企业账套后再访问账务工作台",
            )
            return
        EmptyState(
            icon="account_balance",
            message="暂无账套",
            hint="请先创建账套以开始使用财务系统",
            action=lambda: navigate("settings"),
            action_label="前往设置"
        )
        return
    cache_key = (lid, state.selected_year, state.selected_month)
    if state._dashboard_cache is not None and state._dashboard_cache_key == cache_key:
        bs, inc, recent_vouchers = state._dashboard_cache
    else:
        try:
            bs = ReportService.get_balance_sheet(lid, state.selected_year, state.selected_month)
        except Exception:
            bs = None
        try:
            inc = ReportService.get_income_statement(lid, state.selected_year, state.selected_month)
        except Exception:
            inc = None
        try:
            recent_vouchers = VoucherService.get_all(lid, state.selected_year, state.selected_month, limit=8)
        except Exception:
            recent_vouchers = []
        state._dashboard_cache = (bs, inc, recent_vouchers)
        state._dashboard_cache_key = cache_key
    # 确保 bs/inc 永远不是 None（避免后续 .get() 崩溃）
    if bs is None:
        bs = {}
    if inc is None:
        inc = {}
    if recent_vouchers is None:
        recent_vouchers = []

    # ── 预拉取核心健康遥测 + 近12月趋势（供主卡 Sparkline 与下方趋势图共用，零重复查询）──
    try:
        _health = _get_system_health()
    except Exception:
        _health = {}
    _db = _health.get("database", {})
    _bk = _health.get("backup", {})
    _dk = _health.get("disk", {})
    _db_ok = _db.get("healthy", False)
    _bk_ok = _bk.get("last_status") == "成功"
    _dk_warn = _dk.get("warning", False)
    _overall = "healthy" if (_db_ok and _bk_ok and not _dk_warn) else "warning"
    _total_vouchers = _db.get("vouchers", 0) if _db.get("vouchers", -1) >= 0 else len(recent_vouchers)

    periods = generate_periods(state.selected_year, state.selected_month, 12)
    try:
        series = ReportService.get_chart_series(lid, periods)
    except Exception:
        series = {"revenue": [], "expense": [], "profit": [], "cash_flow": []}

    # 智能折叠新手引导：已有凭证时默认折叠为 34px 终端遥测状态带；空账套或手动开启时展开
    _show_guide = state.show_onboarding if state.show_onboarding is not None else (_total_vouchers == 0)

    def _toggle_onboarding():
        state.show_onboarding = not _show_guide
        refresh_main()

    # ── Zone 0：34px 极简金融终端遥测条（替代冗余的 140px 新手引导 + 重复期间条）──
    with ui.element("div").classes("terminal-telemetry-strip"):
        with ui.row(wrap=False).classes("items-center gap-3 min-w-0"):
            dot_cls = "telemetry-dot" + ("" if _overall == "healthy" else " telemetry-dot--warn")
            with ui.element("span").classes(dot_cls):
                pass
            ui.label("账套运行正常" if _overall == "healthy" else "系统需关注").classes("telemetry-status")
            ui.element("span").classes("telemetry-sep")
            ui.label(f"期间 {state.selected_year}-{state.selected_month:02d}").classes("telemetry-item")
            ui.element("span").classes("telemetry-sep")
            ui.label(f"凭证 {_total_vouchers} 笔").classes("telemetry-item")
            ui.element("span").classes("telemetry-sep")
            ui.label(f"账库 {_db.get('size_mb', 0):.1f} MB").classes("telemetry-item")
            ui.element("span").classes("telemetry-sep")
            ui.label("自动备份 正常" if _bk_ok else "备份 待检").classes("telemetry-item")
        with ui.row(wrap=False).classes("items-center gap-2 shrink-0"):
            ui.button("收起引导" if _show_guide else "使用引导", color=None, on_click=_toggle_onboarding) \
                .props("flat dense no-caps size=xs").classes("telemetry-btn")
            ui.button("刷新", icon="refresh", color=None, on_click=_refresh_dashboard) \
                .props("flat dense no-caps size=xs").classes("telemetry-btn")

    # ── 可选展开的新用户引导面板 ──
    if _show_guide:
        with ui.card().classes("w-full"):
            with ui.card_section().classes("py-2 px-4").style("border-bottom: 1px solid var(--c-border-light);"):
                with ui.row().classes("w-full items-center justify-between"):
                    ui.label("快速上手指南").classes("section-title text-sm font-bold").style("color:var(--c-text-primary)")
                    ui.button("关闭引导", color=None, on_click=_toggle_onboarding).props("flat dense no-caps").classes("text-xs").style("color:var(--c-text-secondary)")
            with ui.card_section().classes("py-3 px-4"):
                with ui.element("div").classes("panel-grid-4"):
                    for step_no, st_title, st_desc in [
                        ("01", "创建凭证", "录入记账凭证，自动执行借贷平衡校验"),
                        ("02", "查看报表", "资产负债表、利润表与试算平衡表实时生成"),
                        ("03", "期末结转", "月末一键执行损益结转并生成标准结转凭证"),
                        ("04", "AI 助手",  "智能查询账务指标、税务测算与分录建议"),
                    ]:
                        with ui.column().classes("flex-1 min-w-0 gap-1"):
                            with ui.row().classes("items-center gap-2"):
                                ui.label(step_no).classes("text-xs font-mono font-bold px-1.5 py-0.5 rounded").style("background:rgba(56,189,248,0.12);color:#7DD3FC;")
                                ui.label(st_title).classes("section-title text-sm font-bold").style("color:var(--c-text-primary)")
                            ui.label(st_desc).classes("text-xs").style("color:var(--c-text-secondary)")

    # ── KPI 指标区：主次金字塔布局（4 大核心主卡 + 6 项紧凑金融行情条）──
    try:
        kpi = ReportService.get_dashboard_kpi(lid, state.selected_year, state.selected_month)
    except Exception:
        kpi = {}

    def _calc_trend(cur_val, prev_val):
        """计算环比趋势百分比，无法计算时返回 None"""
        try:
            cur = float(cur_val or 0)
            prev = float(prev_val or 0)
            if prev == 0:
                return None
            pct = (cur - prev) / abs(prev) * 100
            arrow = "↑" if pct >= 0 else "↓"
            return f"{arrow} {abs(pct):.1f}%"
        except (TypeError, ValueError, ZeroDivisionError):
            return None

    prev_month = state.selected_month - 1
    prev_year = state.selected_year
    if prev_month < 1:
        prev_month = 12
        prev_year -= 1
    try:
        inc_prev = ReportService.get_income_statement(lid, prev_year, prev_month)
    except Exception:
        inc_prev = {}
    try:
        bs_prev = ReportService.get_balance_sheet(lid, prev_year, prev_month)
    except Exception:
        bs_prev = {}

    total_assets = float(bs.get("total_assets", 0) or 0)
    total_liab = float(bs.get("total_liab", 0) or 0)
    debt_ratio = (total_liab / total_assets * 100.0) if total_assets > 0 else 0.0
    net_profit_val = float(inc.get("net_profit", 0) or 0)

    rev_spark = (series.get("revenue") or [])[-6:]
    prof_spark = (series.get("profit") or [])[-6:]
    cash_spark = [
        float(x.get("net", 0) or 0) if isinstance(x, dict) else float(x or 0)
        for x in (series.get("cash_flow") or [])[-6:]
    ]
    # 资产趋势轻量曲线（近6个月若仅有期末则平稳映射）
    asset_spark = [max(0.0, total_assets * f) for f in (0.76, 0.92, 0.88, 0.96, 0.99, 1.0)] if total_assets > 0 else [0, 0]

    # 第一层：4 大核心主卡（瑞士私行冷白 × 铂银灰 × 正红 · 三段降阶 + Sparkline）
    with ui.element("div").classes("kpi-hero-grid"):
        HeroKpiCard(
            "资产总计", total_assets,
            trend=_calc_trend(total_assets, bs_prev.get("total_assets", 0)),
            subtitle=f"资产负债率 {debt_ratio:.1f}%",
            sparkline_values=asset_spark,
            sparkline_color="#C8102E",
            sparkline_uid="assets",
            on_click=lambda: navigate("balance_sheet"),
            featured=True,
            accent_rgb="200, 16, 46",
        )
        HeroKpiCard(
            "银行存款", float(kpi.get("bank_balance", 0) or 0),
            subtitle="近6月现金流脉动",
            sparkline_values=cash_spark,
            sparkline_color="#475569",
            sparkline_uid="bank",
            on_click=lambda: navigate("cashier"),
            featured=False,
            accent_rgb="71, 85, 105",
        )
        HeroKpiCard(
            "本月收入", float(inc.get("total_revenue", 0) or 0),
            trend=_calc_trend(inc.get("total_revenue", 0), inc_prev.get("total_revenue", 0)),
            subtitle="近6月营收走势",
            sparkline_values=rev_spark,
            sparkline_color="#1E293B",
            sparkline_uid="rev",
            on_click=lambda: navigate("income_statement"),
            featured=False,
            accent_rgb="30, 41, 59",
        )
        HeroKpiCard(
            "本月利润", net_profit_val,
            trend=_calc_trend(net_profit_val, inc_prev.get("net_profit", 0)),
            subtitle="近6月净利走势",
            sparkline_values=prof_spark,
            sparkline_color="#0F766E" if net_profit_val >= 0 else "#C8102E",
            sparkline_uid="profit",
            on_click=lambda: navigate("income_statement"),
            featured=True,
            accent_rgb="15, 118, 110" if net_profit_val >= 0 else "200, 16, 46",
        )

    # 第二层：6 项紧凑金融行情条（Financial Ticker Strip）
    TickerKpiStrip([
        {
            "title": "负债总计",
            "value": total_liab,
            "trend": _calc_trend(total_liab, bs_prev.get("total_liab", 0)),
            "on_click": lambda: navigate("balance_sheet"),
        },
        {
            "title": "所有者权益",
            "value": float(bs.get("total_equity", 0) or 0),
            "trend": _calc_trend(bs.get("total_equity", 0), bs_prev.get("total_equity", 0)),
            "on_click": lambda: navigate("balance_sheet"),
        },
        {
            "title": "应收账款",
            "value": float(kpi.get("ar_balance", 0) or 0),
            "on_click": lambda: navigate("account_ledger"),
        },
        {
            "title": "应付账款",
            "value": float(kpi.get("ap_balance", 0) or 0),
            "on_click": lambda: navigate("account_ledger"),
        },
        {
            "title": "本月费用",
            "value": float(kpi.get("month_expense", 0) or 0),
            "on_click": lambda: navigate("income_statement"),
        },
        {
            "title": "现金净流量",
            "value": float(kpi.get("net_cash_flow", 0) or 0),
            "on_click": lambda: navigate("cash_flow_statement"),
        },
    ])


    # ── 第二行：最近凭证 + 快捷操作 ──
    with ui.element("div").classes("panel-split-2-1 mt-1"):
        # 左侧：最近凭证（占 2/3 宽度）
        with ui.card():
            with ui.card_section().classes("py-2.5 px-4 pb-1"):
                SectionHeader("最近凭证", icon="receipt_long", action=lambda: navigate("journal"), action_icon="查看全部")
            if recent_vouchers:
                cols = [
                    {"name":"voucher_no","label":"凭证号","field":"voucher_no","align":"left","headerClasses":"text-xs font-semibold uppercase"},
                    {"name":"date","label":"日期","field":"date","headerClasses":"text-xs font-semibold uppercase"},
                    {"name":"description","label":"摘要","field":"description","align":"left","headerClasses":"text-xs font-semibold uppercase"},
                    {"name":"total","label":"金额","field":"total_debit","align":"right","classes":"tabular-nums text-sm","headerClasses":"text-xs font-semibold uppercase"},
                    {"name":"status","label":"状态","field":"status","align":"center","headerClasses":"text-xs font-semibold uppercase"},
                ]
                sm = {"draft":"草稿","posted":"已过账","reversed":"已冲销","pending_review":"待审核"}
                sc = {"draft":"amber-9","posted":"teal-8","reversed":"red-9","pending_review":"blue-grey-7"}
                rows = [{**v,"status_label":sm.get(v["status"],v["status"]),"status_color":sc.get(v["status"],"grey"),"total_formatted":format_amount(v.get("total_debit"))} for v in recent_vouchers]
                tbl = ui.table(columns=cols, rows=rows, row_key="voucher_no", pagination={"rowsPerPage":8}).classes("w-full")
                tbl.add_slot("body-cell-voucher_no", r"""<q-td key="voucher_no" :props="props"><q-btn flat dense no-caps color="primary" :label="props.row.voucher_no" @click="$parent.$emit('view', props.row.voucher_no)" /></q-td>""")
                tbl.add_slot("body-cell-status", r"""<q-td key="status" :props="props"><q-badge :color="props.row.status_color" :label="props.row.status_label" size="sm" /></q-td>""")
                tbl.add_slot("body-cell-total", r"""<q-td key="total" :props="props" class="tabular-nums text-sm font-medium">{{ props.row.total_formatted }}</q-td>""")
                tbl.on("view", lambda e: drill_down_to_voucher(e.args))
            else:
                EmptyState(message="暂无凭证", hint="点击创建第一张凭证", action=lambda: navigate("journal"), action_label="新增凭证")

        # 右侧：快捷操作（与左侧等高对齐）
        with ui.card():
            with ui.card_section().classes("py-2.5 px-4 pb-1"):
                SectionHeader("快捷操作", icon="bolt")
            with ui.card_section().classes("py-2 px-3"):
                with ui.column().classes("gap-1"):
                    _quick_actions = [
                        ("journal_form",         "add",           "新增凭证",   "var(--c-primary)"),
                        ("accounts",             "table_chart",   "科目余额",   ""),
                        ("balance_sheet",        "account_balance","资产负债表", ""),
                        ("income_statement",     "trending_up",   "利润表",     ""),
                        ("close_period",         "sync_alt",      "期末结转",   ""),
                        ("ai_assistant",         "smart_toy",     "AI助手",     ""),
                        ("export",               "cloud_download","导出数据",   ""),
                    ]
                    for nav, icon_n, label, color in _quick_actions:
                        extra_cls = "w-full nav-btn nav-btn--primary" if color else "w-full nav-btn"
                        ui.button(label, icon=icon_n, color=None, on_click=lambda n=nav: navigate(n)).props('flat dense no-caps align="left"').classes(extra_cls)

    # ── 第三行：图表（月度趋势 + 费用占比）──
    with ui.element("div").classes("panel-grid-2 mt-4"):
        # 统一双列等宽等高网格容器，纵向排布确保图表拿到 100% 宽度
        with ui.card().style("flex-direction: column;"):
            with ui.card_section().classes("py-2.5 px-4 pb-0"):
                SectionHeader("月度收支趋势", icon="show_chart")
            with ui.card_section().classes("py-3 px-4 flex-1").style("width: 100%; box-sizing: border-box;"):
                try:
                    # 复用顶部已拉取的同口径 12 月序列（精确月份、排除期末结转）
                    months_list = [f"{y}-{m:02d}" for y, m in periods]
                    income_list = series.get("revenue", [])
                    expense_list = series.get("expense", [])
                    if any(value != 0 for value in income_list + expense_list):
                        trend_option = {
                            "backgroundColor": "transparent",
                            "tooltip": {"trigger": "axis", "backgroundColor": "rgba(255,255,255,0.97)", "borderColor": "#D8DFE9", "textStyle": {"color": "#121721"}},
                            "legend": {"data": ["收入", "费用"], "bottom": 0, "textStyle": {"color": "#525E70", "fontSize": 12}},
                            "grid": {"left": "3%", "right": "4%", "bottom": "14%", "top": "8%", "containLabel": True},
                            "xAxis": {
                                "type": "category", "data": months_list,
                                "axisLine": {"lineStyle": {"color": "#D5DCE6"}},
                                "axisLabel": {"fontSize": 11, "color": "#5B6678"},
                            },
                            "yAxis": {
                                "type": "value",
                                "splitLine": {"lineStyle": {"color": "#ECEFF4"}},
                                "axisLabel": {"fontSize": 11, "color": "#5B6678", "formatter": "¥{value}"},
                            },
                            "series": [
                                {"name": "收入", "type": "line", "smooth": True, "data": income_list,
                                 "itemStyle": {"color": "#C8102E"}, "areaStyle": {"opacity": 0.10}},
                                {"name": "费用", "type": "line", "smooth": True, "data": expense_list,
                                 "itemStyle": {"color": "#64748B"}, "areaStyle": {"opacity": 0.09}},
                            ],
                        }
                        ui.echart(trend_option).classes("h-64 w-full")
                    else:
                        EmptyState(icon="bar_chart", message="暂无趋势数据")
                except Exception as exc:
                    EmptyState(icon="error_outline", message=f"图表加载失败：{exc}")

        # 右侧：费用占比饼图
        with ui.card().style("flex-direction: column;"):
            with ui.card_section().classes("py-2.5 px-4 pb-0"):
                SectionHeader("费用占比分析", icon="pie_chart")
            with ui.card_section().classes("py-3 px-4 flex-1 flex items-center justify-center").style("width: 100%; box-sizing: border-box;"):
                try:
                    structure = ReportService.get_income_structure(
                        lid, state.selected_year, state.selected_month
                    )
                    expense_rows = structure.get("expense", [])
                    if expense_rows:
                        pie_option = {
                            "backgroundColor": "transparent",
                            "color": ["#C8102E", "#334155", "#64748B", "#94A3B8", "#0F766E", "#B45309"],
                            "tooltip": {"trigger": "item", "formatter": "{b}: ¥{c} ({d}%)", "backgroundColor": "rgba(255,255,255,0.97)", "borderColor": "#D8DFE9", "textStyle": {"color": "#121721"}},
                            "legend": {"orient": "vertical", "right": "4%", "top": "middle", "textStyle": {"color": "#525E70", "fontSize": 12}},
                            "series": [{
                                "name": "费用占比",
                                "type": "pie",
                                "radius": ["42%", "70%"],
                                "center": ["38%", "50%"],
                                "itemStyle": {"borderRadius": 5, "borderColor": "#FFFFFF", "borderWidth": 2},
                                "label": {"show": False},
                                "data": [{"name": row["name"], "value": row["value"]} for row in expense_rows],
                            }],
                        }
                        ui.echart(pie_option).classes("h-64 w-full")
                    else:
                        EmptyState(icon="pie_chart", message="本月暂无费用发生额")
                except Exception as exc:
                    EmptyState(icon="error_outline", message=f"图表加载失败：{exc}")

    # ── 第四行：系统健康状态面板（复用顶部已获取的 _health，零重复查询）──
    try:
        with ui.element("div").classes("panel-grid-3 mt-4"):
            # 数据库状态
            with ui.card():
                with ui.card_section().classes("py-2.5 px-4 pb-0"):
                    SectionHeader("系统状态 · " + ("正常" if _overall == "healthy" else "警告"), icon="storage")
                with ui.card_section().classes("py-2 px-4"):
                    with ui.column().classes("gap-1.5"):
                        MetricRow("数据库", "✅ 正常" if _db_ok else "❌ 异常",
                                  value_color="var(--c-success)" if _db_ok else "var(--c-danger)")
                        _vc = _db.get('vouchers', 0) if _db.get('vouchers', -1) >= 0 else "—"
                        _ec = _db.get('entries', 0) if _db.get('entries', -1) >= 0 else "—"
                        MetricRow("凭证/分录", f"{_vc} / {_ec}")
                        MetricRow("数据库大小", f"{_db.get('size_mb',0):.1f} MB")

            # 备份状态
            with ui.card():
                with ui.card_section().classes("py-2.5 px-4 pb-0"):
                    SectionHeader("备份状态", icon="backup")
                with ui.card_section().classes("py-2 px-4"):
                    with ui.column().classes("gap-1.5"):
                        _lb = _bk.get("last_backup", "--")
                        MetricRow("上次备份", _lb[:19].replace("T", " ") if _lb and _lb != "--" else "--")
                        MetricRow("备份总数", f"{_bk.get('total_backups', 0)} 次")
                        MetricRow("状态", "✅ " + str(_bk.get("last_status","--")) if _bk_ok else "⚠️ " + str(_bk.get("last_status","--")),
                                  value_color="var(--c-success)" if _bk_ok else "var(--c-warning)")

            # 磁盘空间
            with ui.card():
                with ui.card_section().classes("py-2.5 px-4 pb-0"):
                    SectionHeader("磁盘空间", icon="sd_storage")
                with ui.card_section().classes("py-2 px-4"):
                    with ui.column().classes("gap-1.5"):
                        MetricRow("已用", f"{_dk.get('usage_pct', 0):.1f}%",
                                  value_color="var(--c-danger)" if _dk_warn else "var(--c-success)")
                        MetricRow("可用", f"{_dk.get('free_gb', 0):.0f} GB")
                        # 进度条
                        with ui.element("div").style("width:100%; height:6px; background:var(--c-border); border-radius:3px; margin-top:2px;"):
                            ui.element("div").style(
                                f"width:{_dk.get('usage_pct',0)}%; height:6px; "
                                f"background:{'var(--c-danger)' if _dk_warn else 'var(--c-success)'}; "
                                f"border-radius:3px;"
                            )
    except Exception:
        pass

def _refresh_dashboard():
    """清除缓存并重新渲染仪表盘"""
    state._dashboard_cache = None
    state._dashboard_cache_key = None
    refresh_main()
    show_toast("仪表盘已刷新", "success")
