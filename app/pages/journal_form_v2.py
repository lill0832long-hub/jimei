"""凭证表单 v5 — 传统记账凭证格式（仿照标准会计凭证）"""
import html as html_mod
import inspect
import json
import uuid

from nicegui import ui

from app.components.state import state
from app.components.ui_helpers import show_toast, refresh_main
from app.services import AccountService, AuthService, VoucherService
from app.utils.error_messages import friendly_error


def _create_voucher_idempotent(
    lid, date_str, desc, entries, status, user_id, idempotency_key=None, actor=None
):
    """调用凭证服务创建凭证并兼容透传表单级幂等键与当前 actor，防弱网重复入账并校验 RBAC。"""
    kwargs = {
        "entries": entries,
        "status": status,
        "user_id": user_id,
    }
    resolved_actor = actor if actor is not None else state.current_user
    try:
        sig = inspect.signature(VoucherService.create)
        if idempotency_key and "idempotency_key" in sig.parameters:
            kwargs["idempotency_key"] = idempotency_key
        if resolved_actor is not None and "actor" in sig.parameters:
            kwargs["actor"] = resolved_actor
    except Exception:
        pass
    return VoucherService.create(lid, date_str, desc, **kwargs)


def _update_voucher_with_actor(voucher_no, **kwargs):
    """调用凭证服务更新凭证并兼容透传当前登录 actor 以强制 RBAC 与制单归属校验。"""
    call_kwargs = dict(kwargs)
    actor = state.current_user
    if actor is not None:
        try:
            sig = inspect.signature(VoucherService.update)
            if "actor" in sig.parameters:
                call_kwargs["actor"] = actor
        except Exception:
            pass
    return VoucherService.update(voucher_no, **call_kwargs)


def _dedupe_templates(templates):
    """对历史重复写入的同名系统凭证模板去重，保留全部自定义模板与首个标准系统模板。"""
    deduped = []
    seen_sys = set()
    for tpl in templates or []:
        if tpl.get("is_system"):
            sig = (tpl.get("name", ""), tpl.get("category", ""), tpl.get("description", ""))
            if sig in seen_sys:
                continue
            seen_sys.add(sig)
        deduped.append(tpl)
    return deduped


def _compact_acct_option_html(selected_code, acct_disp_map, fallback_name=""):
    """生成轻量单行科目选项 HTML（初始仅含占位项与已选科目，支持历史停用科目名称回退）。"""
    base = '<option value="">— 选择科目 —</option>'
    if selected_code:
        safe_code = html_mod.escape(str(selected_code), quote=True)
        if selected_code in acct_disp_map:
            disp = acct_disp_map[selected_code]
        elif fallback_name:
            disp = f"{selected_code} {fallback_name}"
        else:
            disp = str(selected_code)
        safe_disp = html_mod.escape(str(disp))
        return f'{base}<option value="{safe_code}" selected>{safe_disp}</option>'
    return base


def _build_mobile_cards_html(entries, acct_disp_map):
    """生成手机端原生分录卡片流初始 HTML（每卡含科目、摘要、借/贷分段按钮与 >=16px 金额输入）。"""
    active = []
    for idx, e in enumerate(entries):
        has_val = bool(
            (e.get("acct_code") or "").strip()
            or (e.get("summary") or "").strip()
            or float(e.get("debit", 0) or 0) > 0
            or float(e.get("credit", 0) or 0) > 0
        )
        if has_val or idx < 2:
            active.append((idx, e))
    if len(active) < 2:
        for idx, e in enumerate(entries):
            if all(a_idx != idx for a_idx, _ in active):
                active.append((idx, e))
            if len(active) >= 2:
                break

    cards = []
    for card_pos, (row_idx, e) in enumerate(active):
        dr = float(e.get("debit", 0) or 0)
        cr = float(e.get("credit", 0) or 0)
        if cr > 0 and dr == 0:
            direction = "credit"
            amt_str = f"{cr:.2f}"
        elif dr > 0:
            direction = "debit"
            amt_str = f"{dr:.2f}"
        else:
            direction = "debit" if card_pos % 2 == 0 else "credit"
            amt_str = ""
        acct_sel = _compact_acct_option_html(e.get("acct_code", ""), acct_disp_map, fallback_name=e.get("acct_name", ""))
        summ_val = html_mod.escape(e.get("summary", "") or "", quote=True)
        dr_cls = " is-active" if direction == "debit" else ""
        cr_cls = " is-active" if direction == "credit" else ""
        cards.append(
            f'<div class="vc-entry-card" data-row-idx="{row_idx}" data-dir="{direction}">'
            f'<div class="vc-entry-card__head">'
            f'<span class="vc-entry-card__seq">分录 #{card_pos + 1}</span>'
            f'<button type="button" class="vc-entry-card__del" onclick="window.__nivoVcCards && window.__nivoVcCards.delCard(this)">✕ 删除</button>'
            f'</div>'
            f'<div class="vc-entry-card__field">'
            f'<label class="vc-card-lbl">会计科目</label>'
            f'<select class="vctd-sel vc-card-sel" data-vc-field="acct">{acct_sel}</select>'
            f'</div>'
            f'<div class="vc-entry-card__field">'
            f'<label class="vc-card-lbl">摘要</label>'
            f'<input type="text" class="vc-card-inp" data-vc-field="summ" value="{summ_val}" placeholder="输入分录摘要..." />'
            f'</div>'
            f'<div class="vc-entry-card__field">'
            f'<label class="vc-card-lbl">方向与金额</label>'
            f'<div class="vc-entry-card__money-row">'
            f'<div class="vc-dir-seg">'
            f'<button type="button" class="vc-dir-btn vc-dir-btn--dr{dr_cls}" data-dir="debit" onclick="window.__nivoVcCards && window.__nivoVcCards.setDir(this, \'debit\')">借方</button>'
            f'<button type="button" class="vc-dir-btn vc-dir-btn--cr{cr_cls}" data-dir="credit" onclick="window.__nivoVcCards && window.__nivoVcCards.setDir(this, \'credit\')">贷方</button>'
            f'</div>'
            f'<input type="number" inputmode="decimal" step="0.01" min="0" class="vc-card-amt" data-vc-field="amt" value="{html_mod.escape(amt_str, quote=True)}" placeholder="0.00" />'
            f'</div>'
            f'</div>'
            f'</div>'
        )
    return "".join(cards)


def _build_voucher_editor_html(entries, acct_disp_map):
    """构建响应式双视图凭证分录编辑器（桌面/平板传统表格 + 手机端原生卡片流与吸底平衡条）。"""
    rows = ""
    for i, e in enumerate(entries):
        acct_sel = _compact_acct_option_html(e.get("acct_code", ""), acct_disp_map, fallback_name=e.get("acct_name", ""))
        summ_val = html_mod.escape(e.get("summary", "") or "", quote=True)
        debit_val = html_mod.escape(str(e.get("debit", "") or ""), quote=True)
        credit_val = html_mod.escape(str(e.get("credit", "") or ""), quote=True)
        rows += f'''<tr>
            <td class="vctd vctd-seq">{i + 1}</td>
            <td class="vctd vctd-summary"><input type="text" class="vctd-inp" name="r{i}_summ" value="{summ_val}" placeholder="摘要" /></td>
            <td class="vctd vctd-acct"><select class="vctd-sel" name="r{i}_acct">{acct_sel}</select></td>
            <td class="vctd vctd-debit"><input type="number" class="vctd-inp vctd-num" name="r{i}_dr" value="{debit_val}" placeholder="0.00" step="0.01" min="0" /></td>
            <td class="vctd vctd-credit"><input type="number" class="vctd-inp vctd-num" name="r{i}_cr" value="{credit_val}" placeholder="0.00" step="0.01" min="0" /></td>
            <td class="vctd vctd-op"><button type="button" class="vctd-del-btn" onclick="v5delRow(this)">&times;</button></td>
        </tr>'''

    tDr = sum(float(e.get("debit", 0) or 0) for e in entries)
    tCr = sum(float(e.get("credit", 0) or 0) for e in entries)
    diff = abs(tDr - tCr)
    if tDr == 0 and tCr == 0:
        bal_txt, bal_cls = "请填写借贷分录", "vc-balance-ok"
    elif diff < 0.01:
        bal_txt, bal_cls = "✓ 借贷平衡", "vc-balance-ok"
    else:
        bal_txt, bal_cls = f"借贷不平衡（差额 ¥{diff:.2f}）", "vc-balance-bad"

    cards_html = _build_mobile_cards_html(entries, acct_disp_map)
    return f'''<div class="vc-editor-root">
<div class="vc-view-mode-bar">
    <span class="vc-view-mode-hint">分录录入视图</span>
    <div class="vc-view-mode-seg">
        <button type="button" class="vc-mode-btn vc-mode-btn--cards is-active" onclick="window.__nivoVcCards && window.__nivoVcCards.setMode(this, 'cards')">📱 卡片录入</button>
        <button type="button" class="vc-mode-btn vc-mode-btn--table" onclick="window.__nivoVcCards && window.__nivoVcCards.setMode(this, 'table')">📊 表格视图</button>
    </div>
</div>
<div class="vc-mobile-wrap">
    <div class="vc-mobile-balance-bar">
        <div class="vc-mbal-nums">
            <span>借方合计：<strong class="vc-mbal-dr">¥{tDr:.2f}</strong></span>
            <span>贷方合计：<strong class="vc-mbal-cr">¥{tCr:.2f}</strong></span>
        </div>
        <span class="vc-mbal-status {bal_cls}">{bal_txt}</span>
    </div>
    <div class="vc-mobile-cards">{cards_html}</div>
    <button type="button" class="vc-mobile-add-btn" onclick="window.__nivoVcCards && window.__nivoVcCards.addCard(this)">＋ 添加分录</button>
</div>
<div class="vc-table-scroll"><table class="vctable" id="vcTable">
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
            <span id="vcBalance" class="{bal_cls}">{bal_txt}</span>
        </td>
    </tr>
</tfoot>
</table></div>
</div>'''


def _register_acct_opts_js(acct_opts_base: str):
    """在客户端单份缓存科目下拉 HTML、按需水合科目选项并注册手机原生分录卡片双向同步引擎（纯 ES5）。"""
    opts_json = json.dumps(acct_opts_base)
    ui.run_javascript(
        f"window.__nivoAcctOptsHtml = {opts_json};"
        "if (!window.__nivoVcAcctHydrateBound) {"
        "  window.__nivoVcAcctHydrateBound = true;"
        "  var hydrate = function(e) {"
        "    var sel = e.target && e.target.closest ? e.target.closest('select.vctd-sel') : null;"
        "    if (!sel || sel.dataset.hydrated === '1' || !window.__nivoAcctOptsHtml) return;"
        "    var cur = sel.value || '';"
        "    var curOpt = (sel.selectedIndex >= 0 && sel.options) ? sel.options[sel.selectedIndex] : null;"
        "    var curText = curOpt ? (curOpt.textContent || cur) : cur;"
        "    sel.innerHTML = window.__nivoAcctOptsHtml;"
        "    if (cur) {"
        "      sel.value = cur;"
        "      if (sel.value !== cur) {"
        "        var extra = document.createElement('option');"
        "        extra.value = cur;"
        "        extra.textContent = curText || cur;"
        "        extra.selected = true;"
        "        sel.insertBefore(extra, sel.options[1] || null);"
        "        sel.value = cur;"
        "      }"
        "    }"
        "    sel.dataset.hydrated = '1';"
        "  };"
        "  document.addEventListener('touchstart', hydrate, { capture: true, passive: true });"
        "  document.addEventListener('pointerdown', hydrate, true);"
        "  document.addEventListener('mousedown', hydrate, true);"
        "  document.addEventListener('focusin', hydrate, true);"
        "}"
        "if (!window.__nivoVcCards) {"
        "  (function() {"
        "    function _esc(s) {"
        "      return String(s == null ? '' : s).replace(/&/g,'&amp;').replace(/\"/g,'&quot;').replace(/</g,'&lt;').replace(/>/g,'&gt;');"
        "    }"
        "    function _activeRoot() {"
        "      var dlg = document.querySelector('.q-dialog .vc-editor-root');"
        "      if (dlg && dlg.offsetParent !== null) return dlg;"
        "      var all = document.querySelectorAll('.vc-editor-root');"
        "      for (var i = all.length - 1; i >= 0; i--) {"
        "        if (all[i].offsetParent !== null) return all[i];"
        "      }"
        "      return all[0] || null;"
        "    }"
        "    function _ensureRow(root, rowIdx) {"
        "      var tbody = root && root.querySelector('#vcBody');"
        "      if (!tbody) return null;"
        "      while (tbody.querySelectorAll('tr').length <= rowIdx) {"
        "        var idx = tbody.querySelectorAll('tr').length;"
        "        var tr = document.createElement('tr');"
        "        tr.innerHTML ="
        "          '<td class=\"vctd vctd-seq\">' + (idx + 1) + '</td>' +"
        "          '<td class=\"vctd vctd-summary\"><input type=\"text\" class=\"vctd-inp\" name=\"r' + idx + '_summ\" placeholder=\"摘要\" /></td>' +"
        "          '<td class=\"vctd vctd-acct\"><select class=\"vctd-sel\" name=\"r' + idx + '_acct\"><option value=\"\">— 选择科目 —</option></select></td>' +"
        "          '<td class=\"vctd vctd-debit\"><input type=\"number\" class=\"vctd-inp vctd-num\" name=\"r' + idx + '_dr\" placeholder=\"0.00\" step=\"0.01\" min=\"0\" /></td>' +"
        "          '<td class=\"vctd vctd-credit\"><input type=\"number\" class=\"vctd-inp vctd-num\" name=\"r' + idx + '_cr\" placeholder=\"0.00\" step=\"0.01\" min=\"0\" /></td>' +"
        "          '<td class=\"vctd vctd-op\"><button type=\"button\" class=\"vctd-del-btn\" onclick=\"v5delRow(this)\">&times;</button></td>';"
        "        tbody.appendChild(tr);"
        "      }"
        "      return tbody.querySelectorAll('tr')[rowIdx] || null;"
        "    }"
        "    function _syncBalance(root) {"
        "      if (!root) return;"
        "      var table = root.querySelector('#vcTable');"
        "      if (table && typeof window.v5calcTotals === 'function') window.v5calcTotals(table);"
        "      var rows = table ? table.querySelectorAll('tbody tr') : [];"
        "      var tDr = 0, tCr = 0;"
        "      for (var i = 0; i < rows.length; i++) {"
        "        var drEl = rows[i].querySelector('[name$=\"_dr\"]');"
        "        var crEl = rows[i].querySelector('[name$=\"_cr\"]');"
        "        tDr += parseFloat(drEl ? drEl.value : 0) || 0;"
        "        tCr += parseFloat(crEl ? crEl.value : 0) || 0;"
        "      }"
        "      var mDr = root.querySelector('.vc-mbal-dr');"
        "      var mCr = root.querySelector('.vc-mbal-cr');"
        "      var mSt = root.querySelector('.vc-mbal-status');"
        "      if (mDr) mDr.textContent = '¥' + tDr.toFixed(2);"
        "      if (mCr) mCr.textContent = '¥' + tCr.toFixed(2);"
        "      if (mSt) {"
        "        var diff = Math.abs(tDr - tCr);"
        "        if (tDr === 0 && tCr === 0) { mSt.textContent = '请填写借贷分录'; mSt.className = 'vc-mbal-status vc-balance-ok'; }"
        "        else if (diff < 0.01) { mSt.textContent = '✓ 借贷平衡'; mSt.className = 'vc-mbal-status vc-balance-ok'; }"
        "        else { mSt.textContent = '借贷不平衡（差额 ¥' + diff.toFixed(2) + '）'; mSt.className = 'vc-mbal-status vc-balance-bad'; }"
        "      }"
        "    }"
        "    function _syncCardToRow(card) {"
        "      var root = card && card.closest ? card.closest('.vc-editor-root') : null;"
        "      if (!root) return;"
        "      var rowIdx = parseInt(card.getAttribute('data-row-idx') || '0', 10);"
        "      var tr = _ensureRow(root, rowIdx);"
        "      if (!tr) return;"
        "      var acctSel = card.querySelector('[data-vc-field=\"acct\"]');"
        "      var summInp = card.querySelector('[data-vc-field=\"summ\"]');"
        "      var amtInp = card.querySelector('[data-vc-field=\"amt\"]');"
        "      var dir = card.getAttribute('data-dir') || 'debit';"
        "      var tAcct = tr.querySelector('[name$=\"_acct\"]');"
        "      var tSumm = tr.querySelector('[name$=\"_summ\"]');"
        "      var tDr = tr.querySelector('[name$=\"_dr\"]');"
        "      var tCr = tr.querySelector('[name$=\"_cr\"]');"
        "      if (tAcct && acctSel) {"
        "        var code = acctSel.value || '';"
        "        tAcct.value = code;"
        "        if (code && tAcct.value !== code) {"
        "          var opt = document.createElement('option');"
        "          opt.value = code;"
        "          opt.textContent = (acctSel.options[acctSel.selectedIndex] || {}).textContent || code;"
        "          opt.selected = true;"
        "          tAcct.appendChild(opt);"
        "          tAcct.value = code;"
        "        }"
        "      }"
        "      if (tSumm && summInp) tSumm.value = summInp.value || '';"
        "      var rawAmt = amtInp ? String(amtInp.value || '').trim() : '';"
        "      if (tDr && tCr) {"
        "        if (dir === 'credit') { tDr.value = ''; tCr.value = rawAmt; }"
        "        else { tDr.value = rawAmt; tCr.value = ''; }"
        "      }"
        "      _syncBalance(root);"
        "    }"
        "    function _buildCardNode(rowIdx, seqNum, acctCode, acctLabel, summ, dir, amtStr) {"
        "      var div = document.createElement('div');"
        "      div.className = 'vc-entry-card';"
        "      div.setAttribute('data-row-idx', String(rowIdx));"
        "      div.setAttribute('data-dir', dir);"
        "      var optHtml = '<option value=\"\">— 选择科目 —</option>';"
        "      if (acctCode) optHtml += '<option value=\"' + _esc(acctCode) + '\" selected>' + _esc(acctLabel || acctCode) + '</option>';"
        "      div.innerHTML ="
        "        '<div class=\"vc-entry-card__head\">' +"
        "        '<span class=\"vc-entry-card__seq\">分录 #' + seqNum + '</span>' +"
        "        '<button type=\"button\" class=\"vc-entry-card__del\" onclick=\"window.__nivoVcCards && window.__nivoVcCards.delCard(this)\">✕ 删除</button>' +"
        "        '</div>' +"
        "        '<div class=\"vc-entry-card__field\"><label class=\"vc-card-lbl\">会计科目</label>' +"
        "        '<select class=\"vctd-sel vc-card-sel\" data-vc-field=\"acct\">' + optHtml + '</select></div>' +"
        "        '<div class=\"vc-entry-card__field\"><label class=\"vc-card-lbl\">摘要</label>' +"
        "        '<input type=\"text\" class=\"vc-card-inp\" data-vc-field=\"summ\" value=\"' + _esc(summ) + '\" placeholder=\"输入分录摘要...\" /></div>' +"
        "        '<div class=\"vc-entry-card__field\"><label class=\"vc-card-lbl\">方向与金额</label>' +"
        "        '<div class=\"vc-entry-card__money-row\"><div class=\"vc-dir-seg\">' +"
        "        '<button type=\"button\" class=\"vc-dir-btn vc-dir-btn--dr' + (dir === 'debit' ? ' is-active' : '') + '\" data-dir=\"debit\" onclick=\"window.__nivoVcCards && window.__nivoVcCards.setDir(this, \\'debit\\')\">借方</button>' +"
        "        '<button type=\"button\" class=\"vc-dir-btn vc-dir-btn--cr' + (dir === 'credit' ? ' is-active' : '') + '\" data-dir=\"credit\" onclick=\"window.__nivoVcCards && window.__nivoVcCards.setDir(this, \\'credit\\')\">贷方</button>' +"
        "        '</div><input type=\"number\" inputmode=\"decimal\" step=\"0.01\" min=\"0\" class=\"vc-card-amt\" data-vc-field=\"amt\" value=\"' + _esc(amtStr) + '\" placeholder=\"0.00\" /></div></div>';"
        "      return div;"
        "    }"
        "    function _syncFromTable(root) {"
        "      root = root || _activeRoot();"
        "      if (!root) return;"
        "      var box = root.querySelector('.vc-mobile-cards');"
        "      var rows = root.querySelectorAll('#vcBody tr');"
        "      if (!box) return;"
        "      box.innerHTML = '';"
        "      var picked = [];"
        "      for (var i = 0; i < rows.length; i++) {"
        "        var r = rows[i];"
        "        var sEl = r.querySelector('[name$=\"_summ\"]');"
        "        var aEl = r.querySelector('[name$=\"_acct\"]');"
        "        var dEl = r.querySelector('[name$=\"_dr\"]');"
        "        var cEl = r.querySelector('[name$=\"_cr\"]');"
        "        var ac = aEl ? (aEl.value || '') : '';"
        "        var al = (aEl && aEl.selectedIndex >= 0 && aEl.options[aEl.selectedIndex]) ? aEl.options[aEl.selectedIndex].textContent : ac;"
        "        var sm = sEl ? (sEl.value || '') : '';"
        "        var dr = parseFloat(dEl ? dEl.value : 0) || 0;"
        "        var cr = parseFloat(cEl ? cEl.value : 0) || 0;"
        "        if (ac || sm || dr > 0 || cr > 0 || i < 2) {"
        "          var dir = (cr > 0 && dr === 0) ? 'credit' : (dr > 0 ? 'debit' : (picked.length % 2 === 0 ? 'debit' : 'credit'));"
        "          var amtStr = cr > 0 && dr === 0 ? cr.toFixed(2) : (dr > 0 ? dr.toFixed(2) : '');"
        "          picked.push({ idx: i, ac: ac, al: al, sm: sm, dir: dir, amt: amtStr });"
        "        }"
        "      }"
        "      for (var j = 0; j < picked.length; j++) {"
        "        var p = picked[j];"
        "        box.appendChild(_buildCardNode(p.idx, j + 1, p.ac, p.al, p.sm, p.dir, p.amt));"
        "      }"
        "      _syncBalance(root);"
        "    }"
        "    window.__nivoVcCards = {"
        "      setMode: function(btn, mode) {"
        "        var root = btn && btn.closest ? btn.closest('.vc-editor-root') : _activeRoot();"
        "        if (!root) return;"
        "        if (mode === 'table') {"
        "          root.classList.add('vc-force-table'); root.classList.remove('vc-force-cards');"
        "        } else {"
        "          root.classList.add('vc-force-cards'); root.classList.remove('vc-force-table');"
        "          _syncFromTable(root);"
        "        }"
        "        var bCards = root.querySelector('.vc-mode-btn--cards');"
        "        var bTable = root.querySelector('.vc-mode-btn--table');"
        "        if (bCards) bCards.classList.toggle('is-active', mode !== 'table');"
        "        if (bTable) bTable.classList.toggle('is-active', mode === 'table');"
        "      },"
        "      setDir: function(btn, dir) {"
        "        var card = btn && btn.closest ? btn.closest('.vc-entry-card') : null;"
        "        if (!card) return;"
        "        card.setAttribute('data-dir', dir);"
        "        var drBtn = card.querySelector('.vc-dir-btn--dr');"
        "        var crBtn = card.querySelector('.vc-dir-btn--cr');"
        "        if (drBtn) drBtn.classList.toggle('is-active', dir === 'debit');"
        "        if (crBtn) crBtn.classList.toggle('is-active', dir === 'credit');"
        "        _syncCardToRow(card);"
        "      },"
        "      addCard: function(btn) {"
        "        var root = btn && btn.closest ? btn.closest('.vc-editor-root') : _activeRoot();"
        "        if (!root) return;"
        "        var box = root.querySelector('.vc-mobile-cards');"
        "        if (!box) return;"
        "        var cards = box.querySelectorAll('.vc-entry-card');"
        "        var maxIdx = -1;"
        "        for (var i = 0; i < cards.length; i++) {"
        "          var ri = parseInt(cards[i].getAttribute('data-row-idx') || '0', 10);"
        "          if (ri > maxIdx) maxIdx = ri;"
        "        }"
        "        var nextIdx = maxIdx + 1;"
        "        _ensureRow(root, nextIdx);"
        "        var mDr = parseFloat(String((root.querySelector('.vc-mbal-dr') || {}).textContent || '').replace(/[^0-9.-]/g,'')) || 0;"
        "        var mCr = parseFloat(String((root.querySelector('.vc-mbal-cr') || {}).textContent || '').replace(/[^0-9.-]/g,'')) || 0;"
        "        var sugDir = (mDr > mCr) ? 'credit' : ((mCr > mDr) ? 'debit' : (cards.length % 2 === 0 ? 'debit' : 'credit'));"
        "        var node = _buildCardNode(nextIdx, cards.length + 1, '', '', '', sugDir, '');"
        "        box.appendChild(node);"
        "        _syncBalance(root);"
        "      },"
        "      addRowOrCard: function() {"
        "        var root = _activeRoot();"
        "        if (!root) {"
        "          if (typeof v5addRow === 'function') v5addRow('<option value=\"\">— 选择科目 —</option>');"
        "          return;"
        "        }"
        "        var mWrap = root.querySelector('.vc-mobile-wrap');"
        "        if (mWrap && mWrap.offsetParent !== null) {"
        "          window.__nivoVcCards.addCard();"
        "          return;"
        "        }"
        "        var tbody = root.querySelector('#vcBody');"
        "        if (!tbody) return;"
        "        var nextIdx = tbody.querySelectorAll('tr').length;"
        "        _ensureRow(root, nextIdx);"
        "        var table = root.querySelector('#vcTable');"
        "        if (typeof window.v5calcTotals === 'function' && table) {"
        "          window.v5calcTotals(table);"
        "        }"
        "      },"
        "      delCard: function(btn) {"
        "        var card = btn && btn.closest ? btn.closest('.vc-entry-card') : null;"
        "        var root = card && card.closest ? card.closest('.vc-editor-root') : null;"
        "        if (!card || !root) return;"
        "        var box = root.querySelector('.vc-mobile-cards');"
        "        var cards = box ? box.querySelectorAll('.vc-entry-card') : [];"
        "        var rowIdx = parseInt(card.getAttribute('data-row-idx') || '0', 10);"
        "        var rows = root.querySelectorAll('#vcBody tr');"
        "        var tr = rows[rowIdx];"
        "        if (cards.length <= 2) {"
        "          var sel = card.querySelector('[data-vc-field=\"acct\"]');"
        "          var inp = card.querySelector('[data-vc-field=\"summ\"]');"
        "          var amt = card.querySelector('[data-vc-field=\"amt\"]');"
        "          if (sel) sel.value = ''; if (inp) inp.value = ''; if (amt) amt.value = '';"
        "          _syncCardToRow(card);"
        "          return;"
        "        }"
        "        if (tr) {"
        "          ['[name$=\"_acct\"]','[name$=\"_summ\"]','[name$=\"_dr\"]','[name$=\"_cr\"]'].forEach(function(q){ var el = tr.querySelector(q); if (el) el.value = ''; });"
        "        }"
        "        card.remove();"
        "        var left = box.querySelectorAll('.vc-entry-card');"
        "        for (var i = 0; i < left.length; i++) {"
        "          var seq = left[i].querySelector('.vc-entry-card__seq');"
        "          if (seq) seq.textContent = '分录 #' + (i + 1);"
        "        }"
        "        _syncBalance(root);"
        "      },"
        "      syncFromTable: _syncFromTable,"
        "      collectEntries: function() {"
        "        var root = _activeRoot();"
        "        var table = root ? root.querySelector('#vcTable') : document.querySelector('#vcTable');"
        "        if (!table) return JSON.stringify([]);"
        "        var rows = table.querySelectorAll('tbody tr');"
        "        var out = [];"
        "        for (var i = 0; i < rows.length; i++) {"
        "          var r = rows[i];"
        "          var sEl = r.querySelector('[name$=\"_summ\"]');"
        "          var aEl = r.querySelector('[name$=\"_acct\"]');"
        "          var dEl = r.querySelector('[name$=\"_dr\"]');"
        "          var cEl = r.querySelector('[name$=\"_cr\"]');"
        "          out.push({ summary: sEl ? sEl.value : '', acct_code: aEl ? aEl.value : '', debit: parseFloat(dEl ? dEl.value : 0) || 0, credit: parseFloat(cEl ? cEl.value : 0) || 0 });"
        "        }"
        "        return JSON.stringify(out);"
        "      }"
        "    };"
        "    document.addEventListener('input', function(e) {"
        "      var card = e.target && e.target.closest ? e.target.closest('.vc-entry-card') : null;"
        "      if (card) _syncCardToRow(card);"
        "    });"
        "    document.addEventListener('change', function(e) {"
        "      var card = e.target && e.target.closest ? e.target.closest('.vc-entry-card') : null;"
        "      if (card) _syncCardToRow(card);"
        "    });"
        "    if (typeof window.v5rebuildTable === 'function' && !window.v5rebuildTable.__nivoCardWrapped) {"
        "      var _origRebuild = window.v5rebuildTable;"
        "      window.v5rebuildTable = function(acctOpts, entries) {"
        "        var root = _activeRoot();"
        "        var tbody = root ? root.querySelector('#vcBody') : null;"
        "        var table = root ? root.querySelector('#vcTable') : null;"
        "        if (tbody && table) {"
        "          tbody.innerHTML = '';"
        "          (entries || []).forEach(function(e, idx) {"
        "            var code = _esc(e.acct_code || '');"
        "            var sel = code ? String(acctOpts || '').replace('value=\"' + code + '\"', 'value=\"' + code + '\" selected') : String(acctOpts || '');"
        "            var tr = document.createElement('tr');"
        "            tr.innerHTML ="
        "              '<td class=\"vctd vctd-seq\">' + (idx + 1) + '</td>' +"
        "              '<td class=\"vctd vctd-summary\"><input type=\"text\" class=\"vctd-inp\" name=\"r' + idx + '_summ\" value=\"' + _esc(e.summary || '') + '\" placeholder=\"摘要\" /></td>' +"
        "              '<td class=\"vctd vctd-acct\"><select class=\"vctd-sel\" name=\"r' + idx + '_acct\">' + sel + '</select></td>' +"
        "              '<td class=\"vctd vctd-debit\"><input type=\"number\" class=\"vctd-inp vctd-num\" name=\"r' + idx + '_dr\" value=\"' + _esc(e.debit || '') + '\" placeholder=\"0.00\" step=\"0.01\" min=\"0\" /></td>' +"
        "              '<td class=\"vctd vctd-credit\"><input type=\"number\" class=\"vctd-inp vctd-num\" name=\"r' + idx + '_cr\" value=\"' + _esc(e.credit || '') + '\" placeholder=\"0.00\" step=\"0.01\" min=\"0\" /></td>' +"
        "              '<td class=\"vctd vctd-op\"><button type=\"button\" class=\"vctd-del-btn\" onclick=\"v5delRow(this)\">&times;</button></td>';"
        "            tbody.appendChild(tr);"
        "          });"
        "          if (typeof window.v5calcTotals === 'function') window.v5calcTotals(table);"
        "        } else {"
        "          _origRebuild(acctOpts, entries);"
        "        }"
        "        window.__nivoVcCards.syncFromTable(root);"
        "      };"
        "      window.v5rebuildTable.__nivoCardWrapped = true;"
        "    }"
        "  })();"
        "}"
    )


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


def show_edit_voucher_dialog(detail):
    """弹出记账凭证编辑对话框（供凭证列表与凭证详情页调用）。"""
    _render_voucher_form_dialog(detail=detail)


def _render_voucher_form_dialog(detail=None):
    """凭证表单 v5 — 传统记账凭证格式（按 RBAC 角色控制制单与直接过账权限）"""
    is_edit = detail is not None
    lid = state.selected_ledger_id
    req_perm = "edit_voucher" if is_edit else "create_voucher"
    if not AuthService.check_permission(state.current_user, req_perm, ledger_id=lid):
        show_toast("当前角色无权录入或编辑记账凭证", "warning")
        return
    can_direct_post = (
        AuthService.check_permission(state.current_user, "approve_voucher", ledger_id=lid)
        and AuthService.check_permission(state.current_user, "post_voucher", ledger_id=lid)
    )
    d = ui.dialog()

    _acct_data = AccountService.get_all()
    acct_opts_list = sorted([(a["code"], f"{a['code']} {a['name']}") for a in _acct_data])
    _acct_map = {a["code"]: a for a in _acct_data}
    _acct_disp_map = dict(acct_opts_list)

    # 初始化分录数据（保留历史停用科目名称映射，防止保存回写时科目名丢失）
    init_entries = []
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
    while len(init_entries) < 6:
        init_entries.append({"acct_code": "", "acct_name": "", "summary": "", "debit": "", "credit": ""})

    # 科目选项 HTML（前端单份缓存，初始每行仅渲染占位/已选项以削减 DOM 与 WS 载荷）
    _acct_opts_base = '<option value="">— 选择科目 —</option>' + ''.join(
        f'<option value="{html_mod.escape(str(c), quote=True)}">{html_mod.escape(disp)}</option>'
        for c, disp in acct_opts_list
    )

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

    def _build_table_html(entries):
        """构建包含借贷合计校验栏与手机原生卡片流的记账凭证分录编辑器 HTML。"""
        return _build_voucher_editor_html(entries, _acct_disp_map)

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

        # ── 凭证模板（仅新增时显示，对历史重复系统模板去重）──
        if not is_edit:
            try:
                _templates = _dedupe_templates(
                    VoucherService.get_templates(state.selected_ledger_id) if state.selected_ledger_id else []
                )
            except Exception:
                _templates = []
            if _templates:
                with ui.card_section().classes("vcsection-tpl"):
                    ui.icon("description", size="sm").classes("vc-tpl-icon")
                    ui.label("模板").classes("vc-tpl-label")
                    template_opts = {t["id"]: t["name"] for t in _templates}
                    template_select = ui.select(
                        options=template_opts, value=None, label="选择"
                    ).props("outlined dense clearable").classes("w-44 vc-tpl-select")

                    def _on_tpl_apply():
                        """套用所选凭证模板的分录与摘要自动填充当前表单。"""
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
                            show_toast(friendly_error(e, "应用凭证模板"), "error")

                    ui.button("应用", on_click=_on_tpl_apply) \
                        .props("dense color=warning").classes("px-3 text-xs")

        # ── 分录明细表格 ──
        with ui.card_section().classes("vcsection-table"):
            table_html = _build_table_html(init_entries)
            ui.html(table_html, sanitize=False)
            _register_acct_opts_js(_acct_opts_base)

        # ── 底部签章 ──
        with ui.card_section().classes("vcsection-footer"):
            with ui.row().classes("gap-4 items-center flex-wrap"):
                ui.button(
                    "添加分录行",
                    icon="add",
                    on_click=lambda: ui.run_javascript(
                        "if(window.__nivoVcCards && window.__nivoVcCards.addRowOrCard){window.__nivoVcCards.addRowOrCard();}"
                        "else if(typeof v5addRow==='function'){v5addRow('<option value=\"\">— 选择科目 —</option>');}"
                    ),
                ).props("flat dense no-caps color=primary").classes("text-xs")
                maker = state.current_user.get('username', '') if state.current_user else ''
                ui.label(f"制单人：{maker}").classes("vc-sign-label")
                ui.label("审核人：").classes("vc-sign-label")
                ui.label("记账人：").classes("vc-sign-label")
                ui.label("出纳人：").classes("vc-sign-label")
            with ui.row().classes("gap-2"):
                ui.button("打印", icon="print", on_click=lambda: ui.run_javascript("window.print();")) \
                    .props("dense no-caps").classes("vc-action-btn-sm")
                ui.button("取消", on_click=d.close).props("flat").classes("vc-action-btn-sm")

        # ── 保存按钮（底部独立区域）──
        submit_state = {"busy": False, "idem_key": uuid.uuid4().hex}
        snap_lid = state.selected_ledger_id
        snap_gen = getattr(state, "nav_generation", 0)
        with ui.card_section().classes("vcsection-save"):
            if not is_edit:
                if can_direct_post:
                    save_draft = ui.checkbox("存为草稿", value=False).classes("text-xs mr-4")
                else:
                    save_draft = type("_DraftOnlyFlag", (), {"value": True})()
                    ui.label("保存为草稿（需提交财务主管审核过账）").classes("text-xs mr-4").style(
                        "color:var(--c-text-secondary)"
                    )
            if is_edit:
                edit_save_btn = ui.button("保存修改", icon="save", color="primary", on_click=None).props("unelevated no-caps")
                async def _on_edit_click():
                    """响应弹窗保存按钮点击并执行防连点凭证修改提交。"""
                    if submit_state["busy"]:
                        return
                    submit_state["busy"] = True
                    edit_save_btn.disable()
                    edit_save_btn.props("loading")
                    saved_ok = False
                    try:
                        saved_ok = await _do_edit_v3(
                            d, detail.get("voucher_no", ""), date_input.value, desc_input.value,
                            _acct_map, snap_lid=snap_lid, snap_gen=snap_gen,
                        )
                    finally:
                        if not saved_ok:
                            submit_state["busy"] = False
                            if not getattr(edit_save_btn, "is_deleted", False):
                                try:
                                    edit_save_btn.props(remove="loading")
                                    edit_save_btn.enable()
                                except Exception:
                                    pass
                edit_save_btn.on_click(_on_edit_click)
            else:
                new_save_btn = ui.button("保存凭证", icon="save", color="primary", on_click=None).props("unelevated no-caps")
                async def _on_save_click():
                    """响应弹窗保存按钮点击并执行带幂等锁的新建凭证提交。"""
                    if submit_state["busy"]:
                        return
                    submit_state["busy"] = True
                    new_save_btn.disable()
                    new_save_btn.props("loading")
                    saved_ok = False
                    try:
                        saved_ok = await _do_save_v3(
                            d, date_input=date_input, desc_input=desc_input, save_draft=save_draft,
                            acct_map=_acct_map, snap_lid=snap_lid, snap_gen=snap_gen,
                            idempotency_key=submit_state["idem_key"],
                        )
                    finally:
                        if not saved_ok:
                            submit_state["busy"] = False
                            if not getattr(new_save_btn, "is_deleted", False):
                                try:
                                    new_save_btn.props(remove="loading")
                                    new_save_btn.enable()
                                except Exception:
                                    pass
                new_save_btn.on_click(_on_save_click)

    d.open()


class _FormValidationError(ValueError):
    """前端表单校验已弹提示的受控异常，避免重复弹窗。"""


async def _collect_entries(acct_map):
    """从 JS 收集分录数据并执行完整双式记账校验"""
    raw = await ui.run_javascript(
        "return (window.__nivoVcCards ? window.__nivoVcCards.collectEntries() : v5collectEntries());"
    )
    if raw is None or raw == "undefined" or raw == "null":
        show_toast("凭证表格尚未加载完成，请稍后重试", "warning")
        raise _FormValidationError("表格未加载")
    try:
        entries_raw = json.loads(raw) if isinstance(raw, str) else json.loads(str(raw))
    except Exception as e:
        show_toast(friendly_error(e, "读取凭证分录"), "error")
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


async def _do_save_v3(d, date_input, desc_input, save_draft, acct_map, snap_lid=None, snap_gen=None, idempotency_key=None):
    """收集校验分录并向后端提交新建凭证，成功后关闭弹窗并刷新。"""
    try:
        lid = snap_lid if snap_lid is not None else state.selected_ledger_id
        date_str = (date_input.value or "").strip()
        desc = (desc_input.value or "").strip()
        if not date_str:
            show_toast("请填写凭证日期", "warning")
            return False
        entries, total_dr, total_cr = await _collect_entries(acct_map)
        if getattr(d, "is_deleted", False):
            return False
        if state.selected_ledger_id != lid or (snap_gen is not None and getattr(state, "nav_generation", 0) != snap_gen):
            show_toast("账套或页面已切换，已取消提交旧表单", "warning")
            return False

        status = "draft" if save_draft.value else "posted"
        created = _create_voucher_idempotent(
            lid, date_str, desc,
            entries=[{"account_code": e["account_code"], "account_name": e["account_name"],
                       "summary": e["summary"], "debit": e["debit"], "credit": e["credit"]}
                     for e in entries],
            status=status,
            user_id=state.current_user.get("id") if state.current_user else None,
            idempotency_key=idempotency_key,
        )
        vn_label = getattr(created, "voucher_no", None) or (created.get("voucher_no") if isinstance(created, dict) else str(created))
        state._dashboard_cache = None
        d.close()
        show_toast(f"✅ 凭证 {vn_label} 保存成功！", "success")
        refresh_main()
        return True
    except _FormValidationError:
        return False
    except Exception as e:
        if not getattr(d, "is_deleted", False):
            show_toast(friendly_error(e, "保存凭证"), "error")
        return False


async def _do_edit_v3(d, voucher_no, date_str, desc, acct_map, snap_lid=None, snap_gen=None):
    """收集校验分录并向后端提交凭证修改，成功后关闭弹窗并刷新。"""
    try:
        lid = snap_lid if snap_lid is not None else state.selected_ledger_id
        clean_date = (date_str or "").strip()
        if not clean_date:
            show_toast("请填写凭证日期", "warning")
            return False
        entries, total_dr, total_cr = await _collect_entries(acct_map)
        if getattr(d, "is_deleted", False):
            return False
        if state.selected_ledger_id != lid or (snap_gen is not None and getattr(state, "nav_generation", 0) != snap_gen):
            show_toast("账套或页面已切换，已取消提交旧表单", "warning")
            return False

        _update_voucher_with_actor(
            voucher_no, date_str=clean_date, description=(desc or "").strip(),
            entries=[{"account_code": e["account_code"], "account_name": e["account_name"],
                       "summary": e["summary"], "debit": e["debit"], "credit": e["credit"]}
                     for e in entries],
            user_id=state.current_user.get("id") if state.current_user else None,
            ledger_id=lid,
        )
        state._dashboard_cache = None
        d.close()
        show_toast(f"✅ 凭证 {voucher_no} 修改成功！", "success")
        refresh_main()
        return True
    except _FormValidationError:
        return False
    except Exception as e:
        if not getattr(d, "is_deleted", False):
            show_toast(friendly_error(e, "修改凭证"), "error")
        return False
