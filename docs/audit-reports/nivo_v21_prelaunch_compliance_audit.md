# Nivo V2.1 上线前代码清理、字体合规与商标/LOGO 风险评估报告（R3 终审闭环版）

> **审计日期**：2026-12-04  
> **目标仓库**：`E:\ClaudeCode\my-project`（Nivo V2.1）  
> **覆盖范围**：前端无效代码清理、全项目字体商用合规与本地自托管改造、前端未用字体清理、后端废弃路由清理、核心服务与仓储层中文注释补齐、报表导出数据一致性修复、产品名称与 LOGO 知识产权/侵权风险评估。

---

## 一、前端无效与开发调试代码清理

| 清理对象 | 清理内容 | 体积 / 行数减负 |
| :--- | :--- | :--- |
| `app/static/swarm-core.js` | **整文件删除**（仅开发期 `Ctrl+Shift+D` 布局调试器加载，静态路径返回 `404`） | **-115.3 KB / -3,080 行** |
| `app/components/ui_helpers.py` | 移除顶栏生产界面中的两个开发调试按钮：`Swarm 布局体检`（`swarmHudToggleBtn`）与调用不存在对象 `window._annot` 的无效「标注页面」按钮 | -5 行 |
| `app/static/script.js` | 移除 `window.swarmHud`、`Ctrl+Shift+D` 快捷键、`window.toggleDarkTheme` 及无配套 CSS 的 `data-theme="dark"` 死代码（`node --check` 通过） | -120 行 |
| `app/static/style/dashboard.css` | 移除 `.swarm-hud-*`、`.swarm-overflow-flag` 以及 3 处无引用死类（`.quick-action-card`、`.recent-voucher-row`、`.chart-container`） | -89 行 |
| `app/static/style/reports.css` | 移除历史废弃且零引用的 5 套旧样式（两份重复 `.lemon-*`、三份 `.rc-*`、`.report-fold-*`、`.tb-accordion*`、`.tb-clean-*`、`.report-kpi*`、`.report-badge*` 及 `.report-section`） | **-2,090 行（~39 KB）** |
| `app/static/style/reports_center.css` | 移除 18 个未引用的旧版卡片/分栏样式，仅保留当前 4 合 1 财报页签样式 | **-240 行（~5.7 KB）** |
| `app/pages/journal_form_v2.py` / `journal_form.py` | 移除已迁移至全局 `script.js` 的重复死代码 `_VC_JS`（100+ 行）与无调用的 `show_new_voucher_dialog` | -116 行 |
| `app/pages/reports_center.py` | 移除无调用的 `_refresh_report()` | -5 行 |
| `app/pages/reports_export.py` | 消除与 `app/utils/pdf.py` 重复的 `_build_pdf()`，修复资产负债表期初余额（`open` vs `opening_balance`）及利润表 Excel（`ytd`/`month`）静默导出为零的 P0 缺陷，修复利润表同名科目同比按科目代码精准匹配防串值（P1），覆盖工作簿默认 `Normal` 样式清除 `Calibri`，并补齐公式注入转义 | 重构加固 |
| `tests/test_css_modules.py` | 补齐 `reports_center.css` 纳入模块校验、白名单放行 `dashboard.css`（`--mx`/`--my`/`--kpi-accent-rgb`）与 `login.css`（`--login-beam-angle`）局部交互变量、按清理后实测基线设立防膨胀 `!important` 回归上限（全局 `730 <= 735`），全部 CSS 断言跑绿 | 全绿通过 |

---

## 二、全项目字体商用合规改造与本地自托管（零外部 CDN）

### 1. 已根治的字体隐患
- **清除未用字体**：从 `app.py` 删除全站零引用却在首屏下载的 `Noto Serif SC`；从 `tokens.css` 删除零引用的 `--font-serif-menu` 与 `--font-round-menu`。
- **彻底去除 Google Fonts 外链**：`app.py` 已移除 `fonts.googleapis.com` 与 `fonts.gstatic.com` 外部请求，改为加载本地同源 `/static/fonts/fonts.css`，彻底消除中国大陆公网外链延迟与第三方数据请求隐患。
- **彻底清除专有商业字体**：全站 CSS、`charts.py`、`portal.py`、`app/utils/pdf.py` 已清零 `YouYuan / 幼圆`、`Microsoft YaHei / 微软雅黑`、`DengXian`、`SimSun / 宋体`、`Hiragino Sans GB`、`PingFang SC`、`Consolas`、`Monaco`、`msyh.ttc`、`simsun.ttc`；Excel 导出同时覆盖单元格字体与工作簿 `xl/styles.xml` 默认 `Normal` 样式（`font id 0`）为 `LXGW Neo XiHei Plus`，彻底清除 `Calibri` 残留。
- **PDF 统一嵌入随仓开源实体中文字体**：`app/utils/pdf.py`、`app/services/report_service.py`、`database/report.py` 全部统一复用 `resolve_commercial_safe_cjk_font()`，默认加载随仓内置的 `LXGWNeoXiHeiPlus.ttf`（v1.309，共 **33,520** 个 Unicode 字符映射，其中 **31,765** 个位于 BMP 平面 `U+0000–U+FFFF`，支持 ReportLab 子集嵌入 `/FontFile2`，消除原 `STSong-Light` 遇到非 BMP 字符时截断后续金额文本的缺陷），同时修复 `database/report.py` 4 个历史 PDF 导出入口缺失导入导致的 `NameError`。
  - *字符集边界说明*：PDF 32000-1 §9.10.3 规范本身支持 UTF-16BE 代理对，但当前 ReportLab 4.5.1 `TTFont` 的 `ToUnicode` CMap 生成实现仅准确映射 BMP 平面（`U+0000–U+FFFF`）；遇极端生僻的 CJK Ext-B 非 BMP 字符（如字库缺字的 `U+20BB7 𠮷` 或字库虽含字形但码位超出 BMP 的 `U+2000B 𠀋`）时，该非 BMP 单字本身无法被提取器准确还原，但不再破坏其后的中文与金额文本；如需完整提取 CJK Ext-B，需换用支持 UTF-16BE 代理对生成的 PDF 渲染引擎（如 WeasyPrint / Chromium Headless）。

### 2. 当前保留字体与随仓授权清单

| 字体名称 | 托管位置 | 上游开源协议 | 随仓授权文本 | 商用合规结论 |
| :--- | :--- | :--- | :--- | :--- |
| **Inter**（400/500/600/700） | `app/static/fonts/inter-*.woff2` | **SIL OFL 1.1** | `app/static/fonts/licenses/OFL-Inter.txt` | **免费可商用** |
| **JetBrains Mono**（400/500/600/700） | `app/static/fonts/jetbrains-mono-*.woff2` | **SIL OFL 1.1** | `app/static/fonts/licenses/OFL-JetBrainsMono.txt` | **免费可商用** |
| **LXGW Neo XiHei Plus（霞鹜新晰黑 Plus v1.309）** | `app/static/fonts/LXGWNeoXiHeiPlus.ttf` | **IPA Font License v1.0**（OSI 认证开源协议） | `app/static/fonts/licenses/IPA_Font_License_v1.0-LXGWNeoXiHei.txt` | **免费可商用**（允许 Web 分发与 PDF 子集嵌入） |
| `STSong-Light`（仅缺失本地字库时兜底） | ReportLab 内置非嵌入 CID 引用 | PDF Adobe-GB1 标准引用 | 无需嵌入字库字节 | 无商业字库嵌入风险 |
| `system-ui, -apple-system, BlinkMacSystemFont, sans-serif` / `ui-monospace, monospace` | CSS 标准泛型回退栈 | W3C 标准通用族名 | — | 无版权风险 |

---

## 三、后端未使用 / 废弃路由清理

- **已清理 17 条无用/开发期路由**（`app/routes.py` 由 631 行精简至 198 行，实时 `TestClient` 实测 17/17 返回 `404` 且携带完整安全头）：
  - 开发期标注路由（2 条）：`GET/POST /api/v1/annotations/{page}`
  - 历史遗留废弃接口（15 条）：`/api/v3/fa/*`（6 条）、`/api/v3/bank/*`（4 条）、`/api/v3/aux/*`（2 条）、`/api/v3/period/*`（3 条）
- **保留 56 条标准生产 REST API + 2 条页面入口**：`app/api_v1.py`（20 条）、`app/api_portal.py`（26 条）、`app/api_registration.py`（10 条）及 `app.py`（`/`、`/portal`）。流式 413 体积限流中间件、鉴权、角色与跨账套 IDOR 防护全部回归通过。

---

## 四、函数与小工具中文注释补齐（口径精确说明）

- **36 个核心模块**（`app/utils/*`、`app/components/*`、`app/services/*`、`scripts/*`、`app/security.py`、`app/routes.py`、`app/api_*.py`，不含 `__init__.py`）：全部顶层函数与直接类方法（含 `__init__` / 代理魔术方法）中文 docstring 覆盖率达 **490/490（100.0%）**（以实时 AST 扫描为准，内部短闭包回调除外）。
- **19 个数据仓储模块**（`app/repository/*.py`，不含 `__init__.py`）：本轮补齐 **194 处**中文 docstring 并校正作用域表述，仓储层顶层函数与类方法中文注释覆盖率达到 **211/211（100.0%）**；上述 **55 个模块合计 701/701（100.0%）**。
- **前端主脚本**（`app/static/script.js`）：核心交互模块与工具函数均配有清晰中文分段及函数说明注释。

---

## 五、产品名称「Nivo」与 LOGO 知识产权/侵权风险评估（需人工法务/商业决策放行）

> **状态**：**已确认业务策略——对外公开发行前先走商标近似检索与权属留档人工放行**（代码工程侧维持现行「Nivo」名称与 LOGO 不变）。

1. **产品名称「Nivo」—— 中—高商标冲突风险（对外商用上线前阻断项）**
   - 已核实直接同业在先品牌：**Nivo1 LLC**（`nivo1.com`，美国，企业 AP 应付账款/发票自动化 SaaS，直接重叠第 9/42 类）、**Nivo Solutions Ltd**（`nivohub.ai`，英国，受监管银行/金融工作流平台，直接重叠第 9/36/42 类）、**Nivo Finance**（`nivofinance.xyz`，企业财务指标看板）及开源可视化库 **nivo**（`nivo.rocks`）。
   - 中国大陆上线前必须通过国家知识产权局中国商标网（`https://sbj.cnipa.gov.cn/`）对 **第 9 类（0901 软件）、第 35 类（3507 会计/商业管理）、第 36 类（3602 金融事务）、第 42 类（4220 SaaS 服务）** 完成官方近似检索并留存检索证明（权利人、注册号、状态、审查结论）。
   - 如计划长期商用或出海，强烈建议更换为 **「独创 2~3 字中文品牌 + 6~8 字母独创英文造词」** 并在 9/35/36/42 类同步注册商标及软著。
2. **LOGO（`app/static/icons/finance-logo.svg`）—— 低—中风险**
   - 全站 7 个 SVG 均为纯内联矢量，无第三方外链、嵌入位图或版权字体；生产代码与文案中已清零「瑞银 / UBS」「柠檬云」等第三方品牌字样。
   - 但红底白色单字母 `N` 在图形商标审查中显著性偏弱，且提交历史本身不能单独构成原创著作权/权属证明；如准备申请商标或上架应用商店，建议保留设计底稿/创作权属声明，并考虑升级为更具会计/账簿/天平辨识度的原创几何徽标。
