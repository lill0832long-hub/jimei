"""全局状态 — 按 NiceGUI Client 隔离的每标签页独立状态代理

彻底修复多标签页/多客户端共享单一全局容器引用导致的「菜单栏点击无回应」问题：
每个浏览器标签页（context.client.id）拥有独立的 State 实例（含各自独立的
_sidebar_container / _tab_bar_container / _tab_contents / tabs / current_page / _navigate_timer），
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

    def __init__(self, base=None):
        """初始化单个客户端会话的状态实例（可选继承默认状态中的账套与期间）。"""
        self.current_page = "dashboard"
        self.selected_ledger_id = base.selected_ledger_id if base else None
        self.selected_year = base.selected_year if base else datetime.now().year
        self.selected_month = base.selected_month if base else datetime.now().month
        self.selected_voucher_no = None
        self.main_content = None
        self.sidebar_content = None
        self.current_user = None
        self.sidebar_collapsed = False
        self.sidebar_group_expanded = None
        self._sidebar_container = None
        self.compare_months = 6
        self.show_onboarding = None  # None=自动（空账套展开、有凭证时收折为34px遥测带）
        self.onboarding_step = 0
        self._header_css_added = False
        self._dashboard_cache = None
        self._dashboard_cache_key = None
        self.dismissed_tips = set()
        self.show_shortcut_help = False
        self.recent_pages = []
        self.voucher_status_filter = "all"
        self.drill_down_account_code = None
        self.drill_down_voucher_no = None
        self._tabs = None
        self._active_tab_idx = 0
        self._hub_tabs = {}
        self._tab_bar_container = None
        self._tab_contents = None
        self._navigate_timer = None
        self._loading_dialog = None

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
        """解析当前用户有效账套对象（非全局管理员强制锁定其绑定账套）。"""
        user = self.current_user if isinstance(self.current_user, dict) else None
        if user and user.get("role") != "admin":
            bound_lid = user.get("ledger_id")
            if bound_lid is None:
                self.selected_ledger_id = None
                return None
            self.selected_ledger_id = int(bound_lid)
            return _get_ledger(int(bound_lid))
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
        """初始化按 NiceGUI 客户端 ID 隔离的状态代理容器。"""
        object.__setattr__(self, "_default", State())
        object.__setattr__(self, "_clients", OrderedDict())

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
            default_st = object.__getattribute__(self, "_default")
            st = State(base=default_st)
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


# ── 错误提示体系 ──
ERROR_MESSAGES = {
    "UNBALANCED": "借贷金额不平衡，请检查分录",
    "ACCOUNT_NOT_FOUND": "科目编码不存在，请检查输入",
    "ZERO_AMOUNT": "金额不能为零",
    "DUPLICATE_VOUCHER": "凭证编号已存在",
    "PERIOD_CLOSED": "当前会计期间已结账，无法修改",
    "SESSION_EXPIRED": "登录已过期，请重新登录",
    "PERMISSION_DENIED": "您没有权限执行此操作",
    "REQUIRED_FIELD": "请填写必填项",
    "SAVE_SUCCESS": "保存成功",
    "DELETE_SUCCESS": "删除成功",
    "AUDIT_SUCCESS": "审核成功",
}
