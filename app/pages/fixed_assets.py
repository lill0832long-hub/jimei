"""固定资产"""
from nicegui import ui
from app.components.state import state
from app.components.ui_helpers import show_toast, refresh_main, resolve_active_ledger_id
from app.components.ui_components import KpiCard, EmptyState, SectionHeader, StatusBadge
from app.services import AuthService
from app.services.fixed_asset_service import FixedAssetService
from app.utils.error_messages import friendly_error


def render_fixed_assets():
    """固定资产 — 资产卡片+折旧计提+处置流程（按 RBAC 控制写操作）"""
    lid = resolve_active_ledger_id()
    if not lid:
        return
    can_manage_fa = AuthService.check_permission(state.current_user, "manage_fixed_asset", ledger_id=lid)

    def _build_cards():
        """清空并重新渲染固定资产卡片列表或空状态提示。"""
        cards_container.clear()
        if not assets:
            with cards_container:
                EmptyState(
                    icon="precision_manufacturing",
                    message="暂无固定资产",
                    hint="点击右上角「新增资产」添加第一张资产卡片" if can_manage_fa else "当前账套暂无固定资产卡片",
                    action=_show_add_dialog if can_manage_fa else None,
                    action_label="新增资产",
                )
            return
        with cards_container:
            with ui.element("div").classes("asset-card-grid"):
                for asset in assets:
                    _render_asset_card(asset)

    def _render_asset_card(asset):
        """渲染单张固定资产信息卡片，展示原值、净值与操作按钮。"""
        ov = asset.original_value / 100 if isinstance(asset.original_value, int) else (asset.original_value or 0)
        nv = asset.net_value / 100 if isinstance(asset.net_value, int) else (asset.net_value or 0)
        ad = asset.accumulated_depreciation / 100 if isinstance(asset.accumulated_depreciation, int) else (asset.accumulated_depreciation or 0)
        is_in_use = asset.status == "in_use"

        with ui.card():
            # 标题栏 — 状态色彩条
            bar_color = "var(--c-primary)" if is_in_use else "var(--c-text-muted)"
            with ui.element("div").style(f"height:3px; background:{bar_color}; border-radius:12px 12px 0 0;"):
                pass
            with ui.card_section().classes("py-2.5 px-3"):
                with ui.row().classes("items-center justify-between"):
                    with ui.column().classes("gap-0"):
                        ui.label(asset.asset_name or "未命名").classes("text-sm font-semibold").style("color:var(--c-text-primary)")
                        ui.label(asset.asset_code or "").classes("text-xs font-mono").style("color:var(--c-text-muted)")
                    StatusBadge("在用" if is_in_use else "已处置",
                               "approved" if is_in_use else "reversed")

            # 资产信息
            with ui.card_section().classes("py-2 px-3"):
                with ui.column().classes("gap-1"):
                    with ui.row().classes("items-center justify-between"):
                        ui.label("原值").classes("text-xs").style("color:var(--c-text-muted)")
                        ui.label(f"¥{ov:,.2f}").classes("text-xs tabular-nums font-medium").style("color:var(--c-text-primary)")
                    with ui.row().classes("items-center justify-between"):
                        ui.label("累计折旧").classes("text-xs").style("color:var(--c-text-muted)")
                        ui.label(f"¥{ad:,.2f}").classes("text-xs tabular-nums").style("color:var(--c-text-secondary)")
                    with ui.element("div").style("height:1px; background:var(--c-border-light); margin:4px 0;"):
                        pass
                    with ui.row().classes("items-center justify-between"):
                        ui.label("净值").classes("text-xs font-semibold").style("color:var(--c-text-muted)")
                        ui.label(f"¥{nv:,.2f}").classes("text-sm tabular-nums font-bold").style("color:var(--c-success)")
                    with ui.row().classes("items-center justify-between"):
                        ui.label("使用年限").classes("text-xs").style("color:var(--c-text-muted)")
                        ui.label(f"{asset.useful_life_months} 个月").classes("text-xs tabular-nums").style("color:var(--c-text-secondary)")
                    if asset.department:
                        with ui.row().classes("items-center justify-between"):
                            ui.label("使用部门").classes("text-xs").style("color:var(--c-text-muted)")
                            ui.label(asset.department).classes("text-xs").style("color:var(--c-text-secondary)")

            # 操作按钮（仅具备固定资产管理权限的角色可见）
            if is_in_use and can_manage_fa:
                with ui.card_section().classes("py-1.5 px-3 flex gap-1.5 border-t").style("border-color: var(--c-border-light);"):
                    ui.button("折旧", icon="calculate", on_click=lambda a=asset: _do_depreciate(a)).props("dense no-caps color=blue-grey-8").classes("text-xs")
                    ui.button("处置", icon="delete_outline", on_click=lambda a=asset: _do_dispose(a)).props("dense no-caps color=negative").classes("text-xs")

    fa_busy = {"dep": set()}

    def _do_depreciate(asset):
        """对指定固定资产计提当期折旧并失效仪表盘缓存（内置防连点锁）。"""
        if asset.id in fa_busy["dep"]:
            return
        fa_busy["dep"].add(asset.id)
        try:
            amount = FixedAssetService.calculate_depreciation(asset.id, state.selected_year, state.selected_month)
            if amount > 0:
                state._dashboard_cache = None
                show_toast(f"✅ {state.selected_year}年{state.selected_month}月 折旧计提成功：¥{amount/100:,.2f}", "success")
                refresh_main()
            else:
                show_toast("该资产本期无需计提折旧", "info")
        except Exception as e:
            show_toast(friendly_error(e, "计提固定资产折旧"), "error")
        finally:
            fa_busy["dep"].discard(asset.id)

    def _do_dispose(asset):
        """弹出指定固定资产的处置方式与收入录入对话框（含防连点锁）。"""
        disp_busy = {"active": False}
        with ui.dialog() as dlg, ui.card().classes("w-[400px] max-w-[95vw] max-h-[90vh] overflow-y-auto"):
            ui.label("资产处置").classes("text-lg font-bold mb-3")
            nv = asset.net_value / 100 if isinstance(asset.net_value, int) else (asset.net_value or 0)
            ui.label(f"资产：{asset.asset_name}（{asset.asset_code}）").classes("text-sm")
            ui.label(f"当前净值：¥{nv:,.2f}").classes("text-sm").style("color:var(--c-success)")
            with ui.column().classes("gap-2 mt-3"):
                dispose_type = ui.select(
                    options=["出售", "报废", "捐赠", "盘亏"],
                    value="出售", label="处置方式"
                ).props("outlined dense").classes("w-full")
                proceeds = ui.number(label="处置收入（元）", value=0, format="%.2f").props("outlined dense").classes("w-full")
            with ui.row().classes("justify-end gap-2 mt-4"):
                ui.button("取消", on_click=dlg.close).props("flat no-caps")
                disp_btn = ui.button("确认处置", icon="check", color="red").props("no-caps")

                def _on_disp():
                    """防连点提交固定资产处置操作。"""
                    if disp_busy["active"]:
                        return
                    disp_busy["active"] = True
                    disp_btn.disable()
                    ok = False
                    try:
                        ok = _confirm_dispose(asset, dlg, dispose_type.value, float(proceeds.value or 0))
                    finally:
                        if not ok:
                            disp_busy["active"] = False
                            if not getattr(disp_btn, "is_deleted", False):
                                disp_btn.enable()

                disp_btn.on_click(_on_disp)
        dlg.open()

    def _confirm_dispose(asset, dlg, dtype, proceeds_yuan):
        """校验处置收入并执行固定资产处置流程，返回是否成功。"""
        if proceeds_yuan < 0:
            show_toast("处置收入不能为负数", "warning")
            return False
        try:
            proceeds_fen = int(round(proceeds_yuan * 100))
            result = FixedAssetService.dispose(asset.id, dtype, proceeds_fen)
            if result:
                gl = result.get("gain_loss", 0) / 100
                msg = f"处置完成，{'收益' if gl >= 0 else '损失'}：¥{abs(gl):,.2f}"
                show_toast(f"✅ {msg}", "success")
                dlg.close()
                refresh_main()
                return True
            else:
                show_toast("资产不存在", "error")
                return False
        except Exception as e:
            show_toast(friendly_error(e, "处置固定资产"), "error")
            return False

    def _show_add_dialog():
        """弹出新增固定资产卡片录入对话框（含防连点锁）。"""
        add_busy = {"active": False}
        with ui.dialog() as dlg, ui.card().classes("w-[450px] max-w-[95vw] max-h-[90vh] overflow-y-auto"):
            ui.label("新增固定资产").classes("text-lg font-bold mb-3")
            with ui.column().classes("gap-2"):
                code = ui.input("资产编码", placeholder="如：FA-001").props("outlined dense").classes("w-full")
                name = ui.input("资产名称", placeholder="如：戴尔服务器").props("outlined dense").classes("w-full")
                original_value = ui.number(label="原值（元）", value=0, format="%.2f").props("outlined dense").classes("w-full")
                useful_life = ui.number(label="使用年限（月）", value=36, format="%d").props("outlined dense").classes("w-full")
                residual_rate = ui.number(label="残值率", value=0.05, format="%.4f", step=0.01).props("outlined dense").classes("w-full")
                dept = ui.input("使用部门", placeholder="如：技术部").props("outlined dense").classes("w-full")
                location = ui.input("存放地点", placeholder="如：A栋3楼").props("outlined dense").classes("w-full")
                method = ui.select(
                    options=[{"label": "直线法", "value": "straight_line"},
                             {"label": "双倍余额递减法", "value": "double_declining"},
                             {"label": "年数总和法", "value": "sum_of_years"}],
                    value="straight_line", label="折旧方法"
                ).props("outlined dense").classes("w-full")
            with ui.row().classes("justify-end gap-2 mt-4"):
                ui.button("取消", on_click=dlg.close).props("flat no-caps")
                add_btn = ui.button("添加", icon="add", color="green").props("no-caps")

                def _on_add():
                    """防连点提交新增固定资产卡片。"""
                    if add_busy["active"]:
                        return
                    add_busy["active"] = True
                    add_btn.disable()
                    ok = False
                    try:
                        ok = _do_add(
                            dlg, code.value, name.value,
                            float(original_value.value if original_value.value is not None else 0),
                            int(useful_life.value if useful_life.value is not None else 36),
                            float(residual_rate.value if residual_rate.value is not None else 0.05),
                            dept.value, location.value, method.value
                        )
                    finally:
                        if not ok:
                            add_busy["active"] = False
                            if not getattr(add_btn, "is_deleted", False):
                                add_btn.enable()

                add_btn.on_click(_on_add)
        dlg.open()

    def _do_add(dlg, code, name, ov, life, rr, dept, loc, method):
        """校验资产编码、名称与参数后创建固定资产记录，返回是否成功。"""
        code = (code or "").strip()
        name = (name or "").strip()
        if not code or not name:
            show_toast("请填写资产编码和名称", "warning")
            return False
        if ov <= 0:
            show_toast("原值必须大于 0", "warning")
            return False
        if life <= 0:
            show_toast("使用年限（月）必须大于 0", "warning")
            return False
        if rr < 0 or rr >= 1:
            show_toast("残值率必须在 0 到 1 之间（例如 5% 请填 0.05）", "warning")
            return False
        try:
            ov_fen = int(round(ov * 100))
            FixedAssetService.create(
                lid, code, name, ov_fen, life,
                residual_rate=rr, department=(dept or "").strip(), location=(loc or "").strip(),
                depreciation_method=method,
            )
            show_toast(f"✅ 资产 {code} 添加成功", "success")
            dlg.close()
            refresh_main()
            return True
        except Exception as e:
            show_toast(friendly_error(e, "新增固定资产"), "error")
            return False

    # ── 主界面 ──
    assets = FixedAssetService.get_all(lid) or []

    # KPI 概览行
    total_count = len(assets)
    in_use_count = sum(1 for a in assets if a.status == "in_use")
    total_ov = sum((a.original_value or 0) / 100 for a in assets)
    total_nv = sum((a.net_value or 0) / 100 for a in assets)
    total_ad = sum((a.accumulated_depreciation or 0) / 100 for a in assets)

    with ui.element("div").classes("kpi-grid-5"):
        KpiCard("资产总数", str(total_count), "precision_manufacturing", "blue")
        KpiCard("在用资产", str(in_use_count), "check_circle", "green")
        KpiCard("资产原值", f"¥{total_ov:,.0f}", "account_balance", "purple")
        KpiCard("累计折旧", f"¥{total_ad:,.0f}", "trending_down", "orange")
        KpiCard("资产净值", f"¥{total_nv:,.0f}", "savings", "teal")

    def _summary_rows(dimension):
        """按指定汇总维度格式化固定资产统计表行数据。"""
        return [{
            **row,
            "original_value": f"¥{row['original_value'] / 100:,.2f}",
            "accumulated_depreciation": f"¥{row['accumulated_depreciation'] / 100:,.2f}",
            "impairment": f"¥{row['impairment'] / 100:,.2f}",
            "net_value": f"¥{row['net_value'] / 100:,.2f}",
        } for row in FixedAssetService.get_summary(lid, dimension=dimension)]

    with ui.card().classes("w-full mt-3"):
        with ui.card_section().classes("py-2.5 px-4 border-b").style("border-color: var(--c-border-light);"):
            SectionHeader("资产汇总", icon="summarize")
        summary_columns = [
            {"name": "dimension", "label": "汇总维度", "field": "dimension", "align": "left"},
            {"name": "asset_count", "label": "资产数量", "field": "asset_count", "align": "right"},
            {"name": "original_value", "label": "资产原值", "field": "original_value", "align": "right"},
            {"name": "accumulated_depreciation", "label": "累计折旧", "field": "accumulated_depreciation", "align": "right"},
            {"name": "impairment", "label": "减值准备", "field": "impairment", "align": "right"},
            {"name": "net_value", "label": "资产净值", "field": "net_value", "align": "right"},
        ]
        from app.pages.hubs import bind_lazy_tab_panels

        with ui.tabs(value="按部门").props("inline-label outside-arrows mobile-arrows align=left").classes("w-full") as summary_tabs:
            ui.tab("按部门")
            ui.tab("按类别")

        def _render_summary_table(dimension: str):
            """按需渲染指定维度的固定资产汇总表。"""
            ui.table(
                columns=summary_columns,
                rows=_summary_rows(dimension),
                row_key="dimension",
                pagination={"rowsPerPage": 20},
            ).classes("w-full text-sm")

        bind_lazy_tab_panels(
            summary_tabs,
            "按部门",
            {
                "按部门": lambda: _render_summary_table("department"),
                "按类别": lambda: _render_summary_table("category"),
            },
            panels_classes="w-full",
            panel_classes="",
        )

    # 资产卡片列表
    with ui.card().classes("w-full mt-3"):
        with ui.card_section().classes("py-2.5 px-4 border-b").style("border-color: var(--c-border-light);"):
            SectionHeader(
                "资产列表",
                icon="inventory_2",
                action=_show_add_dialog if can_manage_fa else None,
                action_icon="新增资产" if can_manage_fa else None,
                action_color="positive",
            )
        cards_container = ui.card_section().classes("w-full py-3 px-4")
        _build_cards()
