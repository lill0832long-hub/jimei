"""凭证表单 — 内联页面版（无弹窗，直接在主内容区渲染）"""
from datetime import date as _date
import html as html_mod
import json

from nicegui import ui

from app.components.state import state
from app.components.ui_helpers import show_toast, navigate
from app.services import AccountService, LedgerService, VoucherService
from app.pages.journal_form_v2 import (
    _FormValidationError, _generate_voucher_no, _collect_entries,
    _dedupe_templates, _compact_acct_option_html, _register_acct_opts_js,
)


def render_journal_form(detail=None):
    """凭证表单内联渲染 — 直接占据主内容区，无弹窗"""
    is_edit = detail is not None

    if not state.selected_ledger_id:
        ledgers = LedgerService.get_all()
        if ledgers:
            state.selected_ledger_id = ledgers[0]["id"]
        else:
            show_toast("请先创建账套", "error")
            return

    lid = state.selected_ledger_id

    # ── 顶部操作栏（返回 + 标题）──
    with ui.row().classes("w-full items-center justify-between mb-3 vc-top-bar"):
        with ui.row().classes("items-center gap-2"):
            ui.button(icon="arrow_left", on_click=lambda: navigate("journal_list")) \
                .props("flat dense round").classes("text-sm")
            ui.label("编辑凭证" if is_edit else "新增记账凭证") \
                .classes("text-lg font-bold").style("color:var(--c-text-primary)")
        # 右侧：凭证号
        vn = detail.get("voucher_no", "") if is_edit else _generate_voucher_no(lid)
        ui.label(f"No. {vn}") \
            .classes("text-sm font-mono font-bold px-3 py-1 rounded") \
            .style("background:var(--c-primary-light);color:var(--c-primary)")

    # ── 分录明细表格（全局 script.js 已委托绑定 .vctd-num 实时重算） ──
    # ── 科目数据 ──
    _acct_data = AccountService.get_all()
    acct_opts_list = sorted([(a["code"], f"{a['code']} {a['name']}") for a in _acct_data])
    _acct_map = {a["code"]: a for a in _acct_data}
    _acct_disp_map = dict(acct_opts_list)

    # 仅加载一次模板并去重，避免 _pending_template_id 与模板下拉重复查库
    _templates = []
    if not is_edit:
        try:
            _raw_templates = VoucherService.get_templates(lid) or []
        except Exception:
            _raw_templates = []
        _templates = _dedupe_templates(_raw_templates)
    else:
        _raw_templates = []

    # 初始化分录数据（支持从模板页带入 _pending_template_id 自动预填）
    init_entries = []
    pending_tpl = None
    if not is_edit and getattr(state, "_pending_template_id", None):
        _pending_id = state._pending_template_id
        state._pending_template_id = None
        pending_tpl = next((t for t in _raw_templates if t["id"] == _pending_id), None)

    if is_edit and detail:
        for entry in detail.get("entries", []):
            code = entry.get("account_code", "")
            aname = entry.get("account_name", "")
            if code and code not in _acct_map:
                _acct_map[code] = {"code": code, "name": aname}
            init_entries.append({
                "acct_code": code,
                "acct_name": aname,
                "summary": entry.get("summary", ""),
                "debit": str(entry.get("debit", 0) or ""),
                "credit": str(entry.get("credit", 0) or ""),
            })
    elif pending_tpl:
        for entry in pending_tpl.get("entries", []):
            code = entry.get("account_code", "")
            aname = entry.get("account_name", "")
            if code and code not in _acct_map:
                _acct_map[code] = {"code": code, "name": aname}
            direction = entry.get("direction", "debit")
            raw_amt = float(entry.get("amount", 0) or 0)
            dr_val = float(entry.get("debit", 0) or 0)
            cr_val = float(entry.get("credit", 0) or 0)
            if dr_val == 0 and cr_val == 0 and raw_amt > 0:
                dr_val = raw_amt if direction == "debit" else 0
                cr_val = raw_amt if direction == "credit" else 0
            init_entries.append({
                "acct_code": code,
                "acct_name": aname,
                "summary": entry.get("summary", ""),
                "debit": f"{dr_val:.2f}" if dr_val > 0 else "",
                "credit": f"{cr_val:.2f}" if cr_val > 0 else "",
            })
    while len(init_entries) < 6:
        init_entries.append({"acct_code": "", "acct_name": "", "summary": "", "debit": "", "credit": ""})

    _acct_opts_base = '<option value="">— 选择科目 —</option>' + ''.join(
        f'<option value="{html_mod.escape(str(c), quote=True)}">{html_mod.escape(disp)}</option>'
        for c, disp in acct_opts_list
    )

    def _acct_options_html(selected_code="", fallback_name=""):
        """构建单行科目下拉初始选项，兼容不在启用列表中的历史停用科目。"""
        return _compact_acct_option_html(selected_code, _acct_disp_map, fallback_name=fallback_name)

    vtype_opts = {"记": "记", "收": "收", "付": "付"}
    default_vtype = detail.get("voucher_type", "记") if is_edit else "记"
    _today = _date.today()
    _default_new_date = (
        _today.isoformat()
        if (_today.year == state.selected_year and _today.month == state.selected_month)
        else f"{state.selected_year:04d}-{state.selected_month:02d}-01"
    )
    default_date = detail.get("date", "") if is_edit else _default_new_date
    default_desc = (
        detail.get("description", "")
        if is_edit
        else ((pending_tpl.get("description") or pending_tpl.get("name") or "") if pending_tpl else "")
    )
    attach_count = detail.get("attach_count", 0) if is_edit else 0

    def _build_rows_html(entries):
        """将分录数据列表渲染为可编辑凭证表格的 HTML 行片段。"""
        rows = ""
        for i, e in enumerate(entries):
            acct_sel = _acct_options_html(e.get("acct_code", ""), e.get("acct_name", ""))
            summ_val = html_mod.escape(e.get("summary", ""), quote=True)
            debit_val = html_mod.escape(str(e.get("debit", "")), quote=True)
            credit_val = html_mod.escape(str(e.get("credit", "")), quote=True)
            rows += f'''<tr>
                <td class="vctd vctd-seq">{i + 1}</td>
                <td class="vctd vctd-summary"><input type="text" class="vctd-inp" name="r{i}_summ" value="{summ_val}" placeholder="摘要" /></td>
                <td class="vctd vctd-acct"><select class="vctd-sel" name="r{i}_acct">{acct_sel}</select></td>
                <td class="vctd vctd-debit"><input type="number" class="vctd-inp vctd-num" name="r{i}_dr" value="{debit_val}" placeholder="0.00" step="0.01" min="0" /></td>
                <td class="vctd vctd-credit"><input type="number" class="vctd-inp vctd-num" name="r{i}_cr" value="{credit_val}" placeholder="0.00" step="0.01" min="0" /></td>
                <td class="vctd vctd-op"><button type="button" class="vctd-del-btn" onclick="v5delRow(this)">&times;</button></td>
            </tr>'''
        return rows

    def _build_table_html(entries):
        """组装包含表头、分录行与借贷合计栏的完整凭证表格 HTML。"""
        rows = _build_rows_html(entries)
        tDr = sum(float(e.get("debit", 0) or 0) for e in entries)
        tCr = sum(float(e.get("credit", 0) or 0) for e in entries)
        return f'''<div class="vc-table-scroll"><table class="vctable" id="vcTable">
<thead>
    <tr>
        <th class="vcth vcth-seq">序号</th>
        <th class="vcth vcth-summary">摘　　要</th>
        <th class="vcth vcth-acct">会计科目</th>
        <th class="vcth vcth-debit">借方金额</th>
        <th class="vcth vcth-credit">贷方金额</th>
        <th class="vcth vcth-op"></th>
    </tr>
</thead>
<tbody id="vcBody">{rows}</tbody>
<tfoot>
    <tr class="vctfoot-total">
        <td class="vctd"></td>
        <td class="vctd"></td>
        <td class="vctd vctfoot-label">合　计</td>
        <td class="vctd vctd-num"><span id="vcDrTotal">¥{tDr:.2f}</span></td>
        <td class="vctd vctd-num"><span id="vcCrTotal">¥{tCr:.2f}</span></td>
        <td class="vctd"></td>
    </tr>
    <tr>
        <td colspan="6" class="vctfoot-balance">
            <span id="vcBalance" class="vc-balance-ok">借贷平衡</span>
        </td>
    </tr>
</tfoot>
</table></div>'''

    # ── 凭证头部 ──
    with ui.card().classes("w-full"):
        with ui.card_section().classes("vcheader"):
            ui.label("记 账 凭 证").classes("vc-doc-title")
            with ui.row().classes("w-full items-center justify-between"):
                with ui.row().classes("items-center gap-2"):
                    ui.label("凭证字：").classes("vc-field-label")
                    vtype_sel = ui.select(vtype_opts, value=default_vtype).props("outlined dense").classes("vctype-sel")
                with ui.row().classes("items-center gap-2"):
                    ui.label("日期：").classes("vc-field-label")
                    date_input = ui.input(value=default_date).props("type=date outlined dense").classes("vcdate-inp")

        # ── 摘要 + 附件 ──
        with ui.card_section().classes("vcsection-meta"):
            with ui.row().classes("items-center gap-2"):
                ui.label("摘要：").classes("vc-field-label vc-field-label-bold")
                desc_input = ui.input(value=default_desc, placeholder="请输入凭证摘要...").props("outlined dense").classes("vcsummary-inp")
            with ui.row().classes("items-center gap-2"):
                ui.label("附件：").classes("vc-field-label")
                attach_input = ui.number(value=attach_count, precision=0).props("outlined dense").classes("vcattach-inp")
                ui.label("张").classes("vc-field-label")

        # ── 凭证模板（仅新增时，复用已去重列表）──
        if not is_edit and _templates:
            with ui.card_section().classes("vcsection-tpl"):
                ui.icon("description", size="sm").classes("vc-tpl-icon")
                ui.label("模板").classes("vc-tpl-label")
                template_opts = {t["id"]: t["name"] for t in _templates}
                template_select = ui.select(options=template_opts, value=None, label="选择").props("outlined dense clearable").classes("w-44 vc-tpl-select")

                def _on_tpl_apply():
                    """应用所选凭证模板并重建客户端分录表格。"""
                    try:
                        tpl_id = template_select.value
                        if not tpl_id:
                            return
                        tpl = next((t for t in _templates if t["id"] == tpl_id), None)
                        if not tpl:
                            show_toast("模板不存在", "error")
                            return
                        desc_input.value = tpl.get("description", "") or tpl.get("name", "")
                        entries = tpl.get("entries", [])
                        new_entries = []
                        for entry in entries:
                            direction = entry.get("direction", "debit")
                            raw_amt = float(entry.get("amount", 0) or 0)
                            dr_val = float(entry.get("debit", 0) or 0)
                            cr_val = float(entry.get("credit", 0) or 0)
                            if dr_val == 0 and cr_val == 0 and raw_amt > 0:
                                dr_val = raw_amt if direction == "debit" else 0
                                cr_val = raw_amt if direction == "credit" else 0
                            new_entries.append({
                                "acct_code": entry.get("account_code", ""),
                                "summary": entry.get("summary", ""),
                                "debit": f"{dr_val:.2f}" if dr_val > 0 else "",
                                "credit": f"{cr_val:.2f}" if cr_val > 0 else "",
                            })
                        while len(new_entries) < 6:
                            new_entries.append({"acct_code": "", "summary": "", "debit": "", "credit": ""})
                        entries_json = json.dumps(new_entries)
                        ui.run_javascript(
                            f"if (typeof v5rebuildTable === 'function') "
                            f"{{ v5rebuildTable(window.__nivoAcctOptsHtml || '', {entries_json}); }}"
                        )
                        show_toast(f"已应用模板：{tpl['name']}", "success")
                    except Exception as e:
                        show_toast(f"应用模板失败: {e}", "error")

                ui.button("应用", on_click=_on_tpl_apply).props("dense color=warning").classes("px-3 text-xs")

        # ── 分录明细表格 ──
        with ui.card_section().classes("vcsection-table").style("padding:0"):
            table_html = _build_table_html(init_entries)
            ui.html(table_html, sanitize=False)
            _register_acct_opts_js(_acct_opts_base)

        # ── 底部签章 + 添加行按钮 ──
        with ui.card_section().classes("vcsection-footer"):
            with ui.row().classes("gap-4 items-center flex-wrap"):
                ui.button(
                    "➕ 添加分录行",
                    on_click=lambda: ui.run_javascript(
                        "if(typeof v5addRow==='function') v5addRow('<option value=\"\">— 选择科目 —</option>');"
                    ),
                ).props("flat dense no-caps color=primary").classes("text-xs")
                maker = state.current_user.get('username', '') if state.current_user else ''
                ui.label(f"制单人：{maker}").classes("vc-sign-label")
                ui.label("审核人：").classes("vc-sign-label")
                ui.label("记账人：").classes("vc-sign-label")
                ui.label("出纳人：").classes("vc-sign-label")

    # ── 底部操作栏（独立区域，始终可见）──
    with ui.row().classes("w-full items-center justify-between mt-3 vc-bottom-actions"):
        ui.button("返回列表", icon="arrow_left", on_click=lambda: navigate("journal_list")) \
            .props("flat").style("font-size:14px")
        with ui.row().classes("gap-3 items-center flex-wrap"):
            ui.button("🖨️ 打印", on_click=lambda: ui.run_javascript("window.print();")) \
                .props("dense").style("font-size:14px")
            if not is_edit:
                save_draft = ui.checkbox("存为草稿", value=False).classes("text-sm")
            if is_edit:
                edit_save_btn = ui.button("💾 保存修改", color="primary", on_click=None).props("unelevated")
                async def _on_edit_click():
                    """异步收集前端分录并提交保存编辑中的记账凭证。"""
                    edit_save_btn.props("loading")
                    try:
                        voucher_no = detail.get("voucher_no", "")
                        date_str = (date_input.value or "").strip()
                        desc = (desc_input.value or "").strip()
                        if not date_str:
                            show_toast("请填写凭证日期", "warning")
                            return
                        entries, total_dr, total_cr = await _collect_entries(_acct_map)
                        VoucherService.update(
                            voucher_no, date_str=date_str, description=desc,
                            entries=[{"account_code": e["account_code"], "account_name": e["account_name"],
                                       "summary": e["summary"], "debit": e["debit"], "credit": e["credit"]}
                                     for e in entries],
                            user_id=state.current_user.get("id") if state.current_user else None,
                            ledger_id=lid,
                        )
                        state._dashboard_cache = None
                        show_toast(f"✅ 凭证 {voucher_no} 修改成功！", "success")
                        navigate("journal_list")
                    except _FormValidationError:
                        return
                    except Exception as e:
                        show_toast(f"❌ 修改失败: {e}", "error")
                    finally:
                        edit_save_btn.props(remove="loading")
                edit_save_btn.on_click(_on_edit_click)
            else:
                new_save_btn = ui.button("💾 保存凭证", color="primary", on_click=None).props("unelevated")
                async def _on_save_click():
                    """异步收集前端分录并提交新建记账凭证（草稿或直接过账）。"""
                    new_save_btn.props("loading")
                    try:
                        date_str = (date_input.value or "").strip()
                        desc = (desc_input.value or "").strip()
                        if not date_str:
                            show_toast("请填写凭证日期", "warning")
                            return
                        entries, total_dr, total_cr = await _collect_entries(_acct_map)
                        status = "draft" if save_draft.value else "posted"
                        created = VoucherService.create(
                            lid, date_str, desc,
                            entries=[{"account_code": e["account_code"], "account_name": e["account_name"],
                                       "summary": e["summary"], "debit": e["debit"], "credit": e["credit"]}
                                     for e in entries],
                            status=status,
                            user_id=state.current_user.get("id") if state.current_user else None,
                        )
                        vn_label = getattr(created, "voucher_no", None) or (created.get("voucher_no") if isinstance(created, dict) else str(created))
                        state._dashboard_cache = None
                        show_toast(f"✅ 凭证 {vn_label} 保存成功！", "success")
                        navigate("journal_list")
                    except _FormValidationError:
                        return
                    except Exception as e:
                        show_toast(f"❌ 保存失败: {e}", "error")
                    finally:
                        new_save_btn.props(remove="loading")
                new_save_btn.on_click(_on_save_click)
