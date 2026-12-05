---
title: Nivo V2.1 仓库全景树图索引
version: V2.1 (Pre-Launch Final 6-Item Cleanup & Mobile/Perf Sign-Off)
repo: E:\ClaudeCode\my-project
updated: 2026-12-05 22:09
tags: [nivo, tree-index, architecture, catalog]
---

# Nivo V2.1 仓库全景树图索引（Tree & Architecture Index）

> **统一仓库路径**：`E:\ClaudeCode\my-project`（远端 `origin`: `git@github.com:lill0832long-hub/jimei.git`）  
> **同步快照**：共收录 **309 个**仓库文件 · **117,989 行**源码/文档 · **14.02 MB**（自动生成于 `2026-12-05 22:09`，可执行 `python scripts/generate_tree_index.py` 一键刷新）  
> **质量基线**：Codex Round 6 + 移动端/平板深度适配与全链路性能优化 + 上线前 6 项深度清理终检（0 P0 / 0 P1 · 前后端字体物理隔离零外链 · 56 标准 REST API + 2 页面入口零僵尸路由 · 后端/页面/壳层 100% 中文 docstring · SQLite `23/23` 复合索引全就绪）

---

## 一、系统分层架构与仓库拓扑树图（Mermaid）

```mermaid
flowchart TD
    ROOT["Nivo V2.1 统一仓库 (E:/ClaudeCode/my-project)"]

    ROOT --> ENTRY["入口与配置: app.py · alembic.ini · start.bat"]
    ROOT --> APP["核心应用 app/ (182 文件)"]
    ROOT --> DB["底层账务引擎 database/ (21 文件)"]
    ROOT --> MIG["数据库迁移 migrations/ (0001~0003)"]
    ROOT --> TESTS["自动化测试 tests/ (29 套件)"]
    ROOT --> DOCS["设计文档与审计证据 docs/ (43 份)"]
    ROOT --> OPS["部署与运维 deploy/ · scripts/"]

    APP --> PAGES["页面层 app/pages/ (42 页面)"]
    APP --> COMP["组件层 app/components/ (4 模块)"]
    APP --> STATIC["前端静态资源 app/static/ (CSS/ES5 JS/SVG/8 份 WOFF2)"]
    APP --> ASSETS["后端专用资产 app/assets/ (PDF 专用 CJK 字体，不经 /static 暴露)"]
    APP --> API["API 与安全层: routes · api_v1 · api_portal · api_registration · security"]
    APP --> SVC["业务服务层 app/services/ (31 服务)"]
    APP --> REPO["仓储层 app/repository/ (22 仓储)"]
    APP --> MODELS["数据模型层 app/models/ (36 模型)"]

    PAGES --> API
    API --> SVC
    SVC --> REPO
    SVC --> DB
    REPO --> MODELS
    MODELS --> MIG
    DB --> SQLITE[("finance_v2.db · SQLite WAL · 23 复合索引")]
    MIG --> SQLITE

    DOCS --> DESIGN["设计蓝图 docs/design/ & UI设计方案"]
    DOCS --> AUDIT["审计报告 docs/audit-reports/ (17 主报告)"]
    AUDIT --> EVID["原始证据 codex_evidence/ (R1~R6 · 16 份)"]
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
| `(root)` | 9 | 1,868 | 75.9 KB | 根目录核心入口、配置与总览文档 |
| `.claude` | 2 | 28 | 582 B | Claude Code 项目级配置 |
| `.vscode` | 1 | 3 | 54 B | VS Code 工作区配置 |
| `app` | 182 | 67,329 | 11.90 MB | 核心应用层（FastAPI / NiceGUI / 安全 / 路由 / MVC 分层） |
| `database` | 21 | 7,089 | 318.9 KB | 底层 SQLite WAL 连接管理、核心账务查询与报表计算引擎 |
| `deploy` | 5 | 144 | 22.3 KB | 生产环境部署模板（Nginx / Caddy 反向代理与环境变量样例） |
| `docs` | 43 | 25,430 | 983.8 KB | 设计方案、架构文档、树图索引与 Codex R1–R6 全量审计压测归档 |
| `memory` | 7 | 444 | 21.8 KB | 项目演进与协作记忆记录 |
| `migrations` | 4 | 292 | 13.3 KB | Alembic 数据库 Schema 与索引迁移脚本 |
| `scripts` | 6 | 1,717 | 76.8 KB | 运维与工程自动化脚本（数据库迁移、树图索引生成） |
| `tests` | 29 | 13,645 | 654.5 KB | 自动化单元、集成、安全、UI 与 Codex 回归测试套件 |
| **合计** | **309** | **117,989** | **14.02 MB** | **Nivo V2.1 统一仓库本体（不含运行态 DB、依赖包与敏感配置）** |

### 2.2 核心二级子目录明细

| 子目录 | 文件数 | 行数 | 体积 | 职责说明 |
| :--- | ---: | ---: | ---: | :--- |
| `app/assets/` | 2 | 121 | 8.63 MB | 后端专用非公开静态资产（仅服务端本地读取，不经 HTTP /static 暴露） |
| `app/components/` | 4 | 3,928 | 186.5 KB | 共享 UI 组件、主题状态管理与表格/弹窗渲染辅助 |
| `app/models/` | 36 | 1,524 | 68.4 KB | SQLAlchemy ORM 数据模型与数据库 Schema 自动升级定义 |
| `app/pages/` | 42 | 19,940 | 1.04 MB | NiceGUI 业务页面模块（总账、凭证、报表、往来、门户、设置等） |
| `app/repository/` | 22 | 10,927 | 477.3 KB | 数据访问仓储层（封装 SQL / ORM 查询、账套隔离缓存与事务操作） |
| `app/services/` | 31 | 16,728 | 751.2 KB | 领域业务服务层（凭证过账、发票、报表、认证、AI、存储等） |
| `app/static/` | 31 | 9,831 | 622.7 KB | 静态前端资源（模块化 CSS 样式表、ES5 交互脚本、纯矢量 SVG、8 份本地前端字体） |
| `app/utils/` | 5 | 366 | 14.9 KB | 通用工具模块（安全 JSON 读写、PDF 导出、会计期间工具） |
| `docs/audit-reports/` | 33 | 21,786 | 798.2 KB | Nivo V2.1 漏洞审计、功能测试与全链路压测报告归档 |
| `docs/deploy/` | 2 | 169 | 11.2 KB |  |
| `docs/design/` | 1 | 170 | 11.4 KB | 后端架构蓝图与系统设计文档 |
| `docs/integrations/` | 1 | 81 | 4.1 KB |  |
| `docs/licenses/` | 4 | 508 | 40.1 KB |  |
| `memory/daily/` | 1 | 161 | 10.2 KB | 每日开发与运维日志 |
| `memory/projects/` | 2 | 57 | 2.1 KB | 跨项目关联记录 |
| `migrations/versions/` | 3 | 231 | 11.0 KB | 版本化迁移脚本（0001~0003，含 23 项性能优化复合索引） |

---

## 三、完整仓库树图索引（ASCII Directory Tree）

> 注：本树图包含仓库全部源码、配置、迁移、测试、设计方案及 Codex R1–R6 审计证据；已自动过滤 `.env`、`.nivo_secret`、`finance_v2.db*`、`.pip-packages/`、`app/backups/` 等运行态与敏感文件。

```text
Nivo-V2.1 (E:\ClaudeCode\my-project)/
├── .claude/  # Claude Code 项目级配置（2 文件）
│   ├── scheduled_tasks.json  # [3L] JSON 配置 / 实测证据数据
│   └── settings.json  # [25L] JSON 配置 / 实测证据数据
├── .vscode/  # VS Code 工作区配置（1 文件）
│   └── settings.json  # [3L] JSON 配置 / 实测证据数据
├── app/  # 核心应用层（FastAPI / NiceGUI / 安全 / 路由 / MVC 分层）（182 文件）
│   ├── assets/  # 后端专用非公开静态资产（仅服务端本地读取，不经 HTTP /static 暴露）（2 文件）
│   │   └── fonts/  # 后端 PDF 报表专用开源中文字体（霞鹜新晰黑 Plus，ReportLab 子集嵌入）（2 文件）
│   │       ├── licenses/  # 后端 PDF 字体上游开源授权协议全文（IPA Font License v1.0）（1 文件）
│   │       │   └── IPA_Font_License_v1.0-LXGWNeoXiHei.txt  # [121L]
│   │       └── LXGWNeoXiHeiPlus.ttf  # [8818KB]
│   ├── components/  # 共享 UI 组件、主题状态管理与表格/弹窗渲染辅助（4 文件）
│   │   ├── __init__.py  # [13L] 公共 UI 组件与客户端隔离状态导出包。
│   │   ├── state.py  # [419L] 全局状态 — 按 NiceGUI Client 隔离的每标签页独立状态代理
│   │   ├── ui_components.py  # [322L] 统一 UI 组件库 — 财务系统标准化视觉组件
│   │   └── ui_helpers.py  # [3174L] UI辅助函数 — Sidebar v3 与壳层交互辅助模块
│   ├── models/  # SQLAlchemy ORM 数据模型与数据库 Schema 自动升级定义（36 文件）
│   │   ├── __init__.py  # [54L] SQLAlchemy ORM Models — AI 财务系统 v3
│   │   ├── account.py  # [16L] 科目模型
│   │   ├── ai_rule.py  # [22L] AI 业务规则模型
│   │   ├── audit_log.py  # [28L] 审计日志模型
│   │   ├── auxiliary.py  # [40L] 辅助核算类别 + 凭证分录辅助核算关联模型
│   │   ├── bank_account.py  # [45L] 银行账户 + 银行对账单模型
│   │   ├── base.py  # [121L] SQLAlchemy 基础配置 — 异步引擎 + 会话管理
│   │   ├── budget.py  # [39L] 预算 + 预算执行记录模型
│   │   ├── cash_check.py  # [22L] 现金盘点模型
│   │   ├── cash_flow_category.py  # [19L] 现金流分类模型
│   │   ├── check.py  # [22L] 支票管理模型
│   │   ├── closing_entry.py  # [22L] 期末结转记录模型
│   │   ├── counterparty.py  # [122L] 往来单位主档 + 应收应付单 + 收付款核销模型（一期核心 + 二期客户门户字段预留）
│   │   ├── currency.py  # [21L] 币种模型
│   │   ├── document.py  # [35L] 文档模型
│   │   ├── entitlement.py  # [55L] 商业化套餐权益与激活卡密 ORM 模型（租户配额 + 哈希卡密台账）。
│   │   ├── exchange_rate.py  # [32L] 汇率模型
│   │   ├── fa_category.py  # [15L] 固定资产类别模型
│   │   ├── fixed_asset.py  # [48L] 固定资产卡片 + 资产变动记录模型
│   │   ├── idempotency.py  # [23L] 通用 API 幂等防重记录模型（兼容 SQLite 与 PostgreSQL）
│   │   ├── invoice.py  # [51L] 发票 + 发票凭证关联模型
│   │   ├── ledger.py  # [23L] 账套模型
│   │   ├── mixins.py  # [29L] SQLAlchemy ORM 公共混入基类（时间戳与软删除字段）。
│   │   ├── opening_balance.py  # [21L] 期初余额模型
│   │   ├── payroll.py  # [47L] 员工与月度工资记录模型。
│   │   ├── portal.py  # [75L] 二期外部客户自助门户数据模型：工单、对话消息、在线对账签认记录
│   │   ├── registration.py  # [70L] 用户注册、邀请码与短信验证码数据模型（支持 SaaS 企业公开注册 + 客户门户邀请码/审批注册）
│   │   ├── revoked_token.py  # [21L] JWT 撤销黑名单模型（支持登出即时失效、强制下线与定期清理）
│   │   ├── scheduled_voucher.py  # [21L] 定时凭证任务模型
│   │   ├── schema_upgrade.py  # [164L] 幂等数据库结构平滑升级（确保生产库无损创建新表并补齐可空扩展列）
│   │   ├── tax.py  # [30L] 增值税配置 + 税率模型
│   │   ├── user.py  # [27L] 用户模型
│   │   ├── user_ledger.py  # [21L] 用户与多账套权限关联模型
│   │   ├── voucher.py  # [73L] 凭证 + 凭证明细模型
│   │   ├── voucher_template.py  # [22L] 凭证模板模型
│   │   └── voucher_workflow.py  # [28L] 凭证审核工作流模型
│   ├── pages/  # NiceGUI 业务页面模块（总账、凭证、报表、往来、门户、设置等）（42 文件）
│   │   ├── __init__.py  # [26L] 页面包
│   │   ├── account_ledger.py  # [195L] 科目明细账 — 按科目与期间查询期初余额、借贷发生额、累计余额、凭证钻取及 A4 三栏式账簿套打。
│   │   ├── ai_assistant.py  # [1461L] AI 财务副驾驶 — 12 项本地账务工具、离线/混合大模型融合、多格式票据与文档识别、互动凭证草稿卡片与 Hybrid RAG 知识库。
│   │   ├── audit_log.py  # [183L] 审计日志 — 独立页面
│   │   ├── auth.py  # [1064L] 登录/登出 — 专业金融终端深色磨砂玻璃版
│   │   ├── auxiliary.py  # [238L] 辅助核算
│   │   ├── bank_reconciliation.py  # [725L] 银行对账 — 银行账号管理、CSV/扫描流水 OCR 导入、自动匹配、手动核销与余额调节表。
│   │   ├── budget.py  # [155L] 预算管理 P2-4
│   │   ├── cash_flow.py  # [165L] 现金流量表 P2-5
│   │   ├── cash_flow_statement.py  # [522L] 现金流量表 — 直接法与间接法编制、经营/投资/筹资三类现金流明细展示与 Excel/PDF 导出。
│   │   ├── cashier.py  # [85L] 出纳管理
│   │   ├── charts.py  # [889L] 图表分析 — 三Tab + KPI + 响应式ECharts（升级版）
│   │   ├── close_period.py  # [249L] 期末结转
│   │   ├── compare.py  # [187L] 对比分析
│   │   ├── counterparties.py  # [2336L] 客户与往来一体化工作台 — 往来主档 | 应收应付 | 账龄分析 | 往来对账单
│   │   ├── dashboard.py  # [700L] 仪表盘
│   │   ├── fixed_assets.py  # [318L] 固定资产
│   │   ├── general_ledger.py  # [242L] 总分类账 — 按期间汇总展示各科目期初/借方/贷方/期末余额、明细钻取与 A4 账簿规范打印。
│   │   ├── group_cockpit.py  # [491L] 多公司集团总览驾驶舱 — 跨账套资金汇总、合并营收净利趋势、各公司经营对比排行与风险逾期集中预警。
│   │   ├── hubs.py  # [320L] 合并板块统一工作台编排器 — 将高度关联的零散页面整合为多 Tab 一体化工作台
│   │   ├── import_export.py  # [319L] 导入导出
│   │   ├── invoices.py  # [1357L] 发票管理：数电票解析、离线 PaddleOCR 发票/回单识别、台账核验、风险分析与凭证联动。
│   │   ├── journal.py  # [5L] 凭证管理 — 子模块聚合入口
│   │   ├── journal_actions.py  # [325L] 凭证操作 — 过账/冲销/删除/审核（严格校验细粒度 RBAC 与制单≠审核内控）
│   │   ├── journal_detail.py  # [301L] 凭证详情
│   │   ├── journal_form.py  # [433L] 凭证表单 — 内联页面版（无弹窗，直接在主内容区渲染）
│   │   ├── journal_form_v2.py  # [967L] 凭证表单 v5 — 传统记账凭证格式（仿照标准会计凭证）
│   │   ├── journal_list.py  # [303L] 凭证列表
│   │   ├── multi_currency.py  # [169L] 多币种支持 P2-6
│   │   ├── payroll.py  # [186L] 工资统计表。
│   │   ├── portal.py  # [1021L] Nivo V2.1 统一入口下的客户自助工作台（与会计入口 / 一期合并 · 移动 H5 + 桌面响应式 · 瑞士私行精工美学）
│   │   ├── reports.py  # [109L] 报表 — 科目余额表
│   │   ├── reports_balance_sheet.py  # [200L] 报表 — 资产负债表
│   │   ├── reports_center.py  # [110L] 报表中心 — 统一财务三大报表 + 试算平衡（Excel 风格多标签页）
│   │   ├── reports_export.py  # [304L] 报表导出 — 资产负债表与利润表 Excel/PDF 导出功能（商用合规字体 + 防公式注入 + WebKit 下载兼容）
│   │   ├── reports_income_statement.py  # [142L] 报表 — 利润表
│   │   ├── scheduled_vouchers.py  # [255L] 定时自动凭证 P2-7
│   │   ├── settings.py  # [1832L] 系统设置 — 按角色动态裁剪的账套与企业 / 科目管理 / 成员与多账套权限 / AI 规则 / 审计日志 / 关于系统
│   │   ├── setup_wizard.py  # [392L] 新账套初始化向导 — 企业建账配置、会计准则与标准科目体系初始化及初始操作引导。
│   │   ├── tax.py  # [194L] 增值税管理 P2-2
│   │   ├── trial_balance.py  # [146L] 科目余额表 — 左右网格布局（无重复年月）
│   │   └── voucher_template.py  # [319L] 凭证模板管理 — 常用分录模板维护、搜索筛选与一键带入凭证录入表单。
│   ├── repository/  # 数据访问仓储层（封装 SQL / ORM 查询、账套隔离缓存与事务操作）（22 文件）
│   │   ├── __init__.py  # [31L] 数据访问仓储层 — 使用 SQLAlchemy 异步 ORM 替代 database/ 原始 SQL 查询。
│   │   ├── _cache.py  # [441L] 按账套严格隔离的轻量只读缓存与精确写失效核心引擎（仓储层独立模块，无循环导入）。
│   │   ├── _dialect.py  # [101L] 数据库方言感知适配层（统一兼容 SQLite 与 PostgreSQL 生产方言）。
│   │   ├── account_repository.py  # [735L] 科目与资金账户仓储 — 管理会计科目、银行账户、银行对账单与辅助核算项目。
│   │   ├── ai_repository.py  # [795L] 智能做账规则仓储与账套级 Few-Shot 历史凭证学习引擎。
│   │   ├── auth_repository.py  # [420L] 认证与审计仓储 — 管理用户账号、多账套权限绑定、角色状态及系统操作审计日志。
│   │   ├── base.py  # [84L] 异步通用仓储基类 — 提供统一的 SQLAlchemy CRUD 数据访问封装。
│   │   ├── budget_repository.py  # [283L] 预算管理仓储 — 管理账套年度/月度预算编制与执行监控数据。
│   │   ├── cash_flow_repository.py  # [927L] 现金流量仓储 — 提供现金流量项目维护与直接法/间接法现金流量表异步查询。
│   │   ├── classification_repository.py  # [289L] 银行流水与交易分类仓储 — 提供银行 CSV 解析、智能分类引擎与分类规则管理。
│   │   ├── counterparty_repository.py  # [1135L] 往来单位主档与应收应付（AR/AP）数据仓库（含辅助核算自动同步、业财生单、账龄与对账单）
│   │   ├── currency_repository.py  # [103L] 多币种与汇率仓储 — 管理核算币种档案及历史汇率记录。
│   │   ├── dashboard_repository.py  # [385L] 仪表盘数据仓储 — 提供首页 KPI 指标与收支趋势图只读聚合查询。
│   │   ├── fixed_asset_repository.py  # [253L] 固定资产仓储 — 管理固定资产卡片、折旧计提记录与清理处置数据。
│   │   ├── invoice_repository.py  # [436L] 发票台账仓储 — 管理进销项发票主档、明细行及凭证关联状态。
│   │   ├── ledger_repository.py  # [154L] 账套管理仓储 — 管理多企业核算账套基础配置与生命周期。
│   │   ├── payroll_repository.py  # [124L] 工资仓库：员工、月度记录和部门统计。
│   │   ├── period_repository.py  # [442L] 会计期间仓储 — 管理会计期间开闭状态、期末结账与反结账锁。
│   │   ├── portal_repository.py  # [1340L] 二期外部客户自助门户数据仓库 — 传票审核、经营简报、在线对账签认、工单沟通与门户账号管理
│   │   ├── report_repository.py  # [1424L] 财务报表数据仓储 — 提供资产负债表、利润表、科目余额表与明细账异步查询。
│   │   ├── tax_repository.py  # [209L] 税务管理仓储 — 管理纳税人税务参数配置与各期税款申报汇总。
│   │   └── voucher_repository.py  # [816L] 记账凭证仓储 — 管理记账凭证、借贷分录、附件及审核过账流转。
│   ├── services/  # 领域业务服务层（凭证过账、发票、报表、认证、AI、存储等）（31 文件）
│   │   ├── __init__.py  # [47L] 服务层 — 封装 repository 层的高层业务服务
│   │   ├── _cache.py  # [81L] 服务层缓存桥接模块 — 复用 app.repository._cache 并提供受管异步写串行保护与精确失效封装。
│   │   ├── _utils.py  # [101L] 服务层公共工具函数
│   │   ├── account_service.py  # [743L] 科目服务层 — 使用 Repository 模式
│   │   ├── ai_copilot_service.py  # [1520L] Nivo V2.1 统一 12 工具 AI 财务副驾驶引擎（AiCopilotService）。
│   │   ├── analysis_service.py  # [415L] 智能财务风险体检服务 — 12 项深度规则全面监测资产负债、盈利、现金流、税务与内控风险。
│   │   ├── arap_service.py  # [141L] 应收应付（AR/AP）服务层 — 单据、核销、业财生单、6 档账龄与往来对账单
│   │   ├── auth_service.py  # [988L] 认证与多层 RBAC 权限服务层 — 支持老板/财务主管/会计出纳一体/多账套 `user_ledgers` 与强隔离审计。
│   │   ├── backup.py  # [184L] 自动备份与管理员一键热备下载服务
│   │   ├── budget_service.py  # [66L] 预算服务层 — 使用 Repository 模式
│   │   ├── counterparty_service.py  # [61L] 往来单位主档服务层（自动双向同步辅助核算）
│   │   ├── currency_service.py  # [65L] 币种服务层 — 使用 Repository 模式
│   │   ├── einvoice_parser.py  # [1308L] 数电票全格式真实解析与一键批量生成凭证引擎（集成 PaddleOCR 离线中文 OCR）。
│   │   ├── entitlement_service.py  # [1169L] 商业化套餐权益、配额门禁与 HMAC 激活卡密服务层（4 档正式套餐 + 14 天多公司体验版 + 到期只读保护）。
│   │   ├── fixed_asset_service.py  # [130L] 固定资产服务层 — 使用 Repository 模式
│   │   ├── group_cockpit_service.py  # [585L] 多公司集团总览驾驶舱后端聚合服务（严格按 `AuthService.get_authorized_ledgers` 隔离汇总，零跨租户泄露）。
│   │   ├── idempotency_service.py  # [109L] 通用 Idempotency-Key 幂等防重服务（覆盖生单、确认、核销、开票等关键写接口）
│   │   ├── invoice_service.py  # [403L] 发票业务工作流：本地核验、风险分析、凭证生成与关联。
│   │   ├── knowledge_service.py  # [558L] 混合检索财务知识库服务（Hybrid RAG）— CJK BM25 + 长文档按页切片 + 可选 Embedding 融合。
│   │   ├── ledger_service.py  # [223L] 账套服务层 — 使用 Repository 模式
│   │   ├── llm_service.py  # [661L] 现代 LLM 与 VLM 门控网关服务 — 支持 OpenAI/DeepSeek/Qwen-VL、Anthropic Messages API 
│   │   ├── ocr_engine.py  # [2243L] Nivo V2.1 离线中文 OCR 核心引擎与财务票据二维空间版面抽取器（Spatial KIE）。
│   │   ├── payroll_service.py  # [103L] 工资服务层。金额统一以分存储。
│   │   ├── portal_service.py  # [814L] 二期外部客户自助门户服务层 — 传票审核、经营与纳税简报、在线对账签认、工单协同
│   │   ├── print_service.py  # [709L] A4 规范中国会计凭证双联套打与 A4 三栏式账簿装订打印引擎。
│   │   ├── registration_service.py  # [865L] 用户注册编排服务 — SaaS 企业多租户注册 + 客户门户限时邀请码注册 + 自主申请待审绑定 + 短信找回密码
│   │   ├── report_service.py  # [655L] 报表服务层 — 使用 Repository 模式
│   │   ├── sms_service.py  # [537L] 短信验证码服务（可插拔提供商：本地 mock 模拟 / 阿里云短信 / 腾讯云短信）
│   │   ├── storage_service.py  # [386L] 客户门户附件安全存储服务 — 支持本地 Vault 与 S3/MinIO/阿里云OSS（零依赖标准库 AWS SigV4）
│   │   ├── tax_service.py  # [83L] 税务服务层 — 使用 Repository 模式
│   │   └── voucher_service.py  # [775L] 凭证服务层 — 使用 Repository 模式
│   ├── static/  # 静态前端资源（模块化 CSS 样式表、ES5 交互脚本、纯矢量 SVG、8 份本地前端字体）（31 文件）
│   │   ├── fonts/  # 前端自托管免费可商用字体与样式表（仅保留 8 份在用 Inter / JetBrains Mono latin WOFF2）（11 文件）
│   │   │   ├── licenses/  # 前端自托管字体上游开源授权协议全文（SIL OFL 1.1）（2 文件）
│   │   │   │   ├── OFL-Inter.txt  # [93L]
│   │   │   │   └── OFL-JetBrainsMono.txt  # [93L]
│   │   │   ├── fonts.css  # [82L] 模块化样式表
│   │   │   ├── inter-400-latin.woff2  # [47KB]
│   │   │   ├── inter-500-latin.woff2  # [47KB]
│   │   │   ├── inter-600-latin.woff2  # [47KB]
│   │   │   ├── inter-700-latin.woff2  # [47KB]
│   │   │   ├── jetbrains-mono-400-latin.woff2  # [30KB]
│   │   │   ├── jetbrains-mono-500-latin.woff2  # [30KB]
│   │   │   ├── jetbrains-mono-600-latin.woff2  # [30KB]
│   │   │   └── jetbrains-mono-700-latin.woff2  # [30KB]
│   │   ├── icons/  # 自定义矢量 SVG 导航与品牌图标（7 文件）
│   │   │   ├── finance-logo.svg  # [18L] 矢量 SVG 图标
│   │   │   ├── nav-ai.svg  # [1L] 矢量 SVG 图标
│   │   │   ├── nav-finance.svg  # [1L] 矢量 SVG 图标
│   │   │   ├── nav-ledger.svg  # [1L] 矢量 SVG 图标
│   │   │   ├── nav-reports.svg  # [1L] 矢量 SVG 图标
│   │   │   ├── nav-voucher.svg  # [1L] 矢量 SVG 图标
│   │   │   └── nav-work.svg  # [1L] 矢量 SVG 图标
│   │   ├── style/  # 模块化 CSS（Tokens / 侧边栏 / 仪表盘 / 凭证 / 报表等）（12 文件）
│   │   │   ├── base.css  # [542L] 模块化样式表
│   │   │   ├── components.css  # [467L] 模块化样式表
│   │   │   ├── dashboard.css  # [1236L] 模块化样式表
│   │   │   ├── header.css  # [856L] 模块化样式表
│   │   │   ├── index.css  # [15L] 模块化样式表
│   │   │   ├── journal.css  # [977L] 模块化样式表
│   │   │   ├── login.css  # [724L] 模块化样式表
│   │   │   ├── reports.css  # [615L] 模块化样式表
│   │   │   ├── reports_center.css  # [161L] 模块化样式表
│   │   │   ├── responsive.css  # [955L] 模块化样式表
│   │   │   ├── sidebar.css  # [1052L] 模块化样式表
│   │   │   └── tokens.css  # [133L] 模块化样式表
│   │   └── script.js  # [1806L]
│   ├── utils/  # 通用工具模块（安全 JSON 读写、PDF 导出、会计期间工具）（5 文件）
│   │   ├── __init__.py  # [3L] 公共工具包
│   │   ├── error_messages.py  # [175L] 全站技术报错人话化与安全脱敏工具。
│   │   ├── json_file.py  # [37L] JSON 文件读写工具
│   │   ├── pdf.py  # [111L] 通用 PDF 报表导出工具（全链路使用本地随仓开源可商用中文字体，禁止嵌入商业版权字体）
│   │   └── period.py  # [40L] 期间计算工具
│   ├── __init__.py  # [3L] Nivo V2.1 核心应用包（页面渲染入口 `render_page` 由 `app.py` 启动时注入，避免循环导入）。
│   ├── api_portal.py  # [843L] 客户门户 REST API 与文件安全上传/下载端点
│   ├── api_registration.py  # [404L] 自助注册、短信验证码与账号激活 API
│   ├── api_v1.py  # [968L] 核心财务 REST API v1 端点
│   ├── config.py  # [33L] 应用运行配置与环境变量解析
│   ├── mcp_server.py  # [608L] Nivo V2.1 Finance MCP Server（纯标准库 JSON-RPC 2.0 over stdio）。
│   ├── routes.py  # [263L] 全局请求体流式限流（413）、安全响应头、API 审计日志中间件与 REST v1 路由总注册
│   ├── security.py  # [836L] 安全核心（CSP、CSRF、HMAC 令牌、速率限制、角色鉴权）
│   └── version.py  # [6L] 系统版本号定义（V2.1 / V5.1）
├── database/  # 底层 SQLite WAL 连接管理、核心账务查询与报表计算引擎（21 文件）
│   ├── __init__.py  # [25L] 底层数据库访问包 — 按业务域拆分的 SQLite 核心账务与报表查询模块。
│   ├── account.py  # [617L] 底层数据库模块：会计科目与银行账户管理域。
│   ├── ai.py  # [134L] 底层数据库模块：智能做账规则与只读查询域。
│   ├── audit.py  # [92L] 底层数据库模块：操作审计日志记录与检索域。
│   ├── auth.py  # [127L] 底层数据库模块：用户认证、密码哈希与角色权限域。
│   ├── auxiliary.py  # [167L] 底层数据库模块：辅助核算分类与明细查询域。
│   ├── backup.py  # [117L] 底层数据库模块：数据备份、恢复与完整性校验域。
│   ├── budget.py  # [134L] 底层数据库模块：预算编制与执行对比查询域。
│   ├── cash_flow.py  # [405L] 底层数据库模块：现金流量分类与现金流量表计算域。
│   ├── classification.py  # [237L] 底层数据库模块：银行流水解析与交易智能分类域。
│   ├── connection.py  # [1159L] AI 财务系统 — 数据库模块 v2
│   ├── dashboard.py  # [262L] 底层数据库模块：仪表盘指标与趋势汇总查询域。
│   ├── fixed_asset.py  # [144L] 底层数据库模块：固定资产台账与月度折旧域。
│   ├── init_data.py  # [110L] 底层数据库模块：默认标准会计科目体系初始化域。
│   ├── invoice.py  # [161L] 底层数据库模块：进销项发票管理与认证状态域。
│   ├── ledger.py  # [290L] 底层数据库模块：账套管理与期初余额维护域。
│   ├── multi_currency.py  # [94L] 底层数据库模块：多币种档案与汇率换算域。
│   ├── period.py  # [279L] 底层数据库模块：会计期间结账与反结账控制域。
│   ├── report.py  # [766L] 底层数据库模块：财务报表核算与 PDF/CSV 导出域。
│   ├── tax.py  # [104L] 底层数据库模块：税务参数配置与税额计算域。
│   └── voucher.py  # [1665L] 底层数据库模块：记账凭证、分录审核与智能规则解析域。
├── deploy/  # 生产环境部署模板（Nginx / Caddy 反向代理与环境变量样例）（5 文件）
│   ├── .env.production.example  # [65L] 生产环境变量配置模板
│   ├── backup_to_remote.sh  # [4KB]
│   ├── Caddyfile  # [22L] Caddy 自动 HTTPS 反向代理配置
│   ├── install_linux_vps.sh  # [11KB]
│   └── nginx.conf  # [57L] Nginx 生产反向代理与安全头配置
├── docs/  # 设计方案、架构文档、树图索引与 Codex R1–R6 全量审计压测归档（43 文件）
│   ├── audit-reports/  # Nivo V2.1 漏洞审计、功能测试与全链路压测报告归档（33 文件）
│   │   ├── codex_evidence/  # Codex Round 1–6 原始独立审计报告与 JSON 实测证据（16 份）（16 文件）
│   │   │   ├── R1_cleanliness.json  # [26L] JSON 配置 / 实测证据数据
│   │   │   ├── R1_Codex_audit.md  # [101L] Nivo V2.1 独立质量与性能复核
│   │   │   ├── R1_finance_edge.json  # [27L] JSON 配置 / 实测证据数据
│   │   │   ├── R1_full_entry.json  # [19L] JSON 配置 / 实测证据数据
│   │   │   ├── R1_measurements.json  # [6310L] JSON 配置 / 实测证据数据
│   │   │   ├── R1_migrations.json  # [140L] JSON 配置 / 实测证据数据
│   │   │   ├── R2_Codex_audit.md  # [126L] Nivo V2.1 Codex Round 2 独立复审
│   │   │   ├── R2_evidence.json  # [9822L] JSON 配置 / 实测证据数据
│   │   │   ├── R3_Codex_audit.md  # [80L] Nivo V2.1 Codex Round 3 独立复审
│   │   │   ├── R3_evidence.json  # [918L] JSON 配置 / 实测证据数据
│   │   │   ├── R4_Codex_audit.md  # [61L] Nivo V2.1 Codex Round 4 最终闭环复审
│   │   │   ├── R4_evidence.json  # [510L] JSON 配置 / 实测证据数据
│   │   │   ├── R5_Codex_audit.md  # [56L] Nivo V2.1 · Codex Round 5 最终闭环复审
│   │   │   ├── R5_evidence.json  # [683L] JSON 配置 / 实测证据数据
│   │   │   ├── R6_Codex_audit.md  # [81L] Nivo V2.1 · Codex Round 6 最终签认复审
│   │   │   └── R6_evidence.json  # [759L] JSON 配置 / 实测证据数据
│   │   ├── 2026-12-02_Nivo_V2.1_Codex五轮独立复审与闭环修复报告.md  # [52L] Nivo V2.1 Codex 五轮独立复审与全闭环修复报告
│   │   ├── 2026-12-02_Nivo_V2.1_Codex独立复核报告.md  # [125L] Nivo V2.1 Codex 独立审计报告（BLOCK）
│   │   ├── 2026-12-02_Nivo_V2.1_P0-P2修复后全链路压测对比报告.md  # [248L] Nivo V2.1（AI 财务系统）P0–P2 修复后复测与全链路压测对比报告
│   │   ├── 2026-12-02_Nivo_V2.1_漏洞功能与全链路压测报告.md  # [289L] Nivo V2.1（AI 财务系统）安全漏洞审计 · 功能测试 · 全链路 HTTP/DB 性能与压力测试报告
│   │   ├── 2026-12-03_Nivo_V2.1_Codex_Round6_最终签认通过报告.md  # [37L] Nivo V2.1 Codex Round 6 最终签认通过报告（VERDICT: PASS WITH NOTES）
│   │   ├── 2026-12-03_Nivo_V2.1_全量漏洞功能与全链路压测数据总档.md  # [180L] Nivo V2.1（AI 财务系统）全量漏洞测试、功能性测试与全链路压测数据总档
│   │   ├── brand_naming_and_trademark_dossier.md  # [64L] Nivo V2.1 商标风险检索操作指南、候选原创定名方案与更名工程评估档案
│   │   ├── commercial_entitlement_group_cockpit_v21.md  # [76L] Nivo V2.1 商业化套餐卡密权益体系、多公司集团总览驾驶舱与精简公网部署包验收报告
│   │   ├── full_v21_security_compat_stress_report.md  # [112L] Nivo V2.1 上云前全维度安全攻防、多端适配与稳定性深度验证总报告
│   │   ├── functional_burnin_r2_closure_v21.md  # [68L] Nivo V2.1 再次全链路深度功能烧机与 6 项隐藏缺陷闭环验收报告（Round 2）
│   │   ├── human_logic_burnin_closure_v21.md  # [137L] Nivo V2.1 人为使用逻辑全功能进入/退出高强度烧机排查与闭环总报告
│   │   ├── nivo_ai_v2_paddleocr_upgrade.md  # [92L] Nivo V2.1 AI 板块全面升级与 PaddleOCR 深度融合落地报告（Phase 1–3）
│   │   ├── nivo_v21_prelaunch_compliance_audit.md  # [129L] Nivo V2.1 上线前代码清理、字体物理隔离、路由盘点与商标/LOGO 合规终审报告
│   │   ├── paddleocr_integration_notes.md  # [77L] Nivo V2.1 离线中文 OCR 集成研读与实测报告（PaddleOCR Integration Notes）
│   │   ├── precloud_6item_polish_v21.md  # [75L] Nivo V2.1 上云临门一脚「6 项必补加固包」全链路交付与三端烧机验收报告
│   │   ├── prelaunch_6item_final_audit_v21.md  # [170L] Nivo V2.1 上线前六项清场终检与合规总报告（基于 HEAD `0615483` 全仓实扫）
│   │   └── rbac_multiledger_v21.md  # [136L] Nivo V2.1 分层权限体系（RBAC）与多账套 `user_ledgers` 升级归档总报告
│   ├── deploy/  # (2 文件)
│   │   ├── cloud_beta_launch_playbook.md  # [121L] Nivo V2.1 精简公网云部署指南（Ubuntu/Debian 2C2G）与 2 周种子内测手册
│   │   └── PRODUCTION_DRILL_REPORT.md  # [48L] Nivo V2.1 生产环境就绪演练报告（Production Readiness Drill Report）
│   ├── design/  # 后端架构蓝图与系统设计文档（1 文件）
│   │   └── nivo_customer_backend_blueprint.md  # [170L] Nivo V5.1 客户系统后端设计蓝图（一期 + 二期）
│   ├── integrations/  # (1 文件)
│   │   └── nivo_mcp_server.md  # [81L] Nivo V2.1 Finance MCP Server 集成指南
│   ├── licenses/  # (4 文件)
│   │   ├── Apache-2.0-PaddleOCR.txt  # [201L]
│   │   ├── IPA-Font-License-v1.0-LXGWNeoXiHeiPlus.txt  # [121L]
│   │   ├── OFL-1.1-Inter.txt  # [93L]
│   │   └── OFL-1.1-JetBrainsMono.txt  # [93L]
│   ├── TREE_INDEX.md  # [582L] Nivo V2.1 仓库全景树图索引
│   └── 量子财务UI设计方案.md  # [2134L] 量子财务 (Quantum Finance) UI 重设计方案
├── memory/  # 项目演进与协作记忆记录（7 文件）
│   ├── daily/  # 每日开发与运维日志（1 文件）
│   │   └── daily-log.md  # [161L] 每日工作日志
│   ├── projects/  # 跨项目关联记录（2 文件）
│   │   ├── all-projects.md  # [26L] 所有项目汇总
│   │   └── a股风云.md  # [31L] A股风云
│   ├── 2026-05-11.md  # [53L] 2026-05-11 工作日志
│   ├── 2026-05-17.md  # [55L] 2026-05-17 工作日志
│   ├── portal.md  # [91L] Lucianus 统一门户
│   └── python-env.md  # [27L] Python 环境
├── migrations/  # Alembic 数据库 Schema 与索引迁移脚本（4 文件）
│   ├── versions/  # 版本化迁移脚本（0001~0003，含 23 项性能优化复合索引）（3 文件）
│   │   ├── 0001_customer_backend_p1_p2.py  # [100L] 客户门户与往来后端表结构迁移
│   │   ├── 0002_user_registration_and_sms.py  # [41L] 用户自助注册与短信验证码表迁移
│   │   └── 0003_perf_indexes.py  # [90L] 全库 23 项高频查询与防重唯一复合索引迁移
│   └── env.py  # [61L] Alembic 迁移环境入口（同时兼容官方 alembic CLI 与零依赖 scripts/migrate_db.py）
├── scripts/  # 运维与工程自动化脚本（数据库迁移、树图索引生成）（6 文件）
│   ├── generate_tree_index.py  # [470L] 本仓库文件树图索引自动生成脚本
│   ├── migrate_db.py  # [168L] SQLite 安全备份与 Alembic/索引升级执行脚本
│   ├── migrate_sqlite_to_pg.py  # [275L] SQLite 到 PostgreSQL 生产数据迁移与干跑校验工具。
│   ├── nivo_mcp_server.py  # [44L] Nivo V2.1 Finance MCP Server 独立命令行启动脚本（stdio JSON-RPC 2.0）。
│   ├── prod_readiness_drill.py  # [480L] Nivo V2.1 生产环境就绪全自动演练脚本。
│   └── seed_beta_tenants.py  # [280L] Nivo V2.1 种子内测批量开户与发卡密工具（默认安全演练，输出微信可直接转发的脱敏交接单）。
├── tests/  # 自动化单元、集成、安全、UI 与 Codex 回归测试套件（29 文件）
│   ├── __init__.py  # [0KB]
│   ├── conftest.py  # [48L] 测试共享 fixtures 和工具函数
│   ├── report.md  # [49L] 验证报告 — 2026-05-19 14:09:16
│   ├── run_all.py  # [210L] 一键运行所有验证 —— 生成验证报告
│   ├── test_accounting_audit_fixes.py  # [112L] Regression tests for bottom-up accounting logic and per-client UI state 
│   ├── test_ai_v2_upgrade.py  # [731L] Nivo V2.1 AI 板块全面升级（Phase 1 + Phase 2 + Phase 3）全链路集成测试套件。
│   ├── test_browser_ui.py  # [394L] 浏览器 UI 验证 —— 通过 browse 工具在真实浏览器中验证渲染效果
│   ├── test_chart_analysis.py  # [182L] 图表分析数据口径测试。
│   ├── test_codex_r2_remediation.py  # [1403L] Codex Round 1 独立审计全部 P0/P1/P2 缺陷闭环回归测试套件。
│   ├── test_cross_form_burnin.py  # [683L] End-to-end cross-form data connectivity & accounting burn-in stress test
│   ├── test_css_modules.py  # [256L] CSS 模块化验证 —— 验证样式隔离性
│   ├── test_customer_backend.py  # [532L] Nivo V2.1 客户系统后端（Phase 1）端到端测试：
│   ├── test_entitlement_and_group_cockpit.py  # [491L] Nivo V2.1 商业化套餐卡密权益体系、多公司集团总览驾驶舱与云部署内测包专项回归测试。
│   ├── test_finance_summaries.py  # [156L] 第二批财务模块的纯逻辑和数据库集成测试。
│   ├── test_form_logic_and_merges.py  # [177L] 表单逻辑校验与合并板块路由回归测试（独立临时 SQLite，绝不触碰生产库）
│   ├── test_human_logic_burnin.py  # [472L] Nivo V2.1 人为使用逻辑与后端进退状态机高强度烧机回归测试套件（HLB-BE-01 ~ HLB-BE-12）。
│   ├── test_invoice_service.py  # [212L] Invoice workflow unit tests that do not touch the project database.
│   ├── test_json_file.py  # [99L] JSON 文件读取工具测试 (app/utils/json_file.py)
│   ├── test_mobile_tablet_burnin.py  # [2088L] Nivo V2.1 移动端（手机+平板）全链路烧机压测套件。
│   ├── test_p1_p3_upgrade.py  # [584L] Nivo V2.1 P1 → P2 → P3 产品级升级全量后端测试套件。
│   ├── test_paddleocr_upgrade.py  # [381L] Nivo V2.1 PaddleOCR 离线中文 OCR 引擎与财务票据二维空间抽取全量测试套件。
│   ├── test_portal_phase2.py  # [630L] Nivo V2.1 Phase 2 外部客户自助门户端到端测试：
│   ├── test_precloud_launch_polish.py  # [737L] Nivo V2.1 上云临门一脚「6 项必补加固包」专项回归测试。
│   ├── test_production_hardening.py  # [556L] Nivo V2.1 生产级基础设施与安全加固测试（Items 6–9）：
│   ├── test_rbac_multiledger.py  # [526L] Nivo V2.1 完整分层权限体系与多账套 `user_ledgers` 专项回归测试套件。
│   ├── test_render.py  # [175L] 页面渲染验证 —— 所有页面能正常渲染不报错
│   ├── test_security_and_stress_v21.py  # [1037L] Nivo V2.1 上云前全维度安全渗透攻防与高并发竞态专项回归测试套件。
│   ├── test_security_p0_fixes.py  # [373L] Nivo V2.1 P0-P2 安全漏洞修复与防御回归测试套件
│   └── test_user_registration.py  # [351L] Nivo V2.1 用户注册体系全链路测试（方案 C：SaaS 企业多租户公开注册 + 方案 A：客户门户邀请码 & 自主申请审批 + 短信验证
├── .gitignore  # [97L] Git 忽略规则（隔离敏感配置、数据库、缓存与外部脚本）
├── AGENTS.md  # [503L] 多智能体协作规范与工具路由指引
├── alembic.ini  # [35L] Alembic 数据库迁移框架配置
├── app.py  # [550L] 应用主入口（NiceGUI + FastAPI 挂载、安全中间件、生命周期管理）
├── CLAUDE.md  # [503L] 工程架构约束与 AI 协作开发规范（主规范）
├── MEMORY.md  # [6L] 项目级核心记忆入口
├── README.md  # [79L] Nivo V2.1 项目总览、架构说明与快速启动指南
├── requirements.txt  # [19L] Python 运行依赖清单
└── start.bat  # [76L] Windows 一键启动脚本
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
| [docs/audit-reports/2026-12-02_Nivo_V2.1_Codex五轮独立复审与闭环修复报告.md](audit-reports/2026-12-02_Nivo_V2.1_Codex五轮独立复审与闭环修复报告.md) | 4.2 KB | Nivo V2.1 Codex 五轮独立复审与全闭环修复报告 |
| [docs/audit-reports/2026-12-02_Nivo_V2.1_Codex独立复核报告.md](audit-reports/2026-12-02_Nivo_V2.1_Codex独立复核报告.md) | 11.2 KB | Nivo V2.1 Codex 独立审计报告（BLOCK） |
| [docs/audit-reports/2026-12-02_Nivo_V2.1_P0-P2修复后全链路压测对比报告.md](audit-reports/2026-12-02_Nivo_V2.1_P0-P2修复后全链路压测对比报告.md) | 29.4 KB | Nivo V2.1（AI 财务系统）P0–P2 修复后复测与全链路压测对比报告 |
| [docs/audit-reports/2026-12-02_Nivo_V2.1_漏洞功能与全链路压测报告.md](audit-reports/2026-12-02_Nivo_V2.1_漏洞功能与全链路压测报告.md) | 36.3 KB | Nivo V2.1（AI 财务系统）安全漏洞审计 · 功能测试 · 全链路 HTTP/DB 性能与压力测试报告 |
| [docs/audit-reports/2026-12-03_Nivo_V2.1_Codex_Round6_最终签认通过报告.md](audit-reports/2026-12-03_Nivo_V2.1_Codex_Round6_最终签认通过报告.md) | 2.6 KB | Nivo V2.1 Codex Round 6 最终签认通过报告（VERDICT: PASS WITH NOTES） |
| [docs/audit-reports/2026-12-03_Nivo_V2.1_全量漏洞功能与全链路压测数据总档.md](audit-reports/2026-12-03_Nivo_V2.1_全量漏洞功能与全链路压测数据总档.md) | 22.7 KB | Nivo V2.1（AI 财务系统）全量漏洞测试、功能性测试与全链路压测数据总档 |
| [docs/audit-reports/brand_naming_and_trademark_dossier.md](audit-reports/brand_naming_and_trademark_dossier.md) | 7.1 KB | Nivo V2.1 商标风险检索操作指南、候选原创定名方案与更名工程评估档案 |
| [docs/audit-reports/codex_evidence/R1_cleanliness.json](audit-reports/codex_evidence/R1_cleanliness.json) | 1.1 KB | JSON 配置 / 实测证据数据 |
| [docs/audit-reports/codex_evidence/R1_Codex_audit.md](audit-reports/codex_evidence/R1_Codex_audit.md) | 14.4 KB | Nivo V2.1 独立质量与性能复核 |
| [docs/audit-reports/codex_evidence/R1_finance_edge.json](audit-reports/codex_evidence/R1_finance_edge.json) | 458 B | JSON 配置 / 实测证据数据 |
| [docs/audit-reports/codex_evidence/R1_full_entry.json](audit-reports/codex_evidence/R1_full_entry.json) | 203 B | JSON 配置 / 实测证据数据 |
| [docs/audit-reports/codex_evidence/R1_measurements.json](audit-reports/codex_evidence/R1_measurements.json) | 143.9 KB | JSON 配置 / 实测证据数据 |
| [docs/audit-reports/codex_evidence/R1_migrations.json](audit-reports/codex_evidence/R1_migrations.json) | 2.8 KB | JSON 配置 / 实测证据数据 |
| [docs/audit-reports/codex_evidence/R2_Codex_audit.md](audit-reports/codex_evidence/R2_Codex_audit.md) | 14.5 KB | Nivo V2.1 Codex Round 2 独立复审 |
| [docs/audit-reports/codex_evidence/R2_evidence.json](audit-reports/codex_evidence/R2_evidence.json) | 190.8 KB | JSON 配置 / 实测证据数据 |
| [docs/audit-reports/codex_evidence/R3_Codex_audit.md](audit-reports/codex_evidence/R3_Codex_audit.md) | 12.8 KB | Nivo V2.1 Codex Round 3 独立复审 |
| [docs/audit-reports/codex_evidence/R3_evidence.json](audit-reports/codex_evidence/R3_evidence.json) | 27.5 KB | JSON 配置 / 实测证据数据 |
| [docs/audit-reports/codex_evidence/R4_Codex_audit.md](audit-reports/codex_evidence/R4_Codex_audit.md) | 8.8 KB | Nivo V2.1 Codex Round 4 最终闭环复审 |
| [docs/audit-reports/codex_evidence/R4_evidence.json](audit-reports/codex_evidence/R4_evidence.json) | 13.7 KB | JSON 配置 / 实测证据数据 |
| [docs/audit-reports/codex_evidence/R5_Codex_audit.md](audit-reports/codex_evidence/R5_Codex_audit.md) | 7.4 KB | Nivo V2.1 · Codex Round 5 最终闭环复审 |
| [docs/audit-reports/codex_evidence/R5_evidence.json](audit-reports/codex_evidence/R5_evidence.json) | 17.7 KB | JSON 配置 / 实测证据数据 |
| [docs/audit-reports/codex_evidence/R6_Codex_audit.md](audit-reports/codex_evidence/R6_Codex_audit.md) | 8.1 KB | Nivo V2.1 · Codex Round 6 最终签认复审 |
| [docs/audit-reports/codex_evidence/R6_evidence.json](audit-reports/codex_evidence/R6_evidence.json) | 64.7 KB | JSON 配置 / 实测证据数据 |
| [docs/audit-reports/commercial_entitlement_group_cockpit_v21.md](audit-reports/commercial_entitlement_group_cockpit_v21.md) | 11.7 KB | Nivo V2.1 商业化套餐卡密权益体系、多公司集团总览驾驶舱与精简公网部署包验收报告 |
| [docs/audit-reports/full_v21_security_compat_stress_report.md](audit-reports/full_v21_security_compat_stress_report.md) | 18.2 KB | Nivo V2.1 上云前全维度安全攻防、多端适配与稳定性深度验证总报告 |
| [docs/audit-reports/functional_burnin_r2_closure_v21.md](audit-reports/functional_burnin_r2_closure_v21.md) | 10.0 KB | Nivo V2.1 再次全链路深度功能烧机与 6 项隐藏缺陷闭环验收报告（Round 2） |
| [docs/audit-reports/human_logic_burnin_closure_v21.md](audit-reports/human_logic_burnin_closure_v21.md) | 24.6 KB | Nivo V2.1 人为使用逻辑全功能进入/退出高强度烧机排查与闭环总报告 |
| [docs/audit-reports/nivo_ai_v2_paddleocr_upgrade.md](audit-reports/nivo_ai_v2_paddleocr_upgrade.md) | 12.0 KB | Nivo V2.1 AI 板块全面升级与 PaddleOCR 深度融合落地报告（Phase 1–3） |
| [docs/audit-reports/nivo_v21_prelaunch_compliance_audit.md](audit-reports/nivo_v21_prelaunch_compliance_audit.md) | 16.2 KB | Nivo V2.1 上线前代码清理、字体物理隔离、路由盘点与商标/LOGO 合规终审报告 |
| [docs/audit-reports/paddleocr_integration_notes.md](audit-reports/paddleocr_integration_notes.md) | 8.8 KB | Nivo V2.1 离线中文 OCR 集成研读与实测报告（PaddleOCR Integration Notes） |
| [docs/audit-reports/precloud_6item_polish_v21.md](audit-reports/precloud_6item_polish_v21.md) | 10.4 KB | Nivo V2.1 上云临门一脚「6 项必补加固包」全链路交付与三端烧机验收报告 |
| [docs/audit-reports/prelaunch_6item_final_audit_v21.md](audit-reports/prelaunch_6item_final_audit_v21.md) | 23.8 KB | Nivo V2.1 上线前六项清场终检与合规总报告（基于 HEAD `0615483` 全仓实扫） |
| [docs/audit-reports/rbac_multiledger_v21.md](audit-reports/rbac_multiledger_v21.md) | 20.0 KB | Nivo V2.1 分层权限体系（RBAC）与多账套 `user_ledgers` 升级归档总报告 |
| [docs/deploy/cloud_beta_launch_playbook.md](deploy/cloud_beta_launch_playbook.md) | 7.3 KB | Nivo V2.1 精简公网云部署指南（Ubuntu/Debian 2C2G）与 2 周种子内测手册 |
| [docs/deploy/PRODUCTION_DRILL_REPORT.md](deploy/PRODUCTION_DRILL_REPORT.md) | 3.9 KB | Nivo V2.1 生产环境就绪演练报告（Production Readiness Drill Report） |
| [docs/design/nivo_customer_backend_blueprint.md](design/nivo_customer_backend_blueprint.md) | 11.4 KB | Nivo V5.1 客户系统后端设计蓝图（一期 + 二期） |
| [docs/integrations/nivo_mcp_server.md](integrations/nivo_mcp_server.md) | 4.1 KB | Nivo V2.1 Finance MCP Server 集成指南 |
| [docs/licenses/Apache-2.0-PaddleOCR.txt](licenses/Apache-2.0-PaddleOCR.txt) | 11.3 KB | 项目文档/审计证据 |
| [docs/licenses/IPA-Font-License-v1.0-LXGWNeoXiHeiPlus.txt](licenses/IPA-Font-License-v1.0-LXGWNeoXiHeiPlus.txt) | 20.2 KB | 项目文档/审计证据 |
| [docs/licenses/OFL-1.1-Inter.txt](licenses/OFL-1.1-Inter.txt) | 4.3 KB | 项目文档/审计证据 |
| [docs/licenses/OFL-1.1-JetBrainsMono.txt](licenses/OFL-1.1-JetBrainsMono.txt) | 4.3 KB | 项目文档/审计证据 |
| [docs/TREE_INDEX.md](TREE_INDEX.md) | 58.2 KB | Nivo V2.1 仓库全景树图索引 |
| [docs/量子财务UI设计方案.md](量子财务UI设计方案.md) | 60.6 KB | 量子财务 (Quantum Finance) UI 重设计方案 |

---

## 六、自动化测试套件清单（`tests/`）

| 测试文件 | 行数 | 覆盖范围 |
| :--- | ---: | :--- |
| [`tests/__init__.py`](../tests/__init__.py) | 0 |  |
| [`tests/conftest.py`](../tests/conftest.py) | 48 | 测试共享 fixtures 和工具函数 |
| [`tests/run_all.py`](../tests/run_all.py) | 210 | 一键运行所有验证 —— 生成验证报告 |
| [`tests/test_accounting_audit_fixes.py`](../tests/test_accounting_audit_fixes.py) | 112 | Regression tests for bottom-up accounting logic and per-client UI state  |
| [`tests/test_ai_v2_upgrade.py`](../tests/test_ai_v2_upgrade.py) | 731 | Nivo V2.1 AI 板块全面升级（Phase 1 + Phase 2 + Phase 3）全链路集成测试套件。 |
| [`tests/test_browser_ui.py`](../tests/test_browser_ui.py) | 394 | 浏览器 UI 验证 —— 通过 browse 工具在真实浏览器中验证渲染效果 |
| [`tests/test_chart_analysis.py`](../tests/test_chart_analysis.py) | 182 | 图表分析数据口径测试。 |
| [`tests/test_codex_r2_remediation.py`](../tests/test_codex_r2_remediation.py) | 1403 | Codex Round 1 独立审计全部 P0/P1/P2 缺陷闭环回归测试套件。 |
| [`tests/test_cross_form_burnin.py`](../tests/test_cross_form_burnin.py) | 683 | End-to-end cross-form data connectivity & accounting burn-in stress test |
| [`tests/test_css_modules.py`](../tests/test_css_modules.py) | 256 | CSS 模块化验证 —— 验证样式隔离性 |
| [`tests/test_customer_backend.py`](../tests/test_customer_backend.py) | 532 | Nivo V2.1 客户系统后端（Phase 1）端到端测试： |
| [`tests/test_entitlement_and_group_cockpit.py`](../tests/test_entitlement_and_group_cockpit.py) | 491 | Nivo V2.1 商业化套餐卡密权益体系、多公司集团总览驾驶舱与云部署内测包专项回归测试。 |
| [`tests/test_finance_summaries.py`](../tests/test_finance_summaries.py) | 156 | 第二批财务模块的纯逻辑和数据库集成测试。 |
| [`tests/test_form_logic_and_merges.py`](../tests/test_form_logic_and_merges.py) | 177 | 表单逻辑校验与合并板块路由回归测试（独立临时 SQLite，绝不触碰生产库） |
| [`tests/test_human_logic_burnin.py`](../tests/test_human_logic_burnin.py) | 472 | Nivo V2.1 人为使用逻辑与后端进退状态机高强度烧机回归测试套件（HLB-BE-01 ~ HLB-BE-12）。 |
| [`tests/test_invoice_service.py`](../tests/test_invoice_service.py) | 212 | Invoice workflow unit tests that do not touch the project database. |
| [`tests/test_json_file.py`](../tests/test_json_file.py) | 99 | JSON 文件读取工具测试 (app/utils/json_file.py) |
| [`tests/test_mobile_tablet_burnin.py`](../tests/test_mobile_tablet_burnin.py) | 2088 | Nivo V2.1 移动端（手机+平板）全链路烧机压测套件。 |
| [`tests/test_p1_p3_upgrade.py`](../tests/test_p1_p3_upgrade.py) | 584 | Nivo V2.1 P1 → P2 → P3 产品级升级全量后端测试套件。 |
| [`tests/test_paddleocr_upgrade.py`](../tests/test_paddleocr_upgrade.py) | 381 | Nivo V2.1 PaddleOCR 离线中文 OCR 引擎与财务票据二维空间抽取全量测试套件。 |
| [`tests/test_portal_phase2.py`](../tests/test_portal_phase2.py) | 630 | Nivo V2.1 Phase 2 外部客户自助门户端到端测试： |
| [`tests/test_precloud_launch_polish.py`](../tests/test_precloud_launch_polish.py) | 737 | Nivo V2.1 上云临门一脚「6 项必补加固包」专项回归测试。 |
| [`tests/test_production_hardening.py`](../tests/test_production_hardening.py) | 556 | Nivo V2.1 生产级基础设施与安全加固测试（Items 6–9）： |
| [`tests/test_rbac_multiledger.py`](../tests/test_rbac_multiledger.py) | 526 | Nivo V2.1 完整分层权限体系与多账套 `user_ledgers` 专项回归测试套件。 |
| [`tests/test_render.py`](../tests/test_render.py) | 175 | 页面渲染验证 —— 所有页面能正常渲染不报错 |
| [`tests/test_security_and_stress_v21.py`](../tests/test_security_and_stress_v21.py) | 1037 | Nivo V2.1 上云前全维度安全渗透攻防与高并发竞态专项回归测试套件。 |
| [`tests/test_security_p0_fixes.py`](../tests/test_security_p0_fixes.py) | 373 | Nivo V2.1 P0-P2 安全漏洞修复与防御回归测试套件 |
| [`tests/test_user_registration.py`](../tests/test_user_registration.py) | 351 | Nivo V2.1 用户注册体系全链路测试（方案 C：SaaS 企业多租户公开注册 + 方案 A：客户门户邀请码 & 自主申请审批 + 短信验证 |

---

## 七、运行态与隔离说明（不纳入 Git 版本控制）

- **实时数据库与备份**：`finance_v2.db`（WAL 模式）、`data/backups/finance_v2_pre_r6_migration_20261203.db`、`app/backups/`
- **敏感配置**：`.env`、`.nivo_secret`、`.claude/settings.local.json`
- **本地依赖与缓存**：`.pip-packages/`、`node_modules/`、`__pycache__/`、`.pytest_cache/`
- **Obsidian 双向镜像归档**：`E:\Tara's wiki\wiki\projects\Nivo财务系统\index.md`（已与 9090 门户统一知识中心实时联动）
- **已剥离的非 Nivo 历史杂项归档**：原根目录 114 个无关调试脚本与 `.NET DLL` 已安全归档至 `E:\ClaudeCode\_archive_non_nivo_scratch\`
