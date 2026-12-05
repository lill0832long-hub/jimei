"""凭证模板管理 — 常用分录模板维护、搜索筛选与一键带入凭证录入表单。"""
from nicegui import ui
from app.components.state import state
from app.components.ui_helpers import show_toast, navigate, refresh_main, resolve_active_ledger_id
from app.services import AuthService, VoucherService, AccountService
from app.utils.error_messages import friendly_error

def render_voucher_template():
    """凭证模板管理 — 按 RBAC 权限控制模板维护与生成凭证操作"""
    lid = resolve_active_ledger_id()
    if not lid:
        return
    can_manage_tpl = AuthService.check_permission(state.current_user, "manage_voucher_template", ledger_id=lid)

    CATEGORY_LABELS = {
        "daily": "日常报销",
        "salary": "工资发放",
        "depreciation": "折旧计提",
        "revenue": "收入确认",
        "general": "其他",
    }

    # ===== 内部函数定义 =====

    def _show_template_dialog(existing_tpl, ledger_id, category_labels):
        """新增/编辑模板对话框"""
        d = ui.dialog()
        is_edit = existing_tpl is not None
        tpl_data = existing_tpl if existing_tpl else {}

        with d, ui.card().classes("w-[750px] max-w-[95vw]"):
            with ui.card_section():
                ui.label("✏️ " + ("编辑凭证模板" if is_edit else "新增凭证模板")).classes("text-xl font-bold")

            with ui.card_section().classes("gap-2"):
                name_input = ui.input("模板名称", value=tpl_data.get("name", ""),
                                     placeholder="如：收款-客户回款").props("outlined dense").classes("w-full")
                desc_input = ui.input("描述", value=tpl_data.get("description", ""),
                                     placeholder="模板用途说明").props("outlined dense").classes("w-full")
                cat_opts = {k: v for k, v in category_labels.items()}
                cat_select = ui.select(options=cat_opts, value=tpl_data.get("category", "general"),
                                       label="模板分类").props("outlined dense").classes("w-48")
                is_active_val = True if not is_edit else bool(tpl_data.get("is_active", 1))
                is_active_check = ui.checkbox("启用模板", value=is_active_val)

            # 模板分录编辑
            with ui.card_section():
                ui.label("模板分录").classes("text-xs font-semibold text-grey-6 uppercase tracking-wide mb-2")
                entries_col = ui.column().classes("w-full gap-1")
                acct_opts = {a["code"]: f"{a['code']} {a['name']}" for a in AccountService.get_all()}
                entry_rows = []

                def add_entry_row(entry=None):
                    """向凭证模板编辑弹窗追加一行科目与借贷金额输入控件。"""
                    with entries_col:
                        row_el = ui.row().classes("items-center gap-1 w-full")
                        with row_el:
                            acct_sel = ui.select(options=acct_opts,
                                                 value=(entry.get("account_code", "1001") if entry else "1001"),
                                                 label="科目").props("outlined dense").classes("w-52")
                            summ_in = ui.input("摘要",
                                               value=(entry.get("summary", "") if entry else "")).props("outlined dense").classes("flex-grow")
                            dr_in = ui.number("借方",
                                              value=(float(entry.get("debit", 0)) if entry else 0),
                                              precision=2, min=0).props("outlined dense").classes("w-24")
                            cr_in = ui.number("贷方",
                                              value=(float(entry.get("credit", 0)) if entry else 0),
                                              precision=2, min=0).props("outlined dense").classes("w-24")
                            dir_sel = ui.select(
                                options={"debit": "借方", "credit": "贷方"},
                                value=(entry.get("direction", "debit") if entry else "debit"),
                                label="方向"
                            ).props("outlined dense").classes("w-20")
                            row_data = {
                                "acct": acct_sel, "summary": summ_in,
                                "debit": dr_in, "credit": cr_in, "direction": dir_sel,
                                "row_el": row_el,
                            }
                            entry_rows.append(row_data)
                            def _remove_row(r=row_data):
                                """删除凭证模板弹窗中指定的分录行并保持至少保留一行。"""
                                if len(entry_rows) > 1 and r in entry_rows:
                                    entry_rows.remove(r)
                                    r["row_el"].delete()
                                else:
                                    show_toast("至少保留一条分录行", "warning")
                            ui.button(icon="close", color="grey", on_click=_remove_row).props("flat dense")

                # 加载已有分录或默认2行
                existing_entries = tpl_data.get("entries", [])
                if existing_entries:
                    for entry in existing_entries:
                        add_entry_row(entry)
                else:
                    for _ in range(2):
                        add_entry_row()

                ui.button("添加行", icon="add", on_click=lambda: add_entry_row(), color="blue").props("dense flat no-caps")

            with ui.card_section():
                with ui.row().classes("justify-end gap-2"):
                    ui.button("取消", on_click=d.close).props("flat no-caps")
                    ui.button("保存", icon="save", color="primary", on_click=lambda: _do_save_template(
                        d, ledger_id, name_input, desc_input, cat_select, is_active_check,
                        entry_rows, existing_tpl.get("id") if existing_tpl else None
                    )).props("no-caps")
        d.open()

    def _do_save_template(d, ledger_id, name_in, desc_in, cat_sel, active_chk, entry_rows, tpl_id):
        """校验凭证模板名称与借贷分录后新增或更新模板记录。"""
        name = (name_in.value or "").strip()
        if not name:
            show_toast("请输入模板名称", "warning")
            return
        all_accts = {a["code"]: a["name"] for a in AccountService.get_all(ledger_id)}
        entries = []
        total_dr = 0.0
        total_cr = 0.0
        for idx, r in enumerate(entry_rows, 1):
            code = r["acct"].value
            if not code:
                continue
            name_acct = all_accts.get(code, code)
            direction = r["direction"].value
            debit_val = float(r["debit"].value or 0)
            credit_val = float(r["credit"].value or 0)
            if debit_val < 0 or credit_val < 0:
                show_toast(f"第 {idx} 行金额不能为负数", "warning")
                return
            if debit_val > 0 and credit_val > 0:
                show_toast(f"第 {idx} 行不能同时填写借方和贷方", "warning")
                return
            if direction == "debit" and debit_val == 0 and credit_val > 0:
                debit_val = credit_val
                credit_val = 0.0
            elif direction == "credit" and credit_val == 0 and debit_val > 0:
                credit_val = debit_val
                debit_val = 0.0
            total_dr += debit_val
            total_cr += credit_val
            entries.append({
                "account_code": code,
                "account_name": name_acct,
                "direction": direction,
                "debit": debit_val,
                "credit": credit_val,
                "summary": (r["summary"].value or "").strip(),
            })
        if len(entries) < 2:
            show_toast("模板至少需要两条分录", "warning")
            return
        if (total_dr > 0 or total_cr > 0) and abs(total_dr - total_cr) > 0.01:
            show_toast(f"模板固定金额借贷不平衡（借 ¥{total_dr:,.2f} ≠ 贷 ¥{total_cr:,.2f}）", "warning")
            return
        try:
            if tpl_id:
                VoucherService.update_template(
                    tpl_id, ledger_id,
                    name=name, description=desc_in.value,
                    entries=entries, category=cat_sel.value,
                    is_active=active_chk.value
                )
                show_toast(f"✅ 模板「{name}」已更新", "success")
            else:
                VoucherService.create_template(
                    ledger_id, name, desc_in.value,
                    entries, category=cat_sel.value
                )
                show_toast(f"✅ 模板「{name}」已创建", "success")
            d.close()
            refresh_main()
        except Exception as e:
            show_toast(friendly_error(e, "保存凭证模板"), "error")

    def _do_edit(tpl_id):
        """查找指定凭证模板并打开编辑对话框。"""
        tpl = next((t for t in VoucherService.get_templates(lid, include_inactive=True) if t["id"] == tpl_id), None)
        if not tpl:
            show_toast("模板不存在", "error")
            return
        _show_template_dialog(tpl, lid, CATEGORY_LABELS)

    def _do_toggle(tpl_id):
        """切换指定凭证模板的启用或停用状态并刷新列表。"""
        try:
            tpl = next((t for t in VoucherService.get_templates(lid, include_inactive=True) if t["id"] == tpl_id), None)
            if not tpl:
                show_toast("模板不存在", "error")
                return
            new_active = not tpl.get("is_active", 1)
            VoucherService.update_template(tpl_id, lid, is_active=new_active)
            show_toast(f"模板已{'启用' if new_active else '禁用'}", "success")
            refresh_main()
        except Exception as e:
            show_toast(friendly_error(e, "更新模板状态"), "error")

    def _do_delete(tpl_id):
        """弹出删除指定凭证模板的二次确认对话框。"""
        d = ui.dialog()
        with d, ui.card().classes("w-80 max-w-[95vw]"):
            with ui.card_section():
                ui.label("⚠️ 确认删除").classes("text-lg font-bold text-orange-7")
                ui.label("删除后无法恢复，确定要删除此模板吗？").classes("text-sm text-grey-6 mt-2")
            with ui.card_section():
                with ui.row().classes("justify-end gap-2"):
                    ui.button("取消", on_click=d.close)
                    ui.button("确认删除", color="red", on_click=lambda: _confirm_delete(d, tpl_id))
        d.open()

    def _confirm_delete(d, tpl_id):
        """执行删除凭证模板操作并关闭确认弹窗。"""
        try:
            VoucherService.delete_template(tpl_id, ledger_id=lid)
            show_toast("✅ 模板已删除", "success")
            d.close()
            refresh_main()
        except Exception as e:
            show_toast(friendly_error(e, "删除凭证模板"), "error")

    def _do_generate(tpl_id):
        """按指定凭证模板预填分录并跳转至录凭证表单页面。"""
        tpl = next((t for t in VoucherService.get_templates(lid) if t["id"] == tpl_id), None)
        if not tpl:
            show_toast("模板不存在", "error")
            return
        state._pending_template_id = tpl_id
        navigate("journal_form")
        show_toast(f"已带入模板「{tpl['name']}」至凭证录入", "success")

    # ===== 页面主体 =====

    with ui.card().classes("w-full"):
        with ui.card_section().classes("py-2.5 px-4 border-b border-grey-2"):
            with ui.row().classes("items-center justify-between"):
                ui.label("凭证模板管理").classes("text-base font-bold")
                if can_manage_tpl:
                    ui.button("新增模板", icon="add", color="primary",
                              on_click=lambda: _show_template_dialog(None, lid, CATEGORY_LABELS)).props("dense no-caps")
                else:
                    ui.badge("只读查阅模式", color="blue-grey-7").props("outline")

        # 加载模板列表（对历史重复写入的同名系统模板去重，避免向客户端推送数千条重复行）
        from app.pages.journal_form_v2 import _dedupe_templates
        try:
            templates = _dedupe_templates(VoucherService.get_templates(lid, include_inactive=True))
        except Exception:
            templates = []

        if not templates:
            with ui.card_section().classes("py-12 text-center"):
                ui.icon("description").style("font-size: 48px; color: var(--gray-300)")
                ui.label("暂无凭证模板").classes("text-lg font-semibold text-grey-4 mt-4")
                ui.label("点击「新增模板」创建第一个模板").classes("text-sm text-grey-3 mt-2")
        else:
            cols = [
                {"name": "name", "label": "模板名称", "field": "name", "align": "left",
                 "headerClasses": "text-xs font-semibold uppercase text-grey-6"},
                {"name": "category", "label": "分类", "field": "category", "align": "center",
                 "headerClasses": "text-xs font-semibold uppercase text-grey-6"},
                {"name": "description", "label": "描述", "field": "description", "align": "left",
                 "headerClasses": "text-xs font-semibold uppercase text-grey-6"},
                {"name": "status", "label": "状态", "field": "status_label", "align": "center",
                 "headerClasses": "text-xs font-semibold uppercase text-grey-6"},
                {"name": "entries_count", "label": "分录数", "field": "entries_count", "align": "center",
                 "headerClasses": "text-xs font-semibold uppercase text-grey-6"},
            ]
            if can_manage_tpl:
                cols.append(
                    {"name": "actions", "label": "操作", "field": "id", "align": "center",
                     "headerClasses": "text-xs font-semibold uppercase text-grey-6", "style": "width:220px"}
                )
            rows = []
            for t in templates:
                rows.append({
                    "id": t["id"],
                    "name": t["name"],
                    "category": CATEGORY_LABELS.get(t.get("category", "general"), "其他"),
                    "description": t.get("description", "") or "",
                    "status_label": "启用" if t.get("is_active", 1) else "禁用",
                    "status_color": "green" if t.get("is_active", 1) else "grey",
                    "entries_count": len(t.get("entries", [])),
                    "is_system": t.get("is_system", 0),
                })

            tbl = ui.table(columns=cols, rows=rows, row_key="id",
                           pagination={"rowsPerPage": 15}).classes("w-full text-sm")

            tbl.add_slot("body-cell-status", r"""
                <q-td key="status" :props="props">
                    <q-badge :color="props.row.status_color" :label="props.row.status_label" size="sm" />
                </q-td>
            """)

            if can_manage_tpl:
                tbl.add_slot("body-cell-actions", r"""
                    <q-td key="actions" :props="props">
                        <div class="row items-center gap-1 justify-center">
                            <q-btn flat dense no-caps color="primary" icon="edit" label="编辑"
                                   @click="$parent.$emit('edit', props.row.id)" size="sm" />
                            <q-btn flat dense no-caps :color="props.row.status_color === 'green' ? 'orange' : 'green'"
                                   :icon="props.row.status_color === 'green' ? 'pause' : 'play_arrow'"
                                   :label="props.row.status_color === 'green' ? '禁用' : '启用'"
                                   @click="$parent.$emit('toggle', props.row.id)" size="sm" />
                            <q-btn flat dense no-caps color="blue" icon="receipt_long" label="生成凭证"
                                   @click="$parent.$emit('generate', props.row.id)" size="sm" />
                            <q-btn flat dense no-caps color="red" icon="delete" label="删除"
                                   @click="$parent.$emit('delete', props.row.id)"
                                   :disable="props.row.is_system === 1" size="sm" />
                        </div>
                    </q-td>
                """)

                tbl.on("edit", lambda e: _do_edit(e.args))
                tbl.on("toggle", lambda e: _do_toggle(e.args))
                tbl.on("delete", lambda e: _do_delete(e.args))
                tbl.on("generate", lambda e: _do_generate(e.args))



