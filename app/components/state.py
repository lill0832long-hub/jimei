"""全局状态 — 按 NiceGUI Client 隔离的每标签页独立状态代理

彻底修复多标签页/多客户端共享单一全局容器引用导致的「菜单栏点击无回应」问题：
每个浏览器标签页（context.client.id）拥有独立的 State 实例（含各自独立的
_sidebar_container / _tab_bar_container / _tab_contents / tabs / current_page），
在测试或启动阶段（无 NiceGUI client 上下文）自动回退到进程级默认实例，保持 100% API 兼容。
"""
from collections import OrderedDict
import contextvars
from datetime import datetime
import weakref
from app.services import LedgerService

# 任务级活跃 NiceGUI 客户端缓存：仅当当前事件处理器的触发源节点刚被 container.clear() 删除、
# 导致 Slot.get_stack() 仅剩失效栈帧时用于兜底找回同一 asyncio Task 的真实客户端，严禁跨客户端串台。
_LAST_CLIENT_CTX: contextvars.ContextVar = contextvars.ContextVar("nivo_last_client_ctx", default=None)


def _get_ledgers():
    """获取全部账套列表供全局状态代理回退使用。"""
    return LedgerService.get_all()


def _get_ledger(ledger_id):
    """按账套 ID 查询单个账套基础信息。"""
    return LedgerService.get_by_id(ledger_id)


class State:
    """单个浏览器标签页会话的运行期状态容器（封装当前页面、账套期间、标签栏与侧栏状态）。"""
    # 页面 key -> 中文标签映射（与 sidebar 菜单一致）
    _tab_labels = {
        "dashboard": "仪表盘",
        "group_cockpit": "集团总览",
        "journal": "凭证中心",
        "voucher_detail": "凭证详情",
        "accounts": "科目余额表",
        "balance_sheet": "资产负债表",
        "trial_balance": "试算平衡表",
        "income_statement": "利润表",
        "close_period": "期末结转",
        "charts": "经营分析",
        "compare": "期间对比",
        "ai_assistant": "AI助手",
        "import": "批量导入",
        "export": "数据导出",
        "import_export": "数据中心",
        "fixed_assets": "固定资产",
        "cashier": "出纳与对账",
        "counterparties": "客户与往来",
        "auxiliary": "辅助核算",
        "settings": "系统设置",
        "about": "关于",
        "tax": "增值税管理",
        "cash_flow": "现金流量表",
        "budget": "预算管理",
        "scheduled_vouchers": "定时凭证",
        "invoices": "发票与税务",
        "payroll": "工资管理",
        "multi_currency": "多币种",
        "audit_log": "审计日志",
        "setup_wizard": "设置向导",
        "voucher_template": "凭证模板",
        "account_ledger": "科目明细账",
        "general_ledger": "账簿查询",
        "bank_reconciliation": "银行对账",
        "cash_flow_statement": "现金流量表",
        "reports_center": "报表中心",
        "journal_form": "凭证录入",
    }

    def __init__(self, base=None, *, init_snapshot=None):
        """初始化单个客户端会话的状态实例（仅从只读初始快照或显式基线继承账套与期间）。"""
        now = datetime.now()
        if init_snapshot is not None:
            snap_lid, snap_yr, snap_mn = init_snapshot
        elif base is not None:
            snap_lid = base.selected_ledger_id
            snap_yr = base.selected_year
            snap_mn = base.selected_month
        else:
            snap_lid, snap_yr, snap_mn = None, now.year, now.month

        self.current_page = "dashboard"
        self.selected_ledger_id = snap_lid
        self.selected_year = snap_yr
        self.selected_month = snap_mn
        self.nav_generation = 0
        self.selected_voucher_no = None
        self.main_content = None
        self.current_user = None
        self.sidebar_collapsed = False
        self.sidebar_group_expanded = None
        self._sidebar_container = None
        self.compare_months = 6
        self.show_onboarding = None  # None=自动（空账套展开、有凭证时收折为34px遥测带）
        self._dashboard_cache = None
        self._dashboard_cache_key = None
        self.voucher_status_filter = "all"
        self.drill_down_account_code = None
        self.drill_down_voucher_no = None
        self._drill_account_code = None
        self._al_selected_code = None
        self._gl_selected_code = ""
        self._br_bank_account_id = None
        self._cf_method = "direct"
        self._pending_template_id = None
        self._pending_ai_voucher_draft = None
        self._ai_doc_context = {}
        self._tabs = None
        self._active_tab_idx = 0
        self._hub_tabs = {}
        self._tab_bar_container = None
        self._tab_bar_elements = None
        self._tab_contents = None
        self._shell_sync = None
        self._syncing_shell = False
        self._search_dialog = None
        self._notif_dialog = None
        self._pwd_dialog = None

    def bump_nav_generation(self) -> int:
        """单调递增当前客户端会话的导航代数令牌，用于取消过期异步回调。"""
        self.nav_generation = int(getattr(self, "nav_generation", 0) or 0) + 1
        return self.nav_generation

    def clear_page_transient(
        self,
        target_page=None,
        *,
        keep_voucher: bool = False,
        keep_drill: bool = False,
        keep_template: bool = False,
        keep_ai_draft: bool = False,
    ) -> None:
        """按目标页面精准清理跨页瞬态状态，防止旧凭证、钻取筛选与模板草稿跨入口污染。"""
        if not keep_voucher:
            self.selected_voucher_no = None
        if not keep_drill:
            self.drill_down_account_code = None
            self.drill_down_voucher_no = None
            self._drill_account_code = None
            self._al_selected_code = None
            self._gl_selected_code = ""
        if not keep_template:
            self._pending_template_id = None
        if not keep_ai_draft:
            self._pending_ai_voucher_draft = None

    def clear_ledger_scoped(self) -> None:
        """清空全部绑定于单一账套的缓存、选中凭证、钻取条件、AI 文档上下文与待填草稿。"""
        self._dashboard_cache = None
        self._dashboard_cache_key = None
        self.selected_voucher_no = None
        self.drill_down_account_code = None
        self.drill_down_voucher_no = None
        self._drill_account_code = None
        self._al_selected_code = None
        self._gl_selected_code = ""
        self._br_bank_account_id = None
        self._pending_template_id = None
        self._pending_ai_voucher_draft = None
        self._ai_doc_context = {}
        self.voucher_status_filter = "all"
        self.bump_nav_generation()

    def reset(self, keep_period: bool = False, default_period=None) -> None:
        """全量清零当前会话状态（供登出、重登或切换账号时杜绝跨用户/跨账套残留）。"""
        self.current_user = None
        self.current_page = "dashboard"
        self.selected_ledger_id = None
        self.sidebar_group_expanded = None
        self.compare_months = 6
        self.show_onboarding = None
        self._cf_method = "direct"
        self._tabs = None
        self._active_tab_idx = 0
        self._hub_tabs = {}
        self._tab_bar_elements = None
        self._syncing_shell = False
        self._search_dialog = None
        self._notif_dialog = None
        self._pwd_dialog = None
        self.clear_ledger_scoped()
        if not keep_period:
            if default_period and len(default_period) == 2:
                self.selected_year, self.selected_month = int(default_period[0]), int(default_period[1])
            else:
                now = datetime.now()
                self.selected_year = now.year
                self.selected_month = now.month

    def _init_period(self):
        """初始化默认账套与有已过账凭证的最新期间"""
        try:
            import sqlite3
            from database.connection import DB_PATH
            conn = sqlite3.connect(DB_PATH)
            try:
                c = conn.cursor()
                lid = self.selected_ledger_id or 1
                c.execute(
                    "SELECT DISTINCT substr(v.date,1,4) as yr, substr(v.date,6,2) as mn "
                    "FROM vouchers v WHERE v.ledger_id=? AND v.status='posted' "
                    "ORDER BY yr DESC, mn DESC LIMIT 1",
                    (lid,),
                )
                row = c.fetchone()
                if not row:
                    c.execute("SELECT DISTINCT ledger_id FROM vouchers WHERE status='posted' ORDER BY ledger_id LIMIT 1")
                    alt = c.fetchone()
                    if alt:
                        self.selected_ledger_id = alt[0]
                        c.execute(
                            "SELECT DISTINCT substr(v.date,1,4) as yr, substr(v.date,6,2) as mn "
                            "FROM vouchers v WHERE v.ledger_id=? AND v.status='posted' "
                            "ORDER BY yr DESC, mn DESC LIMIT 1",
                            (alt[0],),
                        )
                        row = c.fetchone()
                if row:
                    self.selected_year = int(row[0])
                    self.selected_month = int(row[1])
            finally:
                conn.close()
        except Exception:
            pass

    # ── Tab 管理 ──

    @property
    def tabs(self):
        """读取或设置当前客户端会话已打开的顶部页面标签列表。"""
        if self._tabs is None:
            self._tabs = [{"key": "dashboard", "label": self._tab_labels.get("dashboard", "仪表盘")}]
        return self._tabs

    @tabs.setter
    def tabs(self, value):
        """读取或设置当前客户端会话已打开的顶部页面标签列表。"""
        self._tabs = value

    @property
    def active_tab_idx(self):
        """读取或设置当前激活标签页在标签列表中的索引。"""
        return self._active_tab_idx

    @active_tab_idx.setter
    def active_tab_idx(self, value):
        """读取或设置当前激活标签页在标签列表中的索引。"""
        self._active_tab_idx = value

    @property
    def tab_bar_container(self):
        """读取或设置顶部标签栏 NiceGUI 容器引用。"""
        return self._tab_bar_container

    @tab_bar_container.setter
    def tab_bar_container(self, value):
        """读取或设置顶部标签栏 NiceGUI 容器引用。"""
        self._tab_bar_container = value

    @property
    def tab_contents(self):
        """读取或设置主内容区 NiceGUI 容器引用。"""
        return self._tab_contents

    @tab_contents.setter
    def tab_contents(self, value):
        """读取或设置主内容区 NiceGUI 容器引用。"""
        self._tab_contents = value

    def get_tab_label(self, page_key):
        """根据页面标识 key 返回对应的中文标签标题。"""
        return self._tab_labels.get(page_key, page_key)

    @property
    def ledger(self):
        """解析当前用户有效账套对象（支持多账套授权切换，非管理员严守已授权账套集合硬隔离）。"""
        user = self.current_user if isinstance(self.current_user, dict) else None
        if user and user.get("role") != "admin":
            from app.services.auth_service import AuthService
            auth_ids = AuthService.get_authorized_ledger_ids(user)
            if not auth_ids:
                self.selected_ledger_id = None
                return None
            cur_lid = self.selected_ledger_id
            if cur_lid not in (None, "") and int(cur_lid) in auth_ids:
                chosen = int(cur_lid)
            else:
                primary_lid = user.get("ledger_id")
                chosen = int(primary_lid) if (primary_lid not in (None, "") and int(primary_lid) in auth_ids) else int(auth_ids[0])
            self.selected_ledger_id = chosen
            return _get_ledger(chosen)
        if self.selected_ledger_id:
            return _get_ledger(self.selected_ledger_id)
        ledgers = _get_ledgers()
        if ledgers and not self.selected_ledger_id:
            self.selected_ledger_id = ledgers[0]["id"]
        return ledgers[0] if ledgers else None


class _ClientStateProxy:
    """按 NiceGUI context.client.id 路由读写到独立 State 实例，杜绝多标签页互相劫持。"""

    _MAX_CLIENTS = 64

    def __init__(self):
        """初始化按 NiceGUI 客户端 ID 隔离的状态代理容器与只读启动期快照。"""
        default_st = State()
        object.__setattr__(self, "_default", default_st)
        object.__setattr__(self, "_clients", OrderedDict())
        object.__setattr__(
            self,
            "_init_snapshot",
            (default_st.selected_ledger_id, default_st.selected_year, default_st.selected_month),
        )

    def _capture_init_snapshot(self):
        """锁定启动初始化后的默认账套与期间只读快照，防止运行期脱栈回调污染新客户端。"""
        default_st = object.__getattribute__(self, "_default")
        object.__setattr__(
            self,
            "_init_snapshot",
            (default_st.selected_ledger_id, default_st.selected_year, default_st.selected_month),
        )

    def drop_client(self, cid) -> bool:
        """在 NiceGUI 客户端断开连接时释放其专属 State 实例并清理任务缓存。"""
        if not cid:
            return False
        clients = object.__getattribute__(self, "_clients")
        removed = clients.pop(cid, None) is not None
        cached = _LAST_CLIENT_CTX.get()
        if cached is not None and cached[0] == cid:
            _LAST_CLIENT_CTX.set(None)
        return removed

    def reset_current(self, keep_period: bool = False) -> None:
        """清空当前活跃客户端（或无客户端上下文时的默认态）的全部用户与业务瞬态数据。"""
        snap = object.__getattribute__(self, "_init_snapshot")
        default_period = (snap[1], snap[2]) if snap else None
        st = self._current()
        st.reset(keep_period=keep_period, default_period=default_period)
        _LAST_CLIENT_CTX.set(None)

    def _resolve_live_client(self):
        """解析当前执行上下文的活跃 NiceGUI Client（若触发源槽位刚被 clear 销毁则回退同任务缓存）。"""
        stack = []
        try:
            # 必须直接读取 Slot.get_stack()，避免导入期访问 context.client 触发 NiceGUI script_mode
            # 倒序扫描栈帧，防止容器 .clear() 同步清理当前子元素后栈顶 slot 失效
            from nicegui.slot import Slot
            stack = Slot.get_stack()
            for slot in reversed(stack):
                try:
                    client = slot.parent.client
                    cid = getattr(client, "id", None) if client is not None else None
                    if cid and not getattr(client, "_deleted", False):
                        try:
                            client_ref = weakref.ref(client)
                        except TypeError:
                            client_ref = None
                        _LAST_CLIENT_CTX.set((cid, client_ref))
                        return cid, client
                except Exception:
                    continue
        except Exception:
            stack = []

        # 仅当调用栈中确实存在已失效的 NiceGUI 槽位（说明正处于被 clear 后的事件回调内）时回退同任务客户端
        if stack:
            cached = _LAST_CLIENT_CTX.get()
            if cached is not None:
                last_cid, client_ref = cached
                if client_ref is None:
                    if last_cid:
                        return last_cid, None
                else:
                    live_client = client_ref()
                    if last_cid and live_client is not None and not getattr(live_client, "_deleted", False):
                        return last_cid, live_client
        return None, None

    def get_active_client(self):
        """返回当前协程上下文关联的活跃 NiceGUI Client（不存在或已销毁时返回 None）。"""
        _cid, client = self._resolve_live_client()
        return client

    def _current(self) -> State:
        """根据当前 NiceGUI 客户端上下文定位独立的 State 实例（自动回退进程默认态）。"""
        cid, _client = self._resolve_live_client()
        if not cid:
            return object.__getattribute__(self, "_default")

        clients = object.__getattribute__(self, "_clients")
        st = clients.get(cid)
        if st is None:
            init_snap = object.__getattribute__(self, "_init_snapshot")
            st = State(init_snapshot=init_snap)
            clients[cid] = st
            while len(clients) > self._MAX_CLIENTS:
                clients.popitem(last=False)
        else:
            clients.move_to_end(cid)
        return st

    def __getattr__(self, name):
        """将属性读取透明委托给当前客户端专属的 State 实例。"""
        return getattr(self._current(), name)

    def __setattr__(self, name, value):
        """将属性写入透明委托给当前客户端专属的 State 实例。"""
        setattr(self._current(), name, value)


state = _ClientStateProxy()
state._init_period()
state._capture_init_snapshot()
