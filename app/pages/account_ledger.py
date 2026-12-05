"""科目明细账 — 按科目与期间查询期初余额、借贷发生额、累计余额、凭证钻取及 A4 三栏式账簿套打。"""
import os
from nicegui import ui
from app.components.state import state
from app.components.ui_helpers import refresh_main, drill_down_to_voucher, show_toast, resolve_active_ledger_id
from app.services import AccountService
from app.services.print_service import export_a4_ledger_pdf
from app.utils.error_messages import friendly_error


def _download_account_ledger_a4(ledger_id: int, year: int, month: int, account_code: str):
    """生成 A4 三栏式科目明细账装订打印 PDF 并触发浏览器下载。"""
    try:
        fpath = export_a4_ledger_pdf(
            ledger_id, year, month, account_code=account_code or None, mode="detail"
        )
        fname = os.path.basename(fpath)
        try:
            ui.download(fpath, filename=fname, media_type="application/pdf")
        except RuntimeError:
            pass
        show_toast(f"✅ A4 明细账装订 PDF 已生成 → {fname}", "success")
    except Exception as exc:
        show_toast(friendly_error(exc, "生成 A4 明细账装订 PDF"), "error")

def render_account_ledger():
    """科目明细账 — 科目选择+期间选择+明细列表（日期、凭证号、摘要、借方、贷方、余额）"""
    lid = resolve_active_ledger_id()
    if not lid:
        return

    # 获取所有科目供选择
    accounts = AccountService.get_all()
    acct_opts = {a["code"]: f"{a['code']} {a['name']}" for a in accounts}

    # 支持从报表/全局搜索钻取跳转（兼容 drill_down_account_code 与旧键）
    drill_code = state.drill_down_account_code or getattr(state, '_drill_account_code', None)
    if drill_code:
        state._al_selected_code = drill_code
        state.drill_down_account_code = None
        state._drill_account_code = None  # 消费后清除
    saved_code = getattr(state, '_al_selected_code', None)
    if saved_code not in acct_opts:
        saved_code = accounts[0]["code"] if accounts else "1001"
        state._al_selected_code = saved_code

    def _on_al_account_change(val):
        """切换科目明细账选中科目并刷新主内容区。"""
        if val and val != getattr(state, '_al_selected_code', None):
            state._al_selected_code = val
            refresh_main()

    with ui.card().classes("w-full"):
        with ui.card_section().classes("py-2 px-4 bg-grey-5 border-b border-grey-2"):
            with ui.row().classes("items-center gap-3 report-toolbar-row"):
                ui.label("📒 科目明细账").classes("text-base font-bold")
                ui.separator().props("vertical").classes("report-toolbar-sep")
                ui.label(f"期间：{state.selected_year}年{state.selected_month}月").classes("text-sm text-grey-6 px-2 py-1 bg-blue-50 rounded")
                al_acct_sel = ui.select(
                    options=acct_opts, value=saved_code, label="科目",
                    on_change=lambda e: _on_al_account_change(e.value),
                ).props("outlined dense").classes("w-64 max-w-full")
                ui.button("查询", icon="search", color="primary", on_click=lambda: (setattr(state, '_al_selected_code', al_acct_sel.value), refresh_main())).props("dense no-caps").classes("text-xs")
                default_code = accounts[0]["code"] if accounts else "1001"
                if saved_code != default_code:
                    ui.button(
                        "清除筛选",
                        icon="clear_all",
                        color="grey-7",
                        on_click=lambda d=default_code: (setattr(state, '_al_selected_code', d), refresh_main()),
                    ).props("flat dense no-caps").classes("text-xs")
                ui.button(
                    "A4 账簿装订打印",
                    icon="print",
                    color="blue",
                    on_click=lambda: _download_account_ledger_a4(
                        lid, state.selected_year, state.selected_month, al_acct_sel.value or saved_code
                    ),
                ).props("dense outline no-caps").classes("text-xs")

    # 获取科目明细账数据
    current_code = getattr(state, '_al_selected_code', saved_code)
    try:
        ledger_data = AccountService.get_ledger(lid, current_code, state.selected_year, state.selected_month)
    except Exception:
        ledger_data = None

    HC = "text-xs font-semibold uppercase tracking-wide text-grey-6"

    with ui.card().classes("w-full report-card"):
        if not ledger_data:
            with ui.card_section().classes("py-12 text-center"):
                ui.icon("receipt_long").style("font-size: 48px; color: var(--gray-300)")
                ui.label("暂无明细数据").classes("text-lg font-semibold text-grey-4 mt-4")
                ui.label("请选择科目和期间后点击查询").classes("text-sm text-grey-3 mt-2")
            return

        acct = ledger_data["account"]
        opening = ledger_data["opening_balance"]
        closing = ledger_data["closing_balance"]
        period = ledger_data["period"]
        entries = ledger_data["entries"]

        # 科目信息栏
        with ui.card_section().classes("py-2 px-4 border-b border-grey-2 bg-blue-50"):
            with ui.row().classes("items-center gap-3 flex-wrap"):
                ui.label(f"📒 {acct['code']} {acct['name']}").classes("text-base font-bold text-blue-7")
                ui.separator().props("vertical").classes("report-toolbar-sep")
                ui.label(f"期间：{period}").classes("text-sm text-grey-6")
                ui.separator().props("vertical").classes("report-toolbar-sep")
                ui.label(f"科目类别：{acct.get('category', '')}").classes("text-sm text-grey-6")

        # 期初/期末余额栏
        with ui.card_section().classes("py-1.5 px-4 border-b border-grey-2 bg-grey-50"):
            with ui.row().classes("justify-between items-center flex-wrap gap-3"):
                with ui.row().classes("gap-3 items-center flex-wrap"):
                    ui.label("期初余额").classes("text-xs text-grey-5")
                    ui.label(f"¥{opening:,.2f}").classes("text-sm font-bold text-grey-7 tabular-nums")
                with ui.row().classes("gap-3 items-center flex-wrap"):
                    ui.label("本期借方").classes("text-xs text-grey-5")
                    ui.label(f"¥{sum(e['debit'] for e in entries):,.2f}").classes("text-sm font-bold text-green-7 tabular-nums")
                    ui.label("本期贷方").classes("text-xs text-grey-5")
                    ui.label(f"¥{sum(e['credit'] for e in entries):,.2f}").classes("text-sm font-bold text-red-7 tabular-nums")
                with ui.row().classes("gap-3 items-center flex-wrap"):
                    ui.label("期末余额").classes("text-xs text-grey-5")
                    ui.label(f"¥{closing:,.2f}").classes("text-sm font-bold text-blue-7 tabular-nums")

        if not entries:
            with ui.card_section().classes("py-8 text-center"):
                ui.label("该期间内无发生额").classes("text-grey-5 text-sm")
        else:
            cols = [
                {"name": "date", "label": "日期", "field": "date", "align": "left",
                 "headerClasses": HC, "classes": "text-sm tabular-nums", "style": "width:100px"},
                {"name": "voucher_no", "label": "凭证号", "field": "voucher_no", "align": "left",
                 "headerClasses": HC, "classes": "text-sm text-blue-7", "style": "width:120px"},
                {"name": "summary", "label": "摘要", "field": "summary", "align": "left",
                 "headerClasses": HC, "classes": "text-sm text-grey-7", "style": "min-width:180px"},
                {"name": "debit", "label": "借方", "field": "debit", "align": "right",
                 "headerClasses": HC, "classes": "tabular-nums text-sm", "style": "width:120px"},
                {"name": "credit", "label": "贷方", "field": "credit", "align": "right",
                 "headerClasses": HC, "classes": "tabular-nums text-sm", "style": "width:120px"},
                {"name": "balance", "label": "余额", "field": "balance", "align": "right",
                 "headerClasses": HC, "classes": "tabular-nums text-sm font-semibold", "style": "width:120px"},
            ]
            rows = []
            for idx, e in enumerate(entries):
                rows.append({
                    "id": e.get("id", idx),
                    "date": e.get("date", ""),
                    "voucher_no": e.get("voucher_no", ""),
                    "summary": e.get("summary", "") or e.get("voucher_desc", "") or "",
                    "debit": e.get("debit", 0) or 0,
                    "credit": e.get("credit", 0) or 0,
                    "balance": e.get("balance", 0) or 0,
                })

            tbl = ui.table(columns=cols, rows=rows, row_key="id",
                           pagination={"rowsPerPage": 25}).classes("w-full")

            tbl.add_slot("body-cell-voucher_no", r"""
                <q-td key="voucher_no" :props="props">
                    <q-btn flat dense no-caps color="primary" :label="props.row.voucher_no"
                           @click="$parent.$emit('view_voucher', props.row.voucher_no)" />
                </q-td>
            """)

            tbl.add_slot("body-cell-debit", r"""
                <q-td key="debit" :props="props" class="tabular-nums text-sm">
                    <span class="text-green-7">
                        {{ props.row.debit ? '¥' + props.row.debit.toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2}) : '—' }}
                    </span>
                </q-td>
            """)

            tbl.add_slot("body-cell-credit", r"""
                <q-td key="credit" :props="props" class="tabular-nums text-sm">
                    <span class="text-red-7">
                        {{ props.row.credit ? '¥' + props.row.credit.toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2}) : '—' }}
                    </span>
                </q-td>
            """)

            tbl.add_slot("body-cell-balance", r"""
                <q-td key="balance" :props="props" class="tabular-nums text-sm font-semibold">
                    <span :class="props.row.balance >= 0 ? 'text-blue-7' : 'text-red-7'">
                        {{ props.row.balance !== null ? '¥' + props.row.balance.toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2}) : '—' }}
                    </span>
                </q-td>
            """)

            tbl.on("view_voucher", lambda e: drill_down_to_voucher(e.args))



