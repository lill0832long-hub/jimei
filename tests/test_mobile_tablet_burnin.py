"""Nivo V2.1 移动端（手机+平板）全链路烧机压测套件。

覆盖范围：
1. 严格隔离环境：二进制复制 `finance_v2.db` 至系统临时目录并在独立端口（默认 8092）启动服务，
   启动前屏蔽自动备份写入，运行结束自动停止服务、关闭无头浏览器并删除临时库，
   全程校验生产库 `finance_v2.db` 体积与 SHA-256 零变动。
2. 多视口 UI 烧机稳定性压测（Chrome/Edge Headless CDP）：
   - 覆盖 5 组典型移动端视口：手机 `375×812`、`390×844`；平板竖屏 `683×910`、`768×1024`；
     平板横屏 `1024×768`。
   - 连续 36 轮高频 SPA 页面切换、抽屉开合、横竖屏旋转烧机循环：
     登录 → 仪表盘 → 录凭证 → 凭证列表 → 财报中心 4 页签（资产负债表/利润表/现金流量表/试算平衡表）
     → 图表分析 → 往来 → 发票 → 客户门户 `/portal`。
   - 每轮自动断言：零 `console.error`、零 `pageerror`、零页面级横向溢出
     （`scrollWidth <= innerWidth + 2`）、底部导航/汉堡菜单/主按钮触控热区达标且无重叠裁切、
     全部自托管字体 HTTP 200 且零外部字体 CDN（如 `fonts.googleapis.com`）请求。
   - 首尾对比 GC 后 DOM 节点数与 JS Heap，核实无明显 DOM/内存泄漏与容器重复挂载。
"""

import asyncio
import base64
import hashlib
import http.client
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request

import bcrypt
import websockets


REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROD_DB_PATH = os.path.join(REPO_ROOT, "finance_v2.db")
STATIC_FONTS_DIR = os.path.join(REPO_ROOT, "app", "static", "fonts")
FONTS_CSS_PATH = os.path.join(STATIC_FONTS_DIR, "fonts.css")
BACKEND_PDF_FONT_PATH = os.path.join(REPO_ROOT, "app", "assets", "fonts", "LXGWNeoXiHeiPlus.ttf")
FONT_BINARY_EXTS = (".woff2", ".woff", ".ttf", ".otf", ".eot")

# ── 烧机视口矩阵（手机 + 平板竖屏 + 平板横屏） ──
BURNIN_VIEWPORTS = [
    {"name": "phone_375", "width": 375, "height": 812, "dpr": 2, "mobile": True, "landscape": False},
    {"name": "phone_390", "width": 390, "height": 844, "dpr": 3, "mobile": True, "landscape": False},
    {"name": "tablet_683", "width": 683, "height": 910, "dpr": 1.125, "mobile": True, "landscape": False},
    {"name": "tablet_768", "width": 768, "height": 1024, "dpr": 2, "mobile": True, "landscape": False},
    {"name": "tablet_1024", "width": 1024, "height": 768, "dpr": 2, "mobile": True, "landscape": True},
]

# ── 烧机核心路由序列（覆盖仪表盘/录凭证/凭证列表/财报4页签/图表/往来/发票） ──
BURNIN_ROUTES = [
    ("dashboard", None, "仪表盘"),
    ("journal", "凭证录入", "录凭证"),
    ("journal", "凭证列表", "凭证列表"),
    ("reports_center", "资产负债表", "财报-资产负债表"),
    ("reports_center", "利润表", "财报-利润表"),
    ("reports_center", "现金流量表", "财报-现金流量表"),
    ("reports_center", "试算平衡表", "财报-试算平衡表"),
    ("charts", None, "图表分析"),
    ("counterparties", None, "客户与往来"),
    ("invoices", None, "发票与税务"),
]

# 各路由对应的顶部标签栏激活标题（用于显式校验导航确实生效）
PAGE_EXPECTED_TAB_LABELS = {
    "dashboard": "仪表盘",
    "journal": "凭证中心",
    "reports_center": "报表中心",
    "charts": "经营分析",
    "counterparties": "客户与往来",
    "invoices": "发票与税务",
}

# 客户门户各页签对应的非导航面板专属激活特征关键词（与顶部/底部导航文案完全互斥）
PORTAL_TAB_SIGNATURES = {
    "首页简报": ("常用自助服务", "本月营业收入", "货币资金余额"),
    "票据上传": ("上传财务票据", "我的传票进度", "票据类型"),
    "在线对账": ("在线往来对账与电子签认", "暂无往来单位对账单数据", "刷新对账单"),
    "专属沟通": ("专属会计在线沟通工单", "+ 发起新咨询"),
}

# 禁止出现的外部字体 CDN 域名片段
FORBIDDEN_FONT_HOSTS = (
    "fonts.googleapis.com",
    "fonts.gstatic.com",
    "use.typekit.net",
    "use.fontawesome.com",
    "cdn.jsdelivr.net",
)

# 临时烧机账号（仅写入临时拷贝库，绝不触碰生产库）
_BURNIN_ADMIN_USER = "burnin_admin"
_BURNIN_ADMIN_PASS = "BurninAdmin!2026"
_BURNIN_PORTAL_USER = "burnin_portal"
_BURNIN_PORTAL_PASS = "BurninPortal!2026"


def compute_file_fingerprint(file_path: str) -> tuple[int, str]:
    """以只读二进制方式计算目标文件的字节大小与大写 SHA-256 摘要。"""
    hasher = hashlib.sha256()
    total = 0
    with open(file_path, "rb") as fp:
        while True:
            chunk = fp.read(65536)
            if not chunk:
                break
            total += len(chunk)
            hasher.update(chunk)
    return total, hasher.hexdigest().upper()


def find_free_tcp_port(preferred_port: int) -> int:
    """优先检测并返回首选端口，若已占用或传入 0 则向操作系统申请空闲本地端口。"""
    if preferred_port > 0:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind(("127.0.0.1", preferred_port))
                return int(probe.getsockname()[1])
            except OSError:
                pass
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def locate_headless_browser() -> str:
    """定位本机可用的 Chromium 系无头浏览器（Chrome 或 Edge）。"""
    env_bin = (os.getenv("NIVO_BURNIN_BROWSER") or "").strip()
    candidates = [
        env_bin,
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        shutil.which("chrome") or "",
        shutil.which("chromium") or "",
        shutil.which("msedge") or "",
    ]
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    raise RuntimeError("未找到本机 Chrome/Edge 浏览器，请设置 NIVO_BURNIN_BROWSER 环境变量。")


def _snapshot_db_source_state(source_db: str) -> tuple:
    """以纯只读二进制方式采集源库主文件与 `-wal` 旁路文件的 `(名称, 字节大小, mtime_ns, SHA-256)` 一致性指纹。

    直接以只读模式打开目标文件并捕获 `-wal` 的 `FileNotFoundError`，杜绝 `isfile -> open` TOCTOU 竞态。
    """
    entries = []
    for suffix in ("", "-wal"):
        fpath = source_db + suffix
        label = suffix or "main"
        try:
            hasher = hashlib.sha256()
            total = 0
            with open(fpath, "rb") as fp:
                st = os.fstat(fp.fileno())
                while True:
                    chunk = fp.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    hasher.update(chunk)
            entries.append((label, total, st.st_mtime_ns, hasher.hexdigest().upper()))
        except FileNotFoundError:
            if suffix == "":
                raise
            entries.append((label, None, None, None))
    return tuple(entries)


def _remove_sqlite_bundle(db_path: str) -> None:
    """清理临时 SQLite 主文件及其 `-wal`/`-shm` 旁路文件。"""
    for suffix in ("", "-wal", "-shm"):
        fpath = db_path + suffix
        if os.path.exists(fpath):
            try:
                os.remove(fpath)
            except OSError:
                pass


def prepare_isolated_db_copy(
    source_db: str,
    target_db: str,
    max_retries: int = 5,
    _between_copy_hook=None,
) -> None:
    """以只读二进制一致性快照方式复制生产库及 WAL/SHM 到临时路径，防并发 WAL checkpoint 丢数据与旁路消失 TOCTOU。

    参数 `_between_copy_hook` 仅用于单测探针在主文件与 WAL 拷贝间隙注入并发事件，常规调用保持为 `None`。
    """
    consistent = False
    last_before = None
    last_after = None
    try:
        for attempt in range(1, max_retries + 1):
            _remove_sqlite_bundle(target_db)
            before = _snapshot_db_source_state(source_db)
            with open(source_db, "rb") as src, open(target_db, "wb") as dst:
                shutil.copyfileobj(src, dst, length=1024 * 1024)
            if _between_copy_hook is not None:
                _between_copy_hook(attempt)

            sidecar_disappeared = False
            wal_existed_before = before[1][1] is not None
            for suffix in ("-wal", "-shm"):
                src_path = source_db + suffix
                should_try = os.path.isfile(src_path) or (suffix == "-wal" and wal_existed_before)
                if not should_try:
                    continue
                try:
                    with open(src_path, "rb") as src, open(target_db + suffix, "wb") as dst:
                        shutil.copyfileobj(src, dst, length=1024 * 1024)
                except FileNotFoundError:
                    sidecar_disappeared = True
                    break

            if sidecar_disappeared:
                _remove_sqlite_bundle(target_db)
                last_before, last_after = before, "SIDECAR_REMOVED_DURING_COPY"
                if attempt < max_retries:
                    time.sleep(0.05 * attempt)
                continue

            after = _snapshot_db_source_state(source_db)
            last_before, last_after = before, after
            if before == after:
                consistent = True
                break
            _remove_sqlite_bundle(target_db)
            if attempt < max_retries:
                time.sleep(0.05 * attempt)

        if not consistent:
            _remove_sqlite_bundle(target_db)
            raise RuntimeError(
                f"源库在连续 {max_retries} 次只读快照拷贝窗口内发生并发写入、WAL checkpoint 或旁路移除，拒绝放行不一致副本: "
                f"before={last_before} after={last_after}"
            )
    except Exception:
        _remove_sqlite_bundle(target_db)
        raise

    conn = sqlite3.connect(target_db)
    try:
        # 仅在临时副本上回放并收敛复制过来的 WAL 事务，绝不触碰生产库
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        cur = conn.cursor()
        admin_hash = bcrypt.hashpw(_BURNIN_ADMIN_PASS.encode("utf-8"), bcrypt.gensalt(rounds=10)).decode("utf-8")
        portal_hash = bcrypt.hashpw(_BURNIN_PORTAL_PASS.encode("utf-8"), bcrypt.gensalt(rounds=10)).decode("utf-8")
        cur.execute("DELETE FROM users WHERE username IN (?, ?)", (_BURNIN_ADMIN_USER, _BURNIN_PORTAL_USER))
        cur.execute(
            "INSERT INTO users (username, password_hash, role, ledger_id, is_active, counterparty_id, display_name, token_version) "
            "VALUES (?, ?, 'admin', NULL, 1, NULL, '烧机管理员', 1)",
            (_BURNIN_ADMIN_USER, admin_hash),
        )
        cur.execute(
            "INSERT INTO users (username, password_hash, role, ledger_id, is_active, counterparty_id, display_name, token_version) "
            "VALUES (?, ?, 'client_portal', 1, 1, NULL, '烧机门户客户', 1)",
            (_BURNIN_PORTAL_USER, portal_hash),
        )
        conn.commit()
    except Exception:
        conn.close()
        _remove_sqlite_bundle(target_db)
        raise
    else:
        conn.close()


def collect_declared_font_urls() -> list[str]:
    """解析 `app/static/fonts/fonts.css` 中声明的全部本地自托管字体 URL。"""
    if not os.path.isfile(FONTS_CSS_PATH):
        return []
    with open(FONTS_CSS_PATH, "r", encoding="utf-8") as fp:
        content = fp.read()
    urls = re.findall(r"url\(['\"]?([^'\")]+)['\"]?\)", content)
    seen = []
    for item in urls:
        if item not in seen:
            seen.append(item)
    return seen


def collect_static_font_files() -> list[str]:
    """扫描 `app/static/fonts/` 目录下所有磁盘字体二进制文件并映射为 `/static/fonts/...` URL 列表。"""
    if not os.path.isdir(STATIC_FONTS_DIR):
        return []
    urls: list[str] = []
    for root, _, files in os.walk(STATIC_FONTS_DIR):
        for fname in files:
            if fname.lower().endswith(FONT_BINARY_EXTS):
                abs_path = os.path.join(root, fname)
                rel = os.path.relpath(abs_path, STATIC_FONTS_DIR).replace("\\", "/")
                urls.append(f"/static/fonts/{rel}")
    return sorted(urls)


def terminate_process_tree(proc: subprocess.Popen | None) -> None:
    """彻底终止子进程及其派生进程树并回收句柄，在 taskkill 失败或进程存活时强制兜底 terminate/kill/wait。"""
    if proc is None:
        return
    if proc.poll() is not None:
        try:
            proc.wait(timeout=1)
        except Exception:
            pass
        return

    taskkill_ok = False
    if os.name == "nt":
        try:
            res = subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
                check=False,
            )
            taskkill_ok = res.returncode == 0
        except Exception:
            taskkill_ok = False
        if taskkill_ok:
            try:
                proc.wait(timeout=5)
            except Exception:
                pass

    # 若非 Windows、taskkill 返回非零或目标进程依然存活，强制执行 terminate -> kill -> wait 兜底
    if proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except Exception:
            pass
    if proc.poll() is None:
        try:
            proc.kill()
        except Exception:
            pass
    try:
        proc.wait(timeout=5)
    except Exception:
        pass


class _IsolatedNivoServer:
    """在独立隔离端口与临时 SQLite 副本上运行 Nivo V2.1 的测试服务器句柄。"""

    def __init__(self, port: int, temp_db_path: str):
        """初始化隔离服务器配置（监听端口与临时库路径）。"""
        self.port = port
        self.temp_db_path = temp_db_path
        self.base_url = f"http://127.0.0.1:{port}"
        self._proc: subprocess.Popen | None = None
        self._log_path = temp_db_path + ".server.log"

    def start(self, timeout_sec: float = 35.0) -> None:
        """启动隔离 NiceGUI 服务并轮询直至首页 HTTP 200 就绪。"""
        app_entry = os.path.join(REPO_ROOT, "app.py")
        launcher_code = (
            "import importlib.util, os, sys\n"
            f"sys.path.insert(0, {REPO_ROOT!r})\n"
            "import app.services.backup as _backup_mod\n"
            "_backup_mod.start_auto_backup = lambda: None\n"
            f"_spec = importlib.util.spec_from_file_location('_nivo_entry', {app_entry!r})\n"
            "_main_app = importlib.util.module_from_spec(_spec)\n"
            "_spec.loader.exec_module(_main_app)\n"
            "_run_kwargs = dict(\n"
            "    title=_main_app.APP_TITLE,\n"
            "    viewport=getattr(_main_app, '_MOBILE_VIEWPORT', 'width=device-width, initial-scale=1, viewport-fit=cover'),\n"
            "    favicon=os.path.join(_main_app._STATIC_DIR, 'icons', 'finance-logo.svg'),\n"
            f"    port={self.port},\n"
            "    host='127.0.0.1',\n"
            "    reload=False,\n"
            "    show=False,\n"
            "    language='zh-CN',\n"
            "    ws_max_size=16 * 1024 * 1024,\n"
            ")\n"
            "_gzip_factory = getattr(_main_app, '_make_gzip_middleware', None)\n"
            "if _gzip_factory is not None:\n"
            "    _run_kwargs['gzip_middleware_factory'] = _gzip_factory\n"
            "_main_app.ui.run(**_run_kwargs)\n"
        )
        env = os.environ.copy()
        env["NIVO_DB_PATH"] = self.temp_db_path
        env["DATABASE_URL"] = f"sqlite+aiosqlite:///{self.temp_db_path.replace(os.sep, '/')}"
        env["PYTHONUTF8"] = "1"
        env["PYTHONPATH"] = os.pathsep.join(
            [REPO_ROOT, os.path.join(REPO_ROOT, ".pip-packages")]
        )
        log_fp = open(self._log_path, "w", encoding="utf-8", errors="replace")
        self._log_fp = log_fp
        self._proc = subprocess.Popen(
            [sys.executable, "-B", "-c", launcher_code],
            cwd=REPO_ROOT,
            env=env,
            stdout=log_fp,
            stderr=subprocess.STDOUT,
        )

        deadline = time.monotonic() + timeout_sec
        last_err = None
        while time.monotonic() < deadline:
            if self._proc.poll() is not None:
                log_fp.flush()
                with open(self._log_path, "r", encoding="utf-8", errors="replace") as rf:
                    tail = rf.read()[-1500:]
                raise RuntimeError(f"隔离服务启动异常退出 (rc={self._proc.returncode}):\n{tail}")
            try:
                with urllib.request.urlopen(f"{self.base_url}/", timeout=2.0) as resp:
                    if resp.status == 200:
                        return
            except Exception as exc:
                last_err = exc
            time.sleep(0.35)
        raise TimeoutError(f"等待隔离服务 {self.base_url} 就绪超时: {last_err}")

    def stop(self) -> None:
        """停止隔离服务进程并清理日志文件句柄。"""
        terminate_process_tree(self._proc)
        self._proc = None
        if getattr(self, "_log_fp", None) is not None:
            try:
                self._log_fp.close()
            except Exception:
                pass
            self._log_fp = None
        for suffix in ("", "-wal", "-shm", ".server.log"):
            fpath = self.temp_db_path + suffix
            if os.path.exists(fpath):
                try:
                    os.remove(fpath)
                except OSError:
                    pass


class _AsyncCDPBrowser:
    """基于 Chrome DevTools Protocol（WebSocket）的无头浏览器控制与观测客户端。"""

    def __init__(self, browser_path: str):
        """初始化无头浏览器进程、临时用户目录及事件采集缓冲区。"""
        self.browser_path = browser_path
        self.debug_port = find_free_tcp_port(0)
        self.profile_dir = tempfile.mkdtemp(prefix="nivo_burnin_chrome_")
        self._stderr_path = os.path.join(self.profile_dir, "browser_stderr.log")
        self._stderr_fp = None
        self._proc: subprocess.Popen | None = None
        self._ws = None
        self._reader_task: asyncio.Task | None = None
        self._msg_id = 0
        self._pending: dict[int, asyncio.Future] = {}

        # 运行时实时事件与性能指标收集
        self.console_errors: list[dict] = []
        self.page_errors: list[dict] = []
        self.external_font_requests: list[str] = []
        self.local_font_responses: dict[str, int] = {}
        self.local_font_cache_headers: dict[str, str] = {}
        self.local_font_failures: list[dict] = []
        self.font_encoded_bytes: int = 0
        self.ws_bytes_received: int = 0
        self.context_tag: str = "init"

    def _read_stderr_tail(self, limit: int = 1200) -> str:
        """读取无头浏览器标准错误日志尾部内容，供受限环境启动失败诊断使用。"""
        try:
            if self._stderr_fp is not None:
                self._stderr_fp.flush()
            if os.path.isfile(self._stderr_path):
                with open(self._stderr_path, "r", encoding="utf-8", errors="replace") as fp:
                    return fp.read()[-limit:].strip()
        except Exception:
            pass
        return ""

    async def start(self) -> None:
        """启动受限环境加固的无头 Chrome/Edge 进程，连接页面级 CDP WebSocket 并开启监听域。"""
        cmd = [
            self.browser_path,
            "--headless=new",
            "--no-sandbox",
            "--disable-crash-reporter",
            "--disable-breakpad",
            "--disable-dev-shm-usage",
            "--disable-features=RendererCodeIntegrity",
            f"--remote-debugging-port={self.debug_port}",
            "--remote-allow-origins=*",
            f"--user-data-dir={self.profile_dir}",
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-networking",
            "--disable-sync",
            "--disable-extensions",
            "--disable-popup-blocking",
            "--mute-audio",
            "--window-size=1280,900",
            "about:blank",
        ]
        self._stderr_fp = open(self._stderr_path, "w", encoding="utf-8", errors="replace")
        try:
            self._proc = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=self._stderr_fp,
            )

            ws_url = await self._wait_for_page_ws(timeout_sec=20.0)
            self._ws = await websockets.connect(
                ws_url,
                max_size=32 * 1024 * 1024,
                ping_interval=None,
                close_timeout=5,
            )
            self._reader_task = asyncio.create_task(self._recv_loop())

            await self.send("Page.enable")
            await self.send("Runtime.enable")
            await self.send("Network.enable")
            await self.send("Performance.enable")
            await self.send("HeapProfiler.enable")
            await self.send("Network.setCacheDisabled", {"cacheDisabled": True})
        except Exception:
            await self.close()
            raise

    async def _wait_for_page_ws(self, timeout_sec: float = 20.0) -> str:
        """轮询 CDP HTTP 接口获取首个可调试页面目标的 WebSocket 地址，失败时附带浏览器 stderr 诊断。"""
        deadline = time.monotonic() + timeout_sec
        list_url = f"http://127.0.0.1:{self.debug_port}/json/list"
        while time.monotonic() < deadline:
            if self._proc is not None and self._proc.poll() is not None:
                tail = self._read_stderr_tail()
                raise RuntimeError(
                    f"无头浏览器进程提前退出 (rc={self._proc.returncode}, port={self.debug_port}): {tail}"
                )
            try:
                with urllib.request.urlopen(list_url, timeout=1.5) as resp:
                    targets = json.loads(resp.read().decode("utf-8"))
                for tgt in targets:
                    if tgt.get("type") == "page" and tgt.get("webSocketDebuggerUrl"):
                        return tgt["webSocketDebuggerUrl"]
            except Exception:
                pass
            await asyncio.sleep(0.2)
        tail = self._read_stderr_tail()
        raise TimeoutError(f"等待无头浏览器 CDP 端口 {self.debug_port} 就绪超时; stderr={tail}")

    async def _recv_loop(self) -> None:
        """持续接收 CDP 响应与浏览器事件（控制台错误、未捕获异常、字体网络请求）。"""
        req_url_map: dict[str, str] = {}
        try:
            async for raw in self._ws:
                msg = json.loads(raw)
                if "id" in msg:
                    fut = self._pending.pop(msg["id"], None)
                    if fut is not None and not fut.done():
                        if "error" in msg:
                            fut.set_exception(RuntimeError(f"CDP error: {msg['error']}"))
                        else:
                            fut.set_result(msg.get("result", {}))
                    continue

                method = msg.get("method")
                params = msg.get("params") or {}
                if method == "Runtime.consoleAPICalled":
                    if params.get("type") == "error":
                        parts = []
                        for arg in params.get("args") or []:
                            val = arg.get("value")
                            if val is None:
                                val = arg.get("description") or arg.get("type")
                            parts.append(str(val))
                        self.console_errors.append(
                            {"context": self.context_tag, "message": " ".join(parts)}
                        )
                elif method == "Runtime.exceptionThrown":
                    details = params.get("exceptionDetails") or {}
                    exc_obj = details.get("exception") or {}
                    text = exc_obj.get("description") or details.get("text") or "Uncaught JS Exception"
                    self.page_errors.append(
                        {
                            "context": self.context_tag,
                            "message": str(text),
                            "url": details.get("url") or "",
                            "line": details.get("lineNumber"),
                        }
                    )
                elif method == "Network.requestWillBeSent":
                    req_id = params.get("requestId")
                    req_url = (params.get("request") or {}).get("url") or ""
                    if req_id:
                        req_url_map[req_id] = req_url
                    lower_url = req_url.lower()
                    if any(host in lower_url for host in FORBIDDEN_FONT_HOSTS):
                        self.external_font_requests.append(f"[{self.context_tag}] {req_url}")
                elif method == "Network.responseReceived":
                    resp = params.get("response") or {}
                    r_url = resp.get("url") or ""
                    status = int(resp.get("status") or 0)
                    if "/static/fonts/" in r_url:
                        path_key = urllib.parse.urlsplit(r_url).path
                        self.local_font_responses[path_key] = status
                        headers = resp.get("headers") or {}
                        cc = ""
                        for hk, hv in headers.items():
                            if str(hk).lower() == "cache-control":
                                cc = str(hv)
                                break
                        self.local_font_cache_headers[path_key] = cc
                        if status != 200:
                            self.local_font_failures.append(
                                {"context": self.context_tag, "url": r_url, "status": status}
                            )
                elif method == "Network.loadingFinished":
                    req_id = params.get("requestId")
                    r_url = req_url_map.get(req_id, "")
                    if "/static/fonts/" in r_url:
                        self.font_encoded_bytes += int(params.get("encodedDataLength") or 0)
                elif method == "Network.webSocketFrameReceived":
                    payload = (params.get("response") or {}).get("payloadData") or ""
                    if isinstance(payload, str):
                        self.ws_bytes_received += len(payload.encode("utf-8"))
                elif method == "Network.loadingFailed":
                    req_id = params.get("requestId")
                    r_url = req_url_map.get(req_id, "")
                    err_text = params.get("errorText") or ""
                    if "/static/fonts/" in r_url and err_text != "net::ERR_ABORTED":
                        self.local_font_failures.append(
                            {"context": self.context_tag, "url": r_url, "error": err_text}
                        )
        except asyncio.CancelledError:
            pass
        except Exception:
            pass

    async def send(self, method: str, params: dict | None = None, timeout: float = 20.0) -> dict:
        """发送单条 CDP 指令并等待对应响应结果。"""
        self._msg_id += 1
        cid = self._msg_id
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        self._pending[cid] = fut
        payload = {"id": cid, "method": method}
        if params:
            payload["params"] = params
        await self._ws.send(json.dumps(payload))
        return await asyncio.wait_for(fut, timeout=timeout)

    async def evaluate(self, expression: str, await_promise: bool = True, timeout: float = 20.0):
        """在页面主上下文中执行 JavaScript 表达式并按值返回结果。"""
        res = await self.send(
            "Runtime.evaluate",
            {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": await_promise,
            },
            timeout=timeout,
        )
        if "exceptionDetails" in res:
            desc = (res["exceptionDetails"].get("exception") or {}).get("description") or str(res["exceptionDetails"])
            raise RuntimeError(f"页面 JS 执行异常 ({self.context_tag}): {desc}")
        return (res.get("result") or {}).get("value")

    async def set_viewport(self, vp: dict) -> None:
        """切换移动/平板设备视口尺寸、像素比、触控模拟及屏幕方向事件。"""
        orientation = (
            {"type": "landscapePrimary", "angle": 90}
            if vp["landscape"]
            else {"type": "portraitPrimary", "angle": 0}
        )
        await self.send(
            "Emulation.setDeviceMetricsOverride",
            {
                "width": vp["width"],
                "height": vp["height"],
                "deviceScaleFactor": vp["dpr"],
                "mobile": bool(vp["mobile"]),
                "screenOrientation": orientation,
            },
        )
        await self.send(
            "Emulation.setTouchEmulationEnabled",
            {"enabled": True, "maxTouchPoints": 5},
        )
        await self.evaluate(
            "(function(){"
            "window.dispatchEvent(new Event('resize'));"
            "window.dispatchEvent(new Event('orientationchange'));"
            "return window.innerWidth;"
            "})()",
            await_promise=False,
        )
        await asyncio.sleep(0.18)

    async def navigate(self, url: str, wait_sec: float = 0.8) -> None:
        """导航至指定地址并等待文档加载完成与 NiceGUI 挂载稳定。"""
        await self.send("Page.navigate", {"url": url})
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            ready = await self.evaluate("document.readyState", await_promise=False)
            if ready == "complete":
                break
            await asyncio.sleep(0.15)
        await asyncio.sleep(wait_sec)

    async def collect_memory_metrics(self) -> dict:
        """触发一次 V8 垃圾回收并采集 DOM 节点数与 JS Heap 占用指标。"""
        await self.send("HeapProfiler.collectGarbage")
        await asyncio.sleep(0.15)
        perf = await self.send("Performance.getMetrics")
        metrics = {item["name"]: item["value"] for item in perf.get("metrics") or []}
        dom_nodes = await self.evaluate("document.getElementsByTagName('*').length", await_promise=False)
        return {
            "cdp_nodes": int(metrics.get("Nodes", 0)),
            "dom_nodes": int(dom_nodes or 0),
            "js_heap_used": float(metrics.get("JSHeapUsedSize", 0.0)),
            "js_heap_total": float(metrics.get("JSHeapTotalSize", 0.0)),
            "js_listeners": int(metrics.get("JSEventListeners", 0)),
        }

    async def capture_screenshot(self, output_path: str) -> None:
        """截取当前视口 PNG 图像并写入指定路径。"""
        res = await self.send("Page.captureScreenshot", {"format": "png"})
        data = base64.b64decode(res["data"])
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        with open(output_path, "wb") as fp:
            fp.write(data)

    async def close(self) -> None:
        """关闭 CDP WebSocket、终止无头浏览器进程树并清理临时配置目录。"""
        if self._reader_task is not None:
            self._reader_task.cancel()
            try:
                await self._reader_task
            except Exception:
                pass
            self._reader_task = None
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None
        terminate_process_tree(self._proc)
        self._proc = None
        if self._stderr_fp is not None:
            try:
                self._stderr_fp.close()
            except Exception:
                pass
            self._stderr_fp = None
        shutil.rmtree(self.profile_dir, ignore_errors=True)


# ── 页面布局、溢出、触控热区与元素重叠裁切审计脚本 ──
_AUDIT_PAGE_JS = r"""
(function() {
    var innerW = window.innerWidth;
    var innerH = window.innerHeight;
    var docEl = document.documentElement;
    var scrollW = docEl ? docEl.scrollWidth : innerW;
    var overflowPx = scrollW - innerW;

    function isVisible(el) {
        if (!el || !el.getBoundingClientRect) return false;
        var st = window.getComputedStyle(el);
        if (!st || st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity) === 0) {
            return false;
        }
        var r = el.getBoundingClientRect();
        return r.width > 0.5 && r.height > 0.5;
    }

    function insideScrollableX(el) {
        var cur = el.parentElement;
        while (cur && cur !== document.body && cur !== document.documentElement) {
            var st = window.getComputedStyle(cur);
            if (st && (st.overflowX === 'auto' || st.overflowX === 'scroll')) {
                return true;
            }
            cur = cur.parentElement;
        }
        return false;
    }

    function describeEl(el) {
        var tag = (el.tagName || '').toLowerCase();
        var id = el.id ? '#' + el.id : '';
        var cls = (typeof el.className === 'string' ? el.className.trim().split(/\s+/).slice(0, 3).join('.') : '');
        var txt = (el.innerText || el.getAttribute('aria-label') || '').trim().replace(/\s+/g, ' ').slice(0, 24);
        return tag + id + (cls ? '.' + cls : '') + (txt ? '[' + txt + ']' : '');
    }

    // 1. 采集导致横向溢出的前 5 个嫌疑节点（仅在存在溢出时采集）
    var overflowOffenders = [];
    if (overflowPx > 2) {
        var all = document.querySelectorAll('body *');
        for (var i = 0; i < all.length; i++) {
            var el = all[i];
            if (!isVisible(el) || insideScrollableX(el)) continue;
            var r = el.getBoundingClientRect();
            if (r.right > innerW + 2) {
                overflowOffenders.push({
                    el: describeEl(el),
                    right: Math.round(r.right),
                    width: Math.round(r.width),
                    innerW: innerW
                });
            }
        }
        overflowOffenders.sort(function(a, b) { return b.right - a.right; });
        overflowOffenders = overflowOffenders.slice(0, 5);
    }

    // 2. 检查核心触控热区（底部导航、汉堡按钮、主提交按钮）及视口裁切与重叠
    var touchIssues = [];
    var clipIssues = [];
    var overlapIssues = [];

    function checkGroup(selector, minW, minH, groupName, allowScrollX) {
        var nodes = Array.prototype.slice.call(document.querySelectorAll(selector)).filter(isVisible);
        var rects = [];
        for (var j = 0; j < nodes.length; j++) {
            var node = nodes[j];
            var rect = node.getBoundingClientRect();
            // 跳过完全滚出纵向可视区之外的元素（例如长页面底部尚未滚到的按钮）
            if (rect.bottom < 0 || rect.top > innerH * 2.5) continue;
            var w = rect.width;
            var h = rect.height;
            if (w < minW - 0.5 || h < minH - 0.5) {
                touchIssues.push({
                    group: groupName,
                    el: describeEl(node),
                    w: Math.round(w * 10) / 10,
                    h: Math.round(h * 10) / 10,
                    minW: minW,
                    minH: minH
                });
            }
            if (!(allowScrollX && insideScrollableX(node))) {
                if (rect.left < -2 || rect.right > innerW + 2) {
                    clipIssues.push({
                        group: groupName,
                        el: describeEl(node),
                        left: Math.round(rect.left),
                        right: Math.round(rect.right),
                        innerW: innerW
                    });
                }
            }
            rects.push({ node: node, rect: rect });
        }
        for (var a = 0; a < rects.length; a++) {
            for (var b = a + 1; b < rects.length; b++) {
                var nA = rects[a].node, nB = rects[b].node;
                if (nA.contains(nB) || nB.contains(nA)) continue;
                var rA = rects[a].rect, rB = rects[b].rect;
                var ovW = Math.min(rA.right, rB.right) - Math.max(rA.left, rB.left);
                var ovH = Math.min(rA.bottom, rB.bottom) - Math.max(rA.top, rB.top);
                if (ovW > 4 && ovH > 4) {
                    overlapIssues.push({
                        group: groupName,
                        a: describeEl(nA),
                        b: describeEl(nB),
                        ovW: Math.round(ovW),
                        ovH: Math.round(ovH)
                    });
                }
            }
        }
        return nodes.length;
    }

    var bottomNavCount = checkGroup('#bottomNav .bottom-nav-item, .portal-bottom-nav button, .portal-bottom-nav .q-btn', 40, 40, 'bottom-nav', false);
    var hamburgerCount = checkGroup('.hamburger-btn', 40, 40, 'hamburger', false);
    var primaryBtnCount = checkGroup('.login-submit-btn, .q-btn.bg-primary', 40, 40, 'primary-btn', true);
    var reportTabCount = checkGroup('.reports-tabs .q-tab', 44, 40, 'report-tab', true);

    var mainBottomNavItems = Array.prototype.slice.call(document.querySelectorAll('#bottomNav .bottom-nav-item')).filter(isVisible);
    var bottomNavStackIssues = [];
    for (var s = 0; s < mainBottomNavItems.length; s++) {
        var bItem = mainBottomNavItems[s];
        var ico = bItem.querySelector('.bottom-nav-icon');
        var lbl = bItem.querySelector('.bottom-nav-label');
        if (ico && lbl) {
            var ir = ico.getBoundingClientRect();
            var lr = lbl.getBoundingClientRect();
            if (ir.top >= lr.top - 1) {
                bottomNavStackIssues.push({
                    el: describeEl(bItem),
                    iconTop: Math.round(ir.top),
                    labelTop: Math.round(lr.top)
                });
            }
        }
    }
    var portalBottomNavVisible = Array.prototype.slice.call(document.querySelectorAll('.portal-bottom-nav button, .portal-bottom-nav .q-btn')).filter(isVisible).length;
    var portalDesktopTabsVisible = Array.prototype.slice.call(document.querySelectorAll('.portal-desktop-tabs .q-tab')).filter(isVisible).length;

    // 3. DOM 单例完整性与图表容器健康检查
    var singletons = {
        bottomNav: document.querySelectorAll('#bottomNav, .bottom-nav').length,
        drawerSidebar: document.querySelectorAll('#drawerSidebar, .drawer-sidebar').length,
        sidebarNav: document.querySelectorAll('.sidebar-nav').length
    };

    var chartCanvasIssues = [];
    var canvases = document.querySelectorAll('canvas');
    for (var c = 0; c < canvases.length; c++) {
        var cv = canvases[c];
        if (!isVisible(cv)) continue;
        var cr = cv.getBoundingClientRect();
        if (cr.width < 80 || cr.height < 80) {
            chartCanvasIssues.push({ el: describeEl(cv), w: Math.round(cr.width), h: Math.round(cr.height) });
        }
    }

    // 4. 移动端/平板端（≤1199px）GPU 毛玻璃（backdrop-filter）清零检查
    var backdropFilterIssues = [];
    if (innerW <= 1199) {
        var allVisible = document.querySelectorAll('body *');
        for (var bIdx = 0; bIdx < allVisible.length; bIdx++) {
            var bEl = allVisible[bIdx];
            if (!isVisible(bEl)) continue;
            var bSt = window.getComputedStyle(bEl);
            var bf = (bSt && bSt.backdropFilter) ? bSt.backdropFilter : 'none';
            var wbf = (bSt && bSt.webkitBackdropFilter) ? bSt.webkitBackdropFilter : 'none';
            if ((bf && bf !== 'none') || (wbf && wbf !== 'none')) {
                backdropFilterIssues.push({
                    el: describeEl(bEl),
                    backdropFilter: bf !== 'none' ? bf : wbf
                });
                if (backdropFilterIssues.length >= 6) break;
            }
        }
    }

    var activeTabEl = document.querySelector('.tab-bar-row .tab-item--active .tab-label');
    return {
        innerW: innerW,
        innerH: innerH,
        scrollW: scrollW,
        overflowPx: overflowPx,
        overflowOffenders: overflowOffenders,
        touchIssues: touchIssues,
        clipIssues: clipIssues,
        overlapIssues: overlapIssues,
        bottomNavStackIssues: bottomNavStackIssues,
        backdropFilterIssues: backdropFilterIssues,
        counts: {
            bottomNavItems: bottomNavCount,
            mainBottomNavItems: mainBottomNavItems.length,
            portalBottomNavItems: portalBottomNavVisible,
            portalDesktopTabs: portalDesktopTabsVisible,
            hamburger: hamburgerCount,
            primaryBtns: primaryBtnCount,
            reportTabs: reportTabCount
        },
        singletons: singletons,
        chartCanvasIssues: chartCanvasIssues,
        activeTabLabel: activeTabEl ? activeTabEl.textContent.trim() : '',
        domNodes: document.getElementsByTagName('*').length
    };
})()
"""


class MobileTabletBurnInTests(unittest.TestCase):
    """移动端（手机+平板）与核心账务综合烧机稳定性验证测试集。"""

    server: _IsolatedNivoServer | None = None
    temp_db_path: str = ""
    baseline_prod_fingerprint: tuple[int, str] = (0, "")
    burnin_summary: dict = {}

    @classmethod
    def setUpClass(cls):
        """记录生产库指纹，建立隔离临时副本库并启动独立端口烧机服务。"""
        cls.baseline_prod_fingerprint = compute_file_fingerprint(PROD_DB_PATH)
        cls.browser_path = locate_headless_browser()
        preferred_port = int(os.getenv("NIVO_BURNIN_PORT", "8092"))
        cls.port = find_free_tcp_port(preferred_port)
        stamp = f"{os.getpid()}_{int(time.time())}"
        cls.temp_db_path = os.path.join(tempfile.gettempdir(), f"nivo_burnin_stress_{stamp}.db")
        try:
            prepare_isolated_db_copy(PROD_DB_PATH, cls.temp_db_path)
        except Exception:
            _remove_sqlite_bundle(cls.temp_db_path)
            raise

        cls.server = _IsolatedNivoServer(cls.port, cls.temp_db_path)
        try:
            cls.server.start(timeout_sec=35.0)
        except Exception:
            cls.server.stop()
            cls.server = None
            raise
        cls.screenshot_dir = (os.getenv("NIVO_BURNIN_SCREENSHOT_DIR") or "").strip()
        cls.burnin_summary = {
            "port": cls.port,
            "browser": os.path.basename(cls.browser_path),
            "rounds": 0,
            "max_overflow_px": 0,
            "fonts_verified_200": 0,
            "external_font_requests": 0,
            "console_errors": 0,
            "page_errors": 0,
            "memory": {},
            "portal_rounds": 0,
        }

    @classmethod
    def tearDownClass(cls):
        """关闭隔离烧机服务、清理临时数据库并输出烧机汇总报告。"""
        if cls.server is not None:
            cls.server.stop()
            cls.server = None
        after_fp = compute_file_fingerprint(PROD_DB_PATH)
        cls.burnin_summary["prod_db_unchanged"] = after_fp == cls.baseline_prod_fingerprint
        cls.burnin_summary["prod_db_size"] = after_fp[0]
        cls.burnin_summary["prod_db_sha256"] = after_fp[1]
        print("\n[MOBILE-TABLET BURN-IN SUMMARY]", json.dumps(cls.burnin_summary, ensure_ascii=False))

    def _run_async(self, coro):
        """在独立事件循环中运行异步烧机协程，避免跨测试事件循环污染。"""
        return asyncio.run(coro)

    async def _perform_ui_login(self, browser: _AsyncCDPBrowser, username: str, password: str) -> None:
        """通过真实登录页面输入框与提交按钮完成认证及 HttpOnly Cookie 换取。"""
        browser.context_tag = f"login:{username}"
        await browser.navigate(f"{self.server.base_url}/", wait_sec=1.0)
        filled = await browser.evaluate(
            f"""
            (function() {{
                var inputs = document.querySelectorAll('.login-input input');
                if (inputs.length < 2) return 'NO_INPUTS:' + inputs.length;
                var setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
                setter.call(inputs[0], {json.dumps(username)});
                inputs[0].dispatchEvent(new Event('input', {{ bubbles: true }}));
                inputs[0].dispatchEvent(new Event('change', {{ bubbles: true }}));
                setter.call(inputs[1], {json.dumps(password)});
                inputs[1].dispatchEvent(new Event('input', {{ bubbles: true }}));
                inputs[1].dispatchEvent(new Event('change', {{ bubbles: true }}));
                var btn = document.querySelector('.login-submit-btn');
                if (!btn) return 'NO_SUBMIT_BTN';
                setTimeout(function() {{ btn.click(); }}, 120);
                return 'OK';
            }})()
            """,
            await_promise=False,
        )
        self.assertEqual(filled, "OK", f"登录表单操作失败: {filled}")

        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            state_str = await browser.evaluate(
                """
                (function() {
                    if (document.querySelector('.sidebar-nav') || document.querySelector('.header-bar')) return 'ADMIN_OK';
                    if (document.querySelector('.portal-topbar') || document.querySelector('.portal-shell')) return 'PORTAL_OK';
                    return 'PENDING';
                })()
                """,
                await_promise=False,
            )
            if state_str in ("ADMIN_OK", "PORTAL_OK"):
                await asyncio.sleep(0.7)
                return
            await asyncio.sleep(0.25)
        self.fail(f"登录 {username} 后未在规定时间内进入主工作台。")

    async def _exercise_drawer_cycle(self, browser: _AsyncCDPBrowser) -> dict:
        """在显示汉堡按钮的移动/平板竖屏视口下验证侧栏抽屉一键展开与遮罩/Esc 收起。"""
        opened = await browser.evaluate(
            """
            (function() {
                var btn = document.querySelector('.hamburger-btn');
                if (!btn) return { skipped: true, reason: 'no_hamburger' };
                var st = window.getComputedStyle(btn);
                var r = btn.getBoundingClientRect();
                if (!st || st.display === 'none' || r.width < 1 || r.height < 1) {
                    return { skipped: true, reason: 'hamburger_hidden' };
                }
                btn.click();
                return { skipped: false, clicked: true };
            })()
            """,
            await_promise=False,
        )
        if opened.get("skipped"):
            return opened

        await asyncio.sleep(0.22)
        open_state = await browser.evaluate(
            """
            (function() {
                var drawer = document.querySelector('#drawerSidebar, .drawer-sidebar, .sidebar-nav');
                var overlay = document.querySelector('.drawer-overlay');
                var isOpen = Boolean(
                    (drawer && (drawer.classList.contains('open') || drawer.classList.contains('drawer-open') || drawer.classList.contains('mobile-open') || drawer.classList.contains('is-open'))) ||
                    (overlay && (overlay.classList.contains('open') || overlay.classList.contains('active') || overlay.classList.contains('is-open'))) ||
                    document.body.classList.contains('drawer-open') ||
                    document.body.classList.contains('mobile-drawer-open')
                );
                if (overlay) {
                    overlay.click();
                } else if (window.sidebarCtrl && window.sidebarCtrl.closeDrawer) {
                    window.sidebarCtrl.closeDrawer();
                } else {
                    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
                }
                return { isOpen: isOpen };
            })()
            """,
            await_promise=False,
        )
        await asyncio.sleep(0.2)
        closed_state = await browser.evaluate(
            """
            (function() {
                var drawer = document.querySelector('#drawerSidebar, .drawer-sidebar, .sidebar-nav');
                var overlay = document.querySelector('.drawer-overlay');
                var stillOpen = Boolean(
                    (drawer && (drawer.classList.contains('open') || drawer.classList.contains('drawer-open') || drawer.classList.contains('mobile-open') || drawer.classList.contains('is-open'))) ||
                    (overlay && (overlay.classList.contains('open') || overlay.classList.contains('active') || overlay.classList.contains('is-open'))) ||
                    document.body.classList.contains('drawer-open') ||
                    document.body.classList.contains('mobile-drawer-open')
                );
                return {
                    stillOpen: stillOpen,
                    bodyOverflow: document.body ? (document.body.style.overflow || '') : ''
                };
            })()
            """,
            await_promise=False,
        )
        return {
            "skipped": False,
            "isOpen": open_state.get("isOpen"),
            "stillOpen": closed_state.get("stillOpen"),
            "bodyOverflow": closed_state.get("bodyOverflow"),
        }

    async def _cdp_click_center(self, browser: _AsyncCDPBrowser, css_selector: str) -> dict:
        """通过 CDP 真实鼠标按下/抬起事件点击目标元素的中心坐标（完整兼容 Quasar QSelect 弹层）。"""
        box = await browser.evaluate(
            f"""
            (function() {{
                var el = document.querySelector({json.dumps(css_selector)});
                if (!el) return {{ ok: false, reason: 'NOT_FOUND' }};
                if (el.scrollIntoView) el.scrollIntoView({{ block: 'center', inline: 'center' }});
                var r = el.getBoundingClientRect();
                return {{ ok: r.width > 0 && r.height > 0, x: r.left + r.width / 2, y: r.top + r.height / 2 }};
            }})()
            """,
            await_promise=False,
        )
        if not box or not box.get("ok"):
            return box or {"ok": False}
        x, y = float(box["x"]), float(box["y"])
        await browser.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
        await browser.send("Input.dispatchMouseEvent", {"type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1})
        await browser.send("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1})
        return box

    async def _select_quasar_option(self, browser: _AsyncCDPBrowser, select_css: str, option_text: str) -> None:
        """在指定 Quasar 下拉选择器（兼容桌面 .q-menu 与手机 .q-dialog 弹层）中展开选项并点击匹配目标文本的条目。"""
        box = await self._cdp_click_center(browser, f"{select_css} .q-field__control")
        if not box.get("ok"):
            box = await self._cdp_click_center(browser, select_css)
        self.assertTrue(box.get("ok"), f"展开下拉框 {select_css} 失败: {box}")

        deadline = time.monotonic() + 6.0
        picked = False
        last_res = ""
        while time.monotonic() < deadline:
            res = await browser.evaluate(
                f"""
                (function() {{
                    var items = document.querySelectorAll('.q-menu .q-item, .q-dialog .q-item, [role="listbox"] .q-item, [role="option"]');
                    var texts = [];
                    for (var i = 0; i < items.length; i++) {{
                        var txt = (items[i].innerText || '').trim();
                        texts.push(txt);
                        if (txt === {json.dumps(option_text)}) {{
                            if (items[i].scrollIntoView) items[i].scrollIntoView({{ block: 'center' }});
                            var r = items[i].getBoundingClientRect();
                            return {{ status: 'FOUND', x: r.left + r.width / 2, y: r.top + r.height / 2 }};
                        }}
                    }}
                    return {{ status: 'WAITING', count: items.length, sample: texts.slice(0, 6) }};
                }})()
                """,
                await_promise=False,
            )
            last_res = str(res)
            if isinstance(res, dict) and res.get("status") == "FOUND":
                ox, oy = float(res["x"]), float(res["y"])
                await browser.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": ox, "y": oy})
                await browser.send("Input.dispatchMouseEvent", {"type": "mousePressed", "x": ox, "y": oy, "button": "left", "clickCount": 1})
                await browser.send("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": ox, "y": oy, "button": "left", "clickCount": 1})
                picked = True
                break
            await asyncio.sleep(0.18)
        self.assertTrue(picked, f"下拉框 {select_css} 未找到选项 {option_text}; last={last_res}")
        await asyncio.sleep(0.45)

    async def _read_period_sync_snapshot(self, browser: _AsyncCDPBrowser) -> dict:
        """采集手机上下文条 `#mobileContextBar` 与桌面顶栏 `.header-bar` 的账套及期间文本快照。"""
        return await browser.evaluate(
            """
            (function() {
                function readSel(css) {
                    var el = document.querySelector(css);
                    if (!el) return null;
                    var span = el.querySelector('.q-field__native span, .q-field__native');
                    return span ? (span.innerText || '').trim() : (el.innerText || '').trim();
                }
                var bar = document.getElementById('mobileContextBar');
                var barSt = bar ? window.getComputedStyle(bar) : null;
                return {
                    mobileBarVisible: Boolean(bar && barSt && barSt.display !== 'none' && bar.getBoundingClientRect().height > 10),
                    mobileLedger: readSel('#mobileContextBar .mobile-ledger-select'),
                    mobileYear: readSel('#mobileContextBar .mobile-year-select'),
                    mobileMonth: readSel('#mobileContextBar .mobile-month-select'),
                    headerLedger: readSel('.header-bar .header-select'),
                    headerYear: readSel('.header-bar .header-year-select'),
                    headerMonth: readSel('.header-bar .header-month-select')
                };
            })()
            """,
            await_promise=False,
        )

    async def _verify_mobile_context_bar_and_fast_drawer_nav(self, browser: _AsyncCDPBrowser) -> None:
        """验证手机上下文条期间步进同步、2020/2030 年份边界防 None 及抽屉 300ms 内快速导航关闭解锁滚动。"""
        await browser.set_viewport(BURNIN_VIEWPORTS[1])  # 390x844
        await asyncio.sleep(0.3)

        # 1. 验证 #mobileContextBar 可见且与顶栏双向同步
        init_snap = await self._read_period_sync_snapshot(browser)
        self.assertTrue(init_snap.get("mobileBarVisible"), f"手机端 #mobileContextBar 不可见: {init_snap}")
        self.assertTrue(init_snap.get("mobileLedger"), f"手机端账套选择器为空: {init_snap}")
        self.assertEqual(init_snap.get("mobileYear"), init_snap.get("headerYear"), f"顶栏与手机上下文条年份不同步: {init_snap}")
        self.assertEqual(init_snap.get("mobileMonth"), init_snap.get("headerMonth"), f"顶栏与手机上下文条月份不同步: {init_snap}")
        orig_year = init_snap.get("mobileYear") or "2026"
        orig_month = init_snap.get("mobileMonth") or "5"

        # 2. 点击 #mobileContextBar 下一月 / 上一月步进并校验双向同步
        await browser.evaluate(
            "document.querySelector('#mobileContextBar .mobile-period-step[aria-label=\"下一月\"]').click()",
            await_promise=False,
        )
        await asyncio.sleep(0.55)
        next_snap = await self._read_period_sync_snapshot(browser)
        self.assertEqual(next_snap.get("mobileYear"), next_snap.get("headerYear"), f"步进+1后年份不同步: {next_snap}")
        self.assertEqual(next_snap.get("mobileMonth"), next_snap.get("headerMonth"), f"步进+1后月份不同步: {next_snap}")
        self.assertNotEqual(
            (next_snap.get("mobileYear"), next_snap.get("mobileMonth")),
            (orig_year, orig_month),
            f"点击 #mobileContextBar 下一月未触发期间变化: {next_snap}",
        )

        await browser.evaluate(
            "document.querySelector('#mobileContextBar .mobile-period-step[aria-label=\"上一月\"]').click()",
            await_promise=False,
        )
        await asyncio.sleep(0.55)
        back_snap = await self._read_period_sync_snapshot(browser)
        self.assertEqual(
            (back_snap.get("mobileYear"), back_snap.get("mobileMonth")),
            (orig_year, orig_month),
            f"点击 #mobileContextBar 上一月未恢复原期间: {back_snap}",
        )
        self.assertEqual(back_snap.get("mobileYear"), back_snap.get("headerYear"))
        self.assertEqual(back_snap.get("mobileMonth"), back_snap.get("headerMonth"))

        # 3. 校验年份上下界步进（2030-12 +1 与 2020-01 -1）绝不产生 None / 空值
        await self._select_quasar_option(browser, "#mobileContextBar .mobile-year-select", "2030")
        await self._select_quasar_option(browser, "#mobileContextBar .mobile-month-select", "12")
        await browser.evaluate(
            "document.querySelector('#mobileContextBar .mobile-period-step[aria-label=\"下一月\"]').click()",
            await_promise=False,
        )
        await asyncio.sleep(0.55)
        upper_snap = await self._read_period_sync_snapshot(browser)
        self.assertTrue(
            upper_snap.get("mobileYear") and upper_snap["mobileYear"].isdigit() and upper_snap["mobileYear"] == upper_snap.get("headerYear"),
            f"2030-12 步进+1 后年份异常或为 None/失步: {upper_snap}",
        )
        self.assertTrue(
            upper_snap.get("mobileMonth") and upper_snap["mobileMonth"].isdigit() and upper_snap["mobileMonth"] == upper_snap.get("headerMonth"),
            f"2030-12 步进+1 后月份异常或失步: {upper_snap}",
        )

        await self._select_quasar_option(browser, "#mobileContextBar .mobile-year-select", "2020")
        await self._select_quasar_option(browser, "#mobileContextBar .mobile-month-select", "1")
        await browser.evaluate(
            "document.querySelector('#mobileContextBar .mobile-period-step[aria-label=\"上一月\"]').click()",
            await_promise=False,
        )
        await asyncio.sleep(0.55)
        lower_snap = await self._read_period_sync_snapshot(browser)
        self.assertTrue(
            lower_snap.get("mobileYear") and lower_snap["mobileYear"].isdigit() and lower_snap["mobileYear"] == lower_snap.get("headerYear"),
            f"2020-01 步进-1 后年份异常或为 None/失步: {lower_snap}",
        )
        self.assertTrue(
            lower_snap.get("mobileMonth") and lower_snap["mobileMonth"].isdigit() and lower_snap["mobileMonth"] == lower_snap.get("headerMonth"),
            f"2020-01 步进-1 后月份异常或失步: {lower_snap}",
        )

        # 恢复原始会计期间并等待页面刷新稳定
        await self._select_quasar_option(browser, "#mobileContextBar .mobile-year-select", orig_year)
        await self._select_quasar_option(browser, "#mobileContextBar .mobile-month-select", orig_month)
        await asyncio.sleep(0.5)

        # 4. 验证抽屉打开后 280ms 内快速导航（closeDrawer({fromNav:true})）正常收起并解锁滚动
        await browser.evaluate("document.querySelector('.hamburger-btn').click()", await_promise=False)
        await asyncio.sleep(0.28)
        fast_close = await browser.evaluate(
            """
            (function() {
                var drawer = document.querySelector('#drawerSidebar, .drawer-sidebar, .sidebar-nav');
                var openedBefore = Boolean(drawer && drawer.classList.contains('open'));
                if (window.sidebarCtrl && window.sidebarCtrl.closeDrawer) {
                    window.sidebarCtrl.closeDrawer({ fromNav: true });
                }
                return {
                    openedBefore: openedBefore,
                    stillOpen: Boolean(drawer && drawer.classList.contains('open')),
                    bodyOverflow: document.body ? (document.body.style.overflow || '') : ''
                };
            })()
            """,
            await_promise=False,
        )
        self.assertTrue(fast_close.get("openedBefore"), f"汉堡抽屉快速关闭测试前未展开: {fast_close}")
        self.assertFalse(fast_close.get("stillOpen"), f"抽屉打开 280ms 后 closeDrawer(fromNav:true) 被误吞未收起: {fast_close}")
        self.assertNotEqual(fast_close.get("bodyOverflow"), "hidden", f"抽屉关闭后 body 滚动未解锁: {fast_close}")

        # 5. 验证展开抽屉后 180ms 内点击菜单项切页自动收起抽屉并激活目标页
        await browser.evaluate("document.querySelector('.hamburger-btn').click()", await_promise=False)
        await asyncio.sleep(0.18)
        await browser.evaluate(
            "document.querySelector('.sidebar-nav .sidebar-menu-item[data-page=\"journal\"]').click()",
            await_promise=False,
        )
        deadline = time.monotonic() + 8.0
        nav_close = None
        while time.monotonic() < deadline:
            nav_close = await browser.evaluate(
                """
                (function() {
                    var drawer = document.querySelector('#drawerSidebar, .drawer-sidebar, .sidebar-nav');
                    var tabEl = document.querySelector('.tab-bar-row .tab-item--active .tab-label');
                    return {
                        stillOpen: Boolean(drawer && drawer.classList.contains('open')),
                        bodyOverflow: document.body ? (document.body.style.overflow || '') : '',
                        activeTab: tabEl ? tabEl.textContent.trim() : ''
                    };
                })()
                """,
                await_promise=False,
            )
            if nav_close and not nav_close.get("stillOpen") and nav_close.get("activeTab") == "凭证中心":
                break
            await asyncio.sleep(0.18)
        self.assertFalse(nav_close.get("stillOpen"), f"抽屉内点击导航后未自动收起: {nav_close}")
        self.assertNotEqual(nav_close.get("bodyOverflow"), "hidden", f"抽屉导航后 body 滚动未解锁: {nav_close}")
        self.assertEqual(nav_close.get("activeTab"), "凭证中心", f"抽屉点击凭证中心未激活目标页: {nav_close}")

    async def _spa_navigate_to(self, browser: _AsyncCDPBrowser, page_key: str, subtab_label: str | None) -> dict:
        """在单一 SPA 会话内点击真实侧栏按钮与业务子页签完成无刷新高频页面切换，显式断言激活态并返回本次切换耗时与 WS 载荷。"""
        expected_tab_label = PAGE_EXPECTED_TAB_LABELS.get(page_key, "")
        ws_before = browser.ws_bytes_received
        t_start = time.monotonic()
        nav_res = await browser.evaluate(
            f"""
            (function() {{
                var btn = document.querySelector('.sidebar-nav .sidebar-menu-item[data-page={json.dumps(page_key)}]');
                if (!btn) return 'NO_BTN:' + {json.dumps(page_key)};
                btn.click();
                return 'CLICKED';
            }})()
            """,
            await_promise=False,
        )
        self.assertEqual(nav_res, "CLICKED", f"SPA 导航至 {page_key} 失败: {nav_res}")

        # 显式轮询确认目标路由已在侧栏、顶部标签栏及排除上下文条/标签栏后的真实路由内容区真正激活
        deadline = time.monotonic() + 8.0
        activated_info = None
        while time.monotonic() < deadline:
            activated_info = await browser.evaluate(
                f"""
                (function() {{
                    var btn = document.querySelector('.sidebar-nav .sidebar-menu-item[data-page={json.dumps(page_key)}]');
                    var tabEl = document.querySelector('.tab-bar-row .tab-item--active .tab-label');
                    var tabTxt = tabEl ? (tabEl.textContent || '').trim() : '';
                    var sidebarActive = Boolean(btn && btn.classList.contains('sidebar-menu-active'));
                    var contentEl = document.querySelector('.main-content-area');
                    var routeTextLen = 0;
                    var routeVisibleChildren = 0;
                    if (contentEl) {{
                        var kids = contentEl.children;
                        for (var i = 0; i < kids.length; i++) {{
                            var kid = kids[i];
                            if (
                                kid.id === 'mobileContextBar'
                                || kid.classList.contains('mobile-context-bar')
                                || kid.classList.contains('tab-bar-row')
                            ) {{
                                continue;
                            }}
                            var kst = window.getComputedStyle(kid);
                            var kr = kid.getBoundingClientRect();
                            if (kst && kst.display !== 'none' && kst.visibility !== 'hidden' && kr.width > 0 && kr.height > 0) {{
                                routeTextLen += (kid.innerText || '').trim().length;
                                var subKids = kid.children || [];
                                for (var j = 0; j < subKids.length; j++) {{
                                    var sr = subKids[j].getBoundingClientRect();
                                    var sst = window.getComputedStyle(subKids[j]);
                                    if (sst && sst.display !== 'none' && sst.visibility !== 'hidden' && sr.width > 0 && sr.height > 0) {{
                                        routeVisibleChildren += 1;
                                    }}
                                }}
                            }}
                        }}
                    }}
                    var hasContent = routeTextLen > 0 && routeVisibleChildren > 0;
                    return {{
                        sidebarActive: sidebarActive,
                        activeTab: tabTxt,
                        hasContent: hasContent,
                        routeTextLen: routeTextLen,
                        routeVisibleChildren: routeVisibleChildren
                    }};
                }})()
                """,
                await_promise=False,
            )
            tab_ok = (not expected_tab_label) or (activated_info.get("activeTab") == expected_tab_label)
            if activated_info.get("sidebarActive") and tab_ok and activated_info.get("hasContent"):
                break
            await asyncio.sleep(0.12)

        self.assertTrue(
            activated_info
            and activated_info.get("sidebarActive")
            and activated_info.get("hasContent")
            and ((not expected_tab_label) or activated_info.get("activeTab") == expected_tab_label),
            f"SPA 导航后目标页 {page_key}（期望标签 {expected_tab_label}）未激活或路由内容区为空: {activated_info}",
        )
        nav_ready_ms = (time.monotonic() - t_start) * 1000.0
        await asyncio.sleep(0.18)

        if subtab_label:
            t_sub_start = time.monotonic()
            deadline = time.monotonic() + 8.0
            clicked_tab = False
            while time.monotonic() < deadline:
                res = await browser.evaluate(
                    f"""
                    (function() {{
                        var tabs = document.querySelectorAll('.q-tab');
                        for (var i = 0; i < tabs.length; i++) {{
                            if ((tabs[i].innerText || '').indexOf({json.dumps(subtab_label)}) !== -1) {{
                                tabs[i].click();
                                return 'TAB_CLICKED';
                            }}
                        }}
                        return 'WAITING';
                    }})()
                    """,
                    await_promise=False,
                )
                if res == "TAB_CLICKED":
                    clicked_tab = True
                    break
                await asyncio.sleep(0.15)
            self.assertTrue(clicked_tab, f"页面 {page_key} 未找到目标子页签: {subtab_label}")

            # 显式轮询确认目标子页签处于 active 态且可见面板已懒渲染出非空内容
            act_deadline = time.monotonic() + 6.0
            sub_info = None
            while time.monotonic() < act_deadline:
                sub_info = await browser.evaluate(
                    f"""
                    (function() {{
                        var activeTabs = document.querySelectorAll('.q-tab--active, .q-tab[aria-selected="true"]');
                        var matched = false;
                        for (var i = 0; i < activeTabs.length; i++) {{
                            if ((activeTabs[i].innerText || '').indexOf({json.dumps(subtab_label)}) !== -1) {{
                                matched = true;
                                break;
                            }}
                        }}
                        var panels = document.querySelectorAll('.q-tab-panel');
                        var panelHasContent = false;
                        for (var p = 0; p < panels.length; p++) {{
                            var pr = panels[p].getBoundingClientRect();
                            var pst = window.getComputedStyle(panels[p]);
                            if (pst && pst.display !== 'none' && pst.visibility !== 'hidden' && pr.width > 0 && pr.height > 0) {{
                                if ((panels[p].innerText || '').trim().length > 0) {{
                                    panelHasContent = true;
                                    break;
                                }}
                            }}
                        }}
                        return {{ matched: matched, panelHasContent: panelHasContent }};
                    }})()
                    """,
                    await_promise=False,
                )
                if sub_info and sub_info.get("matched") and sub_info.get("panelHasContent"):
                    break
                await asyncio.sleep(0.12)
            self.assertTrue(
                sub_info and sub_info.get("matched") and sub_info.get("panelHasContent"),
                f"页面 {page_key} 子页签 {subtab_label} 点击后未进入激活态或面板为空: {sub_info}",
            )
            nav_ready_ms += (time.monotonic() - t_sub_start) * 1000.0
            await asyncio.sleep(0.18)

        return {
            "nav_ms": round(nav_ready_ms, 1),
            "ws_bytes": max(0, browser.ws_bytes_received - ws_before),
        }

    def _collect_round_issues(self, label: str, vp: dict, audit: dict, check_bottom_nav: bool = False) -> list[str]:
        """检查单轮烧机采集的横向溢出、触控热区、重叠裁切、底栏堆叠、GPU 毛玻璃与容器单例指标，返回违规详情列表。"""
        issues: list[str] = []
        overflow_px = int(audit.get("overflowPx", 0))
        if overflow_px > self.burnin_summary.get("max_overflow_px", 0):
            self.burnin_summary["max_overflow_px"] = overflow_px

        if audit["scrollW"] > audit["innerW"] + 2:
            issues.append(
                f"[{label} @ {vp['name']}] 页面级横向溢出: scrollWidth={audit['scrollW']} > innerWidth={audit['innerW']}+2; "
                f"offenders={audit.get('overflowOffenders')}"
            )
        if audit.get("touchIssues"):
            issues.append(f"[{label} @ {vp['name']}] 触控热区未达标: {audit.get('touchIssues')}")
        if audit.get("clipIssues"):
            issues.append(f"[{label} @ {vp['name']}] 可见控件横向裁切: {audit.get('clipIssues')}")
        if audit.get("overlapIssues"):
            issues.append(f"[{label} @ {vp['name']}] 可见控件重叠: {audit.get('overlapIssues')}")
        if audit.get("chartCanvasIssues"):
            issues.append(f"[{label} @ {vp['name']}] 图表画布塌陷: {audit.get('chartCanvasIssues')}")
        if vp["width"] <= 1199 and audit.get("backdropFilterIssues"):
            issues.append(
                f"[{label} @ {vp['name']}] 移动端/平板端(≤1199px)残留 GPU 毛玻璃 backdrop-filter: "
                f"{audit.get('backdropFilterIssues')}"
            )
        singletons = audit.get("singletons") or {}
        if singletons.get("bottomNav", 0) > 1 or singletons.get("drawerSidebar", 0) > 1 or singletons.get("sidebarNav", 0) > 1:
            issues.append(f"[{label} @ {vp['name']}] 壳层容器重复挂载: {singletons}")
        if check_bottom_nav and vp["width"] <= 767:
            main_cnt = (audit.get("counts") or {}).get("mainBottomNavItems", 0)
            if main_cnt != 5:
                issues.append(f"[{label} @ {vp['name']}] 手机端底部导航栏项数应为 5，实际为 {main_cnt}: {audit.get('counts')}")
            if audit.get("bottomNavStackIssues"):
                issues.append(f"[{label} @ {vp['name']}] 底部导航图标与文字未垂直堆叠: {audit.get('bottomNavStackIssues')}")
        return issues

    def _assert_round_audit(self, label: str, vp: dict, audit: dict, check_bottom_nav: bool = False) -> None:
        """统一断言单轮烧机各项布局、触控与单例指标零违规。"""
        issues = self._collect_round_issues(label, vp, audit, check_bottom_nav=check_bottom_nav)
        self.assertEqual(issues, [], "\n".join(issues))

    def test_01_login_page_multi_viewport_and_self_hosted_fonts(self):
        """验证登录页在 5 组手机/平板视口下的布局无溢出、零毛玻璃、前后端字体物理隔离（静态 TTF 返回 404）、前端零闲置字体、轻量化体积与强缓存及 GZip SLA。"""
        # 1. 验证 8.8MB 后端 PDF 中文字体已物理迁出前端静态目录且静态访问返回 404
        self.assertFalse(
            os.path.exists(os.path.join(STATIC_FONTS_DIR, "LXGWNeoXiHeiPlus.ttf")),
            "app/static/fonts/LXGWNeoXiHeiPlus.ttf 必须迁出前端静态目录",
        )
        self.assertTrue(
            os.path.isfile(BACKEND_PDF_FONT_PATH),
            f"后端 PDF 专用字体缺失: {BACKEND_PDF_FONT_PATH}",
        )
        for removed_static_url in (
            "/static/fonts/LXGWNeoXiHeiPlus.ttf",
            "/static/fonts/licenses/IPA_Font_License_v1.0-LXGWNeoXiHei.txt",
            "/static/fonts/inter-400-latin-ext.woff2",
        ):
            with self.assertRaises(
                urllib.error.HTTPError,
                msg=f"已移出前端静态目录的资源仍可访问: {removed_static_url}",
            ) as cm:
                urllib.request.urlopen(f"{self.server.base_url}{removed_static_url}", timeout=10.0)
            try:
                self.assertEqual(
                    cm.exception.code,
                    404,
                    f"已移出前端静态目录的资源应返回 404，实际返回 {cm.exception.code}: {removed_static_url}",
                )
            finally:
                cm.exception.close()

        # 2. 验证 app/static/fonts/ 磁盘字体与 fonts.css 声明严格 1:1 对应（0 闲置前端字体）
        declared_fonts = collect_declared_font_urls()
        disk_fonts = collect_static_font_files()
        self.assertGreater(len(declared_fonts), 0, "fonts.css 未解析出任何自托管字体路径")
        unused_disk_fonts = sorted(set(disk_fonts) - set(declared_fonts))
        missing_disk_fonts = sorted(set(declared_fonts) - set(disk_fonts))
        self.assertEqual(
            unused_disk_fonts,
            [],
            f"app/static/fonts/ 存在未被 fonts.css 使用的闲置字体文件: {unused_disk_fonts}",
        )
        self.assertEqual(
            missing_disk_fonts,
            [],
            f"fonts.css 声明了磁盘不存在的字体文件: {missing_disk_fonts}",
        )

        total_declared_bytes = 0
        for font_url in declared_fonts:
            self.assertTrue(font_url.startswith("/static/fonts/"), f"发现非本地字体引用: {font_url}")
            self.assertTrue(font_url.lower().endswith(".woff2"), f"前端静态字体仅允许精简 .woff2 格式: {font_url}")
            self.assertNotIn("latin-ext", font_url.lower(), f"前端静态字体不应保留未用 latin-ext 子集: {font_url}")
            self.assertNotIn(
                "LXGWNeoXiHeiPlus.ttf",
                font_url,
                "浏览器端 fonts.css 不应直接加载后端 PDF 专用 TTF 字体",
            )
            with urllib.request.urlopen(f"{self.server.base_url}{font_url}", timeout=10.0) as resp:
                self.assertEqual(resp.status, 200, f"自托管字体返回非 200: {font_url}")
                cc = (resp.headers.get("Cache-Control") or "").lower()
                self.assertIn("max-age=", cc, f"自托管字体缺少长效 Cache-Control 缓存头: {font_url} -> {cc}")
                self.assertIn("immutable", cc, f"自托管字体缺少 immutable 缓存指令: {font_url} -> {cc}")
                body = resp.read()
                self.assertGreater(len(body), 1024, f"自托管字体文件体积异常过小: {font_url}")
                total_declared_bytes += len(body)
        # 全部保留的前端 .woff2 总原始体积必须 <= 512 KB（较原 9.73 MB 压降 >96%）
        self.assertLessEqual(
            total_declared_bytes,
            512 * 1024,
            f"fonts.css 声明字体总体积超标: {total_declared_bytes / 1024:.1f} KB > 512 KB",
        )
        # 校验静态脚本启用 GZip 压缩与带版本号强缓存
        req = urllib.request.Request(
            f"{self.server.base_url}/static/script.js?v=burnin_sla",
            headers={"Accept-Encoding": "gzip"},
        )
        with urllib.request.urlopen(req, timeout=10.0) as js_resp:
            self.assertEqual(js_resp.status, 200)
            self.assertEqual(
                (js_resp.headers.get("Content-Encoding") or "").lower(),
                "gzip",
                f"/static/script.js 未启用 GZip 压缩: headers={dict(js_resp.headers)}",
            )
            js_cc = (js_resp.headers.get("Cache-Control") or "").lower()
            self.assertIn("max-age=", js_cc, f"带版本号静态脚本缺少长效缓存头: {js_cc}")
            self.assertIn("immutable", js_cc, f"带版本号静态脚本缺少 immutable 缓存指令: {js_cc}")

        self.burnin_summary["fonts_verified_200"] = len(declared_fonts)
        self.burnin_summary["declared_fonts_kb"] = round(total_declared_bytes / 1024.0, 1)
        self.burnin_summary["legacy_ttf_http_404"] = True
        self.burnin_summary["unused_static_fonts"] = len(unused_disk_fonts)

        async def _run():
            """异步驱动无头浏览器遍历 5 组视口校验登录页布局、零毛玻璃与轻量字体实际传输体积。"""
            browser = _AsyncCDPBrowser(self.browser_path)
            try:
                await browser.start()
                for idx, vp in enumerate(BURNIN_VIEWPORTS):
                    browser.context_tag = f"login:{vp['name']}"
                    await browser.set_viewport(vp)
                    if idx == 0:
                        await browser.navigate(f"{self.server.base_url}/", wait_sec=1.0)
                    else:
                        await asyncio.sleep(0.3)
                    audit = await browser.evaluate(_AUDIT_PAGE_JS, await_promise=False)
                    self._assert_round_audit("login", vp, audit, check_bottom_nav=False)
                    if self.screenshot_dir and vp["name"] == "phone_390":
                        await browser.capture_screenshot(
                            os.path.join(self.screenshot_dir, "burnin_login_390x844.png")
                        )

                self.assertEqual(browser.console_errors, [], f"登录页出现 console.error: {browser.console_errors}")
                self.assertEqual(browser.page_errors, [], f"登录页出现 pageerror: {browser.page_errors}")
                self.assertEqual(
                    browser.external_font_requests,
                    [],
                    f"登录页检测到禁止的外部字体 CDN 请求: {browser.external_font_requests}",
                )
                self.assertEqual(
                    browser.local_font_failures,
                    [],
                    f"登录页本地字体加载失败: {browser.local_font_failures}",
                )
                self.assertGreater(
                    len(browser.local_font_responses),
                    0,
                    "浏览器未请求任何本地自托管字体文件",
                )
                # 实际首屏浏览器传输字体字节 <= 512 KB（全站仅留 8 个精简 latin .woff2，彻底杜绝 8.8 MB TTF 回归）
                self.burnin_summary["browser_fonts_kb"] = round(browser.font_encoded_bytes / 1024.0, 1)
                self.assertLessEqual(
                    browser.font_encoded_bytes,
                    512 * 1024,
                    f"浏览器实际下载字体体积超标: {browser.font_encoded_bytes / 1024:.1f} KB > 512 KB",
                )
            finally:
                await browser.close()

        self._run_async(_run())

    def test_02_high_frequency_36_round_spa_burnin_and_leak_guard(self):
        """执行 50 轮（≥30 轮，完整覆盖 5 视口×10 路由笛卡尔积）连续 SPA 页面切换 + 抽屉开合 + 多视口旋转烧机压测，并校验零报错、零溢出及无明显 DOM/内存泄漏。"""
        total_rounds = int(os.getenv("NIVO_BURNIN_ROUNDS", "50"))
        self.assertGreaterEqual(total_rounds, 30, "烧机轮次必须 >= 30 轮")

        async def _run():
            """异步执行 50 轮连续 SPA 页面切换、上下文条同步/边界校验、抽屉开合、视口旋转与内存泄漏采样。"""
            browser = _AsyncCDPBrowser(self.browser_path)
            try:
                await browser.start()
                await browser.set_viewport(BURNIN_VIEWPORTS[1])  # 390x844 启动登录
                await self._perform_ui_login(browser, _BURNIN_ADMIN_USER, _BURNIN_ADMIN_PASS)
                # 登录后启用缓存，模拟真实长会话并减少重复传输干扰
                await browser.send("Network.setCacheDisabled", {"cacheDisabled": False})

                # 校验手机端上下文条双向同步、年份边界钳制及抽屉快速导航关闭解锁滚动
                await self._verify_mobile_context_bar_and_fast_drawer_nav(browser)

                # 预热一轮并采集基线 DOM & JS Heap（固定在 390x844 仪表盘）
                await self._spa_navigate_to(browser, "dashboard", None)
                await asyncio.sleep(0.5)
                baseline_mem = await browser.collect_memory_metrics()

                saved_shots = set()
                round_issues: list[str] = []
                nav_latencies_ms: list[float] = []
                nav_ws_bytes: list[int] = []
                max_dom_nodes = baseline_mem["dom_nodes"]
                for round_idx in range(1, total_rounds + 1):
                    idx0 = round_idx - 1
                    route_idx = idx0 % len(BURNIN_ROUTES)
                    vp_idx = (idx0 + (idx0 // len(BURNIN_ROUTES))) % len(BURNIN_VIEWPORTS)
                    vp = BURNIN_VIEWPORTS[vp_idx]
                    page_key, subtab_label, route_desc = BURNIN_ROUTES[route_idx]
                    tag = f"R{round_idx:02d}:{route_desc}"
                    browser.context_tag = f"{tag}@{vp['name']}"

                    await browser.set_viewport(vp)
                    nav_perf = await self._spa_navigate_to(browser, page_key, subtab_label)
                    nav_latencies_ms.append(float(nav_perf["nav_ms"]))
                    nav_ws_bytes.append(int(nav_perf["ws_bytes"]))

                    # 在 ≤900px（手机及竖屏平板）强制执行汉堡抽屉展开与收起烧机，严禁静默跳过
                    drawer_res = await self._exercise_drawer_cycle(browser)
                    if vp["width"] <= 900:
                        if drawer_res.get("skipped"):
                            round_issues.append(f"[{tag} @ {vp['name']}] 抽屉视口(≤900px)汉堡按钮缺失或被隐藏，禁止跳过: {drawer_res}")
                        else:
                            if not drawer_res.get("isOpen"):
                                round_issues.append(f"[{tag} @ {vp['name']}] 点击汉堡菜单后抽屉未正确展开: {drawer_res}")
                            if drawer_res.get("stillOpen"):
                                round_issues.append(f"[{tag} @ {vp['name']}] 点击遮罩/收起后抽屉未关闭: {drawer_res}")
                            if drawer_res.get("bodyOverflow") == "hidden":
                                round_issues.append(f"[{tag} @ {vp['name']}] 抽屉关闭后 body 仍锁滚: {drawer_res}")

                    audit = await browser.evaluate(_AUDIT_PAGE_JS, await_promise=False)
                    cur_dom = int(audit.get("domNodes") or 0)
                    if cur_dom > max_dom_nodes:
                        max_dom_nodes = cur_dom
                    round_issues.extend(self._collect_round_issues(tag, vp, audit, check_bottom_nav=True))

                    # 按需采集关键手机/平板代表性烧机截图
                    if self.screenshot_dir:
                        shot_map = {
                            ("phone_375", "dashboard"): "burnin_phone375_dashboard.png",
                            ("phone_390", "reports_center"): "burnin_phone390_reports.png",
                            ("tablet_683", "journal"): "burnin_tablet683_journal.png",
                            ("tablet_1024", "charts"): "burnin_tablet1024_charts.png",
                        }
                        shot_name = shot_map.get((vp["name"], page_key))
                        if shot_name and shot_name not in saved_shots:
                            await browser.capture_screenshot(os.path.join(self.screenshot_dir, shot_name))
                            saved_shots.add(shot_name)

                # 回归基线视口与基线页面，触发 GC 后采集末轮内存与 DOM 节点数
                await browser.set_viewport(BURNIN_VIEWPORTS[1])
                await self._spa_navigate_to(browser, "dashboard", None)
                await asyncio.sleep(0.5)
                final_mem = await browser.collect_memory_metrics()

                sorted_lat = sorted(nav_latencies_ms)
                p50_ms = sorted_lat[len(sorted_lat) // 2] if sorted_lat else 0.0
                p95_idx = min(len(sorted_lat) - 1, int(len(sorted_lat) * 0.95)) if sorted_lat else 0
                p95_ms = sorted_lat[p95_idx] if sorted_lat else 0.0
                avg_ms = round(sum(nav_latencies_ms) / len(nav_latencies_ms), 1) if nav_latencies_ms else 0.0
                max_ws = max(nav_ws_bytes) if nav_ws_bytes else 0
                avg_ws = round(sum(nav_ws_bytes) / len(nav_ws_bytes), 1) if nav_ws_bytes else 0.0

                self.burnin_summary["rounds"] = total_rounds
                self.burnin_summary["console_errors"] += len(browser.console_errors)
                self.burnin_summary["page_errors"] += len(browser.page_errors)
                self.burnin_summary["external_font_requests"] += len(browser.external_font_requests)
                self.burnin_summary["memory"] = {
                    "baseline_dom_nodes": baseline_mem["dom_nodes"],
                    "final_dom_nodes": final_mem["dom_nodes"],
                    "max_dom_nodes": max_dom_nodes,
                    "baseline_cdp_nodes": baseline_mem["cdp_nodes"],
                    "final_cdp_nodes": final_mem["cdp_nodes"],
                    "baseline_heap_mb": round(baseline_mem["js_heap_used"] / (1024 * 1024), 2),
                    "final_heap_mb": round(final_mem["js_heap_used"] / (1024 * 1024), 2),
                }
                self.burnin_summary["perf"] = {
                    "avg_nav_ms": avg_ms,
                    "p50_nav_ms": round(p50_ms, 1),
                    "p95_nav_ms": round(p95_ms, 1),
                    "max_nav_ms": round(max(sorted_lat), 1) if sorted_lat else 0.0,
                    "avg_ws_bytes": avg_ws,
                    "max_single_ws_bytes": max_ws,
                }

                self.assertEqual(
                    round_issues,
                    [],
                    f"{total_rounds} 轮烧机检出 {len(round_issues)} 项布局/抽屉/触控/GPU 缺陷:\n" + "\n".join(round_issues),
                )
                self.assertEqual(browser.console_errors, [], f"{total_rounds} 轮烧机期间出现 console.error: {browser.console_errors[:5]}")
                self.assertEqual(browser.page_errors, [], f"{total_rounds} 轮烧机期间出现 pageerror: {browser.page_errors[:5]}")
                self.assertEqual(
                    browser.external_font_requests,
                    [],
                    f"{total_rounds} 轮烧机期间检测到外部字体请求: {browser.external_font_requests[:5]}",
                )
                self.assertEqual(
                    browser.local_font_failures,
                    [],
                    f"{total_rounds} 轮烧机期间本地字体请求失败: {browser.local_font_failures[:5]}",
                )

                # 校验低内存平板性能 SLA（杜绝 2.06 MB WS 爆炸、DOM 膨胀与多秒切页卡顿回归）
                self.assertLessEqual(
                    max_ws,
                    512 * 1024,
                    f"单次 SPA 切页 WebSocket 载荷超标: {max_ws} B > 524288 B（512 KB 上限）",
                )
                self.assertLessEqual(
                    p95_ms,
                    2000.0,
                    f"SPA 切页 P95 耗时超标: {p95_ms:.1f} ms > 2000 ms (avg={avg_ms:.1f} ms)",
                )
                self.assertLessEqual(
                    avg_ms,
                    900.0,
                    f"SPA 切页平均耗时超标: {avg_ms:.1f} ms > 900 ms",
                )
                self.assertLessEqual(
                    max_dom_nodes,
                    1650,
                    f"全站单页峰值 DOM 节点数超标: {max_dom_nodes} > 1650",
                )

                # 校验无明显 DOM 节点泄漏与 JS Heap 持续膨胀
                max_allowed_dom = int(baseline_mem["dom_nodes"] * 1.55) + 350
                self.assertLessEqual(
                    final_mem["dom_nodes"],
                    max_allowed_dom,
                    f"疑似 DOM 节点泄漏: baseline={baseline_mem['dom_nodes']}, final={final_mem['dom_nodes']} (上限 {max_allowed_dom})",
                )
                max_allowed_heap = min(
                    32 * 1024 * 1024,
                    max(
                        baseline_mem["js_heap_used"] * 2.1,
                        baseline_mem["js_heap_used"] + 25 * 1024 * 1024,
                    ),
                )
                self.assertLessEqual(
                    final_mem["js_heap_used"],
                    max_allowed_heap,
                    f"疑似 JS Heap 内存泄漏或超限: baseline={baseline_mem['js_heap_used'] / 1048576:.2f}MB, "
                    f"final={final_mem['js_heap_used'] / 1048576:.2f}MB (上限 {max_allowed_heap / 1048576:.2f}MB)",
                )
            finally:
                await browser.close()

        self._run_async(_run())

    def test_03_portal_redirect_and_client_workspace_burnin(self):
        """验证 `/portal` 302 跳转与客户门户角色在手机/平板多视口下的 4 页签烧机稳定性与角色隔离。"""
        # 1. 验证 /portal 及携带 invite 参数的 302 重定向
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request("GET", "/portal")
            resp1 = conn.getresponse()
            resp1.read()
            self.assertEqual(resp1.status, 302, f"/portal 应返回 302，实际 {resp1.status}")
            self.assertEqual(resp1.getheader("Location"), "/")

            conn.request("GET", "/portal?invite=INV-BURNIN")
            resp2 = conn.getresponse()
            resp2.read()
            self.assertEqual(resp2.status, 302, f"/portal?invite= 应返回 302，实际 {resp2.status}")
            self.assertEqual(resp2.getheader("Location"), "/?invite=INV-BURNIN")
        finally:
            conn.close()

        # 2. 登录客户门户账号并跨全部 5 组手机/平板视口（含 683x910 竖屏平板）循环切换 4 个门户页签
        portal_tabs = ["首页简报", "票据上传", "在线对账", "专属沟通"]
        portal_viewports = list(BURNIN_VIEWPORTS)

        async def _run():
            """异步验证客户门户在全部 5 组手机与平板视口下的 4 页签切换激活稳定性与角色隔离。"""
            browser = _AsyncCDPBrowser(self.browser_path)
            try:
                await browser.start()
                await browser.set_viewport(portal_viewports[1])
                await self._perform_ui_login(browser, _BURNIN_PORTAL_USER, _BURNIN_PORTAL_PASS)

                # 客户门户严禁挂载会计侧边栏
                has_internal_sidebar = await browser.evaluate(
                    "Boolean(document.querySelector('.sidebar-nav'))", await_promise=False
                )
                self.assertFalse(has_internal_sidebar, "安全违例：client_portal 角色页面不应挂载内部会计侧边栏")

                rounds_done = 0
                portal_issues: list[str] = []
                for vp_idx, vp in enumerate(portal_viewports):
                    await browser.set_viewport(vp)
                    for tab_label in portal_tabs:
                        rounds_done += 1
                        browser.context_tag = f"portal:{tab_label}@{vp['name']}"
                        # 按视口宽度严格限定可点控件容器，严禁窄屏误点被父级隐藏的桌面页签
                        nav_selector = ".portal-bottom-nav button" if vp["width"] <= 767 else ".portal-desktop-tabs .q-tab"
                        clicked = await browser.evaluate(
                            f"""
                            (function() {{
                                var candidates = document.querySelectorAll({json.dumps(nav_selector)});
                                for (var i = 0; i < candidates.length; i++) {{
                                    var el = candidates[i];
                                    var st = window.getComputedStyle(el);
                                    var r = el.getBoundingClientRect();
                                    if (!st || st.display === 'none' || st.visibility === 'hidden' || el.offsetParent === null || r.width <= 0 || r.height <= 0) {{
                                        continue;
                                    }}
                                    if ((el.innerText || '').indexOf({json.dumps(tab_label)}) !== -1) {{
                                        el.click();
                                        return 'OK';
                                    }}
                                }}
                                return 'NOT_FOUND';
                            }})()
                            """,
                            await_promise=False,
                        )
                        if clicked != "OK":
                            portal_issues.append(f"[portal-{tab_label} @ {vp['name']}] 在 {nav_selector} 未找到可见可点击页签 {tab_label}")
                            continue

                        # 显式轮询确认剔除导航栏后的真实门户内容面板非空并命中目标页签专属特征
                        sigs = list(PORTAL_TAB_SIGNATURES.get(tab_label, (tab_label,)))
                        deadline = time.monotonic() + 6.0
                        tab_activated = False
                        last_check = None
                        while time.monotonic() < deadline:
                            check_res = await browser.evaluate(
                                f"""
                                (function() {{
                                    var mainEl = document.querySelector('.portal-shell');
                                    var panelParts = [];
                                    var panelVisibleKids = 0;
                                    if (mainEl) {{
                                        var kids = mainEl.children;
                                        for (var m = 0; m < kids.length; m++) {{
                                            var kid = kids[m];
                                            if (
                                                kid.classList.contains('portal-desktop-tabs')
                                                || kid.classList.contains('portal-bottom-nav')
                                                || kid.classList.contains('portal-topbar')
                                            ) {{
                                                continue;
                                            }}
                                            var kst = window.getComputedStyle(kid);
                                            var kr = kid.getBoundingClientRect();
                                            if (kst && kst.display !== 'none' && kst.visibility !== 'hidden' && kr.width > 0 && kr.height > 0) {{
                                                panelVisibleKids += 1;
                                                var kt = (kid.innerText || '').trim();
                                                if (kt) panelParts.push(kt);
                                            }}
                                        }}
                                    }}
                                    var txt = panelParts.join('\\n');
                                    var sigs = {json.dumps(sigs)};
                                    var hit = false;
                                    for (var k = 0; k < sigs.length; k++) {{
                                        if (txt.indexOf(sigs[k]) !== -1) {{ hit = true; break; }}
                                    }}
                                    var activeDesk = document.querySelector('.portal-desktop-tabs .q-tab--active');
                                    var deskTxt = activeDesk ? (activeDesk.innerText || '') : '';
                                    return {{
                                        hit: hit,
                                        panelLen: txt.length,
                                        panelVisibleKids: panelVisibleKids,
                                        deskTxt: deskTxt
                                    }};
                                }})()
                                """,
                                await_promise=False,
                            )
                            last_check = check_res
                            desk_ok = (vp["width"] <= 767) or (tab_label in (check_res.get("deskTxt") or ""))
                            if check_res.get("panelVisibleKids", 0) > 0 and check_res.get("panelLen", 0) > 0 and check_res.get("hit") and desk_ok:
                                tab_activated = True
                                break
                            await asyncio.sleep(0.18)
                        if not tab_activated:
                            portal_issues.append(f"[portal-{tab_label} @ {vp['name']}] 点击门户页签后非导航面板内容未激活: {last_check}")

                        audit = await browser.evaluate(_AUDIT_PAGE_JS, await_promise=False)
                        portal_issues.extend(self._collect_round_issues(f"portal-{tab_label}", vp, audit, check_bottom_nav=False))
                        counts = audit.get("counts") or {}
                        if vp["width"] <= 767:
                            if counts.get("portalBottomNavItems", 0) != 4:
                                portal_issues.append(
                                    f"[portal-{tab_label} @ {vp['name']}] 窄屏(≤767px)门户底栏项数应为 4，实际 {counts.get('portalBottomNavItems')}"
                                )
                        else:
                            if counts.get("portalDesktopTabs", 0) != 4:
                                portal_issues.append(
                                    f"[portal-{tab_label} @ {vp['name']}] 平板宽屏(≥768px)门户桌面页签数应为 4，实际 {counts.get('portalDesktopTabs')}"
                                )
                        if self.screenshot_dir and vp["name"] == "phone_390" and tab_label == "首页简报" and vp_idx == 1:
                            await browser.capture_screenshot(
                                os.path.join(self.screenshot_dir, "burnin_portal_390x844.png")
                            )

                self.burnin_summary["portal_rounds"] = rounds_done
                self.burnin_summary["console_errors"] += len(browser.console_errors)
                self.burnin_summary["page_errors"] += len(browser.page_errors)
                self.burnin_summary["external_font_requests"] += len(browser.external_font_requests)

                self.assertEqual(
                    portal_issues,
                    [],
                    f"客户门户 {rounds_done} 轮烧机检出 {len(portal_issues)} 项缺陷:\n" + "\n".join(portal_issues),
                )

                self.assertEqual(browser.console_errors, [], f"客户门户烧机出现 console.error: {browser.console_errors}")
                self.assertEqual(browser.page_errors, [], f"客户门户烧机出现 pageerror: {browser.page_errors}")
                self.assertEqual(
                    browser.external_font_requests,
                    [],
                    f"客户门户检测到外部字体 CDN 请求: {browser.external_font_requests}",
                )
                self.assertEqual(
                    browser.local_font_failures,
                    [],
                    f"客户门户本地字体加载失败: {browser.local_font_failures}",
                )
            finally:
                await browser.close()

        self._run_async(_run())

    def test_04_production_db_immutability_guard(self):
        """校验全链路烧机执行后生产库 `finance_v2.db` 字节大小与 SHA-256 哈希完全未发生任何变更。"""
        current_fp = compute_file_fingerprint(PROD_DB_PATH)
        self.assertEqual(
            current_fp,
            self.baseline_prod_fingerprint,
            f"生产库 finance_v2.db 疑似被改动！基线={self.baseline_prod_fingerprint}, 当前={current_fp}",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
