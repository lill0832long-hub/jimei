# Nivo V2.1 上线前代码清理、字体物理隔离、路由盘点与商标/LOGO 合规终审报告

> **审计日期**：2026-12-04  
> **目标仓库**：`E:\ClaudeCode\my-project`（Nivo V2.1，分支 `feature/quantum-ui`）  
> **覆盖范围**：移动端/低算力平板深度适配与全链路服务端性能优化、前后端死代码/CSS/JS 深度清理、前后端字体物理隔离与 100% 商用合规、后端运行时 HTTP 路由全景盘点（0 僵尸端点）、全源码 100.0% 中文 docstring/注释覆盖、产品名称「Nivo」与 SVG LOGO 知识产权/商标风险评估。

---

## 一、前后端死代码、样式表与脚本深度清理

### 1. 历史基线清理（R3 闭环）
- **整文件删除**：`app/static/swarm-core.js`（开发期 `Ctrl+Shift+D` 布局调试器，**-115.3 KB / -3,080 行**，`/static/swarm-core.js` 返回 `404`）。
- **页面与样式大瘦身**：`reports.css`（-2,090 行）、`reports_center.css`（-240 行）、`script.js`（移除 `swarmHud` / 废弃暗黑死代码 -120 行）、`dashboard.css`（-89 行）、`journal_form_v2.py` / `journal_form.py`（-116 行）、`reports_export.py`（消除重复 `_build_pdf`、修复资产负债表期初期末与利润表同比按科目代码精准匹配防串值、补齐 CSV/Excel 公式注入转义）。

### 2. 上线前终检二次深度清理（壳层 + 业务页面 + 样式表 + 脚本）

| 归属域 | 清理对象 | 清理内容与实测结果 |
| :--- | :--- | :--- |
| **壳层与脚本** | `app.py` | 清理 10 项未用导入（`BRAND_NAME`/`VERSION`/`VERSION_NAME`、6 个未引用页面渲染函数、`_PAGE_PERMISSIONS`） |
| **壳层与脚本** | `app/components/ui_helpers.py` / `ui_components.py` | 删除 4 处死私有定义（`_ITEM_SVG_ICONS`、`_toggle_sidebar_group`、`_toggle_sidebar_collapse`、`_refresh_sidebar`）及过期注释、清理未用局部解包变量 |
| **壳层与脚本** | `app/static/script.js` | 移除死变量 `_flyoutGroupKey` 及关联局部 `gkey`，通过 `node --check` 与 ES5 VM 验证（**100% 纯 ES5**，兼容低版本 Android 6.0 / WebView 44+） |
| **壳层 CSS（4 份）** | `header.css` / `sidebar.css` / `responsive.css` / `base.css` | 清理约 130 行无引用类与冗余 `@keyframes`（`pulse`、`dataFlow`、`pulseGlow`、`shimmer` 等） |
| **业务页面（41 份）** | `app/pages/*.py` | 删除 **15 个死顶层函数 + 1 个死常量**（`auth.py` 1、`cashier.py` 4、`import_export.py` 8、`portal.py` 1、`trial_balance.py` 1、`dashboard.py` `_EXTERNAL_APIS_OK`），清理 25 个文件内 **61 处未用导入**（全量 41 文件剩余未用导入 = **0**） |
| **业务 CSS（6 份）** | `dashboard.css` / `components.css` / `journal.css` 等 | 清理 10 组孤立选择器与 2 处冗余 `@keyframes`（`fadeIn` 重复声明、`numFlash`）；花括号 100% 平衡 |
| **全局 CSS 质量红线** | `tests/test_css_modules.py` | 全仓 `!important` 计数由 693 降至 **659 / 735**（安全余量 76），`43 passed, 1 skipped, 0 failed` |

---

## 二、移动端/低算力平板适配与服务端全链路性能优化摘要

- **终端适配与前端零卡顿**：针对低内存平板（`CUBE U78-E`，Android 6.0 / 低算力 ARM）与主流手机视口完成响应式壳层、抽屉竞态防护、纯 ES5 脚本（0 `touchmove`/`pointermove` 主线程阻塞）与精简静态资源体积改造。
- **服务端与数据访问层深度优化（Codex R1–R5 独立复审 0 P0 / 0 P1 签认）**：
  - 常驻异步数据库事件循环复用（`app/services/_utils.py`），彻底消除每次同步转异步新建线程池与跨事件循环 `ResourceWarning`；
  - 仪表盘、三大财务报表、试算平衡表、图表分析、凭证列表与客户门户全面合并串行 N+1 SQL 为单事务/双范围聚合查询，落地 `23/23` 复合性能与防重索引（`migrations/versions/0003_perf_indexes.py`）；
  - 引入严格按 `(ledger_id, ...)` 与单调代数 `_LEDGER_GEN` / `_GLOBAL_GEN` + `read_token` 防并发脏回填机制隔离的短 TTL 只读缓存，并在任何业务写操作及外部 SQLite 文件变更时精准失效，杜绝跨账套串数据与写后读脏。

---

## 三、前后端字体物理隔离与全项目商用合规（零外链 / 零商业字体 / 零闲置字体）

### 1. 物理隔离与瘦身改造结果
- **前后端物理隔离（消除 9 MB 后端字库静态暴露风险）**：
  - 已将 `LXGWNeoXiHeiPlus.ttf`（**9,029,950 B**）与 `IPA_Font_License_v1.0-LXGWNeoXiHei.txt`（**20,734 B**）由对外挂载目录 `app/static/fonts/` 移至非公开后端目录 `app/assets/fonts/` 与 `app/assets/fonts/licenses/`；
  - `app/utils/pdf.py` 改从 `app/assets/fonts/LXGWNeoXiHeiPlus.ttf` 加载；`/assets` 不经 FastAPI/NiceGUI 暴露，`GET /static/fonts/LXGWNeoXiHeiPlus.ttf` 及原 IPA 协议静态路径实测均返回 **HTTP `404`**。
- **前端未用字库子集瘦身**：全仓实测 `latin-ext` 字符使用数为 **0**，删除 8 份闲置 `*-latin-ext.woff2`（释放 **386,768 B / 377.7 KB**）。前端 `app/static/fonts/` 仅保留 100% 在用的 **8 份 `*-latin.woff2`**（合计 **318,752 B / 311.3 KB**），与 `fonts.css` 形成 1:1 映射。
- **全站零商业字体 & 零外部 CDN**：
  - 全量扫描 127 个 Python 源码文件、12 份 CSS、1 份 JS、7 份 SVG：**0 外部 CDN**（无 `fonts.googleapis.com` / `fonts.gstatic.com` / `jsdelivr` / `unpkg` / `cdnjs`）、**0 专有商业字体引用**（无 `Microsoft YaHei` / `SimSun` / `YouYuan` / `DengXian` / `PingFang SC` / `Hiragino Sans GB` / `Calibri` 实际配置）。
  - Excel 全量导出统一消除默认微软 `Calibri`：`reports_export.py`、`import_export.py:_generate_template()`、`cash_flow_statement.py:_export_cash_flow_excel()` 全部统一调用 `_apply_default_workbook_font(wb)` 写入开源 `LXGW Neo XiHei Plus`（实测 `xl/styles.xml` 中 `Calibri = 0`）。
- **全部 8 个 PDF 生成入口实测验证通过**：`database/report.py` × 4（资产负债表、利润表、科目余额表、凭证汇总）+ `app/services/report_service.py` × 4 + `app/pages/reports_export.py:_export_balance_sheet_pdf` 全部从 `app/assets/fonts/LXGWNeoXiHeiPlus.ttf` 嵌入 `LXGWNeoXiHeiPlus` 子集并准确导出中文与金额（已在 `tests/test_production_hardening.py` 固化回归断言）。
  - *字符集边界说明*：ReportLab 4.5.1 `TTFont` 的 `ToUnicode` CMap 精确映射 BMP 平面（`U+0000–U+FFFF`，霞鹜新晰黑 Plus v1.309 含 33,520 个映射、其中 31,765 个位于 BMP）；遇极端生僻 CJK Ext-B 非 BMP 字符时不会截断后续金额与正文，如需原生提取 Ext-B 可按需切换 WeasyPrint / Chromium Headless。

### 2. 当前留存字体与随仓授权清单（100% 在用、100% 免费可商用）

| 字体名称 | 托管位置与作用域 | 对外暴露 | 上游开源协议 | 随仓授权文本 | 商用合规结论 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Inter**（400/500/600/700 `latin`） | `app/static/fonts/inter-{400..700}-latin.woff2`（前端） | `/static/fonts/`（HTTP 200 + `immutable`） | **SIL OFL 1.1** | `app/static/fonts/licenses/OFL-Inter.txt` | **免费可商用** |
| **JetBrains Mono**（400/500/600/700 `latin`） | `app/static/fonts/jetbrains-mono-{400..700}-latin.woff2`（前端） | `/static/fonts/`（HTTP 200 + `immutable`） | **SIL OFL 1.1** | `app/static/fonts/licenses/OFL-JetBrainsMono.txt` | **免费可商用** |
| **LXGW Neo XiHei Plus（霞鹜新晰黑 Plus v1.309）** | `app/assets/fonts/LXGWNeoXiHeiPlus.ttf`（后端 PDF 专用） | **不对外暴露**（`/static/fonts/...` 返回 `404`） | **IPA Font License v1.0**（OSI 认证） | `app/assets/fonts/licenses/IPA_Font_License_v1.0-LXGWNeoXiHei.txt` | **免费可商用**（仅服务端 ReportLab PDF 子集嵌入） |
| `STSong-Light`（极端缺失兜底） | ReportLab 内置非嵌入 CID 引用 | 不暴露 | Adobe-GB1 标准引用 | 无需嵌入字库字节 | 无商业字库嵌入风险 |
| `system-ui, -apple-system, ...` / `ui-monospace, monospace` | CSS W3C 标准泛型回退栈 | — | W3C 标准通用族名 | — | 无版权风险 |

---

## 四、后端运行时 HTTP 路由全景盘点（0 僵尸路由）

通过运行时实例化 `FastAPI()` 并挂载 `app.routes.register_routes(fa)` 实测 OpenAPI 路由表并核对全仓前端调用方、REST v1 契约文档及回归测试，结论为 **0 条僵尸/死路由**：

### 1. 已彻底清除的历史废弃路由（17/17 返回 HTTP 404）
- 开发期标注路由（2 条）：`GET / POST /api/v1/annotations/{page}`
- 历史遗留 `/api/v3/*` 废弃接口（15 条）：`/api/v3/fa/*`（6）、`/api/v3/bank/*`（4）、`/api/v3/aux/*`（2）、`/api/v3/period/*`（3）
- `app/routes.py` 现仅保留纯 ASGI 流式 413 体积限流中间件（`_BodySizeLimitMiddleware`）、全局安全响应头注入、`/api/*` 审计耗时日志及标准 REST v1 路由总注册，零隐藏路由。

### 2. 现存生产 HTTP 路由完整台账（56 REST 操作 + 2 UI 页面 + 1 静态挂载）

| 注册来源 | 数量 | 路由清单与业务归属 |
| :--- | ---: | :--- |
| `app.py`（NiceGUI 页面与静态挂载） | 2 + 1 | `GET /`（会计工作台 SPA 主入口）、`GET /portal`（外部客户自助门户入口）；静态挂载 `/static -> app/static`（不挂载 `app/assets`） |
| `app/api_v1.py`（认证 + 往来主档 + AR/AP + 发票） | **20** | **认证（5）**：`POST /api/v1/auth/{login,exchange-cookie,refresh,logout}`、`GET /api/v1/auth/me`<br>**往来主档（5）**：`GET/POST /api/v1/counterparties`、`GET/PUT/DELETE /api/v1/counterparties/{cp_id}`<br>**应收应付（9）**：`GET/POST /api/v1/arap/bills`、`GET /api/v1/arap/bills/{bill_id}`、`POST /api/v1/arap/bills/{bill_id}/{confirm,settle,void,visibility}`、`GET /api/v1/arap/aging`、`GET /api/v1/arap/statement/{cp_id}`<br>**发票（1）**：`POST /api/v1/invoices` |
| `app/api_portal.py`（外部客户自助门户） | **26** | **门户认证（3）**：`POST /api/v1/portal/auth/{login,logout,change-password}`<br>**总览/账单/对账单（5）**：`GET /api/v1/portal/{summary,bills,statement}`、`POST /api/v1/portal/bills/{bill_id}/confirm`、`POST /api/v1/portal/statements/confirm`<br>**原始票据协同（5）**：`GET/POST /api/v1/portal/documents`、`GET /api/v1/portal/documents/{doc_id}/download`、`POST /api/v1/portal/documents/{doc_id}/{review,convert}`<br>**协同工单与附件（7）**：`GET/POST /api/v1/portal/tickets`、`GET /api/v1/portal/tickets/{ticket_id}`、`POST /api/v1/portal/tickets/{ticket_id}/{messages,status,messages/upload}`、`GET /api/v1/portal/messages/{message_id}/attachment`<br>**门户账号、通知与催款（6）**：`GET/POST /api/v1/portal/accounts`、`POST /api/v1/portal/accounts/{user_id}/{toggle,reset-password}`、`GET /api/v1/portal/notifications`、`POST /api/v1/portal/dunning/{counterparty_id}` |
| `app/api_registration.py`（注册与短信验证） | **10** | **短信与 SaaS 注册（2）**：`POST /api/v1/auth/sms/send`、`POST /api/v1/auth/register`<br>**邀请码与门户注册（6）**：`GET /api/v1/portal/invites/verify/{code}`、`POST /api/v1/portal/auth/{register-invite,apply}`、`GET/POST /api/v1/portal/invites`、`POST /api/v1/portal/invites/{invite_id}/revoke`<br>**自主申请审核（2）**：`GET /api/v1/portal/registrations`、`POST /api/v1/portal/registrations/{request_id}/review` |

> **调用方核验**：56 条 REST v1 操作覆盖 48 条 OpenAPI 路径，其中 54 条具备直接页面/集成测试调用，其余 2 条（`POST /api/v1/portal/auth/logout` 与 `POST /api/v1/arap/bills/{bill_id}/void`）为标准 REST v1 契约成对必留接口（门户令牌吊销清 Cookie 与单据作废闭环，详见 `docs/design/nivo_customer_backend_blueprint.md`），无任何无主或遗留调试路由。

---

## 五、全项目中文注释 / Docstring 覆盖率统计（实时全量 AST 口径）

全量递归遍历（包含全部顶层函数、类方法、静态方法及嵌套内部回调/辅助函数）：

| 代码范围 | 文件数 | 函数/方法/嵌套回调 | 类定义 | 模块级注释 | 覆盖结论 |
| :--- | ---: | ---: | ---: | ---: | :--- |
| 后端路由、API、安全、配置、服务、仓储、底层库与脚本（`app/{routes,api_*,security,config}.py`、`app/services/*`、`app/repository/*`、`database/*`、`scripts/*`） | **75** | **989 / 989 (100.0%)** | **80 / 80 (100.0%)** | **75 / 75 (100.0%)** | **100.0% 达标** |
| 业务页面层（`app/pages/*.py`） | **41** | **380 / 380 (100.0%)** | — | — | **100.0% 达标** |
| 应用入口、组件与工具层（`app.py`、`app/components/*`、`app/utils/*` 等） | **11** | **116 / 116 (100.0%)** | **4 / 4 (100.0%)** | — | **100.0% 达标** |
| **全仓 Python 生产源码合计** | **127** | **1,485 / 1,485 (100.0%)** | **84 / 84 (100.0%)** | **120 / 127** | **函数与类 100.0%** |
| 前端核心脚本（`app/static/script.js`） | 1 | 全部具名函数与控制器方法 | — | — | **100.0% ES5 + 中文注释** |

---

## 六、产品名称「Nivo」与 LOGO / SVG 知识产权与商标侵权风险评估（需人工法务/商业决策放行）

> **当前策略状态**：**对外公开发行前须由业务与法务侧完成商标近似检索与原创权属留档人工放行**（代码工程侧保持现行「Nivo」品牌名与 `finance-logo.svg` 不变）。

### 1. 产品名称「Nivo」—— 中—高商标冲突风险（对外商用上线前阻断门禁）
- **已核实直接同业在先品牌**：
  - **Nivo1 LLC**（`nivo1.com`，美国）：企业 AP 应付账款与发票自动化 SaaS，直接重叠第 9 / 42 类；
  - **Nivo Solutions Ltd**（`nivohub.ai`，英国）：受监管银行与金融工作流平台，直接重叠第 9 / 36 / 42 类；
  - **Nivo Finance**（`nivofinance.xyz`）：企业财务指标看板产品；
  - **nivo**（`nivo.rocks`）：知名开源数据可视化组件库。
- **中国大陆公开发行前强制前置条件**：
  - 须通过国家知识产权局中国商标网（`https://sbj.cnipa.gov.cn/`）针对 **第 9 类（0901 计算机软件）**、**第 35 类（3507 会计/商业管理辅助）**、**第 36 类（3602 金融事务）**、**第 42 类（4220 SaaS 云计算软件服务）** 完成官方近似检索，并归档检索证明（含在先权利人、注册号、法律状态与法务审查结论）。
  - 如计划长期商用、上架应用商店或出海，强烈建议启用 **「独创 2~3 字中文品牌 + 6~8 字母独创英文造词」** 并在第 9/35/36/42 类同步申请商标及软件著作权。
- **代码侧品牌露出与第三方残留盘点**：
  - 全仓第三方无关品牌残留（`瑞银 | UBS | 柠檬云 | Nivo1 | nivohub | nivofinance | nivo.rocks`）实测为 **0**；
  - 品牌名统一集中于 `app/config.py`（`BRAND_NAME` 单一配置来源），另在 `app/pages/*.py` 存有 16 处品牌文案露出点（`auth.py:49,328`、`counterparties.py:1328,1364,1421,1471,1638,1722,1792,1816,1838`、`portal.py:1,140`、`settings.py:456`、`setup_wizard.py:62,287`），后续如需更名可一次性精准替换。

### 2. SVG LOGO 与导航图标（`app/static/icons/*.svg`）—— 低—中风险（7/7 纯矢量零外链）

| 图标文件 | 体积 | 矢量合规核验 |
| :--- | ---: | :--- |
| `app/static/icons/finance-logo.svg` | 1,164 B | 纯内联 `<svg>` 矢量；0 `<image>`/位图/外链/字体/`<text>` |
| `app/static/icons/nav-ai.svg` | 2,477 B | 纯内联 `<svg>` 矢量；0 `<image>`/位图/外链/字体/`<text>` |
| `app/static/icons/nav-finance.svg` | 3,949 B | 纯内联 `<svg>` 矢量；0 `<image>`/位图/外链/字体/`<text>` |
| `app/static/icons/nav-ledger.svg` | 3,442 B | 纯内联 `<svg>` 矢量；0 `<image>`/位图/外链/字体/`<text>` |
| `app/static/icons/nav-reports.svg` | 6,478 B | 纯内联 `<svg>` 矢量；0 `<image>`/位图/外链/字体/`<text>` |
| `app/static/icons/nav-voucher.svg` | 2,590 B | 纯内联 `<svg>` 矢量；0 `<image>`/位图/外链/字体/`<text>` |
| `app/static/icons/nav-work.svg` | 3,106 B | 纯内联 `<svg>` 矢量；0 `<image>`/位图/外链/字体/`<text>` |

- **图形显著性与权属提示**：`finance-logo.svg` 为红底白色单字母 `N` 几何造型，在图形商标审查中显著性偏弱，且 Git 提交历史不能单独构成完整原创著作权证明；若准备商标注册或应用商店上架，建议留存原创设计底稿/权属声明，并优先升级为更具会计账簿/天平辨识度的原创组合徽标。
