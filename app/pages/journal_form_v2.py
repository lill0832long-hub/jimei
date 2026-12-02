"""凭证表单 v5 — 传统记账凭证格式（仿照标准会计凭证）"""
import html as html_mod
import json

from nicegui import ui

from app.components.state import state
from app.components.ui_helpers import show_toast, refresh_main
from app.services import AccountService, LedgerService, VoucherService


def _generate_voucher_no(lid, voucher_type="记"):
    """生成凭证号 — 用 SQL 直接查最大序号，避免全量加载"""
    from database.connection import get_conn, release_conn
    prefix = f"PZ{lid:02d}"
    try:
        conn = get_conn()
        row = conn.execute(
            "SELECT MAX(CAST(SUBSTR(voucher_no, ?) AS INTEGER)) as max_seq "
            "FROM vouchers WHERE ledger_id = ? AND voucher_no LIKE ?",
            (len(prefix) + 1, lid, f"{prefix}%")
        ).fetchone()
        max_seq = row["max_seq"] or 0 if row else 0
        return f"{prefix}{max_seq + 1:06d}"
    except Exception:
        return f"{prefix}000001"
    finally:
        try:
            release_conn(conn)
        except Exception:
            pass


def show_new_voucher_dialog():
    if not state.selected_ledger_id:
        ledgers = LedgerService.get_all()
        if ledgers:
            state.selected_ledger_id = ledgers[0]["id"]
        else:
            show_toast("请先创建账套", "error")
            return
    _render_voucher_form_dialog()


def show_edit_voucher_dialog(detail):
    _render_voucher_form_dialog(detail=detail)


# ─── 交互 JS ───
_VC_JS = '''
<script>
if (!window.v5init) {
    window.v5init = true;

    window.v5calcTotals = function() {
        var rows = document.querySelectorAll('#vcBody tr');
        var tDr = 0, tCr = 0;
        rows.forEach(function(row, idx) {
            var dr = parseFloat(row.querySelector('[name$="_dr"]').value) || 0;
            var cr = parseFloat(row.querySelector('[name$="_cr"]').value) || 0;
            tDr += dr; tCr += cr;
            var seqTd = row.querySelector('.vctd-seq');
            if (seqTd) seqTd.textContent = idx + 1;
        });
        var drEl = document.getElementById('vcDrTotal');
        var crEl = document.getElementById('vcCrTotal');
        var balEl = document.getElementById('vcBalance');
        if (drEl) drEl.textContent = '¥' + tDr.toFixed(2);
        if (crEl) crEl.textContent = '¥' + tCr.toFixed(2);
        if (balEl) {
            var diff = Math.abs(tDr - tCr);
            balEl.textContent = diff < 0.01 ? '借贷平衡' : '差额 ¥' + diff.toFixed(2);
            balEl.className = diff < 0.01 ? 'vc-balance-ok' : 'vc-balance-bad';
        }
    };

    window.v5delRow = function(btn) {
        var row = btn.closest('tr');
        var tbody = row.closest('tbody');
        if (tbody && tbody.querySelectorAll('tr').length > 1) {
            row.remove();
            v5calcTotals();
        }
    };

    window.v5addRow = function(acctOpts) {
        var tbody = document.getElementById('vcBody');
        if (!tbody) return;
        var idx = tbody.querySelectorAll('tr').length;
        var tr = document.createElement('tr');
        tr.innerHTML =
            '<td class="vctd vctd-seq">' + (idx+1) + '</td>'
            + '<td class="vctd vctd-summary"><input type="text" class="vctd-inp" name="r' + idx + '_summ" placeholder="摘要" /></td>'
            + '<td class="vctd vctd-acct"><select class="vctd-sel" name="r' + idx + '_acct">' + acctOpts + '</select></td>'
            + '<td class="vctd vctd-debit"><input type="number" class="vctd-inp vctd-num" name="r' + idx + '_dr" placeholder="0.00" step="0.01" min="0" /></td>'
            + '<td class="vctd vctd-credit"><input type="number" class="vctd-inp vctd-num" name="r' + idx + '_cr" placeholder="0.00" step="0.01" min="0" /></td>'
            + '<td class="vctd vctd-op"><button type="button" class="vctd-del-btn" onclick="v5delRow(this)">&times;</button></td>';
        tbody.appendChild(tr);
        tr.querySelectorAll('.vctd-num').forEach(function(inp) {
            inp.addEventListener('input', v5calcTotals);
        });
        v5calcTotals();
    };

    function _v5EscAttr(v) {
        return String(v == null ? '' : v)
            .replace(/&/g, '&amp;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;');
    }

    window.v5rebuildTable = function(acctOpts, entries) {
        var tbody = document.getElementById('vcBody');
        if (!tbody) return;
        tbody.innerHTML = '';
        entries.forEach(function(e, idx) {
            var safeCode = _v5EscAttr(e.acct_code || '');
            var sel = safeCode ? acctOpts.replace('value="' + safeCode + '"', 'value="' + safeCode + '" selected') : acctOpts;
            var tr = document.createElement('tr');
            tr.innerHTML =
                '<td class="vctd vctd-seq">' + (idx+1) + '</td>'
                + '<td class="vctd vctd-summary"><input type="text" class="vctd-inp" name="r' + idx + '_summ" value="' + _v5EscAttr(e.summary || '') + '" placeholder="摘要" /></td>'
                + '<td class="vctd vctd-acct"><select class="vctd-sel" name="r' + idx + '_acct">' + sel + '</select></td>'
                + '<td class="vctd vctd-debit"><input type="number" class="vctd-inp vctd-num" name="r' + idx + '_dr" value="' + _v5EscAttr(e.debit || '') + '" placeholder="0.00" step="0.01" min="0" /></td>'
                + '<td class="vctd vctd-credit"><input type="number" class="vctd-inp vctd-num" name="r' + idx + '_cr" value="' + _v5EscAttr(e.credit || '') + '" placeholder="0.00" step="0.01" min="0" /></td>'
                + '<td class="vctd vctd-op"><button type="button" class="vctd-del-btn" onclick="v5delRow(this)">&times;</button></td>';
            tbody.appendChild(tr);
            tr.querySelectorAll('.vctd-num').forEach(function(inp) {
                inp.addEventListener('input', v5calcTotals);
            });
        });
        v5calcTotals();
    };

    window.v5collectEntries = function() {
        var rows = document.querySelectorAll('#vcBody tr');
        var entries = [];
        rows.forEach(function(row) {
            var summ = row.querySelector('[name$="_summ"]').value;
            var acct = row.querySelector('[name$="_acct"]').value;
            var dr = parseFloat(row.querySelector('[name$="_dr"]').value) || 0;
            var cr = parseFloat(row.querySelector('[name$="_cr"]').value) || 0;
            entries.push({summary: summ, acct_code: acct, debit: dr, credit: cr});
        });
        return JSON.stringify(entries);
    };
}
</script>
'''


def _render_voucher_form_dialog(detail=None):
    """凭证表单 v5 — 传统记账凭证格式（JS 引擎已常驻 script.js）"""
    d = ui.dialog()
    is_edit = detail is not None

    _acct_data = AccountService.get_all()
    acct_opts_list = sorted([(a["code"], f"{a['code']} {a['name']}") for a in _acct_data])
    _acct_map = {a["code"]: a for a in _acct_data}

    # 初始化分录数据
    init_entries = []
    if is_edit and detail:
        for entry in detail.get("entries", []):
            init_entries.append({
                "acct_code": entry.get("account_code", ""),
                "summary": entry.get("summary", ""),
                "debit": str(entry.get("debit", 0) or ""),
                "credit": str(entry.get("credit", 0) or ""),
            })
    while len(init_entries) < 6:
        init_entries.append({"acct_code": "", "summary": "", "debit": "", "credit": ""})

    # 科目选项 HTML
    _acct_opts_base = '<option value="">— 选择科目 —</option>' + ''.join(
        f'<option value="{html_mod.escape(str(c), quote=True)}">{html_mod.escape(disp)}</option>'
        for c, disp in acct_opts_list
    )

    def _acct_options_html(selected_code=""):
        if selected_code:
            safe_sel = html_mod.escape(str(selected_code), quote=True)
            return _acct_opts_base.replace(
                f'value="{safe_sel}"',
                f'value="{safe_sel}" selected'
            )
        return _acct_opts_base

    # 凭证数据
    from datetime import date as _date
    vtype_opts = {"记": "记", "收": "收", "付": "付"}
    default_vtype = detail.get("voucher_type", "记") if is_edit else "记"
    _today = _date.today()
    _default_new_date = (
        _today.isoformat()
        if (_today.year == state.selected_year and _today.month == state.selected_month)
        else f"{state.selected_year:04d}-{state.selected_month:02d}-01"
    )
    default_date = detail.get("date", "") if is_edit else _default_new_date
    default_desc = detail.get("description", "") if is_edit else ""
    vn = detail.get("voucher_no", "") if is_edit else _generate_voucher_no(state.selected_ledger_id)
    attach_count = detail.get("attach_count", 0) if is_edit else 0

    # 构建分录表格行
    def _build_rows_html(entries):
        rows = ""
        for i, e in enumerate(entries):
            acct_sel = _acct_options_html(e.get("acct_code", ""))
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
        rows = _build_rows_html(entries)
        tDr = sum(float(e.get("debit", 0) or 0) for e in entries)
        tCr = sum(float(e.get("credit", 0) or 0) for e in entries)
        return f'''<table class="vctable" id="vcTable">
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
</table>'''

    # ── 渲染对话框 ──
    with d, ui.card().classes("vcdialog"):
        # ── 凭证头部（标题 + 凭证字/号/日期）──
        with ui.card_section().classes("vcheader"):
            ui.label("记 账 凭 证").classes("vc-doc-title")
            with ui.row().classes("w-full items-center justify-between"):
                with ui.row().classes("items-center gap-2"):
                    ui.label("凭证字：").classes("vc-field-label")
                    vtype_sel = ui.select(vtype_opts, value=default_vtype) \
                        .props("outlined dense").classes("vctype-sel")
                ui.label(f"No. {vn}").classes("vc-vno-text")
                with ui.row().classes("items-center gap-2"):
                    ui.label("日期：").classes("vc-field-label")
                    date_input = ui.input(value=default_date) \
                        .props("type=date outlined dense").classes("vcdate-inp")

        # ── 摘要 + 附件 ──
        with ui.card_section().classes("vcsection-meta"):
            with ui.row().classes("items-center gap-2"):
                ui.label("摘要：").classes("vc-field-label vc-field-label-bold")
                desc_input = ui.input(value=default_desc, placeholder="请输入凭证摘要...") \
                    .props("outlined dense").classes("vcsummary-inp")
            with ui.row().classes("items-center gap-2"):
                ui.label("附件：").classes("vc-field-label")
                attach_input = ui.number(value=attach_count, precision=0) \
                    .props("outlined dense").classes("vcattach-inp")
                ui.label("张").classes("vc-field-label")

        # ── 凭证模板（仅新增时显示）──
        if not is_edit:
            try:
                _templates = VoucherService.get_templates(state.selected_ledger_id) if state.selected_ledger_id else []
            except Exception:
                _templates = []
            if _templates:
                with ui.card_section().classes("vcsection-tpl"):
                    ui.icon("description", size="sm").classes("vc-tpl-icon")
                    ui.label("模板").classes("vc-tpl-label")
                    template_opts = {t["id"]: t["name"] for t in _templates}
                    template_select = ui.select(
                        options=template_opts, value=None, label="选择"
                    ).props("outlined dense clearable").classes("w-44")

                    def _on_tpl_apply():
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
                            acct_opts_json = json.dumps(_acct_options_html())
                            entries_json = json.dumps(new_entries)
                            ui.run_javascript(
                                f"if (typeof v5rebuildTable === 'function') "
                                f"{{ v5rebuildTable({acct_opts_json}, {entries_json}); }}"
                            )
                            show_toast(f"已应用模板：{tpl['name']}", "success")
                        except Exception as e:
                            show_toast(f"应用模板失败: {e}", "error")

                    ui.button("应用", on_click=_on_tpl_apply) \
                        .props("dense color=warning").classes("px-3 text-xs")

        # ── 分录明细表格 ──
        with ui.card_section().classes("vcsection-table"):
            table_html = _build_table_html(init_entries)
            ui.html(table_html, sanitize=False)

        # ── 底部签章 ──
        with ui.card_section().classes("vcsection-footer"):
            with ui.row().classes("gap-6 items-center"):
                ui.button(
                    "➕ 添加分录行",
                    on_click=lambda: ui.run_javascript(f"if(typeof v5addRow==='function') v5addRow({json.dumps(_acct_options_html())});"),
                ).props("flat dense no-caps color=primary").classes("text-xs")
                maker = state.current_user.get('username', '') if state.current_user else ''
                ui.label(f"制单人：{maker}").classes("vc-sign-label")
                ui.label("审核人：").classes("vc-sign-label")
                ui.label("记账人：").classes("vc-sign-label")
                ui.label("出纳人：").classes("vc-sign-label")
            with ui.row().classes("gap-2"):
                ui.button("🖨️ 打印", on_click=lambda: ui.run_javascript("window.print();")) \
                    .props("dense").classes("vc-action-btn-sm")
                ui.button("取消", on_click=d.close).props("flat").classes("vc-action-btn-sm")

        # ── 保存按钮（底部独立区域）──
        with ui.card_section().classes("vcsection-save"):
            if not is_edit:
                save_draft = ui.checkbox("存为草稿", value=False).classes("text-xs mr-4")
            if is_edit:
                edit_save_btn = ui.button("💾 保存修改", color="primary", on_click=None).props("unelevated")
                async def _on_edit_click():
                    edit_save_btn.props("loading")
                    try:
                        await _do_edit_v3(d, detail.get("voucher_no", ""), date_input.value, desc_input.value, _acct_map)
                    finally:
                        edit_save_btn.props(remove="loading")
                edit_save_btn.on_click(_on_edit_click)
            else:
                new_save_btn = ui.button("💾 保存凭证", color="primary", on_click=None).props("unelevated")
                async def _on_save_click():
                    new_save_btn.props("loading")
                    try:
                        await _do_save_v3(d, date_input=date_input, desc_input=desc_input, save_draft=save_draft, acct_map=_acct_map)
                    finally:
                        new_save_btn.props(remove="loading")
                new_save_btn.on_click(_on_save_click)

    d.open()


class _FormValidationError(ValueError):
    """前端表单校验已弹提示的受控异常，避免重复弹窗。"""


async def _collect_entries(acct_map):
    """从 JS 收集分录数据并执行完整双式记账校验"""
    raw = await ui.run_javascript("return v5collectEntries();")
    if raw is None or raw == "undefined" or raw == "null":
        show_toast("凭证表格尚未加载完成，请稍后重试", "warning")
        raise _FormValidationError("表格未加载")
    try:
        entries_raw = json.loads(raw) if isinstance(raw, str) else json.loads(str(raw))
    except Exception as e:
        show_toast(f"数据收集失败: {e}", "error")
        raise _FormValidationError(str(e)) from e

    entries = []
    total_debit = 0.0
    total_credit = 0.0
    for i, row in enumerate(entries_raw):
        acct_code = row.get("acct_code", "").strip()
        summary = row.get("summary", "").strip()
        debit = float(row.get("debit", 0) or 0)
        credit = float(row.get("credit", 0) or 0)

        if not acct_code and debit == 0 and credit == 0:
            continue
        if not acct_code:
            show_toast(f"第 {i + 1} 行：请选择会计科目", "warning")
            raise _FormValidationError(f"第 {i + 1} 行缺少科目")
        if debit < 0 or credit < 0:
            show_toast(f"第 {i + 1} 行：借贷金额不能为负数", "warning")
            raise _FormValidationError(f"第 {i + 1} 行金额为负")
        if debit > 0 and credit > 0:
            show_toast(f"第 {i + 1} 行：同一分录不能同时填写借方和贷方", "warning")
            raise _FormValidationError(f"第 {i + 1} 行同时存在借贷方")
        if debit == 0 and credit == 0:
            show_toast(f"第 {i + 1} 行：请填写借方或贷方金额", "warning")
            raise _FormValidationError(f"第 {i + 1} 行金额为零")

        acct_info = acct_map.get(acct_code, {})
        entries.append({
            "account_code": acct_code,
            "account_name": acct_info.get("name", ""),
            "summary": summary,
            "debit": debit,
            "credit": credit,
        })
        total_debit += debit
        total_credit += credit

    if not entries:
        show_toast("请至少填写一条有效分录", "warning")
        raise _FormValidationError("空分录")

    if len(entries) < 2:
        show_toast("凭证至少需要两条分录", "warning")
        raise _FormValidationError("分录行数不足")

    if total_debit <= 0 or total_credit <= 0:
        show_toast("凭证借贷金额合计必须大于 0", "warning")
        raise _FormValidationError("金额合计为零")

    diff = abs(total_debit - total_credit)
    if diff > 0.01:
        show_toast(f"借贷不平衡，差额 ¥{diff:.2f}", "warning")
        raise _FormValidationError(f"借贷不平衡: {diff}")

    return entries, total_debit, total_credit


async def _do_save_v3(d, date_input, desc_input, save_draft, acct_map):
    try:
        lid = state.selected_ledger_id
        date_str = (date_input.value or "").strip()
        desc = (desc_input.value or "").strip()
        if not date_str:
            show_toast("请填写凭证日期", "warning")
            return
        entries, total_dr, total_cr = await _collect_entries(acct_map)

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
        d.close()
        show_toast(f"✅ 凭证 {vn_label} 保存成功！", "success")
        refresh_main()
    except _FormValidationError:
        return
    except Exception as e:
        show_toast(f"❌ 保存失败: {e}", "error")


async def _do_edit_v3(d, voucher_no, date_str, desc, acct_map):
    try:
        clean_date = (date_str or "").strip()
        if not clean_date:
            show_toast("请填写凭证日期", "warning")
            return
        entries, total_dr, total_cr = await _collect_entries(acct_map)

        VoucherService.update(
            voucher_no, date_str=clean_date, description=(desc or "").strip(),
            entries=[{"account_code": e["account_code"], "account_name": e["account_name"],
                       "summary": e["summary"], "debit": e["debit"], "credit": e["credit"]}
                     for e in entries],
            user_id=state.current_user.get("id") if state.current_user else None,
            ledger_id=state.selected_ledger_id,
        )
        d.close()
        show_toast(f"✅ 凭证 {voucher_no} 修改成功！", "success")
        refresh_main()
    except _FormValidationError:
        return
    except Exception as e:
        show_toast(f"❌ 修改失败: {e}", "error")
