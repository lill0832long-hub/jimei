"""Nivo V2.1 统一入口下的客户自助工作台（与会计入口 / 一期合并 · 移动 H5 + 桌面响应式 · 瑞士私行精工美学）

所有角色均通过统一登录与注册入口（/）进入：
- 内部会计 / 管理员 / SaaS 企业管理员 → 会计工作台
- 外部客户账号（role=client_portal）→ 直接渲染本客户自助工作台（严禁渲染内部会计侧栏与多账套切换器）
同时支持在会计端「客户与往来 → 客户自助协同」内一键弹出实时客户视角预览（embedded_preview=True）。

核心能力：
1. 首页简报（往来客户账单概览 / 企业老板月度经营与纳税预估简报）
2. 票据自助上传与审核进度追踪（待审 / 已入账+凭证号 / 已退回+原因）
3. 在线往来对账单查看、一键签认或异议自动建工单
4. 专属会计在线工单对话与附件收发
"""
import asyncio
from collections import OrderedDict
import os
from datetime import date

from nicegui import context, ui

from app.services import (
    CounterpartyService,
    LedgerService,
    PortalService,
)
from app.services.einvoice_parser import parse_einvoice_bytes, parse_receipt_bytes
from app.version import APP_TITLE
from app.utils.error_messages import friendly_error

_PORTAL_OCR_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".pdf")
_PORTAL_OCR_MAX_BYTES = 10 * 1024 * 1024
_PORTAL_CSS_CLIENTS: "OrderedDict[str, bool]" = OrderedDict()
_MAX_PORTAL_CSS_CLIENTS = 256


def _inject_portal_css_once():
    """按客户端 ID 幂等且有界地注入客户门户局部样式，避免预览模式重复往主工作台塞入 style 标签。"""
    cid = None
    try:
        cid = context.client.id
    except Exception:
        cid = None
    if cid:
        if cid in _PORTAL_CSS_CLIENTS:
            _PORTAL_CSS_CLIENTS.move_to_end(cid)
            return
        _PORTAL_CSS_CLIENTS[cid] = True
        while len(_PORTAL_CSS_CLIENTS) > _MAX_PORTAL_CSS_CLIENTS:
            _PORTAL_CSS_CLIENTS.popitem(last=False)
    ui.add_head_html(_PORTAL_CSS)


def _extract_portal_ocr_summary(fname: str, raw: bytes, doc_category: str, ledger_id: int) -> dict:
    """在后台线程对客户上传的发票/回单照片或 PDF 执行离线 PaddleOCR 预提取（异常安全静默降级）。"""
    ext = os.path.splitext(str(fname or ""))[1].lower()
    if ext not in _PORTAL_OCR_EXTS or not raw or len(raw) > _PORTAL_OCR_MAX_BYTES:
        return {"ok": False, "skipped": True}
    cat = str(doc_category or "invoice").strip().lower()
    if cat not in ("invoice", "bank_slip"):
        return {"ok": False, "skipped": True}

    try:
        if cat == "bank_slip":
            rec = parse_receipt_bytes(fname, raw, ledger_id=ledger_id)
            parts: list[str] = []
            lbl = str(rec.get("receipt_type_label") or "银行回单").strip()
            if lbl:
                parts.append(lbl)
            cp = str(rec.get("counterparty_name") or "").strip()
            if cp:
                parts.append(f"对方 {cp[:28]}")
            amt = float(rec.get("amount") or 0.0)
            if amt > 0:
                parts.append(f"金额 ¥{amt:,.2f}")
            tx_date = str(rec.get("transaction_date") or "").strip()
            if tx_date and (amt > 0 or cp):
                parts.append(tx_date)
            if amt > 0 or cp:
                return {
                    "ok": True,
                    "kind": "receipt",
                    "summary": " · ".join(parts),
                    "confidence_pct": int(round(float(rec.get("ocr_confidence") or 0.0) * 100)),
                    "parse_source": str(rec.get("parse_source") or "paddleocr_receipt"),
                }
            return {"ok": False}

        inv = parse_einvoice_bytes(fname, raw, ledger_id=ledger_id)
        inv_no = str(inv.get("invoice_no") or "").strip()
        seller = str(inv.get("seller_name") or "").strip()
        gross = float(inv.get("total_with_tax") or 0.0)
        inv_date = str(inv.get("invoice_date") or "").strip()
        parts = []
        if inv_no:
            parts.append(f"发票号 {inv_no}")
        if seller:
            parts.append(f"销方 {seller[:28]}")
        if gross > 0:
            parts.append(f"价税合计 ¥{gross:,.2f}")
        if inv_date and (inv_no or gross > 0):
            parts.append(inv_date)
        if inv_no or gross > 0 or seller:
            return {
                "ok": True,
                "kind": "invoice",
                "summary": " · ".join(parts),
                "confidence_pct": int(round(float(inv.get("ocr_confidence") or 0.0) * 100)),
                "parse_source": str(inv.get("parse_source") or ""),
            }
        return {"ok": False}
    except Exception:
        return {"ok": False}

_DOC_CAT_LABELS = {
    "invoice": "发票",
    "bank_slip": "银行回单",
    "contract": "合同协议",
    "other": "其他资料",
}

_DOC_STATUS_META = {
    "pending": ("待会计审核", "orange"),
    "booked": ("已审核入账", "positive"),
    "rejected": ("已退回补传", "negative"),
}

_TICKET_CAT_LABELS = {
    "billing": "账单与开票",
    "tax": "税务咨询",
    "document": "票据上传",
    "reconciliation": "对账异议",
    "general": "综合咨询",
}

_TICKET_STATUS_META = {
    "open": ("待受理", "orange"),
    "in_progress": ("处理中", "blue"),
    "resolved": ("已解决", "positive"),
    "closed": ("已关闭", "grey"),
}

_PORTAL_CSS = """
<style>
  :root {
    --p-bg: #F3F5F8;
    --p-card: #FFFFFF;
    --p-border: #E2E8F0;
    --p-ink: #0F172A;
    --p-muted: #64748B;
    --p-accent: #C8102E;
    --p-accent-soft: #FDF2F4;
  }
  .portal-shell { max-width: 980px; margin: 0 auto; width: 100%; padding: 12px 14px calc(92px + env(safe-area-inset-bottom, 0px)); box-sizing: border-box; }
  .portal-topbar { background: #FFFFFF; border-bottom: 1px solid var(--p-border); position: sticky; top: 0; z-index: 40; padding-top: env(safe-area-inset-top, 0px); }
  .portal-topbar-inner { max-width: 980px; margin: 0 auto; padding: 10px 14px; display: flex; align-items: center; justify-content: space-between; gap: 8px 10px; flex-wrap: wrap; box-sizing: border-box; }
  .portal-brand-dot { width: 28px; height: 28px; border-radius: 7px; background: var(--p-accent); color: #FFF; font-weight: 700; display: inline-flex; align-items: center; justify-content: center; font-size: 14px; letter-spacing: .5px; flex-shrink: 0; }
  .portal-kpi-grid { display: flex; flex-wrap: wrap; justify-content: space-between; width: 100%; box-sizing: border-box; }
  .portal-kpi-grid > * { flex: 0 0 calc(25% - 8px); width: calc(25% - 8px); max-width: calc(25% - 8px); margin-bottom: 10px; min-width: 0; box-sizing: border-box; }
  @media (max-width: 900px) {
    .portal-kpi-grid > * { flex: 0 0 calc(50% - 5px); width: calc(50% - 5px); max-width: calc(50% - 5px); }
  }
  @media (max-width: 520px) {
    .portal-kpi-grid > * { flex: 0 0 100%; width: 100%; max-width: 100%; }
  }
  @supports (display: grid) {
    .portal-kpi-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; }
    .portal-kpi-grid > * { flex: none; width: auto; max-width: 100%; margin-bottom: 0; }
    @media (max-width: 900px) { .portal-kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
    @media (max-width: 520px) { .portal-kpi-grid { grid-template-columns: 1fr; } }
  }
  .portal-kpi-card { background: var(--p-card); border: 1px solid var(--p-border); border-top: 2px solid var(--p-accent); border-radius: 10px; padding: 12px 14px; min-width: 0; contain: layout style; }
  .portal-kpi-num { font-family: 'JetBrains Mono', ui-monospace, monospace; font-size: 19px; font-weight: 700; color: var(--p-ink); line-height: 1.25; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .portal-card { background: var(--p-card); border: 1px solid var(--p-border); border-radius: 10px; max-width: 100%; min-width: 0; box-sizing: border-box; contain: layout style; }
  .portal-card .q-table__container { max-width: 100%; }
  .portal-card .q-table__middle { overflow-x: auto; overscroll-behavior-x: contain; -webkit-overflow-scrolling: touch; }
  .portal-desktop-tabs .q-tabs__content { flex-wrap: nowrap; overflow-x: auto; overscroll-behavior-x: contain; -webkit-overflow-scrolling: touch; }
  .portal-desktop-tabs .q-tab { flex-shrink: 0; white-space: nowrap; min-height: 44px; touch-action: manipulation; -webkit-tap-highlight-color: transparent; }
  .portal-msg-client { background: var(--p-accent-soft); border: 1px solid #F5C2CB; border-radius: 10px; padding: 10px 12px; max-width: 85%; margin-left: auto; word-break: break-word; }
  .portal-msg-staff { background: #F8FAFC; border: 1px solid var(--p-border); border-radius: 10px; padding: 10px 12px; max-width: 85%; margin-right: auto; word-break: break-word; }
  .ocr-compact-uploader .q-uploader__list { min-height: 0; max-height: 88px; padding: 4px 8px; overflow-y: auto; -webkit-overflow-scrolling: touch; }
  .ocr-compact-uploader .q-uploader__file { min-height: 0; padding: 4px 8px; }
  .portal-bottom-nav { display: none; }
  @media (max-width: 1199px) {
    .portal-shell .q-btn,
    .portal-topbar .q-btn { min-height: 44px; min-width: 44px; padding-left: 12px; padding-right: 12px; touch-action: manipulation; -webkit-tap-highlight-color: transparent; }
  }
  @media (max-width: 767px), (hover: none) and (pointer: coarse), (pointer: coarse) {
    .portal-shell input,
    .portal-shell textarea,
    .portal-shell select,
    .portal-shell .q-field__native,
    .portal-shell .q-field__input,
    .portal-preview-scope input,
    .portal-preview-scope textarea,
    .portal-preview-scope select,
    .portal-preview-scope .q-field__native,
    .portal-preview-scope .q-field__input { font-size: 16px !important; }
  }
  @media (max-width: 767px) {
    .portal-shell { padding: 10px 10px calc(92px + env(safe-area-inset-bottom, 0px)); }
    .portal-desktop-tabs { display: none !important; }
    .portal-bottom-nav {
      display: flex !important; position: fixed; bottom: 0; left: 0; right: 0;
      background: #FFF; border-top: 1px solid var(--p-border); z-index: 50;
      justify-content: space-around; align-items: center;
      padding: 6px 4px calc(6px + env(safe-area-inset-bottom, 0px));
      min-height: calc(58px + env(safe-area-inset-bottom, 0px));
      box-sizing: border-box;
      box-shadow: 0 -2px 12px rgba(15, 23, 42, 0.06);
    }
    .portal-bottom-nav .q-btn { min-height: 44px; min-width: 64px; flex: 1; touch-action: manipulation; -webkit-tap-highlight-color: transparent; }
    .portal-msg-client, .portal-msg-staff { max-width: 94%; }
  }
</style>
"""

_PORTAL_FULLPAGE_CSS = """
<style>
  html, body { min-height: 100vh; min-height: 100dvh; }
  body { background: var(--p-bg, #F3F5F8) !important; color: var(--p-ink, #0F172A); font-family: 'Inter', 'Noto Sans CJK SC', system-ui, -apple-system, BlinkMacSystemFont, sans-serif; }
</style>
"""


def _fmt_yuan(val) -> str:
    """将元金额格式化为人民币展示文本，负数使用括号表示。"""
    try:
        v = float(val or 0)
        return f"¥({abs(v):,.2f})" if v < 0 else f"¥{v:,.2f}"
    except Exception:
        return "¥0.00"


def _fmt_fen(fen) -> str:
    """将整型分金额换算为元并格式化为人民币文本。"""
    return _fmt_yuan(int(fen or 0) / 100.0)


def _toast(msg: str, kind: str = "info"):
    """在客户门户页面弹出轻量操作提示通知。"""
    color = {"success": "positive", "error": "negative", "warning": "warning", "info": "primary"}.get(kind, "primary")
    ui.notify(msg, color=color, position="top", timeout=3500)


def render_client_workspace(puser: dict, embedded_preview: bool = False):
    """统一的 Nivo V2.1 客户自助工作台（合并至单一入口 /，按 client_portal 角色自动进入，内嵌预览强制只读保护）。"""
    _inject_portal_css_once()
    if not embedded_preview:
        ui.colors(primary="#C8102E", secondary="#475569", accent="#C8102E", positive="#0F766E", negative="#C8102E")
        ui.add_head_html(
            '<meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover">'
            '<meta name="apple-mobile-web-app-capable" content="yes">'
            '<meta name="apple-mobile-web-app-status-bar-style" content="default">'
        )
        ui.add_head_html(_PORTAL_FULLPAGE_CSS)

    ledger_id = puser.get("ledger_id") if isinstance(puser, dict) else None
    if not ledger_id and isinstance(puser, dict) and puser.get("role") == "admin":
        ledgers = LedgerService.get_all() or []
        if ledgers:
            ledger_id = ledgers[0]["id"]
    if not ledger_id:
        with ui.column().classes("w-full items-center justify-center py-12 gap-2"):
            ui.icon("lock", size="42px").classes("text-warning")
            ui.label("当前账号尚未绑定企业账套，请联系专属会计分配后再访问。").classes("text-base text-grey-7")
        return

    cp_id = puser.get("counterparty_id")
    nav_state = {"tab": "home"}

    def _do_logout():
        """退出当前客户门户登录会话并返回登录页。"""
        from app.pages.auth import do_logout
        do_logout()

    def _open_change_pwd():
        """弹出客户门户修改登录密码对话框。"""
        dlg = ui.dialog()
        with dlg, ui.card().classes("w-[420px] max-w-[95vw] max-h-[90vh] overflow-y-auto"):
            with ui.card_section():
                ui.label("修改登录密码").classes("text-base font-bold")
                ui.label("修改成功后下次登录请使用新密码。").classes("text-xs").style("color:var(--p-muted)")
            with ui.card_section().classes("gap-2.5 pt-0"):
                old_p = ui.input("当前原密码 *", password=True, password_toggle_button=True).props("outlined dense").classes("w-full")
                new_p = ui.input("新密码（至少 6 位）*", password=True, password_toggle_button=True).props("outlined dense").classes("w-full")
                cfm_p = ui.input("确认新密码 *", password=True, password_toggle_button=True).props("outlined dense").classes("w-full")
            chg_busy = {"active": False}
            def _do_chg():
                """校验两次新密码一致后以防连点保护提交客户门户密码修改。"""
                if chg_busy["active"]:
                    return
                if (new_p.value or "") != (cfm_p.value or ""):
                    _toast("两次输入的新密码不一致", "warning")
                    return
                chg_busy["active"] = True
                chg_btn.disable()
                ok = False
                try:
                    PortalService.change_own_password(int(puser["id"]), old_p.value or "", new_p.value or "")
                    _toast("登录密码已修改成功！", "success")
                    dlg.close()
                    ok = True
                except Exception as exc:
                    _toast(friendly_error(exc, "修改密码"), "error")
                finally:
                    if not ok:
                        chg_busy["active"] = False
                        if not getattr(chg_btn, "is_deleted", False):
                            chg_btn.enable()
            with ui.card_section().classes("row justify-end gap-2 pt-0"):
                ui.button("取消", on_click=dlg.close).props("flat no-caps")
                chg_btn = ui.button("确认修改", color="primary", on_click=_do_chg).props("no-caps")
        dlg.open()

    # ── 顶部栏（内嵌预览时隐藏退出按钮，避免干扰会计端会话） ──
    if not embedded_preview:
        with ui.element("header").classes("portal-topbar w-full"):
            with ui.element("div").classes("portal-topbar-inner"):
                with ui.row().classes("items-center gap-2 no-wrap"):
                    ui.html('<span class="portal-brand-dot">N</span>', sanitize=False)
                    with ui.column().classes("gap-0"):
                        ui.label(f"{APP_TITLE} · 客户自助工作台").classes("text-sm font-bold leading-tight")
                        role_desc = "往来客户视角" if cp_id else "企业经营视角"
                        ui.label(f"{puser.get('username', '')} · {role_desc}").classes("text-xs").style("color:var(--p-muted)")
                with ui.row().classes("items-center gap-1.5 no-wrap"):
                    ui.button("改密", icon="vpn_key", on_click=_open_change_pwd).props("flat dense no-caps size=sm color=grey-8")
                    ui.button("退出", icon="logout", on_click=_do_logout).props("flat dense no-caps size=sm color=negative")

    # ── 主内容区 ──
    shell_cls = "w-full px-1 py-1 portal-preview-scope" if embedded_preview else "portal-shell"
    with ui.element("main").classes(shell_cls):
        if embedded_preview:
            with ui.row().classes("w-full items-center gap-2 px-3 py-2 mb-3 rounded-lg").style(
                "background:#FFFBEB;border:1px solid #FDE68A;color:#92400E;"
            ):
                ui.icon("visibility", size="18px", color="amber-9")
                ui.label("只读视角预览模式：当前仅模拟客户界面展示，上传票据、电子签认、异议提交与工单回复均已禁写保护。").classes("text-xs font-medium")

        tab_items = [
            ("home", "首页简报", "dashboard"),
            ("docs", "票据上传", "cloud_upload"),
            ("reconcile", "在线对账", "fact_check"),
            ("tickets", "专属沟通", "support_agent"),
        ]

        def _switch_tab(target_key: str):
            """切换客户门户顶部与底部导航激活页签并重绘内容区。"""
            nav_state["tab"] = target_key
            desktop_tabs.value = target_key
            _render_active()

        with ui.tabs(value="home", on_change=lambda e: _switch_tab(e.value)).props("inline-label outside-arrows mobile-arrows align=left").classes("w-full bg-white rounded-lg border mb-3 portal-desktop-tabs").style("border-color:var(--p-border)") as desktop_tabs:
            for k, lbl, ico in tab_items:
                ui.tab(k, label=lbl, icon=ico).props("no-caps")

        content_box = ui.column().classes("w-full gap-3")

        def _render_active():
            """按当前激活页签键值分发渲染客户门户对应功能视图。"""
            content_box.clear()
            with content_box:
                t = nav_state["tab"]
                if t == "home":
                    _render_home_tab(ledger_id, cp_id, puser, _switch_tab)
                elif t == "docs":
                    _render_docs_tab(ledger_id, cp_id, puser, read_only=embedded_preview)
                elif t == "reconcile":
                    _render_reconcile_tab(ledger_id, cp_id, puser, read_only=embedded_preview)
                elif t == "tickets":
                    _render_tickets_tab(ledger_id, cp_id, puser, read_only=embedded_preview)

        _render_active()

    # ── 移动端 H5 底部导航栏（独立客户端模式启用） ──
    if not embedded_preview:
        with ui.element("nav").classes("portal-bottom-nav"):
            for k, lbl, ico in tab_items:
                ui.button(lbl, icon=ico, on_click=lambda key=k: _switch_tab(key)).props("flat dense stack no-caps size=sm color=grey-9")


# ═══════════════════════════════════════
#  Tab 1: 首页简报
# ═══════════════════════════════════════

def _render_home_tab(ledger_id: int, cp_id, puser: dict, switch_tab):
    """渲染客户门户首页经营概览与快捷入口。"""
    today = date.today()
    period_state = {"year": today.year, "month": today.month}
    summary_box = ui.column().classes("w-full gap-3")

    def _load():
        """按选定年月加载并渲染客户门户经营与往来汇总数据。"""
        summary_box.clear()
        data = PortalService.get_summary(
            ledger_id, counterparty_id=cp_id, year=period_state["year"], month=period_state["month"]
        )
        bills = data.get("bills") or {}
        docs = data.get("documents") or {}
        tks = data.get("tickets") or {}
        brief = data.get("briefing")

        with summary_box:
            # 顶部身份/期间横幅
            with ui.element("div").classes("portal-card p-4 w-full"):
                with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                    with ui.column().classes("gap-0.5"):
                        title_txt = data["counterparty"]["name"] if data.get("counterparty") else data.get("company_name") or "企业账套"
                        ui.label(title_txt).classes("text-base font-bold")
                        sub_txt = (
                            f"往来编码 {data['counterparty']['code']} · 默认账期 {data['counterparty']['payment_term_days']} 天"
                            if data.get("counterparty")
                            else f"账套：{data.get('ledger_name')} · 报表期间 {data.get('period')}"
                        )
                        ui.label(sub_txt).classes("text-xs").style("color:var(--p-muted)")
                    if data["mode"] == "enterprise":
                        with ui.row().classes("items-center gap-1.5"):
                            _min_yr = min(2020, int(period_state["year"]))
                            _max_yr = max(2031, today.year + 3, int(period_state["year"]) + 1)
                            yr_sel = ui.select(list(range(_min_yr, _max_yr)), value=period_state["year"]).props("outlined dense").classes("w-28")
                            mn_sel = ui.select(list(range(1, 13)), value=period_state["month"]).props("outlined dense").classes("w-24")
                            def _on_period(_e=None):
                                """切换客户门户首页查询期间并重新加载汇总数据。"""
                                period_state["year"] = int(yr_sel.value)
                                period_state["month"] = int(mn_sel.value)
                                _load()
                            yr_sel.on_value_change(_on_period)
                            mn_sel.on_value_change(_on_period)

            # 4 格核心 KPI
            with ui.element("div").classes("portal-kpi-grid"):
                if data["mode"] == "enterprise" and brief is not None:
                    kpis = [
                        ("本月营业收入", _fmt_yuan(brief["revenue"]), f"{data['period']} 已过账口径"),
                        ("本月净利润", _fmt_yuan(brief["net_profit"]), f"费用 {_fmt_yuan(brief['expense'])}"),
                        ("货币资金余额", _fmt_yuan(brief["cash_balance"]), "现金 + 银行存款"),
                        ("应交增值税预估", _fmt_yuan(brief["est_vat_payable"]), "以申报表最终确认为准"),
                    ]
                else:
                    out_fen = int(bills.get("receivable_remaining_fen") or 0) + int(bills.get("payable_remaining_fen") or 0)
                    kpis = [
                        ("未结往来余额", _fmt_fen(out_fen), f"未结账单 {bills.get('open_count', 0)} 笔"),
                        ("逾期金额", _fmt_fen(bills.get("overdue_fen")), f"待签认账单 {bills.get('unconfirmed_count', 0)} 笔"),
                        ("票据审核进度", f"{docs.get('booked', 0)} / {docs.get('total', 0)}", f"待审 {docs.get('pending', 0)} · 退回 {docs.get('rejected', 0)}"),
                        ("沟通工单", f"{tks.get('open', 0)} 处理中", f"累计共 {tks.get('total', 0)} 个工单"),
                    ]
                for lbl, val, sub in kpis:
                    with ui.element("div").classes("portal-kpi-card"):
                        ui.label(lbl).classes("text-xs").style("color:var(--p-muted)")
                        ui.label(val).classes("portal-kpi-num mt-1")
                        ui.label(sub).classes("text-[11px] mt-1").style("color:var(--p-muted)")

            # 快捷功能卡片
            with ui.element("div").classes("portal-card p-4 w-full"):
                ui.label("常用自助服务").classes("text-sm font-bold mb-2.5")
                with ui.row().classes("w-full gap-2 flex-wrap"):
                    ui.button("拍照 / 上传票据", icon="cloud_upload", color="primary", on_click=lambda: switch_tab("docs")).props("unelevated no-caps")
                    ui.button("查看并签认对账单", icon="fact_check", color="secondary", on_click=lambda: switch_tab("reconcile")).props("outline no-caps")
                    ui.button("联系专属会计", icon="support_agent", color="secondary", on_click=lambda: switch_tab("tickets")).props("outline no-caps")

            # 最近进度提示
            if docs.get("rejected", 0) > 0:
                with ui.element("div").classes("portal-card p-3 w-full").style("border-left: 4px solid #C8102E; background: #FDF2F4;"):
                    ui.label(f"提醒：您有 {docs['rejected']} 份票据被会计退回，请前往「票据上传」查看退回原因并补传。").classes("text-xs font-medium").style("color:#9F1239")

    _load()


# ═══════════════════════════════════════
#  Tab 2: 票据上传与审核进度
# ═══════════════════════════════════════

def _render_docs_tab(ledger_id: int, cp_id, puser: dict, *, read_only: bool = False):
    """渲染客户门户票据上传与审核进度查询页签（内嵌预览时严格只读禁写）。"""
    upload_busy = {"active": False}
    with ui.element("div").classes("portal-card p-4 w-full"):
        ui.label("上传财务票据（发票 / 银行回单 / 合同 · 图片与 PDF 自动离线识别）").classes("text-sm font-bold mb-2")
        with ui.row().classes("w-full gap-2 flex-wrap mb-2"):
            cat_sel = ui.select(options=_DOC_CAT_LABELS, value="invoice", label="票据类型").props("outlined dense").classes("w-40")
            note_inp = ui.input("票据说明（选填）", placeholder="例如：11月办公房租发票 / 招行付款回单").props("outlined dense").classes("flex-1 min-w-[200px]")

        ocr_status_row = ui.row().classes("w-full items-center gap-2 px-3 py-2 rounded mb-2").style(
            "background:#EFF6FF;border:1px solid #BFDBFE;color:#1E3A8A;"
        )
        with ocr_status_row:
            ui.spinner("dots", size="sm", color="primary")
            ocr_status_lbl = ui.label("正在上传并离线提取票据摘要，请稍候...").classes("text-xs font-medium")
        ocr_status_row.set_visibility(False)

        def _render_docs_list():
            """刷新并渲染当前客户已上传票据的审核状态列表。"""
            list_box.clear()
            docs = PortalService.list_documents(ledger_id, counterparty_id=cp_id, limit=100) or []
            with list_box:
                if not docs:
                    ui.label("暂无上传票据记录，请在上方选择文件上传。").classes("text-xs py-6 text-center w-full").style("color:var(--p-muted)")
                    return
                for d in docs:
                    st_lbl, st_col = _DOC_STATUS_META.get(d.get("review_status"), ("待审核", "orange"))
                    with ui.element("div").classes("portal-card p-3 w-full"):
                        with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                            with ui.column().classes("gap-0.5 min-w-0 flex-1"):
                                with ui.row().classes("items-center gap-1.5 flex-wrap"):
                                    ui.badge(_DOC_CAT_LABELS.get(d.get("doc_category"), "其他"), color="grey-7").props("outline")
                                    ui.label(d["file_name"]).classes("text-sm font-semibold")
                                meta = f"上传时间：{d.get('created_at') or '—'} ｜ 大小：{round((d.get('file_size') or 0)/1024, 1)} KB"
                                ui.label(meta).classes("text-[11px]").style("color:var(--p-muted)")
                                if d.get("client_note"):
                                    ui.label(f"我的备注：{d['client_note']}").classes("text-xs").style("color:var(--p-muted)")
                                if d.get("linked_voucher_no"):
                                    ui.label(f"已关联记账凭证：{d['linked_voucher_no']}").classes("text-xs font-medium text-teal-8")
                                if d.get("review_note"):
                                    color_style = "color:#B91C1C" if d.get("review_status") == "rejected" else "color:#475569"
                                    ui.label(f"会计批注：{d['review_note']}").classes("text-xs font-medium").style(color_style)
                            with ui.row().classes("items-center gap-1.5"):
                                ui.badge(st_lbl, color=st_col)
                                if d.get("file_path"):
                                    ui.link("下载", f"/api/v1/portal/documents/{d['id']}/download", new_tab=True).classes("text-xs text-primary font-medium ml-1")

        async def _on_upload(event):
            """异步接收客户上传的财务票据，非阻塞触发离线 OCR 摘要预提取后提交审核队列。"""
            if read_only:
                _toast("预览模式仅支持浏览，不支持上传提交", "info")
                return
            if upload_busy["active"]:
                return
            upload_busy["active"] = True
            try:
                fobj = getattr(event, "file", None)
                if fobj is not None:
                    fname = fobj.name
                    raw = await fobj.read()
                else:
                    fname = getattr(event, "name", "upload.pdf")
                    raw = event.content.read()
                if getattr(list_box, "is_deleted", False):
                    return

                doc_cat = cat_sel.value or "invoice"
                user_note = (note_inp.value or "").strip()
                ext = os.path.splitext(str(fname or ""))[1].lower()
                ocr_meta: dict = {"ok": False}

                if ext in _PORTAL_OCR_EXTS and doc_cat in ("invoice", "bank_slip"):
                    if not getattr(ocr_status_row, "is_deleted", False):
                        ocr_status_lbl.text = f"正在上传「{fname}」并执行离线票据识别，请稍候..."
                        ocr_status_row.set_visibility(True)
                    try:
                        ocr_meta = await asyncio.wait_for(
                            asyncio.to_thread(_extract_portal_ocr_summary, fname, raw, doc_cat, ledger_id),
                            timeout=25.0,
                        )
                    except Exception:
                        ocr_meta = {"ok": False}
                    finally:
                        if not getattr(ocr_status_row, "is_deleted", False):
                            ocr_status_row.set_visibility(False)

                if getattr(list_box, "is_deleted", False):
                    return

                final_note = user_note
                if ocr_meta.get("ok") and ocr_meta.get("summary"):
                    ocr_tag = f"[OCR预提取] {ocr_meta['summary']}"
                    final_note = f"{user_note} ｜ {ocr_tag}" if user_note else ocr_tag
                    final_note = final_note[:300]

                PortalService.upload_document(
                    ledger_id=ledger_id,
                    file_name=fname,
                    content=raw,
                    doc_category=doc_cat,
                    client_note=final_note,
                    uploaded_by=puser.get("id"),
                    counterparty_id=cp_id,
                )
                if getattr(list_box, "is_deleted", False):
                    return
                note_inp.value = ""
                if ocr_meta.get("ok") and ocr_meta.get("summary"):
                    conf_pct = int(ocr_meta.get("confidence_pct") or 0)
                    conf_txt = f"（置信度 {conf_pct}%）" if conf_pct > 0 else ""
                    _toast(f"「{fname}」已上传 · 离线 OCR 已提取：{ocr_meta['summary']}{conf_txt}", "success")
                else:
                    _toast(f"「{fname}」已上传，等待专属会计审核", "success")
                _render_docs_list()
            except Exception as exc:
                if not getattr(ocr_status_row, "is_deleted", False):
                    ocr_status_row.set_visibility(False)
                if not getattr(list_box, "is_deleted", False):
                    _toast(friendly_error(exc, "上传财务票据"), "error")
            finally:
                upload_busy["active"] = False

        if read_only:
            ui.label("预览模式下票据上传入口已禁用，避免误向生产账套写入测试文件。").classes("text-xs px-3 py-2 rounded").style(
                "background:#F8FAFC;border:1px dashed var(--p-border);color:var(--p-muted);"
            )
        else:
            ui.upload(
                label="点击拍照或拖拽上传（支持 JPG/PNG/WEBP/PDF/Excel，≤10MB，发票/回单自动离线识别）",
                auto_upload=True,
                on_upload=_on_upload,
            ).props("accept=.jpg,.jpeg,.png,.webp,.bmp,.pdf,.xlsx,.xls,.csv flat bordered no-thumbnails").classes("w-full ocr-compact-uploader")

        ui.separator().classes("my-3")
        ui.label("我的传票进度").classes("text-sm font-bold")
        list_box = ui.column().classes("w-full gap-2 mt-2")
        _render_docs_list()


# ═══════════════════════════════════════
#  Tab 3: 在线对账单查看与一键签认
# ═══════════════════════════════════════

def _render_reconcile_tab(ledger_id: int, cp_id, puser: dict, *, read_only: bool = False):
    """渲染客户门户在线对账单查询与电子签章确认页签（内嵌预览时禁写）。"""
    target_cp_id = cp_id
    cps = []
    if target_cp_id is None:
        cps = CounterpartyService.list(ledger_id, active_only=False) or []
        if not cps:
            with ui.element("div").classes("portal-card p-6 text-center w-full"):
                ui.label("当前账套暂无往来单位对账单数据").classes("text-sm").style("color:var(--p-muted)")
            return
        target_cp_id = cps[0]["id"]

    today = date.today()
    sel_state = {
        "cp_id": target_cp_id,
        "bill_type": "receivable",
        "start_date": date(today.year, 1, 1).isoformat(),
        "end_date": today.isoformat(),
    }

    with ui.element("div").classes("portal-card p-4 w-full"):
        ui.label("在线往来对账与电子签认").classes("text-sm font-bold mb-2.5")
        with ui.row().classes("w-full gap-2 flex-wrap items-center"):
            if cp_id is None and cps:
                cp_sel = ui.select(
                    options={c["id"]: f"{c['code']} · {c['name']}" for c in cps},
                    value=sel_state["cp_id"],
                    label="选择往来单位",
                ).props("outlined dense").classes("w-52 max-w-full")
                cp_sel.on_value_change(lambda e: (sel_state.__setitem__("cp_id", int(e.value)), _load_stmt()))
            bt_sel = ui.select(
                options={"receivable": "应收账单", "payable": "应付账单"},
                value="receivable",
                label="对账方向",
            ).props("outlined dense").classes("w-32 max-w-full")
            s_inp = ui.input("开始日期", value=sel_state["start_date"]).props("type=date outlined dense").classes("w-36 max-w-full")
            e_inp = ui.input("结束日期", value=sel_state["end_date"]).props("type=date outlined dense").classes("w-36 max-w-full")
            q_btn = ui.button("刷新对账单", color="primary", icon="refresh").props("dense no-caps")

    stmt_area = ui.column().classes("w-full gap-3")

    def _open_sign_dialog(status_mode: str, stmt_data: dict):
        """弹出客户对账单确认无误或提出异议的签署对话框（含只读预览拦截与防连点锁）。"""
        if read_only:
            _toast("预览模式仅支持浏览，不支持签认或提交异议", "info")
            return
        is_confirm = status_mode == "confirmed"
        dlg = ui.dialog()
        sign_busy = {"active": False}
        with dlg, ui.card().classes("w-[440px] max-w-[95vw] max-h-[90vh] overflow-y-auto"):
            with ui.card_section():
                ui.label("确认对账单无误" if is_confirm else "提交对账异议").classes("text-base font-bold")
                ui.label(
                    f"期间：{stmt_data['start_date']} ~ {stmt_data['end_date']} ｜ 期末余额：{_fmt_fen(stmt_data['closing_balance_fen'])}"
                ).classes("text-xs mt-1").style("color:var(--p-muted)")
            with ui.card_section().classes("pt-0"):
                cmt = ui.textarea(
                    label="签认备注（选填）" if is_confirm else "异议说明（必填，系统将自动生成紧急工单通知会计）*",
                    placeholder="请说明哪一笔金额或收付款存在差异..." if not is_confirm else "例如：核对一致，确认无误",
                ).props("outlined dense rows=3").classes("w-full")
            def _do_sign():
                """提交客户对账单电子确认或异议反馈结果（防连点保护）。"""
                if sign_busy["active"]:
                    return
                sign_busy["active"] = True
                sign_btn.disable()
                ok = False
                try:
                    PortalService.confirm_statement(
                        ledger_id=ledger_id,
                        counterparty_id=int(sel_state["cp_id"]),
                        bill_type=sel_state["bill_type"],
                        start_date=stmt_data["start_date"],
                        end_date=stmt_data["end_date"],
                        status=status_mode,
                        user_id=int(puser.get("id") or 0),
                        user_name=puser.get("username") or "",
                        client_comment=(cmt.value or "").strip(),
                    )
                    _toast("已完成电子签认！" if is_confirm else "已提交对账异议并自动通知专属会计", "success")
                    dlg.close()
                    _load_stmt()
                    ok = True
                except Exception as exc:
                    _toast(friendly_error(exc, "提交对账签认"), "error")
                finally:
                    if not ok:
                        sign_busy["active"] = False
                        if not getattr(sign_btn, "is_deleted", False):
                            sign_btn.enable()
            with ui.card_section().classes("row justify-end gap-2 pt-0"):
                ui.button("取消", on_click=dlg.close).props("flat no-caps")
                sign_btn = ui.button(
                    "确认签认" if is_confirm else "提交异议",
                    color="positive" if is_confirm else "negative",
                    on_click=_do_sign,
                ).props("no-caps")
        dlg.open()

    def _load_stmt():
        """按起止日期与应收应付方向加载并渲染客户对账单明细。"""
        stmt_area.clear()
        sel_state["bill_type"] = bt_sel.value or "receivable"
        sel_state["start_date"] = (s_inp.value or "").strip()
        sel_state["end_date"] = (e_inp.value or "").strip()
        try:
            stmt = PortalService.get_statement(
                ledger_id,
                int(sel_state["cp_id"]),
                bill_type=sel_state["bill_type"],
                start_date=sel_state["start_date"],
                end_date=sel_state["end_date"],
            )
        except Exception as exc:
            _toast(friendly_error(exc, "加载往来对账单"), "error")
            return

        with stmt_area:
            with ui.element("div").classes("portal-kpi-grid"):
                for lbl, fen_v in [
                    ("期初余额", stmt["opening_balance_fen"]),
                    ("本期新增", stmt["period_billed_fen"]),
                    ("本期核销", stmt["period_settled_fen"]),
                    ("期末结存", stmt["closing_balance_fen"]),
                ]:
                    with ui.element("div").classes("portal-kpi-card"):
                        ui.label(lbl).classes("text-xs").style("color:var(--p-muted)")
                        ui.label(_fmt_fen(fen_v)).classes("portal-kpi-num mt-1")

            with ui.element("div").classes("portal-card p-4 w-full"):
                with ui.row().classes("w-full items-center justify-between flex-wrap gap-2 mb-3"):
                    ui.label(f"{stmt['counterparty']['name']} · 往来明细").classes("text-sm font-bold")
                    with ui.row().classes("gap-2"):
                        ok_btn = ui.button("确认对账无误", icon="verified", color="positive", on_click=lambda: _open_sign_dialog("confirmed", stmt)).props("dense unelevated no-caps")
                        dis_btn = ui.button("提交异议", icon="report_problem", color="negative", on_click=lambda: _open_sign_dialog("disputed", stmt)).props("dense outline no-caps")
                        if read_only:
                            ok_btn.disable()
                            dis_btn.disable()

                lines = stmt.get("lines") or []
                if not lines:
                    ui.label("该期间无往来发生明细").classes("text-xs py-4 text-center w-full").style("color:var(--p-muted)")
                else:
                    cols = [
                        {"name": "date", "label": "日期", "field": "date", "align": "center"},
                        {"name": "doc_type", "label": "类型", "field": "doc_type", "align": "center"},
                        {"name": "doc_no", "label": "单号", "field": "doc_no", "align": "left"},
                        {"name": "summary", "label": "摘要", "field": "summary", "align": "left"},
                        {"name": "billed", "label": "新增", "field": "billed", "align": "right"},
                        {"name": "settled", "label": "核销", "field": "settled", "align": "right"},
                        {"name": "balance", "label": "结存", "field": "balance", "align": "right"},
                    ]
                    rows = [
                        {
                            "id": f"l-{i}",
                            "date": ln["date"],
                            "doc_type": ln["doc_type"],
                            "doc_no": ln["doc_no"],
                            "summary": ln.get("summary") or "—",
                            "billed": _fmt_fen(ln["billed_fen"]) if ln.get("billed_fen") else "—",
                            "settled": _fmt_fen(ln["settled_fen"]) if ln.get("settled_fen") else "—",
                            "balance": _fmt_fen(ln["balance_fen"]),
                        }
                        for i, ln in enumerate(lines, 1)
                    ]
                    ui.table(columns=cols, rows=rows, row_key="id").classes("w-full text-xs").props("flat bordered dense")

            confs = stmt.get("confirmations") or []
            if confs:
                with ui.element("div").classes("portal-card p-4 w-full"):
                    ui.label("电子签认记录").classes("text-sm font-bold mb-2")
                    for cf in confs[:8]:
                        is_ok = cf["status"] == "confirmed"
                        with ui.row().classes("w-full items-center justify-between py-1.5 border-b text-xs").style("border-color:var(--p-border)"):
                            with ui.column().classes("gap-0"):
                                ui.label(f"{cf['start_date']} ~ {cf['end_date']} ｜ 期末 {_fmt_fen(cf['closing_balance_fen'])}").classes("font-medium")
                                if cf.get("client_comment"):
                                    ui.label(f"备注：{cf['client_comment']}").style("color:var(--p-muted)")
                            with ui.row().classes("items-center gap-2"):
                                ui.badge("已确认" if is_ok else "有异议", color="positive" if is_ok else "negative")
                                ui.label(str(cf.get("confirmed_at") or "")[:16]).style("color:var(--p-muted)")

    q_btn.on_click(_load_stmt)
    bt_sel.on_value_change(lambda _e: _load_stmt())
    _load_stmt()


# ═══════════════════════════════════════
#  Tab 4: 专属会计工单与对话
# ═══════════════════════════════════════

def _render_tickets_tab(ledger_id: int, cp_id, puser: dict, *, read_only: bool = False):
    """渲染客户门户专属会计在线沟通工单页签（内嵌预览时严格只读禁写）。"""
    selected_state = {"ticket_id": None}

    with ui.row().classes("w-full items-center justify-between mb-1"):
        ui.label("专属会计在线沟通工单").classes("text-sm font-bold")
        new_tk_btn = ui.button("发起新咨询", icon="add", color="primary", on_click=lambda: _open_new_ticket()).props("dense unelevated no-caps")
        if read_only:
            new_tk_btn.disable()

    list_and_chat = ui.column().classes("w-full gap-3")

    def _open_new_ticket():
        """弹出新建客户咨询或异议沟通工单对话框（含只读预览拦截与防连点锁）。"""
        if read_only:
            _toast("预览模式仅支持浏览，不支持发起新工单", "info")
            return
        dlg = ui.dialog()
        tk_busy = {"active": False}
        with dlg, ui.card().classes("w-[480px] max-w-[95vw] max-h-[90vh] overflow-y-auto"):
            with ui.card_section():
                ui.label("发起咨询工单").classes("text-base font-bold")
            with ui.card_section().classes("gap-2.5 pt-0"):
                title_inp = ui.input("咨询主题 *", placeholder="例如：请问11月专票抵扣情况？").props("outlined dense").classes("w-full")
                with ui.row().classes("w-full gap-2 flex-wrap"):
                    cat_sel = ui.select(options=_TICKET_CAT_LABELS, value="general", label="问题类型").props("outlined dense").classes("flex-1 min-w-[150px]")
                    prio_sel = ui.select(options={"normal": "普通", "urgent": "加急"}, value="normal", label="紧急度").props("outlined dense").classes("w-32 flex-1 min-w-[110px]")
                body_inp = ui.textarea("详细描述 *", placeholder="请描述您的问题，专属会计将尽快回复...").props("outlined dense rows=4").classes("w-full")

            def _submit():
                """提交新建客户协同工单并刷新工单列表（防连点保护）。"""
                if tk_busy["active"]:
                    return
                tk_busy["active"] = True
                submit_btn.disable()
                ok = False
                try:
                    tk = PortalService.create_ticket(
                        ledger_id=ledger_id,
                        title=(title_inp.value or "").strip(),
                        body=(body_inp.value or "").strip(),
                        created_by=puser.get("id"),
                        created_by_name=puser.get("username") or "",
                        sender_role=puser.get("role") or "client_portal",
                        counterparty_id=cp_id,
                        category=cat_sel.value or "general",
                        priority=prio_sel.value or "normal",
                    )
                    selected_state["ticket_id"] = tk["id"]
                    _toast(f"工单 {tk['ticket_no']} 已创建", "success")
                    dlg.close()
                    _render_body()
                    ok = True
                except Exception as exc:
                    _toast(friendly_error(exc, "提交咨询工单"), "error")
                finally:
                    if not ok:
                        tk_busy["active"] = False
                        if not getattr(submit_btn, "is_deleted", False):
                            submit_btn.enable()

            with ui.card_section().classes("row justify-end gap-2 pt-0"):
                ui.button("取消", on_click=dlg.close).props("flat no-caps")
                submit_btn = ui.button("提交工单", color="primary", on_click=_submit).props("no-caps")
        dlg.open()

    def _render_body():
        """加载并渲染工单列表及当前选中工单的聊天对话区。"""
        list_and_chat.clear()
        tickets = PortalService.list_tickets(ledger_id, counterparty_id=cp_id, limit=50) or []
        if tickets and selected_state["ticket_id"] is None:
            selected_state["ticket_id"] = tickets[0]["id"]

        with list_and_chat:
            if not tickets:
                with ui.element("div").classes("portal-card p-6 text-center w-full"):
                    ui.label("暂无沟通工单，点击右上角「+ 发起新咨询」联系专属会计。").classes("text-xs").style("color:var(--p-muted)")
                return

            # 工单列表
            with ui.element("div").classes("portal-card p-3 w-full"):
                for tk in tickets:
                    st_lbl, st_col = _TICKET_STATUS_META.get(tk["status"], ("处理中", "blue"))
                    is_sel = tk["id"] == selected_state["ticket_id"]
                    bg = "background:#FDF2F4; border-left:3px solid #C8102E;" if is_sel else "border-bottom:1px solid #F1F5F9;"
                    with ui.row().classes("w-full items-center justify-between p-2 rounded cursor-pointer gap-2").style(bg).on(
                        "click", lambda _e, tid=tk["id"]: (selected_state.__setitem__("ticket_id", tid), _render_body())
                    ):
                        with ui.column().classes("gap-0 min-w-0 flex-1"):
                            with ui.row().classes("items-center gap-1.5"):
                                ui.label(tk["ticket_no"]).classes("text-[11px] font-mono").style("color:var(--p-muted)")
                                if tk.get("priority") == "urgent":
                                    ui.badge("加急", color="negative")
                                ui.label(tk["title"]).classes("text-sm font-semibold")
                            ui.label(tk.get("last_message") or "").classes("text-xs truncate").style("color:var(--p-muted)")
                        ui.badge(st_lbl, color=st_col)

            # 对话详情区
            if selected_state["ticket_id"]:
                detail = PortalService.get_ticket_detail(
                    ledger_id, selected_state["ticket_id"], counterparty_id=cp_id, viewer_role=puser.get("role")
                )
                if detail:
                    st_lbl, st_col = _TICKET_STATUS_META.get(detail["status"], ("处理中", "blue"))
                    with ui.element("div").classes("portal-card p-4 w-full"):
                        with ui.row().classes("w-full items-center justify-between mb-3 flex-wrap gap-2"):
                            with ui.column().classes("gap-0"):
                                ui.label(f"{detail['ticket_no']} · {detail['title']}").classes("text-sm font-bold")
                                ui.label(f"分类：{_TICKET_CAT_LABELS.get(detail['category'], detail['category'])} ｜ 创建时间：{detail.get('created_at') or '—'}").classes("text-[11px]").style("color:var(--p-muted)")
                            with ui.row().classes("items-center gap-2"):
                                ui.badge(st_lbl, color=st_col)
                                if detail["status"] not in ("resolved", "closed") and not read_only:
                                    res_busy = {"active": False}
                                    def _mark_resolved(tid=detail["id"]):
                                        """将当前选中工单标记为已解决并刷新对话界面（防连点保护）。"""
                                        if res_busy["active"]:
                                            return
                                        res_busy["active"] = True
                                        try:
                                            PortalService.update_ticket_status(ledger_id, tid, "resolved", counterparty_id=cp_id)
                                            _toast("工单已标记为已解决", "success")
                                            _render_body()
                                        except Exception as exc:
                                            res_busy["active"] = False
                                            _toast(friendly_error(exc, "更新工单状态"), "error")
                                    ui.button("标记已解决", on_click=_mark_resolved).props("flat dense no-caps size=sm color=positive")

                        with ui.column().classes("w-full gap-2.5 mb-3"):
                            for m in detail.get("messages") or []:
                                is_client = m.get("sender_role") == "client_portal"
                                cls = "portal-msg-client" if is_client else "portal-msg-staff"
                                role_tag = "客户" if is_client else "专属会计"
                                with ui.element("div").classes(cls):
                                    ui.label(f"{m.get('sender_name') or role_tag}（{role_tag}） · {str(m.get('created_at') or '')[:16]}").classes("text-[11px] font-medium mb-1").style("color:var(--p-muted)")
                                    ui.label(m["body"]).classes("text-sm whitespace-pre-wrap")
                                    if m.get("attachment_path"):
                                        att_lbl = m.get("attachment_name") or "查看附件"
                                        ui.link(
                                            f"📎 {att_lbl}",
                                            f"/api/v1/portal/messages/{m['id']}/attachment",
                                            new_tab=True,
                                        ).classes("text-xs text-primary font-medium mt-1 inline-block")

                        if detail["status"] != "closed" and not read_only:
                            reply_busy = {"active": False}
                            with ui.column().classes("w-full gap-2"):
                                with ui.row().classes("w-full items-end gap-2 flex-wrap"):
                                    reply_inp = ui.input(placeholder="输入补充说明或回复...").props("outlined dense").classes("flex-1 min-w-[180px]")
                                    def _send_reply(tid=detail["id"]):
                                        """在当前工单对话中发送客户文字回复消息（含防连点保护）。"""
                                        if reply_busy["active"]:
                                            return
                                        txt = (reply_inp.value or "").strip()
                                        if not txt:
                                            return
                                        reply_busy["active"] = True
                                        try:
                                            PortalService.post_message(
                                                ledger_id=ledger_id,
                                                ticket_id=tid,
                                                body=txt,
                                                sender_id=puser.get("id"),
                                                sender_name=puser.get("username") or "",
                                                sender_role=puser.get("role") or "client_portal",
                                                counterparty_id=cp_id,
                                            )
                                            _render_body()
                                        except Exception as exc:
                                            reply_busy["active"] = False
                                            _toast(friendly_error(exc, "发送工单回复"), "error")
                                    reply_inp.on("keydown.enter", _send_reply)
                                    ui.button("发送", color="primary", icon="send", on_click=_send_reply).props("dense unelevated no-caps")

                                async def _upload_msg_file(event, tid=detail["id"]):
                                    """异步上传客户工单沟通附件并追加到当前对话流（含防连点与销毁守卫）。"""
                                    if reply_busy["active"]:
                                        return
                                    reply_busy["active"] = True
                                    try:
                                        fobj = getattr(event, "file", None)
                                        if fobj is not None:
                                            fname = fobj.name
                                            raw = await fobj.read()
                                        else:
                                            fname = getattr(event, "name", "attachment.pdf")
                                            raw = event.content.read()
                                        if getattr(list_and_chat, "is_deleted", False):
                                            return
                                        PortalService.post_message_with_attachment(
                                            ledger_id=ledger_id,
                                            ticket_id=tid,
                                            body=(reply_inp.value or "").strip(),
                                            sender_id=puser.get("id"),
                                            sender_name=puser.get("username") or "",
                                            sender_role=puser.get("role") or "client_portal",
                                            counterparty_id=cp_id,
                                            file_name=fname,
                                            file_bytes=raw,
                                        )
                                        if getattr(list_and_chat, "is_deleted", False):
                                            return
                                        _toast(f"附件「{fname}」已发送", "success")
                                        _render_body()
                                    except Exception as exc:
                                        if not getattr(list_and_chat, "is_deleted", False):
                                            _toast(friendly_error(exc, "上传工单附件"), "error")
                                    finally:
                                        reply_busy["active"] = False

                                ui.upload(
                                    label="直接发送图片 / PDF / 表格附件（≤10MB）",
                                    auto_upload=True,
                                    on_upload=_upload_msg_file,
                                ).props("accept=.jpg,.jpeg,.png,.webp,.pdf,.xlsx,.xls,.csv flat bordered dense").classes("w-full")

    _render_body()
