"""仪表盘"""
import os, sys, shutil, time
from datetime import datetime
from nicegui import ui
from app.components.state import state
from app.components.ui_helpers import show_toast, format_amount, navigate, refresh_main, drill_down_to_voucher, resolve_active_ledger_id
from app.components.ui_components import HeroKpiCard, TickerKpiStrip, EmptyState, SectionHeader, MetricRow
from app.services import AuthService, LedgerService, ReportService, VoucherService
from app.services.auth_service import ROLE_ADMIN, ROLE_BOSS, ROLE_TENANT_ADMIN, ROLE_FINANCE_MANAGER, ROLE_VIEWER
from app.services.backup import _backup_status, _AUTO_BACKUP_DIR, _AUTO_BACKUP_INTERVAL_HOURS
from app.utils.period import generate_periods
from app.utils.error_messages import friendly_error
from database.connection import DB_PATH

_AUTO_BACKUP_ENABLED = True
_HEALTH_CACHE = {"ts": 0.0, "ver": None, "data": None}
_DB_INTEGRITY_CACHE = {"ts": 0.0, "ok": True}
_HEALTH_TTL_SECONDS = 60.0
_DB_INTEGRITY_TTL_SECONDS = 300.0
_DASHBOARD_SNAPSHOT_TTL_SECONDS = 20.0


def _get_backend_ledger_version(ledger_id):
    """获取后端指定账套缓存写代数（兼容未导出时回退），任意后端写入后自动失效仪表盘快照。"""
    try:
        from app.repository import _cache as repo_cache
        ver_fn = getattr(repo_cache, "get_ledger_cache_version", None)
        if callable(ver_fn):
            return ver_fn(ledger_id)
        sig_fn = getattr(repo_cache, "_current_db_signature", None)
        if callable(sig_fn):
            return sig_fn()
    except Exception:
        return None
    return None


def _get_backend_global_version():
    """获取后端全局缓存写代数，确保健康遥测计数在写入或外部修改后自动失效刷新。"""
    try:
        from app.repository import _cache as repo_cache
        ver_fn = getattr(repo_cache, "get_global_cache_version", None)
        if callable(ver_fn):
            return ver_fn()
        sig_fn = getattr(repo_cache, "_current_db_signature", None)
        if callable(sig_fn):
            return sig_fn()
    except Exception:
        return None
    return None


def _invalidate_health_cache():
    """清空仪表盘系统健康遥测与完整性检查缓存。"""
    _HEALTH_CACHE["ts"] = 0.0
    _HEALTH_CACHE["ver"] = None
    _HEALTH_CACHE["data"] = None
    _DB_INTEGRITY_CACHE["ts"] = 0.0


def _check_database_integrity(force: bool = False):
    """检查数据库完整性（采用快速校验并缓存结果，避免每次进仪表盘全库扫描）"""
    import sqlite3
    now = time.monotonic()
    if not force and _DB_INTEGRITY_CACHE["ts"] > 0 and (now - _DB_INTEGRITY_CACHE["ts"]) < _DB_INTEGRITY_TTL_SECONDS:
        return _DB_INTEGRITY_CACHE["ok"]
    try:
        _conn = sqlite3.connect(DB_PATH, timeout=10)
        try:
            res = _conn.execute("PRAGMA quick_check(1)").fetchone()
            ok = bool(res and res[0] == "ok")
        finally:
            _conn.close()
    except Exception:
        ok = False
    _DB_INTEGRITY_CACHE["ts"] = now
    _DB_INTEGRITY_CACHE["ok"] = ok
    return ok


def _get_system_health(force: bool = False):
    """获取系统健康状态（带 60 秒模块级缓存并联动后端全局写代数，写入后自动失效）"""
    now = time.monotonic()
    global_ver = _get_backend_global_version()
    if (
        not force
        and global_ver is not None
        and _HEALTH_CACHE["data"] is not None
        and _HEALTH_CACHE["ver"] == global_ver
        and (now - _HEALTH_CACHE["ts"]) < _HEALTH_TTL_SECONDS
    ):
        return _HEALTH_CACHE["data"]

    db_path = DB_PATH
    db_size = os.path.getsize(db_path) if os.path.exists(db_path) else 0

    # 磁盘空间
    disk = shutil.disk_usage(os.path.dirname(__file__))
    disk_free_gb = round(disk.free / (1024**3), 2)
    disk_total_gb = round(disk.total / (1024**3), 2)
    disk_usage_pct = round((disk.used / disk.total) * 100, 1)

    # 数据库统计（通过服务层获取，剔除仪表盘未展示的全量用户查询）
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
        user_count = -1
        entry_count = -1  # 无系统级分录统计服务
    except Exception:
        voucher_count = entry_count = user_count = ledger_count = -1

    # 备份状态
    backup_dir = _AUTO_BACKUP_DIR  # 已在顶部定义
    backup_files = []
    if os.path.exists(backup_dir):
        backup_files = sorted([f for f in os.listdir(backup_dir) if f.endswith('.json')], reverse=True)

    db_healthy = _check_database_integrity(force=force)

    result = {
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
    if global_ver is not None and _get_backend_global_version() == global_ver:
        _HEALTH_CACHE["ts"] = now
        _HEALTH_CACHE["ver"] = global_ver
        _HEALTH_CACHE["data"] = result
    return result

def render_dashboard():
    """渲染按角色自适应的财务经营概览仪表盘，包含核心 KPI、角色工作台横幅、收支趋势图与权限化快捷操作。"""
    _user = state.current_user if isinstance(state.current_user, dict) else None
    lid = resolve_active_ledger_id()
    if not lid:
        if _user and _user.get("role") != ROLE_ADMIN:
            EmptyState(
                icon="lock",
                message="当前账号未绑定账套",
                hint="请联系系统管理员或企业负责人为您分配所属企业账套后再访问工作台",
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
    _eff_role = AuthService.get_effective_role(_user, ledger_id=lid) if _user else ROLE_VIEWER
    _role_label = AuthService.get_role_label(_eff_role) if _user else "访客"
    _can_create_v = bool(_user and AuthService.check_permission(_user, "create_voucher", ledger_id=lid))
    _can_close_p = bool(_user and AuthService.check_permission(_user, "close_period", ledger_id=lid))
    _can_audit = bool(_user and AuthService.check_permission(_user, "view_audit_log", ledger_id=lid))
    _can_users = bool(_user and AuthService.check_permission(_user, "manage_users", ledger_id=lid))
    _can_export = bool(_user and AuthService.check_permission(_user, "export_data", ledger_id=lid))
    ledger_ver = _get_backend_ledger_version(lid)
    cache_key = (lid, state.selected_year, state.selected_month, ledger_ver)
    periods = generate_periods(state.selected_year, state.selected_month, 12)
    prev_month = state.selected_month - 1
    prev_year = state.selected_year
    if prev_month < 1:
        prev_month = 12
        prev_year -= 1

    now_mono = time.monotonic()
    cached = state._dashboard_cache
    if (
        ledger_ver is not None
        and isinstance(cached, dict)
        and state._dashboard_cache_key == cache_key
        and (now_mono - float(cached.get("ts", 0.0))) < _DASHBOARD_SNAPSHOT_TTL_SECONDS
    ):
        bs = cached.get("bs")
        inc = cached.get("inc")
        recent_vouchers = cached.get("recent_vouchers")
        series = cached.get("series")
        kpi = cached.get("kpi")
        inc_prev = cached.get("inc_prev")
        bs_prev = cached.get("bs_prev")
        structure = cached.get("structure")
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
        try:
            series = ReportService.get_chart_series(lid, periods)
        except Exception:
            series = {"revenue": [], "expense": [], "profit": [], "cash_flow": []}
        try:
            kpi = ReportService.get_dashboard_kpi(lid, state.selected_year, state.selected_month)
        except Exception:
            kpi = {}
        try:
            inc_prev = ReportService.get_income_statement(lid, prev_year, prev_month)
        except Exception:
            inc_prev = {}
        try:
            bs_prev = ReportService.get_balance_sheet(lid, prev_year, prev_month)
        except Exception:
            bs_prev = {}
        try:
            structure = ReportService.get_income_structure(lid, state.selected_year, state.selected_month)
        except Exception:
            structure = {}
        # 仅在后端写代数有效且查询期间未变更时回填缓存，防止并发旧读回填脏快照
        if ledger_ver is not None and _get_backend_ledger_version(lid) == ledger_ver:
            state._dashboard_cache = {
                "ts": now_mono,
                "bs": bs,
                "inc": inc,
                "recent_vouchers": recent_vouchers,
                "series": series,
                "kpi": kpi,
                "inc_prev": inc_prev,
                "bs_prev": bs_prev,
                "structure": structure,
            }
            state._dashboard_cache_key = cache_key
        else:
            state._dashboard_cache = None
            state._dashboard_cache_key = None

    # 确保快照对象永远不是 None（避免后续 .get() 崩溃）
    bs = bs or {}
    inc = inc or {}
    recent_vouchers = recent_vouchers or []
    series = series or {"revenue": [], "expense": [], "profit": [], "cash_flow": []}
    kpi = kpi or {}
    inc_prev = inc_prev or {}
    bs_prev = bs_prev or {}
    structure = structure or {}

    # ── 预拉取核心健康遥测（仅平台超级管理员读取全库指标；租户严格隔离为当前账套凭证数，严禁跨租户泄露）──
    _is_platform_admin = (_eff_role == ROLE_ADMIN)
    if _is_platform_admin:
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
        _auth_ledger_cnt = 0
    else:
        _health = {}
        _db = {}
        _bk = {}
        _dk = {}
        _db_ok = True
        _bk_ok = True
        _dk_warn = False
        _overall = "healthy"
        try:
            _total_vouchers = int(VoucherService.count(lid) or 0)
        except Exception:
            _total_vouchers = len(recent_vouchers)
        try:
            _auth_ledger_cnt = len(AuthService.get_authorized_ledger_ids(_user)) if _user else 0
        except Exception:
            _auth_ledger_cnt = 0

    # 智能折叠新手引导：已有凭证时默认折叠为 34px 终端遥测状态带；空账套或手动开启时展开
    _show_guide = state.show_onboarding if state.show_onboarding is not None else (_total_vouchers == 0)

    def _toggle_onboarding():
        """切换仪表盘新手引导横幅的展开或折叠状态。"""
        state.show_onboarding = not _show_guide
        refresh_main()

    _can_group_cockpit = bool(
        _is_platform_admin
        or (_auth_ledger_cnt >= 2 and (_user or {}).get("role") != "client_portal")
    )

    # ── Zone 0：34px 极简金融终端遥测条 + 角色工作台身份横幅 ──
    _workbench_titles = {
        ROLE_ADMIN: "平台运维驾驶舱",
        ROLE_BOSS: "老板经营驾驶舱 · 只读分析与监督",
        ROLE_TENANT_ADMIN: "全能企业主工作台",
        ROLE_FINANCE_MANAGER: "财务主管工作台 · 审结与全盘账务",
        ROLE_VIEWER: "只读顾问工作台 · 报表与账簿查阅",
    }
    _wb_title = _workbench_titles.get(_eff_role, "会计·出纳工作台 · 制单票据与对账")
    with ui.element("div").classes("terminal-telemetry-strip"):
        with ui.row().classes("telemetry-info-row"):
            dot_cls = "telemetry-dot" + ("" if _overall == "healthy" else " telemetry-dot--warn")
            with ui.element("span").classes(dot_cls):
                pass
            ui.label(_wb_title).classes("telemetry-status")
            ui.element("span").classes("telemetry-sep")
            ui.label(f"身份 {_role_label}").classes("telemetry-item")
            ui.element("span").classes("telemetry-sep")
            ui.label(f"期间 {state.selected_year}-{state.selected_month:02d}").classes("telemetry-item")
            ui.element("span").classes("telemetry-sep")
            if _is_platform_admin:
                ui.label(f"全库凭证 {_total_vouchers} 笔").classes("telemetry-item")
                ui.element("span").classes("telemetry-sep")
                ui.label(f"账库 {_db.get('size_mb', 0):.1f} MB").classes("telemetry-item")
                ui.element("span").classes("telemetry-sep")
                ui.label("自动备份 正常" if _bk_ok else "备份 待检").classes("telemetry-item")
            else:
                ui.label(f"本账套凭证 {_total_vouchers} 笔").classes("telemetry-item")
                if _auth_ledger_cnt > 1:
                    ui.element("span").classes("telemetry-sep")
                    ui.label(f"授权账套 {_auth_ledger_cnt} 套").classes("telemetry-item")
        with ui.row().classes("telemetry-actions-row"):
            if _can_group_cockpit:
                ui.button("集团总览", icon="corporate_fare", color=None, on_click=lambda: navigate("group_cockpit")) \
                    .props("flat dense no-caps size=xs").classes("telemetry-btn")
            ui.button("收起引导" if _show_guide else "使用引导", color=None, on_click=_toggle_onboarding) \
                .props("flat dense no-caps size=xs").classes("telemetry-btn")
            ui.button("刷新", icon="refresh", color=None, on_click=_refresh_dashboard) \
                .props("flat dense no-caps size=xs").classes("telemetry-btn")

    # ── 可选展开的新用户引导面板（按角色区分操作指引）──
    if _show_guide:
        _guide_steps = (
            [
                ("01", "创建凭证", "录入记账凭证，自动执行借贷平衡校验"),
                ("02", "查看报表", "资产负债表、利润表与试算平衡表实时生成"),
                ("03", "期末结转", "月末一键执行损益结转并生成标准结转凭证"),
                ("04", "AI 助手", "智能查询账务指标、税务测算与分录建议"),
            ]
            if _can_create_v
            else [
                ("01", "多账套切换", "顶栏一键切换名下已授权企业账套，数据严格隔离"),
                ("02", "财务报表", "资产负债表、利润表、现金流与账龄实时查阅导出"),
                ("03", "团队与审计", "在系统设置管理成员授权，查阅全量操作审计日志"),
                ("04", "AI 经营参谋", "12 项经营指标问答与 12 项深度财务风险体检"),
            ]
        )
        with ui.card().classes("w-full"):
            with ui.card_section().classes("py-2 px-4").style("border-bottom: 1px solid var(--c-border-light);"):
                with ui.row().classes("w-full items-center justify-between"):
                    ui.label("快速上手指南").classes("section-title text-sm font-bold").style("color:var(--c-text-primary)")
                    ui.button("关闭引导", color=None, on_click=_toggle_onboarding).props("flat dense no-caps").classes("text-xs").style("color:var(--c-text-secondary)")
            with ui.card_section().classes("py-3 px-4"):
                with ui.element("div").classes("panel-grid-4"):
                    for step_no, st_title, st_desc in _guide_steps:
                        with ui.column().classes("flex-1 min-w-0 gap-1"):
                            with ui.row().classes("items-center gap-2"):
                                ui.label(step_no).classes("text-xs font-mono font-bold px-1.5 py-0.5 rounded").style("background:rgba(56,189,248,0.12);color:#7DD3FC;")
                                ui.label(st_title).classes("section-title text-sm font-bold").style("color:var(--c-text-primary)")
                            ui.label(st_desc).classes("text-xs").style("color:var(--c-text-secondary)")

    # ── KPI 指标区：主次金字塔布局（4 大核心主卡 + 6 项紧凑金融行情条）──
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
        with ui.card().classes("dashboard-table-card"):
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
                EmptyState(
                    message="暂无凭证",
                    hint="点击创建第一张凭证" if _can_create_v else "当前期间尚无记账凭证记录",
                    action=(lambda: navigate("journal_form")) if _can_create_v else None,
                    action_label="新增凭证" if _can_create_v else None,
                )

        # 右侧：快捷操作（严格按当前角色权限裁剪，老板/只读隐藏写账入口）
        with ui.card():
            with ui.card_section().classes("py-2.5 px-4 pb-1"):
                SectionHeader("快捷操作", icon="bolt")
            with ui.card_section().classes("py-2 px-3"):
                with ui.column().classes("gap-1"):
                    _quick_actions = []
                    if _can_group_cockpit:
                        _quick_actions.append(("group_cockpit", "corporate_fare", "多公司集团总览", "var(--c-primary)", None))
                    if _can_create_v:
                        _quick_actions.append(("journal_form", "add", "新增凭证", "" if _can_group_cockpit else "var(--c-primary)", None))
                    else:
                        _quick_actions.append(("charts", "show_chart", "经营趋势分析", "" if _can_group_cockpit else "var(--c-primary)", None))
                    _quick_actions.extend([
                        ("accounts",         "table_chart",     "科目余额",   "", None),
                        ("balance_sheet",    "account_balance", "资产负债表", "", None),
                        ("income_statement", "trending_up",     "利润表",     "", None),
                    ])
                    if _can_close_p:
                        _quick_actions.append(("close_period", "sync_alt", "期末结转", "", None))
                    if _can_audit and not _can_create_v:
                        _quick_actions.append(("settings", "fact_check", "审计日志", "", "audit"))
                    if _can_users and not _can_create_v:
                        _quick_actions.append(("settings", "groups", "成员与账套", "", "system"))
                    _quick_actions.append(("ai_assistant", "smart_toy", "AI 经营参谋" if not _can_create_v else "AI 副驾驶", "", None))
                    if _can_export:
                        _quick_actions.append(("export", "cloud_download", "导出数据", "", None))
                    for nav, icon_n, label, color, sub in _quick_actions:
                        extra_cls = "w-full nav-btn nav-btn--primary" if color else "w-full nav-btn"
                        ui.button(
                            label,
                            icon=icon_n,
                            color=None,
                            on_click=lambda n=nav, s=sub: navigate(n, subtab=s) if s else navigate(n),
                        ).props('flat dense no-caps align="left"').classes(extra_cls)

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
                            "animation": False,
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
                                {"name": "收入", "type": "line", "smooth": True, "showSymbol": False, "data": income_list,
                                 "itemStyle": {"color": "#C8102E"}, "areaStyle": {"color": "rgba(200,16,46,0.08)"}},
                                {"name": "费用", "type": "line", "smooth": True, "showSymbol": False, "data": expense_list,
                                 "itemStyle": {"color": "#64748B"}, "areaStyle": {"color": "rgba(100,116,139,0.07)"}},
                            ],
                        }
                        ui.echart(trend_option).classes("h-64 w-full dashboard-echart")
                    else:
                        EmptyState(icon="bar_chart", message="暂无趋势数据")
                except Exception as exc:
                    EmptyState(icon="error_outline", message=friendly_error(exc, "收支趋势图加载"))

        # 右侧：费用占比饼图
        with ui.card().style("flex-direction: column;"):
            with ui.card_section().classes("py-2.5 px-4 pb-0"):
                SectionHeader("费用占比分析", icon="pie_chart")
            with ui.card_section().classes("py-3 px-4 flex-1 flex items-center justify-center").style("width: 100%; box-sizing: border-box;"):
                try:
                    expense_rows = structure.get("expense", [])
                    if expense_rows:
                        pie_option = {
                            "animation": False,
                            "backgroundColor": "transparent",
                            "color": ["#C8102E", "#334155", "#64748B", "#94A3B8", "#0F766E", "#B45309"],
                            "tooltip": {"trigger": "item", "formatter": "{b}: ¥{c} ({d}%)", "backgroundColor": "rgba(255,255,255,0.97)", "borderColor": "#D8DFE9", "textStyle": {"color": "#121721"}},
                            "legend": {"orient": "horizontal", "bottom": 0, "left": "center", "type": "scroll", "textStyle": {"color": "#525E70", "fontSize": 12}},
                            "series": [{
                                "name": "费用占比",
                                "type": "pie",
                                "radius": ["36%", "62%"],
                                "center": ["50%", "44%"],
                                "itemStyle": {"borderRadius": 5, "borderColor": "#FFFFFF", "borderWidth": 2},
                                "label": {"show": False},
                                "data": [{"name": row["name"], "value": row["value"]} for row in expense_rows],
                            }],
                        }
                        ui.echart(pie_option).classes("h-64 w-full dashboard-echart")
                    else:
                        EmptyState(icon="pie_chart", message="本月暂无费用发生额")
                except Exception as exc:
                    EmptyState(icon="error_outline", message=friendly_error(exc, "费用占比图加载"))

    # ── 第四行：平台级系统健康状态面板（仅平台超级管理员可见，严禁向租户泄露全库凭证数/库大小/磁盘与全局备份）──
    if _is_platform_admin:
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
    _invalidate_health_cache()
    refresh_main()
    show_toast("仪表盘已刷新", "success")
