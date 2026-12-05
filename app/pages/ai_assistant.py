"""AI 财务副驾驶 — 12 项本地账务工具、离线/混合大模型融合、多格式票据与文档识别、互动凭证草稿卡片与 Hybrid RAG 知识库。"""
import asyncio
from collections import OrderedDict
import html as html_mod
import inspect
import json
import os
from pathlib import Path

from nicegui import ui

from app.components.state import state
from app.components import ui_helpers as _ui_helpers
from app.components.ui_components import SectionHeader
from app.components.ui_helpers import navigate, show_toast, drill_down_to_voucher
from app.repository.ai_repository import (
    invalidate_learned_memory,
    learn_from_posted_vouchers,
)
from app.services import AuthService, LedgerService, knowledge_service, llm_service
from app.services.ai_copilot_service import copilot_service
from app.utils.error_messages import friendly_error

# ── 对话历史本地持久化（按用户 + 账套双维度隔离，有界 LRU 防跨账号串话与内存膨胀） ──
_DEFAULT_HISTORY_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "chat_history"
_MAX_CHAT_CACHE_SIZE = 64
_chat_cache: "OrderedDict[tuple, list[dict]]" = OrderedDict()


def _current_chat_uid() -> str:
    """获取当前登录用户隔离键，未登录时回落匿名隔离槽。"""
    u = state.current_user if isinstance(state.current_user, dict) else None
    if u and u.get("id") is not None:
        return f"u{int(u['id'])}"
    return "anon"


def clear_user_chat_cache(user_id=None) -> int:
    """清理指定用户（或全部用户）在进程内的 AI 对话内存缓存，供登出与切换账号调用。"""
    removed = 0
    if user_id is None:
        removed = len(_chat_cache)
        _chat_cache.clear()
        return removed
    target_uid = f"u{int(user_id)}" if str(user_id).isdigit() else str(user_id)
    for k in list(_chat_cache.keys()):
        if len(k) >= 2 and k[1] == target_uid:
            _chat_cache.pop(k, None)
            removed += 1
    return removed


def _resolve_ai_ledger_id():
    """角色安全地解析 AI 副驾驶当前账套 ID。"""
    resolver = getattr(_ui_helpers, "resolve_active_ledger_id", None)
    if callable(resolver):
        return resolver()
    user = state.current_user if isinstance(state.current_user, dict) else None
    if user and user.get("role") != "admin":
        user_lid = user.get("ledger_id")
        state.selected_ledger_id = int(user_lid) if user_lid is not None else None
        return state.selected_ledger_id
    if not state.selected_ledger_id:
        ledgers = LedgerService.get_all()
        if ledgers:
            state.selected_ledger_id = ledgers[0]["id"]
    return state.selected_ledger_id


def _get_history_dir() -> Path:
    """解析当前 AI 对话历史存储目录（优先读取 NIVO_CHAT_HISTORY_DIR 环境变量实现测试隔离）。"""
    env_dir = (os.getenv("NIVO_CHAT_HISTORY_DIR") or "").strip()
    return Path(env_dir) if env_dir else _DEFAULT_HISTORY_DIR


def _get_history(lid, uid: str | None = None) -> list[dict]:
    """获取当前登录用户在指定账套下的 AI 对话历史缓存列表（有界 LRU）。"""
    safe_uid = uid or _current_chat_uid()
    key = (str(_get_history_dir()), safe_uid, lid or "default")
    if key in _chat_cache:
        _chat_cache.move_to_end(key)
        return _chat_cache[key]
    _chat_cache[key] = _load_history(lid or "default", safe_uid)
    while len(_chat_cache) > _MAX_CHAT_CACHE_SIZE:
        _chat_cache.popitem(last=False)
    return _chat_cache[key]


def _load_history(lid, uid: str | None = None) -> list[dict]:
    """从按用户与账套隔离的本地文件加载最近 AI 对话历史记录。"""
    hist_dir = _get_history_dir()
    safe_uid = uid or _current_chat_uid()
    try:
        hist_dir.mkdir(parents=True, exist_ok=True)
    except Exception:
        return []
    fpath = hist_dir / f"chat_{safe_uid}_{lid}.json"
    if fpath.exists():
        try:
            data = json.loads(fpath.read_text(encoding="utf-8"))
            return data[-40:] if isinstance(data, list) else []
        except Exception:
            pass
    return []


def _sanitize_history_item(item: dict) -> dict:
    """清理单条历史消息中的大体积载荷以保持本地持久化文件精简。"""
    cleaned = {
        "role": item.get("role", "assistant"),
        "content": str(item.get("content") or ""),
    }
    if item.get("tools_used"):
        cleaned["tools_used"] = list(item["tools_used"])
    if item.get("mode"):
        cleaned["mode"] = str(item["mode"])
    if item.get("elapsed_ms") is not None:
        cleaned["elapsed_ms"] = float(item.get("elapsed_ms") or 0.0)
    if item.get("citations"):
        cleaned["citations"] = list(item["citations"])[:8]
    if item.get("action_cards"):
        slim_cards = []
        for c in item["action_cards"]:
            if not isinstance(c, dict):
                continue
            cc = dict(c)
            cc.pop("invoice_payload", None)
            if cc.get("type") == "bank_statement_table" and isinstance(cc.get("rows"), list):
                cc["rows"] = cc["rows"][:25]
            slim_cards.append(cc)
        cleaned["action_cards"] = slim_cards
    return cleaned


def _save_history(lid, history: list[dict], uid: str | None = None):
    """将当前用户在指定账套下最近的 AI 对话历史持久化到本地 JSON 文件。"""
    hist_dir = _get_history_dir()
    safe_uid = uid or _current_chat_uid()
    try:
        hist_dir.mkdir(parents=True, exist_ok=True)
        fpath = hist_dir / f"chat_{safe_uid}_{lid}.json"
        payload = [_sanitize_history_item(m) for m in (history or [])[-40:]]
        fpath.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    except Exception:
        pass


def _safe_navigate_delayed(page_key: str, subtab: str | None = None):
    """通过短延时定时器安全跳转页面，避免在回调销毁当前节点槽位时触发 NiceGUI 异常。"""
    def _go():
        """在短延时回调中安全执行路由跳转。"""
        if subtab is not None:
            try:
                navigate(page_key, subtab=subtab)
                return
            except TypeError:
                pass
        navigate(page_key)
    ui.timer(0.05, _go, once=True)


def _safe_drill_voucher_delayed(voucher_no: str):
    """通过短延时安全钻取至凭证中心列表查看目标凭证，避免落入无返回孤立详情页。"""
    ui.timer(0.05, lambda v=voucher_no: drill_down_to_voucher(v), once=True)


def _scroll_bottom():
    """通过 ES5 兼容脚本将对话消息区平滑滚动到底部。"""
    ui.run_javascript("var _el=document.querySelector('.chat-messages');if(_el){_el.scrollTop=_el.scrollHeight;}")


def _scroll_back_to_chat_if_stacked():
    """在竖屏/窄屏堆叠布局下触发工具区快捷指令后自动平滑滚回顶部对话区。"""
    ui.run_javascript(
        "if ((window.innerWidth || 1280) <= 900) {"
        "  var _c = document.querySelector('.ai-chat-col');"
        "  if (_c && _c.scrollIntoView) { _c.scrollIntoView({behavior:'smooth', block:'start'}); }"
        "}"
    )


def _format_seal_meta(seal_info: dict | None) -> tuple[str, str, str] | None:
    """将红章核验字典转换为前端展示文案、样式修饰类与 Material 图标名。"""
    if not isinstance(seal_info, dict):
        return None
    st = str(seal_info.get("seal_status") or "").strip().lower()
    if st == "verified":
        return ("印章已核验", "seal-badge--ok", "verified")
    if st == "mismatch":
        return ("印章销方不符", "seal-badge--err", "gpp_bad")
    if st == "missing":
        return ("未检测到发票章", "seal-badge--warn", "report_problem")
    if st == "unreadable":
        return ("印章模糊待核验", "seal-badge--warn", "help_outline")
    if seal_info.get("has_seal") and seal_info.get("seal_verified") is True:
        return ("印章已核验", "seal-badge--ok", "verified")
    if seal_info.get("has_seal"):
        return ("已检测到红章", "seal-badge--ok", "verified")
    return None


def _format_fewshot_label(rec: dict | None) -> str:
    """将 Few-Shot 科目推荐结果格式化为简洁来源徽章文案。"""
    if not isinstance(rec, dict) or not rec:
        return ""
    src = str(rec.get("match_source") or "").strip().lower()
    cnt = int(rec.get("match_count") or 0)
    reason = str(rec.get("reason") or "").strip()
    if src == "history_few_shot":
        return f"历史凭证学习 {cnt} 次" if cnt > 0 else (reason or "历史凭证学习推荐")
    if src == "rule":
        return f"账套规则匹配 {cnt} 次" if cnt > 0 else (reason or "账套规则匹配")
    return reason[:36] if reason else ""


def _format_fusion_label(source: str | None) -> tuple[str, str] | None:
    """将 OCR 置信度门控来源标识格式化为徽章文案与 Material 图标名。"""
    src = str(source or "").strip().lower()
    if src == "ppocr_vlm_fusion":
        return ("PP-OCR + VLM 融合", "hub")
    if src == "offline_ppocr":
        return ("离线 PP-OCR", "memory")
    if src == "vlm_only":
        return ("VLM 视觉识别", "visibility")
    if src == "native_structured":
        return ("数电原件直解析", "code")
    return None


def _render_citation_chips(citations: list[dict]):
    """渲染知识库与文档问答的可溯源引用标签芯片组。"""
    valid = [c for c in (citations or []) if isinstance(c, dict) and (c.get("citation") or c.get("title"))]
    if not valid:
        return
    with ui.element("div").classes("ai-source-chips"):
        for cite in valid[:6]:
            lbl = str(cite.get("citation") or f"[来源: {cite.get('title', '知识库')} · 第{cite.get('page', 1)}页]")
            with ui.element("span").classes("ai-citation-chip"):
                ui.icon("menu_book", size="13px")
                ui.label(lbl)


def _call_copilot(fn, *args, actor=None, **kwargs):
    """兼容透传当前登录 actor 调用 AI 副驾驶服务方法，保障后端 RBAC 强制生效。"""
    call_kwargs = dict(kwargs)
    if actor is not None:
        try:
            sig = inspect.signature(fn)
            if "actor" in sig.parameters:
                call_kwargs["actor"] = actor
        except Exception:
            pass
    return fn(*args, **call_kwargs)


def _ai_can_write_voucher(lid) -> bool:
    """判断当前登录角色在指定账套下是否具备通过 AI 生成并保存草稿凭证的权限。"""
    return AuthService.check_permission(state.current_user, "ai_write_voucher", ledger_id=lid)


def _ai_can_manage_kb(lid) -> bool:
    """判断当前登录角色在指定账套下是否具备上传与删除企业知识库文档的权限。"""
    return (
        AuthService.check_permission(state.current_user, "manage_ai_rules", ledger_id=lid)
        or AuthService.check_permission(state.current_user, "ai_write_voucher", ledger_id=lid)
    )


def _render_voucher_draft_card(card: dict, lid: int, history: list[dict]):
    """渲染可交互凭证草稿卡片：展示日期、借贷分录、红章/Few-Shot 徽章，按 RBAC 角色控制保存草稿与跳转权限。"""
    entries = list(card.get("entries") or [])
    total_dr = float(card.get("total_debit") or 0.0)
    total_cr = float(card.get("total_credit") or 0.0)
    balanced = bool(card.get("balanced"))
    can_write = _ai_can_write_voucher(lid)
    seal_info = card.get("seal_info") or {}
    seal_meta = _format_seal_meta(seal_info)
    fewshot_lbl = _format_fewshot_label(card.get("account_recommendation"))
    fusion_meta = _format_fusion_label(card.get("ocr_fusion_source"))
    saved_state = {"vno": str(card.get("_saved_voucher_no") or "")}

    with ui.element("div").classes("ai-action-card ai-voucher-card"):
        with ui.element("div").classes("ai-action-card__header"):
            with ui.row().classes("items-center gap-1.5 flex-wrap"):
                ui.icon("receipt_long", color="primary", size="18px")
                ui.label(str(card.get("title") or "智能凭证草稿")).classes("text-xs font-bold")
            with ui.row().classes("items-center gap-1.5 flex-wrap ai-badge-row"):
                ui.badge("借贷平衡" if balanced else "待补平衡", color="positive" if balanced else "warning")
                if fusion_meta:
                    with ui.element("span").classes("fusion-badge"):
                        ui.icon(fusion_meta[1], size="12px")
                        ui.label(fusion_meta[0])
                if seal_meta:
                    with ui.element("span").classes(f"seal-badge {seal_meta[1]}"):
                        ui.icon(seal_meta[2], size="12px")
                        ui.label(seal_meta[0])
                if fewshot_lbl:
                    with ui.element("span").classes("fewshot-badge"):
                        ui.icon("auto_fix_high", size="12px")
                        ui.label(fewshot_lbl)

        with ui.element("div").classes("ai-action-card__body"):
            seal_warn = str(seal_info.get("seal_warning") or "").strip() if isinstance(seal_info, dict) else ""
            if seal_warn:
                is_err = str(seal_info.get("seal_status") or "").lower() == "mismatch"
                with ui.row().classes("items-center gap-1.5 w-full"):
                    ui.icon("gpp_bad" if is_err else "report_problem", color="negative" if is_err else "amber-9", size="15px")
                    ui.label(seal_warn).classes("text-xs text-negative" if is_err else "text-xs text-amber-10")

            with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                ro_prop = " readonly" if not can_write else ""
                ui.input(
                    label="凭证日期",
                    value=str(card.get("date") or ""),
                    on_change=lambda e, c=card: c.__setitem__("date", (e.value or "").strip()),
                ).props(f"type=date outlined dense{ro_prop}").classes("w-40 min-w-[148px]")
                ui.input(
                    label="凭证摘要",
                    value=str(card.get("description") or ""),
                    on_change=lambda e, c=card: c.__setitem__("description", (e.value or "").strip()),
                ).props(f"outlined dense{ro_prop}").classes("flex-1 min-w-[180px]")

            if entries:
                rows_html = []
                for ent in entries:
                    code = html_mod.escape(str(ent.get("account_code") or ""))
                    name = html_mod.escape(str(ent.get("account_name") or ""))
                    summ = html_mod.escape(str(ent.get("summary") or ""))
                    dr = float(ent.get("debit") or 0.0)
                    cr = float(ent.get("credit") or 0.0)
                    dr_s = f"¥{dr:,.2f}" if dr > 0 else "—"
                    cr_s = f"¥{cr:,.2f}" if cr > 0 else "—"
                    rows_html.append(
                        f"<tr><td>{code} {name}</td><td>{summ}</td>"
                        f"<td class='num'>{dr_s}</td><td class='num'>{cr_s}</td></tr>"
                    )
                rows_html.append(
                    f"<tr style='font-weight:700;background:#F8FAFC;'><td colspan='2'>合计</td>"
                    f"<td class='num'>¥{total_dr:,.2f}</td><td class='num'>¥{total_cr:,.2f}</td></tr>"
                )
                table_html = (
                    "<div class='ai-table-scroll ai-voucher-table-wrap'>"
                    "<table class='ai-voucher-table'>"
                    "<thead><tr><th>会计科目</th><th>摘要</th><th class='num'>借方金额</th><th class='num'>贷方金额</th></tr></thead>"
                    f"<tbody>{''.join(rows_html)}</tbody>"
                    "</table></div>"
                )
                ui.html(table_html, sanitize=False).classes("w-full")
            else:
                ui.label("请补充金额信息后重新生成借贷分录。").classes("text-xs").style("color:var(--c-text-muted)")

            saved_banner = ui.row().classes("w-full items-center justify-between flex-wrap gap-2")

            def _render_saved_banner():
                """刷新凭证草稿卡片的已保存凭证号跳转提示条。"""
                saved_banner.clear()
                if not saved_state["vno"]:
                    return
                vno_val = saved_state["vno"]
                with saved_banner:
                    with ui.row().classes("items-center gap-1.5"):
                        ui.icon("check_circle", color="positive", size="16px")
                        ui.label(f"已保存草稿凭证：{vno_val}").classes("text-xs font-bold text-teal-8")

                    def _jump_voucher(target_vno=vno_val):
                        """安全钻取至凭证中心列表查看刚保存的草稿凭证。"""
                        _safe_drill_voucher_delayed(target_vno)

                    ui.button(f"查看凭证 {vno_val}", icon="open_in_new", color="teal-8", on_click=_jump_voucher).props(
                        "flat dense no-caps size=sm"
                    )

            _render_saved_banner()

        with ui.element("div").classes("ai-action-card__footer"):
            if not can_write:
                with ui.row().classes("items-center gap-1.5"):
                    ui.icon("visibility", size="15px", color="blue-grey-6")
                    ui.label("只读分析模式 · 如需生成记账凭证请由会计或财务主管操作").classes("text-xs").style(
                        "color:var(--c-text-secondary)"
                    )
                return

            def _go_edit():
                """已保存时钻取查看凭证；未保存时将当前 AI 草稿分录带入凭证录入页预填编辑。"""
                if saved_state["vno"]:
                    _safe_drill_voucher_delayed(saved_state["vno"])
                else:
                    state._pending_ai_voucher_draft = {
                        "date": str(card.get("date") or "").strip(),
                        "description": str(card.get("description") or "").strip(),
                        "entries": [dict(e) for e in entries if isinstance(e, dict)],
                    }
                    _safe_navigate_delayed("journal", subtab="entry")

            ui.button("去凭证页编辑", icon="edit_note", color="secondary", on_click=_go_edit).props("outline dense no-caps")

            save_btn = ui.button(
                "已保存草稿" if saved_state["vno"] else "保存为草稿凭证",
                icon="check_circle" if saved_state["vno"] else "save",
                color="positive" if saved_state["vno"] else "primary",
            ).props("unelevated dense no-caps")
            if saved_state["vno"] or not balanced:
                save_btn.disable()

            save_busy = {"active": False}

            async def _save_draft():
                """异步调用副驾驶服务将当前互动凭证卡片保存为账套草稿凭证（含单飞防连点与账套代数校验）。"""
                if saved_state["vno"] or save_busy["active"]:
                    return
                if not _ai_can_write_voucher(lid):
                    show_toast("当前角色为只读分析模式，禁止保存草稿凭证", "warning")
                    return
                save_busy["active"] = True
                snap_gen = getattr(state, "nav_generation", 0)
                snap_uid = _current_chat_uid()
                actor_snap = state.current_user
                save_btn.disable()
                save_btn.props("loading")
                saved_ok = False
                try:
                    op_uid = (actor_snap or {}).get("id")
                    res = await asyncio.to_thread(
                        _call_copilot,
                        copilot_service.save_draft_voucher_from_card,
                        lid,
                        dict(card),
                        user_id=op_uid,
                        actor=actor_snap,
                    )
                    if (
                        getattr(save_btn, "is_deleted", False)
                        or state.selected_ledger_id != lid
                        or getattr(state, "nav_generation", 0) != snap_gen
                    ):
                        return
                    vno = str(res.get("voucher_no") or "")
                    saved_state["vno"] = vno
                    card["_saved_voucher_no"] = vno
                    state._dashboard_cache = None
                    _save_history(lid, history, uid=snap_uid)
                    save_btn.props(remove="loading")
                    save_btn.text = f"已保存 {vno}"
                    save_btn.props("icon=check_circle color=positive")
                    save_btn.disable()
                    _render_saved_banner()
                    show_toast(f"草稿凭证 {vno} 保存成功，可点击卡片内链接直达查看", "success")
                    saved_ok = True
                except Exception as exc:
                    if not getattr(save_btn, "is_deleted", False):
                        save_btn.props(remove="loading")
                        show_toast(friendly_error(exc, "保存草稿凭证"), "error")
                finally:
                    if not saved_ok:
                        save_busy["active"] = False
                        if not getattr(save_btn, "is_deleted", False) and not saved_state["vno"] and balanced:
                            save_btn.enable()

            save_btn.on_click(_save_draft)


def _render_risk_report_card(card: dict):
    """渲染 12 项财务深度体检结果互动卡片。"""
    score = int(card.get("risk_score") or 100)
    rules_checked = int(card.get("rules_checked") or 12)
    anomalies = list(card.get("anomalies") or [])
    score_col = "positive" if score >= 85 else ("warning" if score >= 60 else "negative")
    sev_meta = {
        "high": ("高危", "negative"),
        "medium": ("中危", "warning"),
        "low": ("提示", "blue-7"),
    }

    with ui.element("div").classes("ai-action-card"):
        with ui.element("div").classes("ai-action-card__header"):
            with ui.row().classes("items-center gap-1.5"):
                ui.icon("shield", color="primary", size="18px")
                ui.label(str(card.get("title") or "财务深度体检报告")).classes("text-xs font-bold")
            with ui.row().classes("items-center gap-1.5 flex-wrap"):
                ui.badge(f"健康分 {score}/100", color=score_col)
                ui.badge(f"已查 {rules_checked} 项规则", color="grey-7").props("outline")
                if card.get("high_risk_count"):
                    ui.badge(f"高危 {card['high_risk_count']}", color="negative")
                if card.get("medium_risk_count"):
                    ui.badge(f"中危 {card['medium_risk_count']}", color="warning")

        with ui.element("div").classes("ai-action-card__body"):
            if not anomalies:
                with ui.row().classes("items-center gap-1.5"):
                    ui.icon("verified", color="positive", size="18px")
                    ui.label(f"全部 {rules_checked} 项财税与内控规则检查正常，未发现显著异常风险。").classes("text-xs text-teal-8 font-medium")
            else:
                for item in anomalies[:12]:
                    sev_lbl, sev_col = sev_meta.get(str(item.get("severity") or "low"), ("提示", "blue-7"))
                    with ui.element("div").classes("p-2 rounded").style("border:1px solid var(--c-border-light);background:#FFFFFF;"):
                        with ui.row().classes("items-center justify-between gap-2 flex-wrap"):
                            with ui.row().classes("items-center gap-1.5"):
                                ui.badge(sev_lbl, color=sev_col)
                                ui.label(str(item.get("title") or "风险提示")).classes("text-xs font-bold")
                            if item.get("metric_value") is not None and str(item.get("metric_value")) != "":
                                ui.label(str(item["metric_value"])).classes("text-xs font-mono font-semibold").style("color:var(--c-text-secondary)")
                        if item.get("detail"):
                            ui.label(str(item["detail"])).classes("text-xs mt-1").style("color:var(--c-text-primary)")
                        if item.get("suggestion"):
                            ui.label(f"建议：{item['suggestion']}").classes("text-xs mt-0.5").style("color:var(--c-text-secondary)")


def _render_report_snapshot_card(card: dict):
    """渲染财务报表与账务工具快照指标卡片。"""
    metrics = list(card.get("metrics") or [])
    rows = list(card.get("rows") or [])
    tone_color = {
        "good": "var(--c-success, #0F766E)",
        "warn": "var(--c-warning, #B45309)",
        "danger": "var(--c-danger, #C8102E)",
        "default": "var(--c-text-primary, #121721)",
    }

    with ui.element("div").classes("ai-action-card"):
        with ui.element("div").classes("ai-action-card__header"):
            with ui.row().classes("items-center gap-1.5"):
                ui.icon("assessment", color="primary", size="18px")
                ui.label(str(card.get("title") or "财务数据快照")).classes("text-xs font-bold")
            if card.get("period"):
                ui.badge(str(card["period"]), color="grey-7").props("outline")

        with ui.element("div").classes("ai-action-card__body"):
            if metrics:
                with ui.row().classes("w-full gap-2 flex-wrap"):
                    for m in metrics[:8]:
                        t_col = tone_color.get(str(m.get("tone") or "default"), tone_color["default"])
                        with ui.element("div").classes("px-2.5 py-2 rounded flex-1 min-w-[118px]").style(
                            "border:1px solid var(--c-border-light);background:var(--c-ai-card-subtle,#F8FAFC);"
                        ):
                            ui.label(str(m.get("label") or "")).classes("text-[11px]").style("color:var(--c-text-secondary)")
                            ui.label(str(m.get("value") or "—")).classes("text-sm font-bold tabular-nums mt-0.5").style(f"color:{t_col}")

            if rows and isinstance(rows[0], dict):
                keys = list(rows[0].keys())[:5]
                ths = "".join(f"<th>{html_mod.escape(str(k))}</th>" for k in keys)
                trs = []
                for r in rows[:8]:
                    tds = "".join(f"<td>{html_mod.escape(str(r.get(k, '')))}</td>" for k in keys)
                    trs.append(f"<tr>{tds}</tr>")
                ui.html(
                    "<div class='ai-table-scroll'>"
                    "<table class='ai-voucher-table'>"
                    f"<thead><tr>{ths}</tr></thead><tbody>{''.join(trs)}</tbody></table></div>",
                    sanitize=False,
                ).classes("w-full")


def _render_kb_citations_card(card: dict):
    """渲染知识库与文档检索溯源引用卡片。"""
    cites = list(card.get("citations") or [])
    if not cites:
        return
    with ui.element("div").classes("ai-action-card"):
        with ui.element("div").classes("ai-action-card__header"):
            with ui.row().classes("items-center gap-1.5"):
                ui.icon("menu_book", color="primary", size="18px")
                ui.label(str(card.get("title") or "知识库溯源引用")).classes("text-xs font-bold")
        with ui.element("div").classes("ai-action-card__body"):
            _render_citation_chips(cites)
            for c in cites[:4]:
                snippet = str(c.get("snippet") or "").strip()
                if snippet:
                    ui.label(f"{c.get('citation', '')}：{snippet[:140]}").classes("text-xs").style("color:var(--c-text-secondary)")


def _render_bank_statement_card(card: dict):
    """渲染对话上传的扫描版银行流水识别预览卡片与快捷跳转导入按钮。"""
    rows = list(card.get("rows") or [])
    conf_pct = int(round(float(card.get("confidence") or 0.0) * 100))

    with ui.element("div").classes("ai-action-card"):
        with ui.element("div").classes("ai-action-card__header"):
            with ui.row().classes("items-center gap-1.5 flex-wrap"):
                ui.icon("account_balance", color="primary", size="18px")
                ui.label(str(card.get("title") or "扫描银行流水识别")).classes("text-xs font-bold")
            with ui.row().classes("items-center gap-1.5 flex-wrap"):
                if card.get("bank_name"):
                    ui.badge(str(card["bank_name"]), color="teal-7")
                ui.badge(f"置信度 {conf_pct}%", color="positive" if conf_pct >= 85 else "warning")

        with ui.element("div").classes("ai-action-card__body"):
            ui.label(
                f"文件：{card.get('filename') or '银行流水'} · 共 {int(card.get('row_count') or len(rows))} 笔 · "
                f"总收入 ¥{float(card.get('total_income') or 0):,.2f} · 总支出 ¥{float(card.get('total_expense') or 0):,.2f}"
            ).classes("text-xs font-medium tabular-nums")

            if rows:
                trs = []
                for r in rows[:10]:
                    dt = html_mod.escape(str(r.get("date") or "—"))
                    sm = html_mod.escape(str(r.get("summary") or "—")[:24])
                    cp = html_mod.escape(str(r.get("counterparty") or "—")[:18])
                    inc = float(r.get("income") or 0.0)
                    exp = float(r.get("expense") or 0.0)
                    trs.append(
                        f"<tr><td>{dt}</td><td>{sm}</td><td>{cp}</td>"
                        f"<td class='num'>{f'¥{inc:,.2f}' if inc > 0 else '—'}</td>"
                        f"<td class='num'>{f'¥{exp:,.2f}' if exp > 0 else '—'}</td></tr>"
                    )
                ui.html(
                    "<div class='ai-table-scroll bank-ocr-table-wrap'>"
                    "<table class='ai-voucher-table'>"
                    "<thead><tr><th>日期</th><th>摘要</th><th>对方户名</th><th class='num'>收入</th><th class='num'>支出</th></tr></thead>"
                    f"<tbody>{''.join(trs)}</tbody></table></div>",
                    sanitize=False,
                ).classes("w-full")

        with ui.element("div").classes("ai-action-card__footer"):
            can_bank = AuthService.check_permission(
                state.current_user, "manage_bank_account", ledger_id=state.selected_ledger_id
            )
            ui.button(
                "前往银行对账导入" if can_bank else "查看银行对账",
                icon="open_in_new",
                color="primary",
                on_click=lambda: _safe_navigate_delayed("bank_reconciliation"),
            ).props("unelevated dense no-caps")


def _render_doc_context_card(card: dict):
    """渲染已挂载至对话上下文的合同/制度文档结构化解析摘要卡片。"""
    seal_meta = _format_seal_meta(card.get("seal_info"))
    with ui.element("div").classes("ai-action-card"):
        with ui.element("div").classes("ai-action-card__header"):
            with ui.row().classes("items-center gap-1.5 flex-wrap"):
                ui.icon("description", color="primary", size="18px")
                ui.label(str(card.get("title") or "文档问答上下文")).classes("text-xs font-bold")
            with ui.row().classes("items-center gap-1.5 flex-wrap"):
                ui.badge(f"共 {int(card.get('page_count') or 1)} 页", color="blue-8")
                if seal_meta:
                    with ui.element("span").classes(f"seal-badge {seal_meta[1]}"):
                        ui.icon(seal_meta[2], size="12px")
                        ui.label(seal_meta[0])
        with ui.element("div").classes("ai-action-card__body"):
            preview = str(card.get("preview") or "").strip()
            if preview:
                ui.label(preview[:240]).classes("text-xs whitespace-pre-wrap").style("color:var(--c-text-secondary)")
            ui.label("可直接追问本文件内容（如「付款条件是什么」「违约条款在第几页」）。").classes("text-[11px]").style("color:var(--c-ai-chip-text,#1E40AF)")


def _render_action_cards(cards: list[dict], lid: int, history: list[dict]):
    """按类型分发并渲染 AI 助手返回的全部互动卡片。"""
    for card in (cards or []):
        if not isinstance(card, dict):
            continue
        ctype = str(card.get("type") or "").strip()
        if ctype == "voucher_draft":
            _render_voucher_draft_card(card, lid, history)
        elif ctype == "risk_report":
            _render_risk_report_card(card)
        elif ctype == "report_snapshot":
            _render_report_snapshot_card(card)
        elif ctype == "kb_citations":
            _render_kb_citations_card(card)
        elif ctype == "bank_statement_table":
            _render_bank_statement_card(card)
        elif ctype == "doc_context":
            _render_doc_context_card(card)


def _append_user_msg(container, content: str):
    """向聊天消息容器追加一条用户发送的气泡消息。"""
    with container:
        with ui.row().classes("w-full justify-end"):
            with ui.card().classes("ai-msg-bubble-user"):
                ui.label(content).classes("text-sm p-3 whitespace-pre-wrap")


def _append_ai_msg(container, msg: dict, lid: int, history: list[dict]):
    """向聊天消息容器追加一条 AI 助手回复气泡、Markdown 正文、引用芯片与互动卡片。"""
    content = str(msg.get("content") or "")
    cards = list(msg.get("action_cards") or [])
    citations = list(msg.get("citations") or [])
    tools_used = list(msg.get("tools_used") or [])
    elapsed_ms = float(msg.get("elapsed_ms") or 0.0)
    has_kb_card = any(isinstance(c, dict) and c.get("type") == "kb_citations" for c in cards)

    with container:
        with ui.row().classes("w-full"):
            with ui.card().classes("ai-msg-bubble-ai w-full"):
                with ui.row().classes("items-center justify-between gap-2 px-3 pt-2 flex-wrap"):
                    with ui.row().classes("items-center gap-1.5"):
                        ui.icon("smart_toy", size="16px", color="primary")
                        ui.label("AI 财务副驾驶").classes("text-xs font-bold text-primary")
                    with ui.row().classes("items-center gap-1 flex-wrap"):
                        if tools_used:
                            ui.badge(f"工具 {len(tools_used)}", color="grey-7").props("outline")
                        if elapsed_ms > 0:
                            e_txt = f"{elapsed_ms / 1000.0:.1f}s" if elapsed_ms >= 1000 else f"{int(round(elapsed_ms))}ms"
                            ui.badge(e_txt, color="grey-6").props("outline")

                with ui.column().classes("w-full min-w-0 px-3 pb-3 pt-1 gap-1.5"):
                    if content:
                        with ui.element("div").classes("w-full min-w-0 ai-table-scroll"):
                            ui.markdown(content).classes("text-sm text-grey-9 w-full")
                    if citations and not has_kb_card:
                        _render_citation_chips(citations)
                    if cards:
                        _render_action_cards(cards, lid, history)


def _append_thinking(container, text: str = "正在调取账套数据并智能分析..."):
    """向聊天区追加非阻塞思考加载指示卡片并返回可删除的容器引用。"""
    with container:
        row = ui.row().classes("w-full")
        with row:
            with ui.card().classes("ai-msg-bubble-ai"):
                with ui.row().classes("items-center gap-2 p-3"):
                    ui.spinner("dots", size="sm", color="primary")
                    ui.label(text).classes("text-xs").style("color:var(--c-text-secondary)")
    return row


def render_ai_assistant():
    """渲染 AI 财务副驾驶主页面：离线/融合引擎状态、异步对话、多格式票据文档上传、互动卡片与知识库管理。"""
    lid = _resolve_ai_ledger_id()
    if not lid:
        show_toast("请先创建或绑定企业账套", "warning")
        return

    chat_uid = _current_chat_uid()
    snap_gen = getattr(state, "nav_generation", 0)
    history = _get_history(lid, uid=chat_uid)
    can_write_voucher = _ai_can_write_voucher(lid)
    can_manage_kb = _ai_can_manage_kb(lid)
    status_info = copilot_service.get_engine_status()
    quick_cmds = _call_copilot(copilot_service.get_quick_commands, actor=state.current_user)
    if not isinstance(getattr(state, "_ai_doc_context", None), dict):
        state._ai_doc_context = {}
    doc_ctx_state: dict = {"ctx": state._ai_doc_context.get(lid)}
    busy_state = {"sending": False, "uploading": False, "kb": False, "compressing": False}

    with ui.element("div").classes("ai-split-layout"):
        # ── 左侧：主对话工作区 ──
        with ui.column().classes("ai-chat-col gap-2 min-w-0"):
            # 顶部状态栏
            with ui.card().classes("w-full"):
                with ui.row().classes("items-center justify-between gap-2 px-3 py-2 flex-wrap"):
                    with ui.row().classes("items-center gap-2 flex-wrap"):
                        ui.icon("smart_toy", size="22px", color="primary")
                        ui.label("AI 财务副驾驶" if can_write_voucher else "AI 经营参谋").classes("text-base font-bold")
                        if not can_write_voucher:
                            ui.badge("只读分析模式", color="blue-grey-7").props("outline")
                        is_hybrid = status_info.get("mode") == "hybrid"
                        with ui.element("span").classes("fusion-badge" if is_hybrid else "fewshot-badge"):
                            ui.icon("hub" if is_hybrid else "memory", size="14px")
                            ui.label(str(status_info.get("label") or "离线智能引擎就绪 · 12 项本地账务工具"))
                    with ui.row().classes("items-center gap-1.5 flex-wrap"):
                        ui.badge(f"{state.selected_year}年{state.selected_month}月", color="grey-7").props("outline")
                        if status_info.get("ocr_available"):
                            ui.badge("离线 OCR 就绪", color="positive").props("outline")
                        tools_jump_btn = ui.button(
                            "工具箱",
                            icon="tune",
                            color="secondary",
                            on_click=lambda: ui.run_javascript(
                                "var _t=document.querySelector('.ai-tools-col');if(_t){_t.scrollIntoView({behavior:'smooth',block:'start'});}"
                            ),
                        ).props("flat dense no-caps size=sm")
                        tools_jump_btn.classes("ai-tools-jump-btn")

            # 首屏单行横向可滑快捷指令与传票入口条（保障平板竖屏/手机首屏直达，0 横向溢出）
            quick_strip_slot = ui.element("div").classes("ai-quick-strip")

            # 消息流区域（保持 .chat-messages 类名兼容滚动脚本与响应式壳层）
            chat_box = ui.column().classes("w-full gap-2 chat-messages ai-chat-messages")

            def _render_welcome():
                """在空白对话状态下渲染 AI 财务副驾驶 / 经营参谋欢迎引导卡。"""
                with chat_box:
                    with ui.card().classes("w-full ai-welcome-card").style(
                        "background:var(--c-ai-chip-bg,#EFF6FF);border:1px solid var(--c-ai-chip-border,#BFDBFE);max-width:100%;"
                    ):
                        with ui.column().classes("items-center gap-1.5 p-4 text-center"):
                            ui.icon("auto_awesome", size="30px", color="primary")
                            if can_write_voucher:
                                ui.label("Nivo AI 财务副驾驶已就绪").classes("text-base font-bold").style("color:var(--c-text-primary)")
                                ui.label(
                                    "内置 12 项实时账务工具与离线 PaddleOCR，支持直接查报表、12 项深度风险体检、历史凭证学习生分录，以及上传发票/回单/银行流水/合同 PDF 溯源问答。"
                                ).classes("text-xs").style("color:var(--c-text-secondary)")
                            else:
                                ui.label("Nivo AI 经营参谋已就绪（只读分析模式）").classes("text-base font-bold").style("color:var(--c-text-primary)")
                                ui.label(
                                    "内置 12 项实时账务查询工具与 12 项深度风险体检，支持报表洞察、资金与往来分析、合同与制度 PDF 溯源问答（不修改账套数据）。"
                                ).classes("text-xs").style("color:var(--c-text-secondary)")

            if not history:
                _render_welcome()
            else:
                for msg in history:
                    role = msg.get("role", "user")
                    if role == "user":
                        _append_user_msg(chat_box, str(msg.get("content") or ""))
                    elif role == "assistant":
                        _append_ai_msg(chat_box, msg, lid, history)
                    elif role == "system":
                        with chat_box:
                            with ui.card().classes("w-full").style("background:#FFFBEB;border:1px solid #FDE68A;"):
                                ui.label(str(msg.get("content") or "")).classes("text-xs p-2.5 text-amber-10 whitespace-pre-wrap")

            # 当前文档问答上下文胶囊（上传合同/制度 PDF 后可见）
            doc_capsule_box = ui.column().classes("w-full")

            def _render_doc_capsule():
                """刷新输入框上方的当前上传文档问答上下文胶囊与一键清除按钮。"""
                doc_capsule_box.clear()
                ctx = doc_ctx_state["ctx"]
                if not ctx:
                    return
                with doc_capsule_box:
                    with ui.element("div").classes("ai-doc-context-pill"):
                        with ui.row().classes("items-center gap-1.5 min-w-0 flex-1"):
                            ui.icon("description", size="16px")
                            ui.label(
                                f"当前文档上下文：{ctx.get('filename', '文档')}（共 {int(ctx.get('page_count') or 1)} 页）"
                            ).classes("text-xs font-semibold truncate")

                        def _clear_doc_ctx():
                            """清除当前挂载的文档问答上下文。"""
                            doc_ctx_state["ctx"] = None
                            if isinstance(getattr(state, "_ai_doc_context", None), dict):
                                state._ai_doc_context.pop(lid, None)
                            _render_doc_capsule()
                            show_toast("已清除当前文档问答上下文", "info")

                        ui.button("清除", icon="close", on_click=_clear_doc_ctx).props("flat dense no-caps size=sm")

            _render_doc_capsule()

            # 非阻塞文档/票据处理加载条
            chat_upload_bar = ui.element("div").classes("ocr-loading-bar")
            with chat_upload_bar:
                ui.spinner("dots", size="sm", color="primary")
                chat_upload_lbl = ui.label("正在本地离线解析上传文档，请稍候...").classes("text-xs font-medium")
            chat_upload_bar.set_visibility(False)

            # 底部输入与发送栏（左侧内置 44px 触控传票/文档识别按钮，单行完整可读占位符）
            with ui.card().classes("w-full ai-input-bar"):
                with ui.row().classes("w-full no-wrap items-end gap-2 p-2.5"):
                    upload_trigger_btn = (
                        ui.button(icon="document_scanner", color="secondary")
                        .props("round dense flat")
                        .classes("mb-1 shrink-0")
                        .style("min-width:44px;min-height:44px;")
                    )
                    upload_trigger_btn.tooltip("拍照或上传发票 / 银行回单 / 流水 / 合同文档")
                    msg_input = (
                        ui.textarea(
                            placeholder="输入财务问题或做账指令..."
                            if can_write_voucher
                            else "输入经营分析、报表查询或风险体检问题..."
                        )
                        .props("outlined dense autogrow rows=1")
                        .classes("flex-1 min-w-0 ai-chat-input")
                        .style("max-height:120px;")
                    )
                    send_btn = (
                        ui.button(icon="send", color="primary")
                        .props("round dense unelevated")
                        .classes("mb-1 shrink-0")
                        .style("min-width:44px;min-height:44px;")
                    )

            async def _run_chat_turn(raw_text: str):
                """在后台线程异步调用 AiCopilotService.chat 并渲染回复与互动卡片（含账套与导航代数校验）。"""
                if busy_state["sending"]:
                    return
                if (
                    getattr(chat_box, "is_deleted", False)
                    or state.selected_ledger_id != lid
                    or getattr(state, "nav_generation", 0) != snap_gen
                ):
                    return
                busy_state["sending"] = True
                if not history:
                    chat_box.clear()
                history.append({"role": "user", "content": raw_text})
                _append_user_msg(chat_box, raw_text)
                _scroll_bottom()
                thinking = _append_thinking(chat_box)
                _scroll_bottom()

                try:
                    hist_payload = [
                        {"role": m["role"], "content": str(m.get("content") or "")}
                        for m in history[:-1][-10:]
                        if m.get("role") in ("user", "assistant")
                    ]
                    actor_snap = state.current_user
                    res = await asyncio.to_thread(
                        _call_copilot,
                        copilot_service.chat,
                        lid,
                        state.selected_year,
                        state.selected_month,
                        raw_text,
                        history=hist_payload,
                        doc_context=doc_ctx_state["ctx"],
                        actor=actor_snap,
                    )
                    if (
                        getattr(chat_box, "is_deleted", False)
                        or state.selected_ledger_id != lid
                        or getattr(state, "nav_generation", 0) != snap_gen
                    ):
                        return
                    ai_msg = {
                        "role": "assistant",
                        "content": str(res.get("reply") or ""),
                        "action_cards": list(res.get("action_cards") or []),
                        "citations": list(res.get("citations") or []),
                        "tools_used": list(res.get("tools_used") or []),
                        "mode": str(res.get("mode") or "offline"),
                        "elapsed_ms": float(res.get("elapsed_ms") or 0.0),
                    }
                except Exception as exc:
                    if (
                        getattr(chat_box, "is_deleted", False)
                        or state.selected_ledger_id != lid
                        or getattr(state, "nav_generation", 0) != snap_gen
                    ):
                        return
                    ai_msg = {
                        "role": "assistant",
                        "content": friendly_error(exc, "AI 财务副驾驶回复"),
                        "action_cards": [],
                        "citations": [],
                    }
                finally:
                    busy_state["sending"] = False

                try:
                    if not getattr(thinking, "is_deleted", False):
                        thinking.delete()
                except Exception:
                    pass
                history.append(ai_msg)
                _save_history(lid, history, uid=chat_uid)
                _append_ai_msg(chat_box, ai_msg, lid, history)
                _scroll_bottom()

            def _do_send(text: str | None = None, *, from_tools: bool = False):
                """触发发送指定文本并启动异步 AI 对话回复，工具区触发时自动滚回对话区。"""
                raw = (text or "").strip()
                if not raw:
                    return
                if not getattr(msg_input, "is_deleted", False):
                    msg_input.set_value("")
                if from_tools:
                    _scroll_back_to_chat_if_stacked()
                ui.timer(0.02, lambda r=raw: _run_chat_turn(r), once=True)

            async def _read_and_send():
                """读取输入框当前内容并提交发送（兼容按钮点击与 Enter 快捷键，含销毁守卫）。"""
                if getattr(msg_input, "is_deleted", False):
                    return
                val = (msg_input.value or "").strip()
                if not val:
                    try:
                        js_val = await ui.run_javascript(
                            "(function(){var el=document.querySelector('.ai-chat-input textarea');"
                            "if(!el)return '';var v=(el.value||'').trim();el.value='';return v;})()"
                        )
                        val = str(js_val or "").strip()
                    except Exception:
                        val = ""
                if (
                    getattr(chat_box, "is_deleted", False)
                    or state.selected_ledger_id != lid
                    or getattr(state, "nav_generation", 0) != snap_gen
                ):
                    return
                if val:
                    _do_send(val)

            def _on_keydown(e):
                """监听输入框 Enter 键事件实现快捷发送（Shift+Enter 换行）。"""
                args = e.args or {}
                if args.get("key") == "Enter" and not args.get("shiftKey"):
                    ui.timer(0.02, _read_and_send, once=True)

            msg_input.on("keydown", _on_keydown)
            send_btn.on_click(_read_and_send)

            async def _on_upload_chat_doc(event, *, from_tools: bool = False):
                """异步读取对话上传的发票/回单/银行流水/合同文档并调用真实解析与互动卡片生成。"""
                if busy_state["uploading"]:
                    return
                busy_state["uploading"] = True
                if from_tools:
                    _scroll_back_to_chat_if_stacked()
                fname = "document"
                try:
                    fobj = getattr(event, "file", None)
                    if fobj is not None:
                        fname = fobj.name
                        raw_bytes = await fobj.read()
                    else:
                        fname = getattr(event, "name", "document.pdf")
                        raw_bytes = event.content.read()

                    if (
                        getattr(chat_box, "is_deleted", False)
                        or state.selected_ledger_id != lid
                        or getattr(state, "nav_generation", 0) != snap_gen
                    ):
                        return

                    if not getattr(chat_upload_bar, "is_deleted", False):
                        chat_upload_lbl.text = f"正在离线识别与解析「{fname}」（零阻塞后台处理）..."
                        chat_upload_bar.set_visibility(True)

                    actor_snap = state.current_user
                    res = await asyncio.to_thread(
                        _call_copilot,
                        copilot_service.process_chat_document,
                        lid,
                        fname,
                        raw_bytes,
                        year=state.selected_year,
                        month=state.selected_month,
                        actor=actor_snap,
                    )
                    if (
                        getattr(chat_box, "is_deleted", False)
                        or state.selected_ledger_id != lid
                        or getattr(state, "nav_generation", 0) != snap_gen
                    ):
                        return

                    if not history:
                        chat_box.clear()
                    user_note = f"已上传文档：{fname}"
                    history.append({"role": "user", "content": user_note})
                    _append_user_msg(chat_box, user_note)

                    if res.get("doc_context"):
                        doc_ctx_state["ctx"] = res["doc_context"]
                        if not isinstance(getattr(state, "_ai_doc_context", None), dict):
                            state._ai_doc_context = {}
                        state._ai_doc_context[lid] = res["doc_context"]
                        _render_doc_capsule()

                    ai_msg = {
                        "role": "assistant",
                        "content": str(res.get("reply") or f"已完成「{fname}」识别解析。"),
                        "action_cards": list(res.get("action_cards") or []),
                        "citations": [],
                        "tools_used": [f"doc:{res.get('doc_kind', 'document')}"],
                        "elapsed_ms": float(res.get("elapsed_ms") or 0.0),
                    }
                    history.append(ai_msg)
                    _save_history(lid, history, uid=chat_uid)
                    _append_ai_msg(chat_box, ai_msg, lid, history)
                    _scroll_bottom()
                    show_toast(f"「{fname}」解析完成，已在对话中生成互动卡片", "success")
                except Exception as exc:
                    if not getattr(chat_box, "is_deleted", False):
                        show_toast(friendly_error(exc, "解析上传文档"), "error")
                finally:
                    busy_state["uploading"] = False
                    if not getattr(chat_upload_bar, "is_deleted", False):
                        chat_upload_bar.set_visibility(False)

            def _open_upload_dialog():
                """在手机与平板首屏一键弹出紧凑多格式票据与文档识别上传对话框（抗旋转保护）。"""
                up_dialog = ui.dialog().props("no-refocus")
                with up_dialog, ui.card().classes("w-[520px] max-w-[95vw] ocr-dialog-card").style(
                    "display:flex;flex-direction:column;flex-wrap:nowrap;max-height:85vh;overflow:hidden;padding:0;gap:0;"
                ):
                    with ui.card_section().classes("ocr-dialog-header shrink-0").style(
                        "flex:0 0 auto;padding:12px 16px;border-bottom:1px solid var(--c-border-light);"
                    ):
                        with ui.row().classes("w-full items-center justify-between gap-2"):
                            with ui.row().classes("items-center gap-2"):
                                ui.icon("document_scanner", color="primary", size="20px")
                                ui.label("上传票据或文档识别分析").classes("text-base font-bold")
                            ui.button(icon="close", on_click=up_dialog.close).props("flat round dense")
                    with ui.card_section().classes("ocr-dialog-body flex-1 min-h-0 overflow-y-auto").style(
                        "flex:1 1 auto;min-height:0;overflow-y:auto;padding:12px 16px;display:flex;flex-direction:column;gap:8px;"
                    ):
                        ui.label(
                            "支持数电票 XML/PDF/OFD、拍照发票（含红章核验）、银行回单、扫描流水及合同制度 PDF/MD/TXT。"
                        ).classes("text-xs").style("color:var(--c-text-secondary)")

                        async def _on_dialog_upload(ev):
                            """关闭上传弹窗并将文件交由对话文档解析主流程异步处理。"""
                            if not getattr(up_dialog, "is_deleted", False):
                                up_dialog.close()
                            await _on_upload_chat_doc(ev)

                        ui.upload(
                            label="点击拍照 / 选择票据或文档",
                            auto_upload=True,
                            multiple=False,
                            on_upload=_on_dialog_upload,
                        ).props('accept=".xml,.pdf,.ofd,.md,.txt,image/*" flat bordered no-thumbnails').classes(
                            "w-full ocr-compact-uploader"
                        )
                    with ui.card_section().classes("ocr-dialog-footer shrink-0 row justify-end").style(
                        "flex:0 0 auto;padding:8px 16px;border-top:1px solid var(--c-border);background:#FFFFFF;"
                    ):
                        ui.button("取消", on_click=up_dialog.close).props("flat no-caps")
                up_dialog.open()

            upload_trigger_btn.on_click(_open_upload_dialog)

            with quick_strip_slot:
                ui.button(
                    "传票 / 传文档",
                    icon="document_scanner",
                    color="primary",
                    on_click=_open_upload_dialog,
                ).props("dense unelevated no-caps size=sm").classes("ai-quick-pill shrink-0")
                for cmd in quick_cmds[:8]:
                    cp = str(cmd.get("prompt") or "")
                    ci = str(cmd.get("icon") or "bolt")
                    cl = str(cmd.get("label") or "快捷指令")
                    ui.button(
                        cl,
                        icon=ci,
                        color="secondary",
                        on_click=lambda p=cp: _do_send(p),
                    ).props("dense outline no-caps size=sm").classes("ai-quick-pill shrink-0")

        # ── 右侧：12 项快捷指令、真实多格式票据上传、知识库与 Few-Shot 记忆面板 ──
        with ui.column().classes("ai-tools-col gap-2"):
            # 竖屏/窄屏顶部「返回对话」出口条（桌面隐藏，≤900px 可见）
            with ui.row().classes("w-full items-center justify-between px-3 py-2 rounded-lg ai-back-to-chat-bar").style(
                "background:var(--c-ai-card-subtle,#F8FAFC);border:1px solid var(--c-border-light);"
            ):
                with ui.row().classes("items-center gap-1.5"):
                    ui.icon("tune", color="primary", size="18px")
                    ui.label("AI 快捷工具箱").classes("text-sm font-bold")
                ui.button(
                    "返回对话",
                    icon="arrow_upward",
                    color="primary",
                    on_click=_scroll_back_to_chat_if_stacked,
                ).props("dense outline no-caps size=sm")

            # 1. 多格式票据 / 流水 / 合同智能上传（真实异步 OCR，彻底取代假回显）
            with ui.card().classes("w-full"):
                SectionHeader("票据与文档识别", icon="document_scanner")
                with ui.card_section().classes("pt-1 pb-3 px-3 gap-2"):
                    ui.label(
                        "支持数电票 XML/PDF/OFD、拍照发票（含红章核验）、银行回单、扫描流水及合同制度 PDF。"
                    ).classes("text-xs").style("color:var(--c-text-secondary)")
                    ui.upload(
                        label="点击拍照 / 上传票据或文档",
                        auto_upload=True,
                        multiple=False,
                        on_upload=lambda ev: _on_upload_chat_doc(ev, from_tools=True),
                    ).props('accept=".xml,.pdf,.ofd,.md,.txt,image/*" flat bordered no-thumbnails').classes(
                        "w-full ocr-compact-uploader"
                    )

            # 2. 12 项快捷财务指令（全 Quasar Material Icons，零 Emoji）
            with ui.card().classes("w-full"):
                SectionHeader("12 项快捷财务指令", icon="bolt")
                with ui.card_section().classes("pt-1 pb-2.5 px-2.5"):
                    with ui.element("div").classes("w-full ai-quick-cmd-grid"):
                        for cmd in quick_cmds[:12]:
                            cmd_prompt = str(cmd.get("prompt") or "")
                            cmd_icon = str(cmd.get("icon") or "bolt")
                            cmd_label = str(cmd.get("label") or "快捷指令")
                            ui.button(
                                cmd_label,
                                icon=cmd_icon,
                                on_click=lambda p=cmd_prompt: _do_send(p, from_tools=True),
                            ).props("flat dense no-caps align=left size=sm").classes(
                                "ai-quick-cmd text-xs px-2 rounded"
                            ).style("border:1px solid var(--c-border-light);background:var(--c-ai-card-subtle,#F8FAFC);")

            # 3. 企业知识库文档上传（PDF/MD/TXT 切片入库）与管理
            with ui.card().classes("w-full ai-kb-panel ai-kb-drawer"):
                SectionHeader("财税与企业知识库", icon="menu_book")
                with ui.card_section().classes("pt-1 pb-3 px-3 gap-2"):
                    ui.label("上传企业报销制度、合同范本或税务文件（PDF/MD/TXT）自动分页切片入库。").classes("text-xs").style(
                        "color:var(--c-text-secondary)"
                    )
                    kb_loading = ui.row().classes("items-center gap-2")
                    with kb_loading:
                        ui.spinner("dots", size="xs", color="primary")
                        ui.label("正在解析切片入库...").classes("text-xs").style("color:var(--c-text-secondary)")
                    kb_loading.set_visibility(False)

                    kb_docs_box = ui.column().classes("w-full gap-1")

                    def _refresh_kb_docs():
                        """刷新当前账套已导入的企业自定义知识库文档列表。"""
                        kb_docs_box.clear()
                        try:
                            docs = knowledge_service.list_documents(ledger_id=lid) or []
                        except Exception:
                            docs = []
                        with kb_docs_box:
                            if docs:
                                ui.label(f"已导入制度文档（{len(docs)} 份）").classes("text-xs font-bold mt-1")
                                for d in docs[:10]:
                                    doc_id = d.get("doc_id")
                                    d_title = str(d.get("title") or "未命名文档")
                                    with ui.row().classes("w-full items-center justify-between gap-1 px-2 py-1 rounded").style(
                                        "background:var(--c-ai-card-subtle,#F8FAFC);border:1px solid var(--c-border-light);"
                                    ):
                                        with ui.column().classes("gap-0 min-w-0 flex-1"):
                                            ui.label(d_title).classes("text-xs font-medium truncate")
                                            ui.label(
                                                f"{int(d.get('max_page') or 1)} 页 · {int(d.get('chunk_count') or 0)} 切片"
                                            ).classes("text-[11px]").style("color:var(--c-text-muted)")
                                        with ui.row().classes("items-center gap-0.5"):
                                            ui.button(
                                                icon="search",
                                                on_click=lambda t=d_title: _do_send(f"检索知识库：{t}", from_tools=True),
                                            ).props("flat round dense size=sm color=primary")

                                            if can_manage_kb:
                                                def _del_kb_doc(target_id=doc_id, target_title=d_title):
                                                    """删除指定的自定义知识库文档切片并刷新列表。"""
                                                    try:
                                                        knowledge_service.delete_document(target_id, ledger_id=lid)
                                                        show_toast(f"已移除知识库文档「{target_title}」", "info")
                                                        _refresh_kb_docs()
                                                    except Exception as exc:
                                                        show_toast(friendly_error(exc, "删除知识库文档"), "error")

                                                ui.button(icon="delete_outline", color="grey-7", on_click=_del_kb_doc).props(
                                                    "flat round dense size=sm"
                                                )

                            # 内置财税分类快捷检索（Material 图标，无 Emoji）
                            try:
                                cats = knowledge_service.get_categories()[:4]
                                for cat in cats:
                                    with ui.row().classes("items-center gap-1 mt-1"):
                                        ui.icon("folder_open", size="14px", color="grey-7")
                                        ui.label(str(cat)).classes("text-xs font-bold text-grey-7")
                                    for entry in knowledge_service.get_by_category(cat)[:2]:
                                        et = str(entry.get("title") or "")
                                        ui.button(
                                            et,
                                            on_click=lambda t=et: _do_send(f"解释一下{t}", from_tools=True),
                                        ).props("flat dense no-caps align=left size=sm").classes(
                                            "text-xs justify-start w-full text-left pl-4"
                                        )
                            except Exception:
                                pass

                    async def _on_upload_kb_doc(event):
                        """异步上传 PDF/MD/TXT 文档并切片写入当前账套 Hybrid RAG 知识库（含账套代数守卫）。"""
                        if busy_state["kb"]:
                            return
                        busy_state["kb"] = True
                        try:
                            fobj = getattr(event, "file", None)
                            if fobj is not None:
                                fname = fobj.name
                                raw_bytes = await fobj.read()
                            else:
                                fname = getattr(event, "name", "policy.md")
                                raw_bytes = event.content.read()
                            if (
                                getattr(kb_docs_box, "is_deleted", False)
                                or state.selected_ledger_id != lid
                                or getattr(state, "nav_generation", 0) != snap_gen
                            ):
                                return
                            if not getattr(kb_loading, "is_deleted", False):
                                kb_loading.set_visibility(True)
                            info = await asyncio.to_thread(
                                knowledge_service.import_document,
                                fname,
                                raw_bytes,
                                ledger_id=lid,
                                category="企业制度",
                            )
                            if (
                                getattr(kb_docs_box, "is_deleted", False)
                                or state.selected_ledger_id != lid
                                or getattr(state, "nav_generation", 0) != snap_gen
                            ):
                                return
                            show_toast(
                                f"知识库文档「{info.get('title', fname)}」已入库（{info.get('page_count', 1)} 页 / {info.get('chunk_count', 0)} 切片）",
                                "success",
                            )
                            _refresh_kb_docs()
                        except Exception as exc:
                            if not getattr(kb_docs_box, "is_deleted", False):
                                show_toast(friendly_error(exc, "导入知识库文档"), "error")
                        finally:
                            busy_state["kb"] = False
                            if not getattr(kb_loading, "is_deleted", False):
                                kb_loading.set_visibility(False)

                    if can_manage_kb:
                        ui.upload(
                            label="上传知识库文档（PDF / MD / TXT）",
                            auto_upload=True,
                            multiple=False,
                            on_upload=_on_upload_kb_doc,
                        ).props('accept=".pdf,.md,.txt" flat bordered no-thumbnails').classes("w-full ocr-compact-uploader")
                    else:
                        ui.label("当前角色支持企业知识库检索与问答，维护文档需财务人员权限。").classes("text-xs").style(
                            "color:var(--c-text-muted)"
                        )
                    _refresh_kb_docs()

            # 4. 账套 Few-Shot 学习记忆查看与刷新
            with ui.card().classes("w-full"):
                with ui.row().classes("w-full items-center justify-between px-3 pt-2.5"):
                    with ui.row().classes("items-center gap-1.5"):
                        ui.icon("psychology", color="primary", size="18px")
                        ui.label("账套 Few-Shot 记忆").classes("text-sm font-bold")
                    refresh_mem_btn = ui.button("刷新", icon="refresh", color="primary").props("flat dense no-caps size=sm")
                mem_box = ui.column().classes("w-full px-3 pb-3 pt-1 gap-1")

                def _render_memory_view(mem: dict | None):
                    """渲染当前账套已学习的凭证科目映射记忆摘要与高频习惯列表。"""
                    mem_box.clear()
                    if not mem:
                        with mem_box:
                            ui.label("暂无历史过账凭证学习记忆，点击「刷新」扫描账套凭证。").classes("text-xs").style(
                                "color:var(--c-text-muted)"
                            )
                        return
                    with mem_box:
                        ui.label(
                            f"已扫描 {int(mem.get('vouchers_scanned') or 0)} 笔过账凭证 · 学习 {int(mem.get('patterns_learned') or 0)} 条科目习惯"
                        ).classes("text-xs").style("color:var(--c-text-secondary)")
                        top_p = list(mem.get("top_patterns") or [])
                        if not top_p:
                            ui.label("当前账套尚无高频重复往来/摘要习惯，过账凭证后将自动累积。").classes("text-[11px]").style(
                                "color:var(--c-text-muted)"
                            )
                        else:
                            for p in top_p[:5]:
                                with ui.row().classes("w-full items-center justify-between gap-1 px-2 py-1 rounded text-xs").style(
                                    "background:var(--c-ai-fewshot-bg,#F0FDF4);border:1px solid var(--c-seal-ok-border,#BBF7D0);"
                                ):
                                    ui.label(str(p.get("keyword") or "")[:16]).classes("font-semibold truncate")
                                    ui.label(
                                        f"借 {p.get('debit_code', '')} / 贷 {p.get('credit_code', '')} · {int(p.get('count') or 0)}次"
                                    ).classes("text-[11px] tabular-nums").style("color:var(--c-ai-fewshot-text,#166534)")

                async def _refresh_memory(force_invalidate: bool = False):
                    """异步扫描当前账套已过账凭证刷新 Few-Shot 历史习惯记忆（含账套与代数守卫）。"""
                    try:
                        if (
                            getattr(mem_box, "is_deleted", False)
                            or state.selected_ledger_id != lid
                            or getattr(state, "nav_generation", 0) != snap_gen
                        ):
                            return
                        if force_invalidate:
                            invalidate_learned_memory(lid)
                        mem = await asyncio.to_thread(learn_from_posted_vouchers, lid, 500)
                        if (
                            getattr(mem_box, "is_deleted", False)
                            or state.selected_ledger_id != lid
                            or getattr(state, "nav_generation", 0) != snap_gen
                        ):
                            return
                        _render_memory_view(mem)
                        if force_invalidate:
                            show_toast(
                                f"已刷新账套学习记忆（扫描 {mem.get('vouchers_scanned', 0)} 笔，习得 {mem.get('patterns_learned', 0)} 条习惯）",
                                "success",
                            )
                    except Exception as exc:
                        if force_invalidate and not getattr(mem_box, "is_deleted", False):
                            show_toast(friendly_error(exc, "刷新账套学习记忆"), "error")

                refresh_mem_btn.on_click(lambda: _refresh_memory(True))
                ui.timer(0.15, lambda: _refresh_memory(False), once=True)

            # 5. 对话管理
            with ui.card().classes("w-full p-2 gap-1"):
                async def _compress_history():
                    """异步压缩较早对话消息为摘要并保留最近 5 条完整消息（含防连点与代数守卫）。"""
                    if busy_state["compressing"]:
                        return
                    if len(history) < 8:
                        show_toast("当前对话消息较少，无需压缩", "info")
                        return
                    busy_state["compressing"] = True
                    old_msgs = history[:-5]
                    recent = history[-5:]
                    summary_input = "\n".join(
                        f"{m.get('role', 'user')}: {str(m.get('content') or '')[:180]}"
                        for m in old_msgs
                        if m.get("content")
                    )
                    try:
                        if llm_service.is_llm_configured():
                            res = await asyncio.to_thread(
                                llm_service.chat,
                                [
                                    {
                                        "role": "system",
                                        "content": "你是财务对话压缩助手，请将以下历史压缩为200字以内的关键事实摘要（保留查询过的科目、报表、凭证与结论）。",
                                    },
                                    {"role": "user", "content": summary_input},
                                ],
                            )
                            summary = str(res.get("content") or "").strip() or f"已压缩 {len(old_msgs)} 条历史消息"
                        else:
                            summary = f"（离线模式）已归档压缩 {len(old_msgs)} 条历史对话，保留最近 5 条上下文。"
                    except Exception as exc:
                        summary = friendly_error(exc, "生成对话摘要")
                    finally:
                        busy_state["compressing"] = False

                    if (
                        getattr(chat_box, "is_deleted", False)
                        or state.selected_ledger_id != lid
                        or getattr(state, "nav_generation", 0) != snap_gen
                    ):
                        return
                    history.clear()
                    history.append({"role": "system", "content": f"对话摘要：{summary}"})
                    history.extend(recent)
                    _save_history(lid, history, uid=chat_uid)
                    chat_box.clear()
                    with chat_box:
                        with ui.card().classes("w-full").style("background:#FFFBEB;border:1px solid #FDE68A;"):
                            with ui.row().classes("items-center gap-1.5 px-3 pt-2"):
                                ui.icon("compress", size="16px", color="amber-9")
                                ui.label(f"已压缩 {len(old_msgs)} 条历史消息").classes("text-xs font-bold text-amber-10")
                            ui.label(summary).classes("text-xs px-3 pb-2.5 text-grey-8 whitespace-pre-wrap")
                    for m in recent:
                        if m.get("role") == "user":
                            _append_user_msg(chat_box, str(m.get("content") or ""))
                        elif m.get("role") == "assistant":
                            _append_ai_msg(chat_box, m, lid, history)
                    show_toast(f"已压缩 {len(old_msgs)} 条历史消息", "success")

                def _clear_all():
                    """清空当前用户在当前账套的 AI 对话历史与文档上下文并恢复欢迎视图。"""
                    history.clear()
                    doc_ctx_state["ctx"] = None
                    if isinstance(getattr(state, "_ai_doc_context", None), dict):
                        state._ai_doc_context.pop(lid, None)
                    _save_history(lid, history, uid=chat_uid)
                    _render_doc_capsule()
                    chat_box.clear()
                    _render_welcome()
                    show_toast("对话与文档上下文已清空", "info")

                ui.button("压缩上下文", icon="compress", color="amber-9", on_click=_compress_history).props(
                    "flat dense no-caps"
                ).classes("w-full text-xs")
                ui.button("清空对话", icon="delete_outline", color="red", on_click=_clear_all).props(
                    "flat dense no-caps"
                ).classes("w-full text-xs")
