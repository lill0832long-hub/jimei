"""总分类账 — 按期间汇总展示各科目期初/借方/贷方/期末余额、明细钻取与 A4 账簿规范打印。"""
import os
from nicegui import ui
from app.components.state import state
from app.components.ui_helpers import refresh_main, drill_down_to_voucher, render_kpi_cards, show_toast, resolve_active_ledger_id
from app.services import AccountService
from app.services.print_service import export_a4_ledger_pdf
from app.utils.error_messages import friendly_error


def _download_general_ledger_a4(ledger_id: int, year: int, month: int, account_code=None):
    """生成 A4 三栏式总分类账装订打印 PDF 并触发浏览器下载。"""
    try:
        fpath = export_a4_ledger_pdf(
            ledger_id, year, month, account_code=account_code or None, mode="general"
        )
        fname = os.path.basename(fpath)
        try:
            ui.download(fpath, filename=fname, media_type="application/pdf")
        except RuntimeError:
            pass
        show_toast(f"✅ A4 总账装订 PDF 已生成 → {fname}", "success")
    except Exception as exc:
        show_toast(friendly_error(exc, "生成 A4 总账装订 PDF"), "error")


def render_general_ledger():
    """总分类账 — 期间筛选+科目筛选+全部科目明细列表"""
    lid = resolve_active_ledger_id()
    if not lid:
        return

    # 获取所有科目供选择
    accounts = AccountService.get_all()
    acct_opts = {"": "全部科目"}
    acct_opts.update({a["code"]: f"{a['code']} {a['name']}" for a in accounts})

    # 检查是否有报表钻取的科目筛选或上次查询记忆
    drill_code = state.drill_down_account_code
    if drill_code:
        state._gl_selected_code = drill_code
        state.drill_down_account_code = None  # 消费后清除
    saved_acct = getattr(state, "_gl_selected_code", "")
    if saved_acct not in acct_opts:
        saved_acct = ""
        state._gl_selected_code = ""

    def _on_gl_acct_change(val):
        """切换总分类账筛选科目并刷新主内容区。"""
        new_val = val or ""
        if new_val != getattr(state, "_gl_selected_code", ""):
            state._gl_selected_code = new_val
            refresh_main()

    with ui.card().classes("w-full"):
        with ui.card_section().classes("py-2 px-4 bg-grey-5 border-b border-grey-2"):
            with ui.row().classes("items-center gap-3 report-toolbar-row"):
                ui.label("📖 总分类账").classes("text-base font-bold")
                ui.separator().props("vertical").classes("report-toolbar-sep")
                ui.label(f"期间：{state.selected_year}年{state.selected_month}月").classes("text-sm text-grey-6 px-2 py-1 bg-blue-50 rounded")
                gl_acct_sel = ui.select(
                    options=acct_opts, value=saved_acct, label="科目",
                    on_change=lambda e: _on_gl_acct_change(e.value),
                ).props("outlined dense").classes("w-64 max-w-full")
                ui.button("查询", icon="search", color="primary", on_click=lambda: (setattr(state, "_gl_selected_code", gl_acct_sel.value or ""), refresh_main())).props("dense no-caps").classes("text-xs")
                if saved_acct:
                    ui.button(
                        "清除筛选",
                        icon="clear_all",
                        color="grey-7",
                        on_click=lambda: (setattr(state, "_gl_selected_code", ""), refresh_main()),
                    ).props("flat dense no-caps").classes("text-xs")
                ui.button(
                    "A4 账簿装订打印",
                    icon="print",
                    color="blue",
                    on_click=lambda: _download_general_ledger_a4(
                        lid, state.selected_year, state.selected_month, gl_acct_sel.value or None
                    ),
                ).props("dense outline no-caps").classes("text-xs")

    # 获取总分类账数据
    selected_code = getattr(state, "_gl_selected_code", "") or None
    try:
        entries = AccountService.get_general_ledger(
            lid, account_code=selected_code,
            year=state.selected_year, month=state.selected_month
        )
    except Exception:
        entries = None

    HC = "text-xs font-semibold uppercase tracking-wide text-grey-6"

    with ui.card().classes("w-full report-card"):
        if entries is None:
            with ui.card_section().classes("py-12 text-center"):
                ui.icon("menu_book").style("font-size: 48px; color: var(--gray-300)")
                ui.label("加载失败").classes("text-lg font-semibold text-grey-4 mt-4")
                ui.label("请稍后重试").classes("text-sm text-grey-3 mt-2")
            return

        if not entries:
            with ui.card_section().classes("py-12 text-center"):
                ui.icon("menu_book").style("font-size: 48px; color: var(--gray-300)")
                ui.label("暂无明细数据").classes("text-lg font-semibold text-grey-4 mt-4")
                ui.label("请选择期间后点击查询").classes("text-sm text-grey-3 mt-2")
            return

        # 期间信息栏
        period_label = f"{state.selected_year}年{state.selected_month}月"
        with ui.card_section().classes("py-2 px-4 border-b border-grey-2 bg-blue-50"):
            with ui.row().classes("items-center gap-3 flex-wrap"):
                ui.label(f"📖 总分类账").classes("text-base font-bold text-blue-7")
                ui.separator().props("vertical").classes("report-toolbar-sep")
                ui.label(f"期间：{period_label}").classes("text-sm text-grey-6")
                ui.separator().props("vertical").classes("report-toolbar-sep")
                ui.label(f"共 {len(entries)} 条分录").classes("text-sm text-grey-6")

        # 合计行数据
        total_debit = sum(e.get("debit", 0) or 0 for e in entries)
        total_credit = sum(e.get("credit", 0) or 0 for e in entries)

        # 表格（固定列宽布局，翻至任意页或尾页均保持列宽与表单尺寸完全一致）
        cols = [
            {"name": "date", "label": "日期", "field": "date", "align": "left",
             "headerClasses": HC, "classes": "text-sm tabular-nums", "style": "width:108px", "headerStyle": "width:108px"},
            {"name": "voucher_no", "label": "凭证号", "field": "voucher_no", "align": "left",
             "headerClasses": HC, "classes": "text-sm text-blue-7", "style": "width:155px", "headerStyle": "width:155px"},
            {"name": "account_code", "label": "科目代码", "field": "account_code", "align": "left",
             "headerClasses": HC, "classes": "text-sm tabular-nums", "style": "width:96px", "headerStyle": "width:96px"},
            {"name": "account_name", "label": "科目名称", "field": "account_name", "align": "left",
             "headerClasses": HC, "classes": "text-sm", "style": "width:150px", "headerStyle": "width:150px"},
            {"name": "summary", "label": "摘要", "field": "summary", "align": "left",
             "headerClasses": HC, "classes": "text-sm text-grey-7"},
            {"name": "debit", "label": "借方金额", "field": "debit", "align": "right",
             "headerClasses": HC, "classes": "tabular-nums text-sm", "style": "width:136px", "headerStyle": "width:136px"},
            {"name": "credit", "label": "贷方金额", "field": "credit", "align": "right",
             "headerClasses": HC, "classes": "tabular-nums text-sm", "style": "width:136px", "headerStyle": "width:136px"},
        ]

        rows = []
        for idx, e in enumerate(entries):
            rows.append({
                "id": e.get("id", f"row-{idx}"),
                "date": e.get("date", ""),
                "voucher_no": e.get("voucher_no", ""),
                "account_code": e.get("account_code", ""),
                "account_name": e.get("account_name", ""),
                "summary": e.get("summary", "") or e.get("voucher_desc", "") or "",
                "debit": e.get("debit", 0) or 0,
                "credit": e.get("credit", 0) or 0,
                "is_total": False,
            })

        # 追加合计行
        rows.append({
            "id": "__total__",
            "date": "",
            "voucher_no": "",
            "account_code": "",
            "account_name": "",
            "summary": "合  计",
            "debit": total_debit,
            "credit": total_credit,
            "is_total": True,
        })

        tbl = ui.table(columns=cols, rows=rows, row_key="id",
                       pagination={"rowsPerPage": 20}).classes("w-full gl-fixed-table")

        tbl.add_slot("body-cell-date", r"""
            <q-td key="date" :props="props" class="text-sm tabular-nums"
                :style="props.row.is_total ? 'background:var(--c-bg-subtotal);font-weight:700;' : ''">
                {{ props.row.date }}
            </q-td>
        """)

        tbl.add_slot("body-cell-voucher_no", r"""
            <q-td key="voucher_no" :props="props"
                :style="props.row.is_total ? 'background:var(--c-bg-subtotal);font-weight:700;' : ''">
                <q-btn v-if="props.row.voucher_no" flat dense no-caps color="primary"
                       :label="props.row.voucher_no"
                       @click="$parent.$emit('view_voucher', props.row.voucher_no)" />
                <span v-else></span>
            </q-td>
        """)

        tbl.add_slot("body-cell-account_code", r"""
            <q-td key="account_code" :props="props" class="text-sm tabular-nums"
                :style="props.row.is_total ? 'background:var(--c-bg-subtotal);font-weight:700;' : ''">
                {{ props.row.account_code }}
            </q-td>
        """)

        tbl.add_slot("body-cell-account_name", r"""
            <q-td key="account_name" :props="props" class="text-sm"
                :style="props.row.is_total ? 'background:var(--c-bg-subtotal);font-weight:700;' : ''">
                {{ props.row.account_name }}
            </q-td>
        """)

        tbl.add_slot("body-cell-debit", r"""
            <q-td key="debit" :props="props" class="tabular-nums text-sm"
                :style="props.row.is_total ? 'background:var(--c-bg-subtotal);font-weight:700;' : ''">
                <span :class="props.row.is_total ? 'font-bold text-green-8' : 'text-green-7'">
                    {{ props.row.debit ? '¥' + props.row.debit.toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2}) : '—' }}
                </span>
            </q-td>
        """)

        tbl.add_slot("body-cell-credit", r"""
            <q-td key="credit" :props="props" class="tabular-nums text-sm"
                :style="props.row.is_total ? 'background:var(--c-bg-subtotal);font-weight:700;' : ''">
                <span :class="props.row.is_total ? 'font-bold text-red-8' : 'text-red-7'">
                    {{ props.row.credit ? '¥' + props.row.credit.toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2}) : '—' }}
                </span>
            </q-td>
        """)

        # 合计行整行统一高亮
        tbl.add_slot("body-cell-summary", r"""
            <q-td key="summary" :props="props" class="text-sm"
                :style="props.row.is_total ? 'background:var(--c-bg-subtotal);font-weight:700;' : ''"
                :class="props.row.is_total ? 'font-bold' : 'text-grey-7'">
                {{ props.row.summary }}
            </q-td>
        """)

        tbl.on("view_voucher", lambda e: drill_down_to_voucher(e.args))

    # ── 底部 KPI 统计卡片（置于表格卡片外，采用严格等宽等高 4 列网格）──
    is_balanced = abs(total_debit - total_credit) < 0.01
    kpis = [
        ("借方合计", total_debit, "add_circle", "red", ""),
        ("贷方合计", total_credit, "remove_circle", "green", ""),
        ("分录笔数", f"{len(entries)} 条", "receipt_long", "blue", ""),
    ]
    if is_balanced:
        kpis.append(("借贷校验", "✓ 平衡", "check_circle", "green", ""))
    else:
        kpis.append(("借贷差额", abs(total_debit - total_credit), "warning", "orange", "不平衡"))
    render_kpi_cards(kpis)
