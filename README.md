# Nivo V2.1 — 智能财务与客户门户系统

> **统一仓库**：`E:\ClaudeCode\my-project`（Git 远端 `origin`: `git@github.com:lill0832long-hub/jimei.git`）  
> **质量签认**：Codex Round 6 独立安全/功能/全链路压测复审 `VERDICT: PASS WITH NOTES`（`0 P0 / 0 P1 / 0 P2` · `118/118` unittest + `5/5` JSON + `33/33` 跨解析器上传矩阵全通）  
> **全景树图索引**：👉 **[docs/TREE_INDEX.md](docs/TREE_INDEX.md)**（含 Mermaid 架构树图、完整 ASCII 文件树、模块职责表与 R1–R6 审计证据总目）

---

## 核心架构树图速览

```text
E:\ClaudeCode\my-project/
├── app.py                     # 应用主入口（NiceGUI + FastAPI + 安全中间件）
├── alembic.ini                # Alembic 数据库迁移配置
├── requirements.txt           # Python 依赖清单
├── start.bat                  # Windows 启动脚本
├── app/                       # 核心业务应用层（MVC + Repository 分层）
│   ├── api_v1.py              # 核心财务 REST API
│   ├── api_portal.py          # 客户门户 API 与安全上传/下载
│   ├── api_registration.py    # 用户自助注册与短信验证码 API
│   ├── routes.py              # 页面路由注册与鉴权拦截
│   ├── security.py            # 安全内核（Bcrypt / HMAC / CSRF / CSP / RateLimit / RBAC）
│   ├── components/            # 共享 UI 组件、状态管理与渲染辅助
│   ├── models/                # 34 个 SQLAlchemy ORM 模型与 Schema 升级
│   ├── pages/                 # 41 个 NiceGUI 业务页面（总账/凭证/报表/往来/门户/设置）
│   ├── repository/            # 20 个数据访问仓储
│   ├── services/              # 24 个领域业务服务（幂等/财务校验/发票/AI/存储）
│   ├── static/                # 模块化 CSS、交互脚本与自定义 SVG 图标
│   └── utils/                 # 安全 JSON / PDF / 会计期间工具
├── database/                  # 21 个底层 SQLite WAL 连接与账务报表计算引擎
├── migrations/                # Alembic 迁移脚本（0001~0003，含 23 项性能优化复合索引）
├── deploy/                    # 生产部署模板（Nginx / Caddy / .env.production.example）
├── scripts/                   # 运维脚本（migrate_db.py、generate_tree_index.py）
├── tests/                     # 20 套自动化单元/安全/集成/UI/Codex 回归测试
├── docs/                      # 设计蓝图、完整树图索引与 Codex R1–R6 全量审计证据
│   ├── TREE_INDEX.md          # ★ 仓库全景树图索引（自动生成）
│   ├── 量子财务UI设计方案.md    # 量子财务暗色玻璃 UI 设计方案
│   ├── design/                # 客户门户与后端架构蓝图
│   └── audit-reports/         # 6 份核心测试/审计报告 + 16 份 R1–R6 原始证据
└── memory/                    # 项目演进与开发日志
```

---

## 快速启动与常用命令

### 1. 启动本地服务（端口 `8090`）
```powershell
cd "E:\ClaudeCode\my-project"
$env:PYTHONPATH = "E:\ClaudeCode\my-project\.pip-packages;$env:PYTHONPATH"
F:\tools\Python311\python.exe app.py
# 访问: http://127.0.0.1:8090/
```
也可直接通过 **Lucianus 9090 统一门户**（`http://127.0.0.1:9090/` → `AI财务系统` 或 `系统启动管理器`）一键启停。

### 2. 数据库迁移与备份
```powershell
F:\tools\Python311\python.exe scripts/migrate_db.py
```

### 3. 运行回归测试
```powershell
$env:PYTHONPATH = "E:\ClaudeCode\my-project\.pip-packages;$env:PYTHONPATH"
F:\tools\Python311\python.exe -m unittest discover -s tests -p "test_*.py" -v
```

### 4. 一键刷新仓库树图索引
```powershell
F:\tools\Python311\python.exe scripts/generate_tree_index.py
```

---

## 重要文档导航
- **全景树图与模块索引**：[docs/TREE_INDEX.md](docs/TREE_INDEX.md)
- **全量漏洞、功能与全链路压测数据总档**：[docs/audit-reports/2026-12-03_Nivo_V2.1_全量漏洞功能与全链路压测数据总档.md](docs/audit-reports/2026-12-03_Nivo_V2.1_全量漏洞功能与全链路压测数据总档.md)
- **Codex Round 6 最终签认通过报告**：[docs/audit-reports/2026-12-03_Nivo_V2.1_Codex_Round6_最终签认通过报告.md](docs/audit-reports/2026-12-03_Nivo_V2.1_Codex_Round6_最终签认通过报告.md)
- **UI 与后端设计蓝图**：[docs/量子财务UI设计方案.md](docs/量子财务UI设计方案.md) · [docs/design/nivo_customer_backend_blueprint.md](docs/design/nivo_customer_backend_blueprint.md)
- **工程协作规范**：[CLAUDE.md](CLAUDE.md) · [AGENTS.md](AGENTS.md)
