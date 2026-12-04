"""Nivo V2.1 仓库文件树图索引自动生成器。

扫描仓库内全部 Nivo V2.1 源码、模型、迁移、测试、部署与审计文档，
生成带 Mermaid 架构树图、完整 ASCII 文件树与专题索引表的 `docs/TREE_INDEX.md`。

用法:
    python scripts/generate_tree_index.py
"""
from __future__ import annotations

import ast
import os
import re
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
OUT_FILE = REPO_ROOT / "docs" / "TREE_INDEX.md"

# 仅纳入 Nivo V2.1 仓库本体文件，排除运行态/依赖/外挂目录与敏感配置
EXCLUDE_DIRS = {
    ".git", ".pip-packages", "__pycache__", "node_modules", ".pytest_cache",
    ".kilo", ".gstack", "karpathy_2026", "data", "logs", "backups", "exports", ".venv",
}
EXCLUDE_FILES = {
    ".env", ".nivo_secret", "finance_v2.db", "finance_v2.db-shm", "finance_v2.db-wal",
    "settings.local.json", "backup.log",
}
EXCLUDE_SUFFIXES = {".pyc", ".pyo", ".log", ".tmp", ".bak", ".db", ".db-shm", ".db-wal"}

DIR_DESCRIPTIONS = {
    "app": "核心应用层（FastAPI / NiceGUI / 安全 / 路由 / MVC 分层）",
    "app/assets": "后端专用非公开静态资产（仅服务端本地读取，不经 HTTP /static 暴露）",
    "app/assets/fonts": "后端 PDF 报表专用开源中文字体（霞鹜新晰黑 Plus，ReportLab 子集嵌入）",
    "app/assets/fonts/licenses": "后端 PDF 字体上游开源授权协议全文（IPA Font License v1.0）",
    "app/components": "共享 UI 组件、主题状态管理与表格/弹窗渲染辅助",
    "app/models": "SQLAlchemy ORM 数据模型与数据库 Schema 自动升级定义",
    "app/pages": "NiceGUI 业务页面模块（总账、凭证、报表、往来、门户、设置等）",
    "app/repository": "数据访问仓储层（封装 SQL / ORM 查询、账套隔离缓存与事务操作）",
    "app/services": "领域业务服务层（凭证过账、发票、报表、认证、AI、存储等）",
    "app/static": "静态前端资源（模块化 CSS 样式表、ES5 交互脚本、纯矢量 SVG、8 份本地前端字体）",
    "app/static/fonts": "前端自托管免费可商用字体与样式表（仅保留 8 份在用 Inter / JetBrains Mono latin WOFF2）",
    "app/static/fonts/licenses": "前端自托管字体上游开源授权协议全文（SIL OFL 1.1）",
    "app/static/icons": "自定义矢量 SVG 导航与品牌图标",
    "app/static/style": "模块化 CSS（Tokens / 侧边栏 / 仪表盘 / 凭证 / 报表等）",
    "app/utils": "通用工具模块（安全 JSON 读写、PDF 导出、会计期间工具）",
    "database": "底层 SQLite WAL 连接管理、核心账务查询与报表计算引擎",
    "deploy": "生产环境部署模板（Nginx / Caddy 反向代理与环境变量样例）",
    "docs": "设计方案、架构文档、树图索引与 Codex R1–R6 全量审计压测归档",
    "docs/design": "后端架构蓝图与系统设计文档",
    "docs/audit-reports": "Nivo V2.1 漏洞审计、功能测试与全链路压测报告归档",
    "docs/audit-reports/codex_evidence": "Codex Round 1–6 原始独立审计报告与 JSON 实测证据（16 份）",
    "memory": "项目演进与协作记忆记录",
    "memory/daily": "每日开发与运维日志",
    "memory/projects": "跨项目关联记录",
    "migrations": "Alembic 数据库 Schema 与索引迁移脚本",
    "migrations/versions": "版本化迁移脚本（0001~0003，含 23 项性能优化复合索引）",
    "scripts": "运维与工程自动化脚本（数据库迁移、树图索引生成）",
    "tests": "自动化单元、集成、安全、UI 与 Codex 回归测试套件",
    ".claude": "Claude Code 项目级配置",
    ".vscode": "VS Code 工作区配置",
}

FILE_HINTS = {
    "app.py": "应用主入口（NiceGUI + FastAPI 挂载、安全中间件、生命周期管理）",
    "alembic.ini": "Alembic 数据库迁移框架配置",
    "requirements.txt": "Python 运行依赖清单",
    "start.bat": "Windows 一键启动脚本",
    "README.md": "Nivo V2.1 项目总览、架构说明与快速启动指南",
    "CLAUDE.md": "工程架构约束与 AI 协作开发规范（主规范）",
    "AGENTS.md": "多智能体协作规范与工具路由指引",
    "MEMORY.md": "项目级核心记忆入口",
    ".gitignore": "Git 忽略规则（隔离敏感配置、数据库、缓存与外部脚本）",
    "app/security.py": "安全核心（CSP、CSRF、HMAC 令牌、速率限制、角色鉴权）",
    "app/routes.py": "全局请求体流式限流（413）、安全响应头、API 审计日志中间件与 REST v1 路由总注册",
    "app/api_v1.py": "核心财务 REST API v1 端点",
    "app/api_portal.py": "客户门户 REST API 与文件安全上传/下载端点",
    "app/api_registration.py": "自助注册、短信验证码与账号激活 API",
    "app/config.py": "应用运行配置与环境变量解析",
    "app/version.py": "系统版本号定义（V2.1 / V5.1）",
    "scripts/migrate_db.py": "SQLite 安全备份与 Alembic/索引升级执行脚本",
    "scripts/generate_tree_index.py": "本仓库文件树图索引自动生成脚本",
    "deploy/nginx.conf": "Nginx 生产反向代理与安全头配置",
    "deploy/Caddyfile": "Caddy 自动 HTTPS 反向代理配置",
    "deploy/.env.production.example": "生产环境变量配置模板",
    "migrations/versions/0001_customer_backend_p1_p2.py": "客户门户与往来后端表结构迁移",
    "migrations/versions/0002_user_registration_and_sms.py": "用户自助注册与短信验证码表迁移",
    "migrations/versions/0003_perf_indexes.py": "全库 23 项高频查询与防重唯一复合索引迁移",
}


def should_include(path: Path) -> bool:
    """判断目标路径是否属于 Nivo V2.1 仓库本体文件（过滤缓存与敏感配置）。"""
    rel = path.relative_to(REPO_ROOT)
    for part in rel.parts[:-1]:
        if part in EXCLUDE_DIRS:
            return False
    if path.is_dir():
        return path.name not in EXCLUDE_DIRS
    if path.name in EXCLUDE_FILES:
        return False
    if path.suffix.lower() in EXCLUDE_SUFFIXES:
        return False
    return True


def count_lines(fp: Path) -> int:
    """统计文本类源码或文档文件的总行数，二进制文件返回 0。"""
    text_exts = {".py", ".js", ".css", ".md", ".html", ".ini", ".txt", ".bat", ".conf", ".json", ".svg", ".example", ""}
    if fp.suffix.lower() not in text_exts and fp.name not in {"Caddyfile", ".gitignore"}:
        return 0
    try:
        return len(fp.read_text(encoding="utf-8", errors="ignore").splitlines())
    except Exception:
        return 0


def summarize_file(fp: Path) -> str:
    """提取文件的一句话中文用途摘要（优先预设映射，其次解析模块/标题注释）。"""
    rel = fp.relative_to(REPO_ROOT).as_posix()
    if rel in FILE_HINTS:
        return FILE_HINTS[rel]
    if fp.suffix == ".py":
        try:
            src = fp.read_text(encoding="utf-8", errors="ignore")
            tree = ast.parse(src)
            doc = ast.get_docstring(tree)
            if doc:
                first = doc.strip().splitlines()[0].strip()
                if first:
                    return first[:72]
            # 回退读取首个类/函数名
            names = [n.name for n in tree.body if isinstance(n, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))]
            if names:
                return "定义: " + ", ".join(names[:4]) + ("…" if len(names) > 4 else "")
        except Exception:
            pass
    elif fp.suffix == ".md":
        try:
            txt = fp.read_text(encoding="utf-8-sig", errors="ignore")
            if txt.startswith("---"):
                parts = txt.split("---", 2)
                if len(parts) >= 3:
                    m = re.search(r'^\s*title\s*:\s*["\']?(.+?)["\']?\s*$', parts[1], re.MULTILINE)
                    if m:
                        return m.group(1).strip()[:72]
                    txt = parts[2]
            for line in txt.splitlines()[:20]:
                s = line.strip()
                if s.startswith("#"):
                    cand = s.lstrip("#").strip()
                    if cand:
                        return cand[:72]
        except Exception:
            pass
    elif fp.suffix == ".css":
        try:
            first = fp.read_text(encoding="utf-8", errors="ignore").splitlines()[0].strip()
            m = re.search(r"/\*(.*?)\*/", first)
            if m and m.group(1).strip():
                return m.group(1).strip()[:72]
        except Exception:
            pass
        return "模块化样式表"
    elif fp.suffix == ".svg":
        return "矢量 SVG 图标"
    elif fp.suffix == ".json":
        return "JSON 配置 / 实测证据数据"
    return ""


def collect_files() -> list[Path]:
    """递归扫描仓库并收集所有纳入索引的文件路径列表。"""
    files = []
    for root, dirs, filenames in os.walk(REPO_ROOT):
        root_p = Path(root)
        dirs[:] = sorted(d for d in dirs if d not in EXCLUDE_DIRS)
        for fn in sorted(filenames):
            fp = root_p / fn
            if should_include(fp):
                files.append(fp)
    return sorted(files, key=lambda p: p.relative_to(REPO_ROOT).as_posix().lower())


def build_ascii_tree(files: list[Path]) -> str:
    # 构建嵌套字典树
    """将文件列表构建为带目录说明与行号注释的完整 ASCII 文件树。"""
    root_node: dict = {}
    for fp in files:
        parts = fp.relative_to(REPO_ROOT).parts
        cur = root_node
        for p in parts[:-1]:
            cur = cur.setdefault(p, {})
        cur[parts[-1]] = fp

    lines = ["Nivo-V2.1 (E:\\ClaudeCode\\my-project)/"]

    def walk(node: dict, prefix: str, rel_parts: list[str]):
        """递归遍历目录树字典并格式化输出带缩进枝干与注释的行列表。"""
        # 目录排在文件之前，按名称排序
        entries = sorted(node.items(), key=lambda kv: (not isinstance(kv[1], dict), kv[0].lower()))
        for idx, (name, val) in enumerate(entries):
            is_last = idx == len(entries) - 1
            branch = "└── " if is_last else "├── "
            next_prefix = prefix + ("    " if is_last else "│   ")
            if isinstance(val, dict):
                rel_dir = "/".join(rel_parts + [name])
                desc = DIR_DESCRIPTIONS.get(rel_dir, "")
                sub_cnt = sum(1 for _ in _iter_leaves(val))
                note = f"  # {desc}（{sub_cnt} 文件）" if desc else f"  # ({sub_cnt} 文件)"
                lines.append(f"{prefix}{branch}{name}/{note}")
                walk(val, next_prefix, rel_parts + [name])
            else:
                ln = count_lines(val)
                hint = summarize_file(val)
                meta = f"{ln}L" if ln else f"{val.stat().st_size // 1024}KB"
                note = f"  # [{meta}] {hint}" if hint else f"  # [{meta}]"
                lines.append(f"{prefix}{branch}{name}{note}")

    def _iter_leaves(d: dict):
        """递归迭代目录节点下的全部叶子文件，用于统计子目录文件总数。"""
        for v in d.values():
            if isinstance(v, dict):
                yield from _iter_leaves(v)
            else:
                yield v

    walk(root_node, "", [])
    return "\n".join(lines)


def fmt_size(n: int) -> str:
    """将字节数格式化为易读的 B / KB / MB 体积字符串。"""
    if n >= 1024 * 1024:
        return f"{n / (1024 * 1024):.2f} MB"
    if n >= 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n} B"


def generate() -> str:
    """聚合仓库统计信息、架构图与目录树，生成完整的 TREE_INDEX.md 内容。"""
    files = collect_files()
    # 按顶层与二级目录统计
    top_stats: dict[str, list[int]] = {}
    sub_stats: dict[str, list[int]] = {}
    total_lines = 0
    total_bytes = 0
    for fp in files:
        rel = fp.relative_to(REPO_ROOT).parts
        top = rel[0] if len(rel) > 1 else "(root)"
        sub = "/".join(rel[:2]) if len(rel) > 2 else top
        ln = count_lines(fp)
        sz = fp.stat().st_size
        total_lines += ln
        total_bytes += sz
        for bucket, key in ((top_stats, top), (sub_stats, sub)):
            s = bucket.setdefault(key, [0, 0, 0])
            s[0] += 1
            s[1] += ln
            s[2] += sz

    now_str = time.strftime("%Y-%m-%d %H:%M")

    # 顶层统计表
    top_rows = []
    for k in sorted(top_stats, key=lambda x: (x != "(root)", x)):
        cnt, ln, sz = top_stats[k]
        desc = "根目录核心入口、配置与总览文档" if k == "(root)" else DIR_DESCRIPTIONS.get(k, "项目子目录")
        top_rows.append(f"| `{k}` | {cnt} | {ln:,} | {fmt_size(sz)} | {desc} |")

    # 二级模块明细表（app/ 与 docs/）
    sub_rows = []
    for k in sorted(sub_stats):
        if k.startswith(("app/", "docs/", "migrations/", "memory/")):
            cnt, ln, sz = sub_stats[k]
            desc = DIR_DESCRIPTIONS.get(k, "")
            sub_rows.append(f"| `{k}/` | {cnt} | {ln:,} | {fmt_size(sz)} | {desc} |")

    # 审计与设计文档清单表
    doc_files = [f for f in files if f.relative_to(REPO_ROOT).parts[0] == "docs"]
    doc_rows = []
    for fp in doc_files:
        rel = fp.relative_to(REPO_ROOT).as_posix()
        rel_from_docs = fp.relative_to(REPO_ROOT / "docs").as_posix()
        doc_rows.append(f"| [{rel}]({rel_from_docs}) | {fmt_size(fp.stat().st_size)} | {summarize_file(fp) or '项目文档/审计证据'} |")

    # 测试矩阵清单表
    test_files = [f for f in files if f.relative_to(REPO_ROOT).parts[0] == "tests" and f.suffix == ".py"]
    test_rows = []
    for fp in test_files:
        rel = fp.relative_to(REPO_ROOT).as_posix()
        test_rows.append(f"| [`{rel}`](../{rel}) | {count_lines(fp)} | {summarize_file(fp)} |")

    ascii_tree = build_ascii_tree(files)

    # 动态计算架构图节点文件数，避免硬编码计数漂移
    app_cnt = top_stats.get("app", [0])[0]
    db_cnt = top_stats.get("database", [0])[0]
    tests_cnt = top_stats.get("tests", [0])[0]
    docs_cnt = top_stats.get("docs", [0])[0]
    pages_cnt = sub_stats.get("app/pages", [0])[0]
    comp_cnt = sub_stats.get("app/components", [0])[0]
    svc_cnt = sub_stats.get("app/services", [0])[0]
    repo_cnt = sub_stats.get("app/repository", [0])[0]
    models_cnt = sub_stats.get("app/models", [0])[0]
    audit_main_cnt = sum(
        1 for f in files
        if f.relative_to(REPO_ROOT).parts[:2] == ("docs", "audit-reports")
        and len(f.relative_to(REPO_ROOT).parts) == 3
    )
    evid_cnt = sum(
        1 for f in files
        if f.relative_to(REPO_ROOT).parts[:3] == ("docs", "audit-reports", "codex_evidence")
    )

    md = f"""---
title: Nivo V2.1 仓库全景树图索引
version: V2.1 (Pre-Launch Final 6-Item Cleanup & Mobile/Perf Sign-Off)
repo: E:\\ClaudeCode\\my-project
updated: {now_str}
tags: [nivo, tree-index, architecture, catalog]
---

# Nivo V2.1 仓库全景树图索引（Tree & Architecture Index）

> **统一仓库路径**：`E:\\ClaudeCode\\my-project`（远端 `origin`: `git@github.com:lill0832long-hub/jimei.git`）  
> **同步快照**：共收录 **{len(files)} 个**仓库文件 · **{total_lines:,} 行**源码/文档 · **{fmt_size(total_bytes)}**（自动生成于 `{now_str}`，可执行 `python scripts/generate_tree_index.py` 一键刷新）  
> **质量基线**：Codex Round 6 + 移动端/平板深度适配与全链路性能优化 + 上线前 6 项深度清理终检（0 P0 / 0 P1 · 前后端字体物理隔离零外链 · 56 标准 REST API + 2 页面入口零僵尸路由 · 后端/页面/壳层 100% 中文 docstring · SQLite `23/23` 复合索引全就绪）

---

## 一、系统分层架构与仓库拓扑树图（Mermaid）

```mermaid
flowchart TD
    ROOT["Nivo V2.1 统一仓库 (E:/ClaudeCode/my-project)"]

    ROOT --> ENTRY["入口与配置: app.py · alembic.ini · start.bat"]
    ROOT --> APP["核心应用 app/ ({app_cnt} 文件)"]
    ROOT --> DB["底层账务引擎 database/ ({db_cnt} 文件)"]
    ROOT --> MIG["数据库迁移 migrations/ (0001~0003)"]
    ROOT --> TESTS["自动化测试 tests/ ({tests_cnt} 套件)"]
    ROOT --> DOCS["设计文档与审计证据 docs/ ({docs_cnt} 份)"]
    ROOT --> OPS["部署与运维 deploy/ · scripts/"]

    APP --> PAGES["页面层 app/pages/ ({pages_cnt} 页面)"]
    APP --> COMP["组件层 app/components/ ({comp_cnt} 模块)"]
    APP --> STATIC["前端静态资源 app/static/ (CSS/ES5 JS/SVG/8 份 WOFF2)"]
    APP --> ASSETS["后端专用资产 app/assets/ (PDF 专用 CJK 字体，不经 /static 暴露)"]
    APP --> API["API 与安全层: routes · api_v1 · api_portal · api_registration · security"]
    APP --> SVC["业务服务层 app/services/ ({svc_cnt} 服务)"]
    APP --> REPO["仓储层 app/repository/ ({repo_cnt} 仓储)"]
    APP --> MODELS["数据模型层 app/models/ ({models_cnt} 模型)"]

    PAGES --> API
    API --> SVC
    SVC --> REPO
    SVC --> DB
    REPO --> MODELS
    MODELS --> MIG
    DB --> SQLITE[("finance_v2.db · SQLite WAL · 23 复合索引")]
    MIG --> SQLITE

    DOCS --> DESIGN["设计蓝图 docs/design/ & UI设计方案"]
    DOCS --> AUDIT["审计报告 docs/audit-reports/ ({audit_main_cnt} 主报告)"]
    AUDIT --> EVID["原始证据 codex_evidence/ (R1~R6 · {evid_cnt} 份)"]
```

### 核心请求与安全数据流图

```mermaid
flowchart LR
    U["浏览器 / 客户门户 / API 客户端"] --> MW["安全中间件 app/security.py (CSP · CSRF · HMAC · RateLimit · RBAC)"]
    MW --> R1["NiceGUI 页面路由 (app/routes.py + app/pages)"]
    MW --> R2["REST API (api_v1 · api_portal · api_registration)"]
    R1 --> S["领域服务层 app/services (幂等防重 · 借贷平衡 · 票据/存储校验)"]
    R2 --> S
    S --> D1["ORM 仓储层 (app/repository + app/models)"]
    S --> D2["账务报表引擎 (database/*)"]
    D1 --> SQL[("SQLite WAL: finance_v2.db")]
    D2 --> SQL
```

---

## 二、目录规模与模块职责总览

### 2.1 顶层目录统计

| 顶层目录 | 文件数 | 代码/文本行数 | 体积 | 职责说明 |
| :--- | ---: | ---: | ---: | :--- |
{chr(10).join(top_rows)}
| **合计** | **{len(files)}** | **{total_lines:,}** | **{fmt_size(total_bytes)}** | **Nivo V2.1 统一仓库本体（不含运行态 DB、依赖包与敏感配置）** |

### 2.2 核心二级子目录明细

| 子目录 | 文件数 | 行数 | 体积 | 职责说明 |
| :--- | ---: | ---: | ---: | :--- |
{chr(10).join(sub_rows)}

---

## 三、完整仓库树图索引（ASCII Directory Tree）

> 注：本树图包含仓库全部源码、配置、迁移、测试、设计方案及 Codex R1–R6 审计证据；已自动过滤 `.env`、`.nivo_secret`、`finance_v2.db*`、`.pip-packages/`、`app/backups/` 等运行态与敏感文件。

```text
{ascii_tree}
```

---

## 四、核心功能模块快速索引

### 4.1 入口、路由与安全防护层
- [`app.py`](../app.py) — 应用主入口（NiceGUI + FastAPI 集成、全局安全响应头、定时备份与生命周期）
- [`app/security.py`](../app/security.py) — 统一安全内核（Bcrypt 口令哈希、HMAC 会话令牌、CSRF 校验、登录限流、SVG/XML 跨解析器上传净化、RBAC 权限校验）
- [`app/routes.py`](../app/routes.py) — 全局流式请求体限流（413）、安全响应头注入、`/api/*` 访问日志中间件与 REST API v1 路由总注册
- [`app/api_v1.py`](../app/api_v1.py) — 核心账务 REST API（仪表盘、凭证、科目、报表、往来、预算、固定资产、审计）
- [`app/api_portal.py`](../app/api_portal.py) — 客户自助门户 API（对账单、工单、安全附件上传下载、多租户隔离）
- [`app/api_registration.py`](../app/api_registration.py) — 用户注册、短信验证码与审批流 API

### 4.2 财务前端页面分组（`app/pages/` 41 页）
| 业务域 | 页面模块 |
| :--- | :--- |
| **总览与分析** | `dashboard.py`（主驾驶舱）、`charts.py`（多维图表分析）、`compare.py`（同期对比）、`ai_assistant.py`（AI 财务助手） |
| **凭证与账簿** | `journal_form_v2.py` / `journal_form.py`（录凭证）、`journal_list.py` / `journal_detail.py` / `journal_actions.py`、`voucher_template.py`、`scheduled_vouchers.py`、`general_ledger.py`、`account_ledger.py`、`trial_balance.py`、`auxiliary.py` |
| **三大财务报表** | `reports_center.py`、`reports.py`、`reports_balance_sheet.py`（资产负债表）、`reports_income_statement.py`（利润表）、`cash_flow.py` / `cash_flow_statement.py`（现金流量表）、`reports_export.py` |
| **往来、税务与资产** | `counterparties.py`（客户/供应商往来）、`invoices.py`（发票管理）、`tax.py`（税务核算）、`cashier.py`（出纳）、`bank_reconciliation.py`（银行对账）、`fixed_assets.py`（固定资产）、`payroll.py`（薪酬）、`budget.py`（预算）、`multi_currency.py`（多币种） |
| **结账、门户与系统** | `close_period.py`（期末结账）、`portal.py`（客户门户）、`hubs.py`、`import_export.py`、`auth.py`、`setup_wizard.py`、`settings.py`、`audit_log.py` |

### 4.3 数据库迁移与索引演进（`migrations/versions/`）
1. [`0001_customer_backend_p1_p2.py`](../migrations/versions/0001_customer_backend_p1_p2.py) — 客户门户、往来单位、工单与附件表结构
2. [`0002_user_registration_and_sms.py`](../migrations/versions/0002_user_registration_and_sms.py) — 自助注册与短信验证码表结构
3. [`0003_perf_indexes.py`](../migrations/versions/0003_perf_indexes.py) — **23 项性能优化与防重唯一索引**（覆盖凭证分录、明细账、往来、幂等键与防重复过账约束）

---

## 五、设计文档与 Codex R1–R6 全量审计证据清单（`docs/`）

| 文档路径 | 体积 | 摘要 |
| :--- | ---: | :--- |
{chr(10).join(doc_rows)}

---

## 六、自动化测试套件清单（`tests/`）

| 测试文件 | 行数 | 覆盖范围 |
| :--- | ---: | :--- |
{chr(10).join(test_rows)}

---

## 七、运行态与隔离说明（不纳入 Git 版本控制）

- **实时数据库与备份**：`finance_v2.db`（WAL 模式）、`data/backups/finance_v2_pre_r6_migration_20261203.db`、`app/backups/`
- **敏感配置**：`.env`、`.nivo_secret`、`.claude/settings.local.json`
- **本地依赖与缓存**：`.pip-packages/`、`node_modules/`、`__pycache__/`、`.pytest_cache/`
- **Obsidian 双向镜像归档**：`E:\\Tara's wiki\\wiki\\projects\\Nivo财务系统\\index.md`（已与 9090 门户统一知识中心实时联动）
- **已剥离的非 Nivo 历史杂项归档**：原根目录 114 个无关调试脚本与 `.NET DLL` 已安全归档至 `E:\\ClaudeCode\\_archive_non_nivo_scratch\\`
"""
    OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    OUT_FILE.write_text(md, encoding="utf-8")
    return f"[OK] Generated {OUT_FILE} ({len(files)} files, {total_lines:,} lines, {fmt_size(OUT_FILE.stat().st_size)})"


if __name__ == "__main__":
    print(generate())
