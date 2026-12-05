"""银行对账 — 银行账号管理、CSV/扫描流水 OCR 导入、自动匹配、手动核销与余额调节表。"""
import asyncio
import html as html_mod

from nicegui import ui
from app.components.ui_components import EmptyState
from app.components.state import state
from app.components import ui_helpers as _ui_helpers
from app.components.ui_helpers import show_toast, format_amount, refresh_main
from app.services import AccountService, AuthService
from app.services.ocr_engine import extract_bank_statement_table
from app.utils.error_messages import friendly_error


def _build_bank_import_rows(ocr_rows: list[dict]) -> list[dict]:
    """将扫描银行流水表格抽取结果转换为银行对账单入库行（元转分，合并摘要与对方户名）。"""
    out: list[dict] = []
    for r in (ocr_rows or []):
        if not r.get("_selected", True):
            continue
        tx_date = str(r.get("date") or "").strip()
        summary = str(r.get("summary") or "").strip()
        cp = str(r.get("counterparty") or "").strip()
        if cp and cp not in summary:
            full_summary = f"{summary} - {cp}".strip(" -")
        else:
            full_summary = summary or cp or "扫描流水入账"
        inc_yuan = max(0.0, float(r.get("income") or 0.0))
        exp_yuan = max(0.0, float(r.get("expense") or 0.0))
        if inc_yuan <= 0 and exp_yuan <= 0:
            continue
        out.append({
            "statement_date": tx_date,
            "transaction_date": tx_date,
            "summary": full_summary[:120],
            "debit": int(round(inc_yuan * 100)),
            "credit": int(round(exp_yuan * 100)),
            "reference_no": str(r.get("reference_no") or "").strip()[:60],
        })
    return out


def _show_scan_bank_statement_dialog(ledger_id: int, bank_account_id: int, bank_label: str):
    """弹出扫描版银行流水 PDF/图片离线 OCR 表格识别、复核编辑与一键导入对话框。"""
    if not AuthService.check_permission(state.current_user, "manage_bank_account", ledger_id=ledger_id):
        show_toast("当前角色无权导入银行对账单流水", "warning")
        return
    scan_state = {"result": None, "rows": []}
    in_flight = {"busy": False}

    dialog = ui.dialog()
    with dialog, ui.card().classes("w-[920px] max-w-[96vw] ocr-dialog-card").style(
        "display:flex;flex-direction:column;flex-wrap:nowrap;max-height:90vh;overflow:hidden;padding:0;gap:0;"
    ):
        with ui.card_section().classes("ocr-dialog-header shrink-0").style(
            "flex:0 0 auto;padding:14px 16px 10px;border-bottom:1px solid var(--c-border-light);"
        ):
            with ui.row().classes("w-full items-center justify-between gap-2"):
                with ui.row().classes("items-center gap-2"):
                    ui.icon("document_scanner", color="primary", size="22px")
                    ui.label("扫描版银行流水 OCR 表格识别导入").classes("text-lg font-bold")
                ui.button(icon="close", on_click=dialog.close).props("flat round dense")
            ui.label(
                f"目标账户：{bank_label} · 支持扫描版多页银行流水 PDF 或拍照图片，本地 PP-OCR 自动聚类识别表头与收支金额后一键导入对账单。"
            ).classes("text-xs mt-1").style("color:var(--c-text-secondary)")

        with ui.card_section().classes("ocr-dialog-body flex-1 min-h-0 overflow-y-auto").style(
            "flex:1 1 auto;min-height:0;overflow-y:auto;-webkit-overflow-scrolling:touch;padding:12px 16px;display:flex;flex-direction:column;gap:10px;"
        ):
            upload_slot = ui.column().classes("w-full")

            loading_bar = ui.element("div").classes("ocr-loading-bar")
            with loading_bar:
                ui.spinner("dots", size="sm", color="primary")
                loading_lbl = ui.label("正在本地离线解析银行流水表格，请稍候...").classes("text-xs font-medium")
            loading_bar.set_visibility(False)

            meta_box = ui.column().classes("w-full gap-2")
            table_box = ui.column().classes("w-full gap-2")

            def _refresh_table():
                """重绘扫描银行流水识别汇总、告警提示与可勾选核对明细表。"""
                meta_box.clear()
                table_box.clear()
                res = scan_state["result"]
                rows = scan_state["rows"]

                if not res:
                    with table_box:
                        ui.label(
                            "请点击上方区域上传扫描版银行流水 PDF 或照片（JPG/PNG/WEBP/BMP），识别结果将按行展示供核对后导入。"
                        ).classes("text-xs text-center py-6 w-full").style("color:var(--c-text-muted)")
                    import_btn.text = "一键导入对账单"
                    return

                sel_rows = [r for r in rows if r.get("_selected", True)]
                conf_pct = int(round(float(res.get("confidence") or 0.0) * 100))
                conf_col = "positive" if conf_pct >= 85 else "warning"
                elapsed_ms = float(res.get("elapsed_ms") or 0.0)
                elapsed_txt = f"{elapsed_ms / 1000.0:.1f}s" if elapsed_ms >= 1000 else f"{int(round(elapsed_ms))}ms"

                with meta_box:
                    with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                        with ui.row().classes("items-center gap-1.5 flex-wrap ai-badge-row"):
                            ui.badge(res.get("bank_name") or "银行流水", color="primary")
                            ui.badge(f"识别 {len(rows)} 笔 · 已勾选 {len(sel_rows)} 笔", color="teal-7")
                            ui.badge(f"置信度 {conf_pct}%", color=conf_col)
                            if elapsed_ms > 0:
                                ui.badge(elapsed_txt, color="grey-7").props("outline")
                            ui.label(
                                f"总收入 ¥{float(res.get('total_income') or 0):,.2f} ｜ 总支出 ¥{float(res.get('total_expense') or 0):,.2f}"
                            ).classes("text-xs font-semibold tabular-nums")
                        with ui.row().classes("gap-1"):
                            def _toggle_all(flag: bool):
                                """全选或取消全选当前识别出的银行流水行。"""
                                for r in rows:
                                    r["_selected"] = flag
                                _refresh_table()

                            ui.button("全选", on_click=lambda: _toggle_all(True)).props("flat dense no-caps size=sm")
                            ui.button("全不选", on_click=lambda: _toggle_all(False)).props("flat dense no-caps size=sm")

                    warns = [str(w).strip() for w in (res.get("warnings") or []) if str(w).strip()]
                    if warns:
                        with ui.element("div").classes("ocr-warn-box"):
                            for w_txt in warns:
                                with ui.row().classes("items-center gap-1.5 no-wrap"):
                                    ui.icon("info", color="amber-9", size="15px")
                                    ui.label(w_txt).classes("text-xs")

                with table_box:
                    if not rows:
                        ui.label("未能从文件中提取到有效的银行流水明细行，请上传清晰扫描件或改用 CSV 导入。").classes(
                            "text-xs text-center py-4 w-full text-amber-10"
                        )
                    else:
                        with ui.element("div").classes("bank-ocr-table-wrap ai-table-scroll"):
                            # 紧凑可勾选单行不折行核对表（8 列总宽 820px，手机/平板横滑完整可见含支出列）
                            with ui.element("div").style("min-width:820px;width:100%;"):
                                with ui.row().classes("w-full items-center gap-2 px-2 py-1.5 text-xs font-semibold no-wrap").style(
                                    "flex-wrap:nowrap;background:var(--c-ai-card-subtle,#F8FAFC);border-bottom:1px solid var(--c-border);color:var(--c-text-secondary);"
                                ):
                                    ui.label("选").style("width:32px;flex-shrink:0;text-align:center;")
                                    ui.label("日期").style("width:96px;flex-shrink:0;white-space:nowrap;")
                                    ui.label("摘要").classes("flex-1").style("min-width:150px;white-space:nowrap;")
                                    ui.label("对方户名").style("width:140px;flex-shrink:0;white-space:nowrap;")
                                    ui.label("收入(元)").style("width:92px;flex-shrink:0;text-align:right;white-space:nowrap;")
                                    ui.label("支出(元)").style("width:92px;flex-shrink:0;text-align:right;white-space:nowrap;")
                                    ui.label("余额(元)").style("width:96px;flex-shrink:0;text-align:right;white-space:nowrap;")
                                    ui.label("置信度").style("width:58px;flex-shrink:0;text-align:center;white-space:nowrap;")

                                for r in rows:
                                    r_conf = int(round(float(r.get("confidence") or 0.0) * 100))
                                    row_bg = "#FFFBEB" if r_conf < 80 else "#FFFFFF"
                                    with ui.row().classes("w-full items-center gap-2 px-2 py-1.5 text-xs no-wrap").style(
                                        f"flex-wrap:nowrap;border-bottom:1px solid var(--c-border-light);background:{row_bg};"
                                    ):
                                        ui.checkbox(
                                            value=bool(r.get("_selected", True)),
                                            on_change=lambda e, row=r: (
                                                row.__setitem__("_selected", bool(e.value)),
                                                _refresh_table(),
                                            ),
                                        ).props("dense").style("width:32px;flex-shrink:0;")
                                        ui.label(str(r.get("date") or "—")).classes("tabular-nums").style(
                                            "width:96px;flex-shrink:0;white-space:nowrap;"
                                        )
                                        ui.label(str(r.get("summary") or "—")).classes("flex-1").style(
                                            "min-width:150px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;"
                                        )
                                        ui.label(str(r.get("counterparty") or "—")).style(
                                            "width:140px;flex-shrink:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;"
                                        )
                                        inc_v = float(r.get("income") or 0.0)
                                        exp_v = float(r.get("expense") or 0.0)
                                        bal_v = r.get("balance")
                                        ui.label(f"{inc_v:,.2f}" if inc_v > 0 else "—").classes("tabular-nums font-medium").style(
                                            "width:92px;flex-shrink:0;text-align:right;white-space:nowrap;color:var(--c-success,#0F766E);"
                                        )
                                        ui.label(f"{exp_v:,.2f}" if exp_v > 0 else "—").classes("tabular-nums font-medium").style(
                                            "width:92px;flex-shrink:0;text-align:right;white-space:nowrap;color:var(--c-danger,#C8102E);"
                                        )
                                        bal_txt = f"{float(bal_v):,.2f}" if bal_v is not None and str(bal_v) != "" else "—"
                                        ui.label(bal_txt).classes("tabular-nums").style(
                                            "width:96px;flex-shrink:0;text-align:right;white-space:nowrap;"
                                        )
                                        ui.badge(f"{r_conf}%", color="positive" if r_conf >= 80 else "warning").style(
                                            "width:54px;flex-shrink:0;justify-content:center;"
                                        )

                import_btn.text = f"一键导入对账单（{len(sel_rows)} 条）" if sel_rows else "一键导入对账单"

            snap_gen = getattr(state, "nav_generation", 0)

            async def _on_upload_scan(event):
                """异步读取上传的扫描版银行流水 PDF/图片并在后台线程执行表格 OCR 抽取（含账套与代数守卫）。"""
                if in_flight["busy"]:
                    return
                in_flight["busy"] = True
                fname = "bank_statement.pdf"
                try:
                    fobj = getattr(event, "file", None)
                    if fobj is not None:
                        fname = fobj.name
                        raw_bytes = await fobj.read()
                    else:
                        fname = getattr(event, "name", "bank_statement.pdf")
                        raw_bytes = event.content.read()

                    if (
                        getattr(dialog, "is_deleted", False)
                        or state.selected_ledger_id != ledger_id
                        or getattr(state, "nav_generation", 0) != snap_gen
                    ):
                        return

                    if not getattr(dialog, "is_deleted", False):
                        loading_lbl.text = f"正在离线识别银行流水「{html_mod.escape(fname)}」（本地表格聚类推理）..."
                        loading_bar.set_visibility(True)

                    res = await asyncio.to_thread(extract_bank_statement_table, fname, raw_bytes)
                    if (
                        getattr(dialog, "is_deleted", False)
                        or state.selected_ledger_id != ledger_id
                        or getattr(state, "nav_generation", 0) != snap_gen
                    ):
                        return

                    extracted = []
                    for idx, item in enumerate(res.get("rows") or []):
                        row_copy = dict(item)
                        row_copy["_idx"] = idx
                        row_copy["_selected"] = True
                        extracted.append(row_copy)
                    scan_state["result"] = res
                    scan_state["rows"] = extracted
                    _refresh_table()
                    if extracted:
                        show_toast(
                            f"「{fname}」已识别 {len(extracted)} 笔银行流水（置信度 {int(round(float(res.get('confidence') or 0) * 100))}%）",
                            "success",
                        )
                    else:
                        show_toast(f"「{fname}」未检测到有效银行流水行，请检查图像清晰度", "warning")
                except Exception as exc:
                    if not getattr(dialog, "is_deleted", False):
                        show_toast(friendly_error(exc, "识别扫描版银行流水"), "error")
                finally:
                    in_flight["busy"] = False
                    if not getattr(dialog, "is_deleted", False):
                        loading_bar.set_visibility(False)

            with upload_slot:
                ui.upload(
                    label="点击拍照或上传扫描版银行流水（支持 PDF / JPG / PNG / WEBP / BMP）",
                    auto_upload=True,
                    multiple=False,
                    on_upload=_on_upload_scan,
                ).props('accept=".pdf,image/*" flat bordered no-thumbnails').classes("w-full ocr-compact-uploader")

        with ui.card_section().classes("ocr-dialog-footer shrink-0 row justify-end gap-2 flex-wrap").style(
            "flex:0 0 auto;padding:10px 16px;border-top:1px solid var(--c-border);background:#FFFFFF;"
        ):
            ui.button("取消", on_click=dialog.close).props("flat no-caps")

            commit_busy = {"active": False}

            def _do_commit_import():
                """将已核对勾选的扫描银行流水行批量导入目标银行账户对账单（内置防连点锁与账套校验）。"""
                if commit_busy["active"]:
                    return
                if state.selected_ledger_id != ledger_id:
                    show_toast("账套已切换，已取消导入银行流水", "warning")
                    return
                import_rows = _build_bank_import_rows(scan_state["rows"])
                if not import_rows:
                    show_toast("请先上传识别并勾选至少一条有效收支流水", "warning")
                    return
                commit_busy["active"] = True
                import_btn.disable()
                ok = False
                try:
                    count = AccountService.import_bank_statement(ledger_id, bank_account_id, import_rows)
                    state._dashboard_cache = None
                    show_toast(f"成功从扫描流水导入 {count} 条银行对账单记录", "success")
                    dialog.close()
                    refresh_main()
                    ok = True
                except Exception as exc:
                    show_toast(friendly_error(exc, "导入扫描银行流水"), "error")
                finally:
                    if not ok:
                        commit_busy["active"] = False
                        if not getattr(import_btn, "is_deleted", False):
                            import_btn.enable()

            import_btn = ui.button(
                "一键导入对账单",
                icon="cloud_done",
                color="primary",
                on_click=_do_commit_import,
            ).props("unelevated no-caps")

        _refresh_table()
    dialog.open()


def render_bank_reconciliation():
    """银行对账 — 银行账号选择+CSV/扫描流水OCR导入+自动匹配+手动匹配+余额调节表+未达账项"""
    lid = _ui_helpers.resolve_active_ledger_id()
    if not lid:
        return
    can_manage_bank = AuthService.check_permission(state.current_user, "manage_bank_account", ledger_id=lid)

    # 获取银行账户列表
    try:
        bank_accounts = AccountService.get_bank_accounts(lid)
    except Exception:
        bank_accounts = []

    # 内部函数
    br_snap_gen = getattr(state, "nav_generation", 0)
    csv_busy = {"active": False}

    def _do_import_csv(bank_id):
        """构造带防连点与账套代数守卫的银行对账单 CSV 文件异步导入回调。"""
        async def _on_upload(e):
            """异步读取并解析上传的银行对账单 CSV 数据写入数据库。"""
            import csv, io
            if csv_busy["active"]:
                return
            csv_busy["active"] = True
            try:
                if hasattr(e, "file") and e.file is not None:
                    raw_bytes = await e.file.read()
                else:
                    raw_bytes = e.content.read()
                if state.selected_ledger_id != lid or getattr(state, "nav_generation", 0) != br_snap_gen:
                    return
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
                    state._dashboard_cache = None
                    show_toast(f"成功导入 {count} 条银行对账单", "success")
                    refresh_main()
                else:
                    show_toast("CSV 文件为空或格式不正确", "warning")
            except Exception as ex:
                show_toast(friendly_error(ex, "导入银行对账单"), "error")
            finally:
                csv_busy["active"] = False
        return _on_upload

    def _do_auto_match(bank_id):
        """执行指定银行账户的流水与凭证自动对账匹配。"""
        try:
            matched = AccountService.auto_match(lid, bank_id)
            show_toast(f"自动匹配完成，匹配 {matched} 笔", "success")
            refresh_main()
        except Exception as e:
            show_toast(friendly_error(e, "自动对账匹配"), "error")

    def _do_match(stmt_id, bank_id):
        """手动确认匹配指定的银行对账单流水记录。"""
        try:
            AccountService.match_statement(lid, stmt_id, None)
            show_toast("已确认匹配", "success")
            refresh_main()
        except Exception as e:
            show_toast(friendly_error(e, "手动匹配银行流水"), "error")

    def _do_unmatch(stmt_id):
        """取消指定银行对账单流水记录的已匹配状态。"""
        try:
            AccountService.unmatch_statement(lid, stmt_id)
            show_toast("已取消匹配", "success")
            refresh_main()
        except Exception as e:
            show_toast(friendly_error(e, "取消流水匹配"), "error")

    def _show_add_bank_dialog():
        """弹出新增银行账户配置对话框。"""
        d = ui.dialog()
        with d, ui.card().classes("w-[440px] max-w-[95vw] max-h-[90vh] overflow-y-auto"):
            with ui.card_section():
                with ui.row().classes("items-center gap-2"):
                    ui.icon("account_balance", color="primary", size="20px")
                    ui.label("新增银行账户").classes("text-lg font-bold")
            with ui.card_section().classes("gap-2"):
                bank_name_in = ui.input("开户银行 *", placeholder="如：招商银行").props("outlined dense").classes("w-full")
                acct_no_in = ui.input("银行账号 *", placeholder="如：6225880100001234").props("outlined dense").classes("w-full")
                acct_name_in = ui.input("户名", placeholder="选填，默认同开户行").props("outlined dense").classes("w-full")
                opening_in = ui.number("期初余额（元）", value=0, min=0, format="%.2f").props("outlined dense").classes("w-full")
                subj_in = ui.input("对应科目编码", value="1002").props("outlined dense").classes("w-full")
            with ui.card_section():
                with ui.row().classes("justify-end gap-2"):
                    ui.button("取消", on_click=d.close).props("flat no-caps")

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
                            show_toast(f"银行账户「{bname}」添加成功", "success")
                            d.close()
                            refresh_main()
                        except Exception as ex:
                            show_toast(friendly_error(ex, "新增银行账户"), "error")

                    ui.button("保存", color="primary", on_click=_save_bank).props("unelevated no-caps")
        d.open()

    # ===== 页面主体 =====

    ba_opts = {ba["id"]: f"{ba.get('bank_name','')} - {ba.get('account_no','')}" for ba in bank_accounts}
    saved_ba_id = getattr(state, "_br_bank_account_id", None) if bank_accounts else None
    if bank_accounts and saved_ba_id not in ba_opts:
        saved_ba_id = bank_accounts[0]["id"]
        state._br_bank_account_id = saved_ba_id

    with ui.card().classes("w-full"):
        with ui.card_section().classes("py-2.5 px-4 border-b border-grey-2"):
            with ui.row().classes("gap-3 items-center justify-between w-full flex-wrap"):
                with ui.row().classes("items-center gap-2 flex-wrap"):
                    if bank_accounts:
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
                    if can_manage_bank:
                        ui.button("新增账户", icon="add", color="primary", on_click=_show_add_bank_dialog).props("dense outline no-caps")
                        if bank_accounts and saved_ba_id:
                            ui.button(
                                "扫描流水识别导入",
                                icon="document_scanner",
                                color="primary",
                                on_click=lambda: _show_scan_bank_statement_dialog(
                                    lid,
                                    ba_select.value if ba_select else saved_ba_id,
                                    ba_opts.get(ba_select.value if ba_select else saved_ba_id, "当前银行账户"),
                                ),
                            ).props("dense unelevated no-caps")
                    else:
                        ui.badge("只读查阅模式", color="blue-grey-7").props("outline")
                with ui.row().classes("items-center gap-2 flex-wrap"):
                    def _on_br_period():
                        """切换银行对账会计期间并同步顶栏与手机上下文条选择器。"""
                        state.selected_year = int(br_year_sel.value)
                        state.selected_month = int(br_month_sel.value)
                        state._dashboard_cache = None
                        sync_fn = getattr(_ui_helpers, "sync_shell_selectors", None)
                        if callable(sync_fn):
                            sync_fn()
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
            hint="点击「新增账户」录入银行账号后即可导入对账单与自动勾对" if can_manage_bank else "当前账套尚未配置银行账户",
            action=_show_add_bank_dialog if can_manage_bank else None,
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
        unmatched = AccountService.get_unmatched(lid, selected_ba_id)
    except Exception:
        unmatched = []

    with ui.element("div").classes("panel-grid-2 mt-2"):
        # 左侧：导入 + 对账单列表
        with ui.column().classes("gap-3"):
            if can_manage_bank:
                # CSV / 扫描流水导入
                with ui.card().classes("w-full"):
                    with ui.card_section().classes("py-2 px-3"):
                        with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                            with ui.row().classes("items-center gap-1.5"):
                                ui.icon("upload_file", color="primary", size="18px")
                                ui.label("导入银行对账单").classes("text-sm font-semibold")
                            ui.button(
                                "扫描流水识别导入",
                                icon="document_scanner",
                                color="primary",
                                on_click=lambda: _show_scan_bank_statement_dialog(
                                    lid,
                                    selected_ba_id,
                                    ba_opts.get(selected_ba_id, "当前银行账户"),
                                ),
                            ).props("dense outline no-caps")
                    with ui.card_section().classes("py-1 px-3"):
                        ui.label("支持 CSV 对账单直传，或点击上方「扫描流水识别导入」离线 OCR 抽取扫描版银行流水 PDF/照片").classes("text-xs text-grey-5")
                        ui.upload(
                            on_upload=_do_import_csv(selected_ba_id),
                            auto_upload=True,
                            label="点击或拖拽上传 CSV",
                            max_file_size=5*1024*1024,
                        ).props("accept=.csv,.txt flat bordered no-thumbnails").classes("w-full mt-2 ocr-compact-uploader")

                # 自动勾对
                with ui.card().classes("w-full"):
                    with ui.card_section().classes("py-2 px-3"):
                        with ui.row().classes("items-center justify-between"):
                            with ui.row().classes("items-center gap-1.5"):
                                ui.icon("sync", color="blue", size="18px")
                                ui.label("自动勾对").classes("text-sm font-semibold")
                            ui.button("开始勾对", icon="auto_fix_high", color="blue",
                                      on_click=lambda: _do_auto_match(selected_ba_id)).props("dense no-caps")
                    with ui.card_section().classes("py-1 px-3"):
                        ui.label("按金额+日期自动匹配凭证").classes("text-xs text-grey-5")

            # 对账单列表
            with ui.card().classes("w-full"):
                with ui.card_section().classes("py-2 px-3"):
                    with ui.row().classes("items-center gap-1.5"):
                        ui.icon("list_alt", color="primary", size="18px")
                        ui.label("银行对账单").classes("text-sm font-semibold")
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
                    ]
                    if can_manage_bank:
                        stmt_cols.append(
                            {"name": "action", "label": "操作", "field": "id", "align": "center",
                             "headerClasses": "text-xs font-semibold text-grey-6", "style": "width:90px"}
                        )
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
                    if can_manage_bank:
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
                            hint="请上传银行对账单 CSV 文件或扫描版流水" if can_manage_bank else "当前银行账户暂无对账单流水",
                        )

        # 右侧：余额调节表 + 未达账项
        with ui.column().classes("gap-3"):
            # 余额调节表
            with ui.card().classes("w-full"):
                with ui.card_section().classes("py-2 px-3"):
                    with ui.row().classes("items-center gap-1.5"):
                        ui.icon("balance", color="primary", size="18px")
                        ui.label("银行存款余额调节表").classes("text-sm font-semibold")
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
                    with ui.row().classes("items-center gap-1.5"):
                        ui.icon("report_problem", color="amber-9", size="18px")
                        ui.label("未达账项").classes("text-sm font-semibold")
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
                        with ui.row().classes("items-center justify-center gap-1.5"):
                            ui.icon("check_circle", color="positive", size="16px")
                            ui.label("无未达账项").classes("text-green-6 text-sm")









