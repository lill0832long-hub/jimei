# Nivo V2.1 上线前六项清场终检与合规总报告（基于 HEAD `0615483` 全仓实扫）

> **审计基准提交**：`0615483`（含 P1–P3、PaddleOCR v1 离线识票、AI 板块 Phase 1–3 与 Nivo Finance MCP Server 全量最新代码）  
> **目标仓库与分支**：`E:\ClaudeCode\my-project`（分支 `feature/quantum-ui` / `master` 同步）  
> **审计覆盖六大红线**：① 全仓前端死代码/样式/脚本清理；② 全站字体免费可商用核验与上游许可归档；③ 前端 `app/static/fonts/` 零冗余字体 1:1 映射；④ 后端全量 HTTP/SPA/MCP 路由核查（0 僵尸端点）；⑤ 全仓前端 + 后端 + ORM + 数据库 + 迁移 + 小工具 **100.0% 中文注释/docstring**；⑥ 产品名称 `"Nivo"` 与 SVG LOGO 商标/知识产权侵权风险评估（保留原名与原 LOGO 供人工法务/商业决策拍板）。  
> **零污染红线**：全程隔离 `%TEMP%` 测试库，生产库 `E:\ClaudeCode\my-project\finance_v2.db` 保持 **`7,692,288 B`** / SHA-256 `82384C91B5C2E5A816CE06556A1FAD2729883976ADD92CC443682AB48247816B` 零改动。

---

## 一、六项清场终检核心结论总览

| 序号 | 检查项 | 实扫与清场核心结果 | 达标结论 |
| :---: | :--- | :--- | :---: |
| **1** | **前端无效代码、样式与脚本清理** | 清理 `app/components/`、`app/pages/`、`app/static/script.js` 及 9 份 CSS 共 **-514 行死码**（含 15 个死函数、8 个死状态属性、1 死常量、13 不可达图标键、8 处死 JS 导出/方法、17 组死/重复 CSS 选择器、**57 个死 CSS 自定义令牌**）；全局 `!important` 降至 **`646 / 735`**，`test_css_modules` **`43/1/0`**，`script.js` 100% 纯 ES5、`console.* = 0` | **PASS** |
| **2** | **全站字体免费可商用核实** | 全仓 **0 外部 CDN 字体链接**、**0 商业版权字体**、`Plus Jakarta Sans` 已彻底清零（0 文件 / 0 引用）；在用 3 款开源字库（Inter、JetBrains Mono、霞鹜新晰黑 Plus v1.309）均免费可商用，已在 `docs/licenses/` 齐全归档全部 **4 份上游许可原文**（含 PaddleOCR Apache-2.0） | **PASS** |
| **3** | **前端零多余字体残留** | `app/static/fonts/` 精确仅存 **8 枚 Latin WOFF2（`318,752 B / 311.3 KB`）**，与 `fonts.css` 8 条 `@font-face` 严格 **1:1 匹配**（0 孤儿文件、0 孤儿 `@font-face`）；9 MB 后端 PDF 专用字库物理隔离在 `app/assets/fonts/`，不经 `/static/` 暴露 | **PASS** |
| **4** | **后端未用路由接口全量核查** | 源码全扫 + 运行时 FastAPI OpenAPI 实测：**58 条 HTTP 路由（56 REST 操作 / 48 OpenAPI 路径 + 2 UI 页面）+ 1 `/static` 挂载 + 36/36 SPA 页面 + 7 项 MCP 工具**，`0` 僵尸路由、`0` 重复端点；同步清理后端 1 处死辅助函数、1 处 BOM 与 81 处未用 `import` | **PASS** |
| **5** | **全项目前端 + 后端 + 小工具 100% 中文备注** | 全仓 **175 / 175 份生产 Python 文件**（后端/ORM/库/迁移/小工具 `130` + 业务页 `41` + 组件 `4`）实现 **模块级 `175/175 (100%)`** 与 **类/函数/方法/嵌套函数 `1,840/1,840 (100%, missing_zh = 0)`**；`script.js` **`70 / 70 (100%)`** 命名函数/导出全具中文注释 | **PASS** |
| **6** | **产品名称 `"Nivo"` 与 LOGO 侵权风险评估** | 商标检索结论：**`"Nivo"` 名称为中—高商标冲突风险**（公开发行/出海前须经 CNIPA 官方近似检索或更名）；`finance-logo.svg` 等 7 枚 SVG **代码著作权低风险**（100% 原创纯几何矢量），但单字母红底 `N` 图形商标显著性偏弱且视觉近似奈拉符号 `₦`；**本次未擅自更名或改图，完整风险矩阵交用户拍板** | **已出具完整决策依据** |

---

## 二、第 1 项：前端无效代码、样式表与脚本清场明细

### 1. 前端组件与脚本清场（`@shell-adapter`，`10 files changed, +27 / -446`）
- **`app/components/*.py`（4 文件，`py_compile 4/4`，`unused_imports = 0`，`print() = 0`）**：
  - `state.py`：清理全仓 0 引用死常量 `ERROR_MESSAGES` 与 8 个死状态属性（`sidebar_content`、`onboarding_step`、`_header_css_added`、`dismissed_tips`、`show_shortcut_help`、`recent_pages`、`_navigate_timer`、`_loading_dialog`）；
  - `ui_components.py` + `__init__.py`：移除 7 个 0 引用死组件函数（`DataTable`、`MoneyCell`、`FormSection`、`PageHeader`、`TimelineItem`、`LoadingSpinner`、`ConfirmDialog`，`-138` 行）并同步精简包导出；
  - `ui_helpers.py`：移除 7 个 0 引用死函数（`get_table_classes`、`get_table_header_classes`、`show_field_error`、`show_modal_error`、`drill_down_to_account`、`show_loading`、`hide_loading`）及 `_ITEM_SVGS` 中 13 枚已合并旧页面不可达图标键值（`-70` 行）。
- **`app/static/script.js`（`1,601` 行 / `71,079 B`，`node --check` 通过，100% 纯 ES5，`console.* = 0`）**：
  - 移除未使用的 `_syncMobileStickyBarFlag()`（含 `syncStickyBar` 导出与 4 处空转 DOM 查询）、`window.v5init`、`window.navigateTo` 及 `window.sidebarCtrl` 上 5 个 0 调用方法（`syncCapsule`、`toggleGroup`、`openGroup`、`setWidth`、`getOrder`）。
- **5 份壳层 CSS（`tokens` / `base` / `header` / `sidebar` / `responsive.css`）**：
  - `tokens.css`：移除 **57 个全仓零引用死自定义变量**，保留全部 85 个活跃令牌 + 7 个 Quasar 运行时主题覆写变量（`--q-*`）共 **92 个活跃令牌**；全仓 12 份 CSS 未定义变量 `= 0`；
  - `base.css`：清除 5 个 0 引用死选择器（`.page-title`、`.card-title`、`.section-header-title`、`.reports-toolbar__title`、`.kpi-value`），净减 `9` 处 `!important`；
  - `header.css`：合并 3 组重复顶层选择器（`.header-left`、`.header-center`、`.header-right`）；
  - `sidebar.css`：实扫确认 `73` 个自定义类 `orphan_classes = 0`；
  - `responsive.css`：清除 8 个 0 引用死选择器/规则块（`.mobile-card-flow`、`.mobile-flow-card`、`.mobile-sticky-action-bar`、`.is-fixed-bottom`、`.has-mobile-sticky-bar`、`.ai-doc-capsule`、`.ai-citation-chips`、`.ai-quick-bar`）并合并 2 块相邻重复 `body .q-card`；保持 `<=1199px` 模糊 `backdrop-filter = 0`、`vh/dvh = 8/8` 配对、移动端输入框 `>=16px`。

### 2. 41 个前端页面与 4 份业务 CSS 清场（`@pages-adapter`，`10 files changed, +10 / -68`）
- **41 份 `app/pages/*.py`**：
  - `app/pages/fixed_assets.py`：删除 `render_fixed_assets` 内从未调用的嵌套死函数 `_refresh()`（`-6` 行）；
  - `app/pages/charts.py`：删除内联 `<style>` 中无引用的 `.chart-kpi-sub` 与整段 `.chart-grid-3` 死规则（`-38` 行）；
  - 全量 41 页复扫确认：未使用 `import = 0`、未引用模块级死函数/常量 `= 0`、调试 `print()` / `TODO` / `FIXME` / `console.log` `= 0`、原始 `except` 泄露 `= 0`。
- **4 份业务 CSS（`journal` / `dashboard` / `components` / `reports.css`）**：
  - `journal.css`：移除 0 引用 `.vc-action-btn`，净减 `1` 处 `!important`；
  - `dashboard.css`：移除 0 引用 `.kpi-card .kpi-value`（`-3` 行），合并 2 组重复顶层选择器（`.chart-tab-panel`、`.chart-tabs .q-tab`）；
  - `components.css`：合并 2 组重复 `.panel-grid-* > .q-card`（`-13` 行）；
  - `reports.css`：实扫 67 个自定义类 `0` 僵尸、`0` 重复选择器。
- **CSS 红线总验**：`tests/test_css_modules.py` **`43 passed, 1 skipped, 0 failed`**，全仓 `!important` 由 `656` 进一步降至 **`646 / 735`**（安全余量 `89`）。

---

## 三、第 2 & 3 项：全站字体免费可商用核验与零冗余字体清单

### 1. 合规红线与上游许可归档（`docs/licenses/` 共 4 份许可原文）
- **外部 CDN 字体链接**：`app/` + `app.py` 实扫 `fonts.googleapis.com` / `fonts.gstatic.com` / `jsdelivr` / `unpkg` / `cdnjs` / `typekit` = **`0`**；
- **商业版权字体**：`0` 文件、`0` 实际配置引用；历史上已弃用的 `Plus Jakarta Sans` 确认 **`0` 文件、`0` 引用**；
- **`docs/licenses/` 随仓许可全文（4 / 4 齐全）**：
  1. [`docs/licenses/OFL-1.1-Inter.txt`](../licenses/OFL-1.1-Inter.txt)（`4,377 B`，**SIL Open Font License 1.1**，免费可商用）
  2. [`docs/licenses/OFL-1.1-JetBrainsMono.txt`](../licenses/OFL-1.1-JetBrainsMono.txt)（`4,399 B`，**SIL Open Font License 1.1**，免费可商用）
  3. [`docs/licenses/IPA-Font-License-v1.0-LXGWNeoXiHeiPlus.txt`](../licenses/IPA-Font-License-v1.0-LXGWNeoXiHeiPlus.txt)（`20,734 B`，**IPA Font License v1.0**，免费可商用，第 2.5 条明示 PDF 子集嵌入无再分发义务）
  4. [`docs/licenses/Apache-2.0-PaddleOCR.txt`](../licenses/Apache-2.0-PaddleOCR.txt)（**Apache License 2.0**，离线 OCR 算法与 PP-OCRv4 ONNX 模型合规留存）

### 2. 前端 `app/static/fonts/` 精准字体清单（8 枚 WOFF2，318,752 B / 311.3 KB，1:1 零冗余）

| 文件名 | 字体族 | 字重 | 体积 | 许可协议 | `fonts.css` `@font-face` | 前端实测引用点 |
| :--- | :--- | :---: | ---: | :--- | :---: | :--- |
| `inter-400-latin.woff2` | Inter | 400 | 48,256 B | SIL OFL 1.1 | `L12–19` | `tokens.css --font-stack` → `base.css:7` (`body`)、`portal.py:191` |
| `inter-500-latin.woff2` | Inter | 500 | 48,256 B | SIL OFL 1.1 | `L21–28` | `base.css` (`.q-btn`)、`header.css` (`.header-role`)、`components.css` (`.ai-citation-chip`)、32 处 `font-medium` |
| `inter-600-latin.woff2` | Inter | 600 | 48,256 B | SIL OFL 1.1 | `L30–37` | `sidebar.css` / `header.css` / `dashboard.css`（51 处 `600` + 85 处 `font-semibold`） |
| `inter-700-latin.woff2` | Inter | 700 | 48,256 B | SIL OFL 1.1 | `L39–46` | `tokens.css --font-display` → `base.css:114` 标题层级、`header.css:100`（67 处 `700` + 152 处 `font-bold`） |
| `jetbrains-mono-400-latin.woff2` | JetBrains Mono | 400 | 31,432 B | SIL OFL 1.1 | `L48–55` | `tokens.css --font-mono` → `base.css` (`.tabular-nums`)、`journal.css` (`.vctd-seq`/`.vctd-num`)、`reports.css` |
| `jetbrains-mono-500-latin.woff2` | JetBrains Mono | 500 | 31,432 B | SIL OFL 1.1 | `L57–64` | `dashboard.css` (`.fin-money__sym`/`.fin-money__dec`)、`dashboard.py` / `bank_reconciliation.py` / `fixed_assets.py` / `ai_assistant.py` |
| `jetbrains-mono-600-latin.woff2` | JetBrains Mono | 600 | 31,432 B | SIL OFL 1.1 | `L66–73` | `base.css` (`.kpi-trend`)、`dashboard.css` (`.kpi-hero-trend`/`.kpi-ticker-delta`)、`header.css`、`.sidebar-flyout-count` |
| `jetbrains-mono-700-latin.woff2` | JetBrains Mono | 700 | 31,432 B | SIL OFL 1.1 | `L75–82` | `header.css` (`.header-version`/`.header-year-select`)、`dashboard.css` (`.kpi-mini-value`)、`journal.css`、`portal.py:152` |

- **后端 PDF 专用字库（物理隔离、不经 `/static/` 暴露）**：`app/assets/fonts/LXGWNeoXiHeiPlus.ttf`（`9,029,950 B`，IPA Font License v1.0），仅供 `app/utils/pdf.py` ReportLab PDF 子集嵌入（覆盖凭证套打、总账/明细账装订及三大财务报表 PDF 导出）。

---

## 四、第 4 项：后端全量路由核查与死码清理（0 僵尸路由 / 0 重复端点）

### 1. 本轮清理路由明细
- **新增待清理僵尸路由**：**`0` 条**（历史开发期 `/api/v1/annotations/*` 2 条与废弃 `/api/v3/*` 15 条均已于前期彻底移除；本次基于 `0615483` 运行时实例化 `FastAPI()` + `app.routes.register_routes(fa)` 实测确认 `OPENAPI_PATHS = 48`、`OPENAPI_OPS = 56`、`DUPLICATE_METHOD_PATHS = 0`，`app.py` 36 项 `register_page` SPA 页面 `UNREFERENCED_SPA_KEYS = 0`）。
- **本轮同步清理后端死代码与规范问题（`@backend-perf`，`74 files changed, +90 / -83`）**：
  - 删除 `app/repository/cash_flow_repository.py` 中已被 `_compute_merged_cf_buckets` 替代的 0 调用僵尸函数 `_aggregate_explicit_cf`（`-19` 行）；
  - 清除 `database/connection.py` 首部残留 UTF-8 BOM（`U+FEFF`）；
  - 清理跨 `app/api_v1.py`、`app/config.py`、`app/models/{budget,ledger,user,voucher}.py`、14 份 `app/repository/*.py`、4 份 `app/services/*.py`、20 份 `database/*.py` 与 `scripts/prod_readiness_drill.py` 合计 **81 处真实未用 `import`**（完整保留 `app/services/_cache.py` `__all__` 公共重导出与 `scripts/migrate_sqlite_to_pg.py` `# noqa: F401` 元数据注册导入）。

### 2. 全量保留路由与调用方核对表（58 HTTP + 1 静态挂载 + 36 SPA + 7 MCP）

| 分组与定义文件 | 数量 | 路由 / 工具清单 | 调用方与验证来源 |
| :--- | :---: | :--- | :--- |
| **静态挂载与 UI 主入口**<br>（`app.py`） | 1 + 2<br>（含 36 SPA） | `mount /static` → `app/static`<br>`@ui.page("/")`（含 36 项 `register_page` 工作台路由）<br>`@ui.page("/portal")`（302 跳转 `/?invite=`） | 前端全量静态资源、`deploy/nginx.conf`、`deploy/Caddyfile`、全量页面与烧机测试（`36/36` SPA 键值均被引用） |
| **标准 REST API v1**<br>（`app/api_v1.py`） | **20 操作** | **认证（5）**：`POST /api/v1/auth/{login,exchange-cookie,refresh,logout}`、`GET /api/v1/auth/me`<br>**往来主档（5）**：`GET/POST /api/v1/counterparties`、`GET/PUT/DELETE /api/v1/counterparties/{cp_id}`<br>**应收应付（9）**：`GET/POST /api/v1/arap/bills`、`GET /api/v1/arap/bills/{bill_id}`、`POST /api/v1/arap/bills/{bill_id}/{confirm,settle,void,visibility}`、`GET /api/v1/arap/aging`、`GET /api/v1/arap/statement/{cp_id}`<br>**发票（1）**：`POST /api/v1/invoices` | `app/pages/auth.py`（`exchange-cookie` / `logout`）、`app/models/idempotency.py`、`test_customer_backend`、`test_portal_phase2`、`test_security_p0_fixes`、`test_production_hardening`、`test_codex_r2_remediation` |
| **客户自助门户 API v1**<br>（`app/api_portal.py`） | **26 操作** | **门户认证（3）**：`POST /api/v1/portal/auth/{login,logout,change-password}`（`logout` 为成对 JWT 吊销与清 Cookie 安全必留接口）<br>**票据协同（5）**：`GET/POST /api/v1/portal/documents`、`GET /documents/{doc_id}/download`、`POST /documents/{doc_id}/{review,convert}`<br>**工单与附件（7）**：`GET/POST /api/v1/portal/tickets`、`GET /tickets/{ticket_id}`、`POST /tickets/{ticket_id}/{messages,status,messages/upload}`、`GET /messages/{message_id}/attachment`<br>**总览/账单/对账/账号/通知/催款（11）**：`summary`、`bills*`、`statement*`、`accounts*`、`notifications`、`dunning/{counterparty_id}` | `app/pages/portal.py`、`app/pages/counterparties.py`、`app/routes.py`（`_BodySizeLimitMiddleware` 413 体积限流）、`test_portal_phase2`、`test_production_hardening`、`test_codex_r2_remediation`、`test_user_registration` |
| **注册与双云短信 API v1**<br>（`app/api_registration.py`） | **10 操作** | `POST /api/v1/auth/{sms/send,register}`、`GET /api/v1/portal/invites/verify/{code}`、`POST /api/v1/portal/auth/{register-invite,apply}`、`GET/POST /api/v1/portal/invites`、`POST /api/v1/portal/invites/{invite_id}/revoke`、`GET /api/v1/portal/registrations`、`POST /api/v1/portal/registrations/{request_id}/review` | `test_user_registration`、`test_security_p0_fixes`、`test_codex_r2_remediation` |
| **Nivo Finance MCP Server**<br>（`app/mcp_server.py`） | **7 工具** | **默认只读（6）**：`nivo_ocr_parse_document`、`nivo_query_financial_summary`、`nivo_query_reports`、`nivo_analyze_financial_risks`、`nivo_search_knowledge`、`nivo_recommend_voucher_accounts`<br>**受控草稿写（1，默认关闭）**：`nivo_create_draft_voucher`（仅 `NIVO_MCP_ALLOW_DRAFT_WRITE=1` 开放，强制 `draft` + 结账硬锁） | `scripts/nivo_mcp_server.py`、Claude Desktop / Cursor / Antigravity、`tests/test_ai_v2_upgrade.py` 真实子进程往返实测 |

---

## 五、第 5 项：全仓前端 + 后端 + 小工具 100% 中文备注实测统计

经严格无 BOM UTF-8 AST 全量递归扫描（覆盖全部模块头、类定义、顶层函数、方法、静态/类方法及命名嵌套内部函数）：

| 源码域 | 文件数 | 模块级中文 docstring | 类 / 函数 / 方法 / 嵌套函数中文 docstring | 缺失数 (`missing_zh`) | 备注 |
| :--- | ---: | ---: | ---: | :---: | :--- |
| **后端应用、API、ORM 模型、仓储、服务、工具、底层库、迁移与小工具**<br>（`app.py`、`app/*.py`、`app/{models,repository,services,utils}/*`、`database/*`、`migrations/*`、`scripts/*`） | **130** | **130 / 130 (100.0%)** | **1,306 / 1,306 (100.0%)** | **0** | 本轮补齐 `app/__init__.py`、`mixins.py`、`base.py`、`schema_upgrade.py`、35 个 ORM 类与 7 个迁移函数中文注释；`UNUSED_IMPORTS = 0` |
| **前端业务页面**<br>（`app/pages/*.py`） | **41** | **41 / 41 (100.0%)** | **443 / 443 (100.0%)** | **0** | 本轮补齐 5 份页面模块头中文注释，全部 `>= 3` 汉字 |
| **前端壳层组件**<br>（`app/components/*.py`） | **4** | **4 / 4 (100.0%)** | **91 / 91 (100.0%)** | **0** | 全部公共组件与状态辅助函数 100% 覆盖 |
| **全仓 Python 生产源码总计** | **175** | **175 / 175 (100.0%)** | **1,840 / 1,840 (100.0%)** | **0** | **`py_compile` 175 / 175 全绿，无 BOM UTF-8** |
| **前端核心脚本**<br>（`app/static/script.js`） | **1** | 头部架构总览注释 | **70 / 70 (100.0%)** 命名函数/方法/全局导出 | **0** | `node --check` 通过，100% 纯 ES5 |

---

## 六、第 6 项：产品名称 `"Nivo"` 与 LOGO 商标及知识产权侵权风险评估（保留现状供用户拍板）

> **声明**：本节为基于 `0615483` 全仓源码实扫与公开信息检索形成的专业工程/合规风险初评，**不构成正式法律意见书**；本次清场**未擅自更改 `"Nivo"` 名称或替换 LOGO 图形**，全部事实与备选方案保留供用户决策。

### 1. 产品名称 `"Nivo"` 商标与同业冲突风险矩阵（综合评级：**中—高风险，公开发行/出海前须人工法务放行或更名**）

| 在先主体 / 商标 | 地区 / 公开来源 | 核心业务与重叠商品/服务类别 | 冲突风险级别 |
| :--- | :--- | :--- | :---: |
| **Nivo Solutions Ltd**（`nivohub.ai`） | 英国 | 金融合规通信、KYC 身份核验与 AI 信贷工作流 B2B SaaS（第 9 / 36 / 42 类） | **高** |
| **Nivo1 LLC / NivoIQ**（`nivo1.com`） | 美国 | 企业 AP 应付账款与发票自动化 ERP Fintech SaaS（第 9 / 35 / 42 类） | **高** |
| **Nivo Business**（`nivo.finance`） | 国际 | 企业财务/资金管理与在线商业金融平台（第 36 / 42 类，与本项目财税/对账高度近似） | **高** |
| **Mediaocean LLC（`NIVO`）** | 美国（USPTO 第 42 类） | **Agentic AI SaaS（`NIVO`）**，与本版本新增 AI 财务副驾驶 & MCP Server 直接同属第 42 类 AI SaaS | **高（海外/出海）** |
| **Nivo Finance**（`nivofinance.xyz`） | 国际 | 创业企业财务分析与 CFO 服务（第 35 / 36 / 42 类） | **中—高** |
| **Spectra Geospatial / Nikon-Trimble（`Nivo`）** | 国际（第 9 类） | 精密测绘硬件与嵌入式软件（第 9 类跨子类近似风险） | **中** |
| **NVivo（Lumivero / QSR）** | 国际 / 中国注册（第 9 / 42 类） | 知名数据分析软件，`Nivo` 与 `NVivo` 仅差一字母，第 9 / 42 类近似驳回风险 | **中** |
| **nivo**（`nivo.rocks`）/ **Softrip LLC** | 开源社区 / 美国 | 知名开源数据可视化图表库 / 旅游 SaaS（第 9 / 42 类） | **中** |

- **中国大陆公开发行前置硬门禁**：公开网页检索不可替代官方检索；若计划以 `"Nivo"` 对外商用、签约销售或上架应用商店，必须在 **国家知识产权局商标局（CNIPA，`https://sbj.cnipa.gov.cn/`）** 完成 **第 9 类（0901 计算机软件）、第 35 类（3507 会计/财务审计、3502 商业管理）、第 36 类（3602 金融财务服务）、第 42 类（4220 SaaS 云计算）** 近似检索并由专业知识产权律师出具放行意见。
- **零冲突备选方案**：若希望彻底规避商标冲突与未来更名成本，可直接选用 [`docs/audit-reports/brand_naming_and_trademark_dossier.md`](brand_naming_and_trademark_dossier.md) 已论证的 5 组原创中文/双语财税品牌名（如 **`厘衡财税 / Liheng`**）。

### 2. `0615483` 全仓 `"Nivo"` 品牌露出点实扫清单（含 AI v2 / MCP 新增点位）
- **第三方竞品/历史品牌残留**（`瑞银|UBS|柠檬云|Nivo1|nivohub|nivofinance|nivo.rocks`）：核心源码实测 **`0`**；
- **单一品牌配置源**：`app/version.py:3`（`BRAND_NAME = "Nivo"`）；
- **前端硬编码可见文案（共 16 处，如未来更名仅需同步更新此处与 `app/version.py`）**：
  - `app/pages/ai_assistant.py:635`（`0615483` 新增：`"Nivo AI 财务副驾驶已就绪"`）
  - `app/pages/auth.py:32,50`（含 `"NIVO FINANCE TERMINAL"`）
  - `app/components/ui_helpers.py:1026,1337`（`alt="Nivo"`）
  - `app/pages/counterparties.py`（8 处）
  - `app/pages/settings.py:457`（1 处）
  - `app/pages/setup_wizard.py:63,288`（2 处）
- **对外协议 / 服务标识（`0615483` 新增）**：
  - `app/mcp_server.py:43`（`SERVER_NAME = "nivo-finance-mcp"` 及 7 个 `nivo_*` MCP 工具名）
  - `app/services/ai_copilot_service.py:364`（`"Nivo-Finance-Router-v2"`）
- **内部技术标识符**：`NIVO_*` 环境变量、Cookie 名、CSS/JS 命名空间共 214 处（属于内部工程前缀，商业更名时无需强行重构）。

### 3. `app/static/icons/finance-logo.svg` 与全套 7 枚 SVG 原创性及侵权风险评估
- **代码与著作权层面（低风险 / 100% 矢量纯净）**：
  - `app/static/icons/finance-logo.svg`（`1,164 B`、18 行，始创于本仓提交 `9f603b2`）仅由 **6 个原创纯几何基元**构成（`#D91436 → #960920` 圆角红方底 + 顶部微高光 + `0.46` 透明横向微杠 + 白色几何折线 `N` + 两枚端点圆点）；
  - 全套 `7 / 7` 枚 `app/static/icons/*.svg` 实扫确认：**0 `<image>`、0 `<text>`、0 外链资源、0 版权字体路径、0 抄袭外部商业图标库路径**，代码著作权风险极低。
- **图形商标显著性与近似风险提示（低—中风险）**：
  - 红底白字单字母 `N` 在全球及中国商标审查中**固有显著性偏弱**且红底 `N` 图形拥挤（与 Netflix 红黑 `N`、多款金融/工具 App 红底 `N` 存在视觉竞争），且横向微杠叠加 `N` 在视觉上近似**尼日利亚法定货币奈拉符号 `₦`（U+20A6）**；
  - Git 提交记录仅能佐证创作时间线，不替代完整职务作品著作权归属与商标检索证明；如计划正式注册图形商标或上架应用商店，建议留存原创设计权属证明并考虑升级为更具中国财税识别度的原创组合图形徽标。

---

## 七、隔离库全量回归与生产零污染门禁证据

| 验证维度 | 执行范围 / 证据 | 实测结论 |
| :--- | :--- | :--- |
| **后端 13 组全量隔离回归（`-W error::ResourceWarning`）** | `test_ai_v2_upgrade`、`test_accounting_audit_fixes`、`test_cross_form_burnin`、`test_codex_r2_remediation`、`test_security_p0_fixes`、`test_production_hardening`、`test_invoice_service`、`test_portal_phase2`、`test_customer_backend`、`test_user_registration`、`test_finance_summaries`、`test_chart_analysis`、`test_p1_p3_upgrade`（`LLM_API_KEY=""`, `OPENAI_API_KEY=""`） | **`128 / 128 PASS`**（245.589s，**0 `ResourceWarning`**） |
| **CSS 模块与 ES5 红线** | `tests/test_css_modules.py` + `node --check app/static/script.js` | **`43 passed, 1 skipped, 0 failed`**，全局 `!important = 646 / 735`，纯 ES5 通过 |
| **小工具与核心包烟测** | `scripts/*.py`（5/5）+ `database` / `app.models` / `app.routes` / `app.api_*` / `app.mcp_server` / `app.components` | **100% 无错导入** |
| **全仓 AST 100% 中文备注** | 全仓 175 份生产 Python 文件 + `script.js` | **Python `175/175` 模块、`1,840/1,840` 定义（`missing_zh = 0`）；JS `70/70`（`missing_zh = 0`）** |
| **仓库洁净度与模型权重红线** | 全仓扫描 `.onnx` / `.pdmodel` / `.pdiparams` / `.pt` / `.safetensors` + `app/pages/exports/` | **0 模型权重入库**，`app/pages/exports/` 不存在 |
| **生产数据库与现网 `8090` 零污染** | `E:\ClaudeCode\my-project\finance_v2.db` + `http://127.0.0.1:8090/` | **`7,692,288 B`** / SHA-256 `82384C91B5C2E5A816CE06556A1FAD2729883976ADD92CC443682AB48247816B`（未变动），现网 `8090` 持续 **`HTTP 200`** |
