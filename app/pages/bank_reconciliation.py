from nicegui import ui
from app.components.ui_components import EmptyState
from app.components.state import state
from app.components.ui_helpers import show_toast, format_amount, refresh_main
from app.services import LedgerService, AccountService
from app.utils.error_messages import friendly_error

def render_bank_reconciliation():
    """银行对账 — 银行账号选择+CSV导入+自动匹配+手动匹配+余额调节表+未达账项"""
    if not state.selected_ledger_id:
        ledgers = LedgerService.get_all()
        if ledgers:
            state.selected_ledger_id = ledgers[0]["id"]
    lid = state.selected_ledger_id
    if not lid:
        return

    # 获取银行账户列表
    try:
        bank_accounts = AccountService.get_bank_accounts(lid)
    except Exception:
        bank_accounts = []

    # 内部函数
    def _do_import_csv(bank_id):
        """弹出银行对账单 CSV 文件上传导入对话框。"""
        async def _on_upload(e):
            """异步读取并解析上传的银行对账单 CSV 数据写入数据库。"""
            import csv, io
            try:
                if hasattr(e, "file") and e.file is not None:
                    raw_bytes = await e.file.read()
                else:
                    raw_bytes = e.content.read()
                text = raw_bytes.decode("utf-8-sig")
                reader = csv.DictReader(io.StringIO(text))
                def _parse_amount(val):
                    """安全解析金额，元转分，非数字返回0"""
                    try:
                        return int(round(float(val or 0) * 100))
                    except (ValueError, TypeError):
                        return 0

                rows = []
                for r in reader:
                    rows.append({
                        "statement_date": r.get("日期", r.get("date", "")),
                        "transaction_date": r.get("交易日期", r.get("transaction_date", r.get("日期", r.get("date", "")))),
                        "summary": r.get("摘要", r.get("summary", r.get("备注", ""))),
                        "debit": _parse_amount(r.get("借方", r.get("debit", r.get("收入", 0)))),
                        "credit": _parse_amount(r.get("贷方", r.get("credit", r.get("支出", 0)))),
                        "reference_no": r.get("参考号", r.get("reference_no", "")),
                    })
                if rows:
                    count = AccountService.import_bank_statement(lid, bank_id, rows)
                    show_toast(f"✅ 成功导入 {count} 条银行对账单", "success")
                    refresh_main()
                else:
                    show_toast("CSV 文件为空或格式不正确", "warning")
            except Exception as ex:
                show_toast(friendly_error(ex, "导入银行对账单"), "error")
        return _on_upload

    def _do_auto_match(bank_id):
        """执行指定银行账户的流水与凭证自动对账匹配。"""
        try:
            matched = AccountService.auto_match(lid, bank_id)
            show_toast(f"✅ 自动匹配完成，匹配 {matched} 笔", "success")
            refresh_main()
        except Exception as e:
            show_toast(friendly_error(e, "自动对账匹配"), "error")

    def _do_match(stmt_id, bank_id):
        """手动确认匹配指定的银行对账单流水记录。"""
        try:
            AccountService.match_statement(lid, stmt_id, None)
            show_toast("✅ 已匹配", "success")
            refresh_main()
        except Exception as e:
            show_toast(friendly_error(e, "手动匹配银行流水"), "error")

    def _do_unmatch(stmt_id):
        """取消指定银行对账单流水记录的已匹配状态。"""
        try:
            AccountService.unmatch_statement(lid, stmt_id)
            show_toast("✅ 已取消匹配", "success")
            refresh_main()
        except Exception as e:
            show_toast(friendly_error(e, "取消流水匹配"), "error")

    def _show_add_bank_dialog():
        """弹出新增银行账户配置对话框。"""
        d = ui.dialog()
        with d, ui.card().classes("w-[440px] max-w-[95vw] max-h-[90vh] overflow-y-auto"):
            with ui.card_section():
                ui.label("🏦 新增银行账户").classes("text-lg font-bold")
            with ui.card_section().classes("gap-2"):
                bank_name_in = ui.input("开户银行 *", placeholder="如：招商银行").props("outlined dense").classes("w-full")
                acct_no_in = ui.input("银行账号 *", placeholder="如：6225880100001234").props("outlined dense").classes("w-full")
                acct_name_in = ui.input("户名", placeholder="选填，默认同开户行").props("outlined dense").classes("w-full")
                opening_in = ui.number("期初余额（元）", value=0, min=0, format="%.2f").props("outlined dense").classes("w-full")
                subj_in = ui.input("对应科目编码", value="1002").props("outlined dense").classes("w-full")
            with ui.card_section():
                with ui.row().classes("justify-end gap-2"):
                    ui.button("取消", on_click=d.close).props("flat")

                    def _save_bank():
                        """校验并保存新建的银行账户信息。"""
                        bname = (bank_name_in.value or "").strip()
                        ano = (acct_no_in.value or "").strip()
                        if not bname or not ano:
                            show_toast("请填写开户银行和银行账号", "warning")
                            return
                        op_yuan = float(opening_in.value or 0)
                        if op_yuan < 0:
                            show_toast("期初余额不能为负数", "warning")
                            return
                        op_fen = int(round(op_yuan * 100))
                        try:
                            AccountService.create_bank_account(
                                lid,
                                bank_name=bname,
                                account_no=ano,
                                account_name=(acct_name_in.value or "").strip() or bname,
                                opening_balance=op_fen,
                                current_balance=op_fen,
                                subject_code=(subj_in.value or "1002").strip(),
                            )
                            show_toast(f"✅ 银行账户「{bname}」添加成功", "success")
                            d.close()
                            refresh_main()
                        except Exception as ex:
                            show_toast(friendly_error(ex, "新增银行账户"), "error")

                    ui.button("保存", color="primary", on_click=_save_bank)
        d.open()

    # ===== 页面主体 =====

    with ui.card().classes("w-full"):
        with ui.card_section().classes("py-2.5 px-4 border-b border-grey-2"):
            with ui.row().classes("gap-3 items-center justify-between w-full flex-wrap"):
                with ui.row().classes("items-center gap-2 flex-wrap"):
                    if bank_accounts:
                        ba_opts = {ba["id"]: f"{ba.get('bank_name','')} - {ba.get('account_no','')}" for ba in bank_accounts}
                        saved_ba_id = getattr(state, "_br_bank_account_id", None)
                        if saved_ba_id not in ba_opts:
                            saved_ba_id = bank_accounts[0]["id"]
                            state._br_bank_account_id = saved_ba_id

                        def _on_ba_change(val):
                            """切换当前对账银行账户并刷新对账视图。"""
                            if val and val != getattr(state, "_br_bank_account_id", None):
                                state._br_bank_account_id = val
                                refresh_main()

                        ba_select = ui.select(
                            options=ba_opts, value=saved_ba_id, label="银行账户",
                            on_change=lambda e: _on_ba_change(e.value),
                        ).props("outlined dense").classes("w-64 max-w-full")
                    else:
                        ba_select = None
                        ui.label("暂无银行账户").classes("text-sm text-grey-5")
                    ui.button("新增账户", icon="add", color="primary", on_click=_show_add_bank_dialog).props("dense outline no-caps")
                with ui.row().classes("items-center gap-2 flex-wrap"):
                    def _on_br_period():
                        """切换银行对账会计期间并刷新页面数据。"""
                        state.selected_year = int(br_year_sel.value)
                        state.selected_month = int(br_month_sel.value)
                        state._dashboard_cache = None
                        refresh_main()

                    br_year_sel = ui.select(
                        options=list(range(2020, 2031)), value=state.selected_year, label="年度",
                        on_change=lambda e: _on_br_period()
                    ).props("dense outlined").style("min-width: 112px;")
                    br_month_sel = ui.select(
                        options=list(range(1, 13)), value=state.selected_month, label="月份",
                        on_change=lambda e: _on_br_period()
                    ).props("dense outlined").style("min-width: 92px;")

    if not bank_accounts:
        EmptyState(
            icon="account_balance",
            message="暂无银行账户",
            hint="点击「新增账户」录入银行账号后即可导入对账单与自动勾对",
            action=_show_add_bank_dialog,
            action_label="新增银行账户",
        )
        return

    selected_ba_id = ba_select.value if ba_select else None
    if not selected_ba_id:
        return

    # 获取对账数据
    try:
        recon_data = AccountService.get_bank_reconciliation(lid, selected_ba_id, state.selected_year, state.selected_month)
    except Exception:
        recon_data = None

    try:
        stmt_list = AccountService.get_bank_statements(lid, selected_ba_id)
    except Exception:
        stmt_list = []

    try:
        unmatched = AccountService.get_unmatched(state.selected_ledger_id, selected_ba_id)
    except Exception:
        unmatched = []

    with ui.element("div").classes("panel-grid-2 mt-2"):
        # 左侧：导入 + 对账单列表
        with ui.column().classes("gap-3"):
            # CSV 导入
            with ui.card().classes("w-full"):
                with ui.card_section().classes("py-2 px-3"):
                    ui.label("📥 导入银行对账单").classes("text-sm font-semibold")
                with ui.card_section().classes("py-1 px-3"):
                    ui.label("支持 CSV 格式").classes("text-xs text-grey-5")
                    ui.upload(
                        on_upload=_do_import_csv(selected_ba_id),
                        auto_upload=True,
                        label="点击或拖拽上传 CSV",
                        max_file_size=5*1024*1024,
                    ).props("accept=.csv,.txt").classes("w-full mt-2")

            # 自动勾对
            with ui.card().classes("w-full"):
                with ui.card_section().classes("py-2 px-3"):
                    with ui.row().classes("items-center justify-between"):
                        ui.label("🔄 自动勾对").classes("text-sm font-semibold")
                        ui.button("开始勾对", color="blue",
                                  on_click=lambda: _do_auto_match(selected_ba_id)).props("dense")
                with ui.card_section().classes("py-1 px-3"):
                    ui.label("按金额+日期自动匹配凭证").classes("text-xs text-grey-5")

            # 对账单列表
            with ui.card().classes("w-full"):
                with ui.card_section().classes("py-2 px-3"):
                    ui.label("📋 银行对账单").classes("text-sm font-semibold")
                if stmt_list:
                    stmt_cols = [
                        {"name": "date", "label": "日期", "field": "date", "align": "left",
                         "headerClasses": "text-xs font-semibold text-grey-6", "style": "width:90px"},
                        {"name": "summary", "label": "摘要", "field": "summary", "align": "left",
                         "headerClasses": "text-xs font-semibold text-grey-6"},
                        {"name": "amount", "label": "金额", "field": "amount", "align": "right",
                         "headerClasses": "text-xs font-semibold text-grey-6", "classes": "tabular-nums text-sm", "style": "width:100px"},
                        {"name": "matched", "label": "状态", "field": "is_matched", "align": "center",
                         "headerClasses": "text-xs font-semibold text-grey-6", "style": "width:72px"},
                        {"name": "action", "label": "操作", "field": "id", "align": "center",
                         "headerClasses": "text-xs font-semibold text-grey-6", "style": "width:90px"},
                    ]
                    stmt_rows = []
                    for s in stmt_list[:50]:
                        amount_fen = (s.get("debit", 0) or 0) - (s.get("credit", 0) or 0)
                        matched_flag = bool(s.get("is_matched"))
                        stmt_rows.append({
                            "id": s["id"],
                            "date": s.get("transaction_date", "") or s.get("statement_date", ""),
                            "summary": (s.get("summary", "") or "")[:30],
                            "amount": format_amount(amount_fen / 100.0),
                            "matched_bool": matched_flag,
                            "is_matched": "已匹配" if matched_flag else "未匹配",
                            "matched_color": "teal-8" if matched_flag else "amber-9",
                        })
                    stmt_tbl = ui.table(columns=stmt_cols, rows=stmt_rows, row_key="id",
                                        pagination={"rowsPerPage": 15}).classes("w-full text-sm")
                    stmt_tbl.add_slot("body-cell-matched", r"""
                        <q-td key="matched" :props="props">
                            <q-badge :color="props.row.matched_color" :label="props.row.is_matched" size="sm" />
                        </q-td>
                    """)
                    stmt_tbl.add_slot("body-cell-action", r"""
                        <q-td key="action" :props="props">
                            <q-btn v-if="!props.row.matched_bool" flat dense no-caps color="positive" label="匹配"
                                   @click="$parent.$emit('stmt_match', props.row.id)" size="sm" />
                            <q-btn v-else flat dense no-caps color="warning" label="取消"
                                   @click="$parent.$emit('stmt_unmatch', props.row.id)" size="sm" />
                        </q-td>
                    """)
                    stmt_tbl.on("stmt_match", lambda e: _do_match(e.args, selected_ba_id))
                    stmt_tbl.on("stmt_unmatch", lambda e: _do_unmatch(e.args))
                else:
                    with ui.card_section():
                        EmptyState(
                            icon="description",
                            message="暂无对账单数据",
                            hint="请上传银行对账单 CSV 文件",
                        )

        # 右侧：余额调节表 + 未达账项
        with ui.column().classes("gap-3"):
            # 余额调节表
            with ui.card().classes("w-full"):
                with ui.card_section().classes("py-2 px-3"):
                    ui.label("📋 银行存款余额调节表").classes("text-sm font-semibold")
                with ui.card_section().classes("py-2 px-3"):
                    ui.label(f"期间：{state.selected_year}年{state.selected_month}月").classes("text-xs text-grey-5 mb-2")
                    HC = "text-xs font-semibold text-grey-6"
                    recon_cols = [
                        {"name": "item", "label": "项目", "field": "item", "align": "left",
                         "headerClasses": HC, "style": "min-width:180px"},
                        {"name": "amount", "label": "金额", "field": "amount", "align": "right",
                         "headerClasses": HC, "classes": "tabular-nums text-sm", "style": "width:130px"},
                    ]
                    if recon_data:
                        recon_rows = [
                            {"item": "银行对账单余额", "amount": f"¥{(recon_data.get('bank_balance',0) or 0)/100:,.2f}"},
                            {"item": "加：企业已收银行未收", "amount": f"¥{(recon_data.get('ent_recv_not_bank',0) or 0)/100:,.2f}"},
                            {"item": "减：企业已付银行未付", "amount": f"¥{(recon_data.get('ent_pay_not_bank',0) or 0)/100:,.2f}"},
                            {"item": "调整后银行余额", "amount": f"¥{(recon_data.get('adjusted_bank_balance',0) or 0)/100:,.2f}"},
                            {"item": "— — — — — — — —", "amount": ""},
                            {"item": "企业账面余额", "amount": f"¥{(recon_data.get('book_balance',0) or 0)/100:,.2f}"},
                            {"item": "加：银行已收企业未收", "amount": f"¥{(recon_data.get('bank_recv_not_book',0) or 0)/100:,.2f}"},
                            {"item": "减：银行已付企业未付", "amount": f"¥{(recon_data.get('bank_pay_not_book',0) or 0)/100:,.2f}"},
                            {"item": "调整后企业余额", "amount": f"¥{(recon_data.get('adjusted_book_balance', recon_data.get('book_balance',0)) or 0)/100:,.2f}"},
                        ]
                    else:
                        recon_rows = [
                            {"item": "银行对账单余额", "amount": "¥0.00"},
                            {"item": "加：企业已收银行未收", "amount": "¥0.00"},
                            {"item": "减：企业已付银行未付", "amount": "¥0.00"},
                            {"item": "调整后银行余额", "amount": "¥0.00"},
                            {"item": "— — — — — — — —", "amount": ""},
                            {"item": "企业账面余额", "amount": "¥0.00"},
                            {"item": "加：银行已收企业未收", "amount": "¥0.00"},
                            {"item": "减：银行已付企业未付", "amount": "¥0.00"},
                            {"item": "调整后企业余额", "amount": "¥0.00"},
                        ]
                    ui.table(columns=recon_cols, rows=recon_rows, row_key="item", pagination=False).classes("w-full text-sm")

            # 未达账项
            with ui.card().classes("w-full"):
                with ui.card_section().classes("py-2 px-3"):
                    ui.label("⚠️ 未达账项").classes("text-sm font-semibold")
                if unmatched:
                    un_cols = [
                        {"name": "date", "label": "日期", "field": "date", "align": "left",
                         "headerClasses": "text-xs font-semibold text-grey-6", "style": "width:90px"},
                        {"name": "summary", "label": "摘要", "field": "summary", "align": "left",
                         "headerClasses": "text-xs font-semibold text-grey-6"},
                        {"name": "amount", "label": "金额", "field": "amount", "align": "right",
                         "headerClasses": "text-xs font-semibold text-grey-6", "classes": "tabular-nums text-sm", "style": "width:110px"},
                    ]
                    un_rows = []
                    for idx, u_item in enumerate(unmatched[:30]):
                        d = dict(u_item) if not isinstance(u_item, dict) else u_item
                        amount = (d.get("debit", 0) or 0) - (d.get("credit", 0) or 0)
                        un_rows.append({
                            "id": d.get("id", f"un-{idx}"),
                            "date": d.get("transaction_date", d.get("date", "")),
                            "summary": (d.get("summary", "") or "")[:30],
                            "amount": f"¥{abs(amount)/100:,.2f}",
                        })
                    ui.table(columns=un_cols, rows=un_rows, row_key="id",
                             pagination={"rowsPerPage": 10}).classes("w-full text-sm")
                else:
                    with ui.card_section().classes("py-4 text-center"):
                        ui.label("✅ 无未达账项").classes("text-green-6 text-sm")









