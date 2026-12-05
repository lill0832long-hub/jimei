# Nivo V2.1 商业化套餐卡密权益体系、多公司集团总览驾驶舱与精简公网部署包验收报告

> **基线版本**：基于已验证并推送的干净 HEAD `daf76da`（`feature/quantum-ui` / `master`）增量构建  
> **品牌保护**：完整保留现有品牌名 `"Nivo"` 与 `app/static/icons/finance-logo.svg` 原状不动  
> **核心结论**：全部 4 大商业化目标——① **14 天多公司体验版 + 4 档正式套餐 + HMAC 卡密发卡/自助激活 + 到期只读保护**、② **多公司集团总览驾驶舱（`group_cockpit`）**、③ **精简 Ubuntu/Debian 2C2G 公网云部署与两周内测包**、④ **三端（Chrome 1280 + 真 iOS WebKit 27.2 + 物理安卓 6.0 平板）全链路烧机与 21 套自动化回归**——均以 **`0 P0 / 0 P1 / 0 P2`** 闭环通过（全量 **21/21 套件 `216 passed / 1 skipped / 0 failed / 0 ResourceWarning`**）。

---

## 一、交付架构总览

### 1.1 商业化套餐与 HMAC 激活卡密权益体系
- **无损幂等数据模型（`app/models/entitlement.py`、`app/models/schema_upgrade.py`、`database/connection.py`）**：
  - `tenant_entitlements`：按企业主账号 `owner_user_id` 唯一索引隔离，记录 `plan_code`、`status`、`expires_at`、三项配额（`max_ledgers` / `max_members` / `max_ocr_per_month`）、4 项功能开关（`allow_portal` / `allow_ai_write` / `allow_mcp` / `allow_group_cockpit`）及自然月自动重置的 OCR 已用计数（`ocr_used_month` / `ocr_used_count`）。
  - `license_keys`：采用 CSPRNG 易抄写随机码 + HMAC-SHA256 校验段（`NIVO-{TAG}-XXXX-XXXX-{MAC}`）；**数据库永不存明文卡密**，仅持久化规范化后的 `SHA-256` 哈希（`code_hash` 唯一索引）与脱敏前缀（`NIVO-BIZ-XXXX-****-XXXX`），物理 SQLite 文件全字节扫描证实 `PLAINTEXT_IN_SQLITE_FILE=False`。
- **5 档套餐目录（`EntitlementService.PLAN_CATALOG`）**：
  - `trial`（多公司体验版）：新注册自动同事务赠送 **14 天**，5 套账套 / 10 成员 / 200 次月 OCR / 全功能开放；
  - `free`（免费基础版）：永久有效，1 套 / 1 人 / 20 次月 OCR（不含门户/MCP/集团驾驶舱）；
  - `pro`（专业单公司版）：365 天，1 套 / 3 人 / 300 次月 OCR / 开放客户门户与 MCP；
  - `business`（多公司集团版）：365 天，5 套 / 10 人 / 不限 OCR / 全功能开放含集团总览；
  - `agency`（财税代账机构版）：365 天，50 套 / 不限人 / 不限 OCR / 全功能开放。
- **到期平滑转只读保护（绝不锁死历史账）**：
  - 到期后自动进入 `expired_readonly` 状态，全端顶栏呈现红色「已到期 · 只读模式」微标与单条全宽 `.plan-expired-banner` 续费引导横幅；
  - 写门禁全量接入：`VoucherService`、`LedgerService.close/reverse`、`AuthService.create_own_ledger / create_for_actor`、`AiCopilotService`、`einvoice_parser` / `ocr_engine` 及 `app/api_v1.py` 全部写路由；
  - **所有只读查询、财务报表、明细账、审计日志、A4 PDF 与集团汇总 Excel 导出 100% 永久放行**；平台 `admin` 恒享免限；存量无权益行老账号平滑兜底保障既有 211 条测试零破坏。
- **原子单次核销与 REST API（`app/api_v1.py`）**：
  - 兑换通过 `get_write_db()` 条件 CAS（`WHERE id=:id AND status='unused'`）防并发双兑重放（10 线程实测严格 1 胜 9 败），同档未到期续费自动叠加剩余天数，全链路记录审计日志；
  - 新增 8 项标准 REST 接口：`GET /api/v1/entitlement/me`、`POST /api/v1/entitlement/redeem`、`GET/POST /api/v1/admin/entitlements`、`GET/POST /api/v1/admin/license-keys`、`POST /api/v1/admin/license-keys/{key_id}/revoke`（非 `admin` 100% 返回 `403`）及 `GET /api/v1/group/overview`。

### 1.2 多公司集团总览驾驶舱（`group_cockpit`）
- **后端单会话批量聚合（`app/services/group_cockpit_service.py` + `app.py` 注册 `group_cockpit` 与 `/group` 302）**：
  - 严格仅聚合 `AuthService.get_authorized_ledgers(actor)` 名下账套（严禁跨租户泄露、外部客户门户 403 拦截）；
  - 单会话批量 SQL 汇总资金、营收/年累计、费用、净利润/净利率、精准逾期应收（对齐 `ArApService.get_aging_report` `summary.overdue_fen`）、未过账草稿、12 项风险评分/预警及近 6 月合并趋势，提供纯内存 `BytesIO` 3-Sheet 集团汇总 Excel 导出（零落盘污染 `app/pages/exports/`）。
- **多端前端与壳层协同（`app/pages/group_cockpit.py`、`app/pages/settings.py`、`app/pages/dashboard.py`、`app/pages/auth.py`、`app/components/ui_helpers.py`、`app/components/state.py`、`app/static/script.js`）**：
  - 仅对 `admin` 或拥有 `>=2` 套授权账套的非门户用户自动在「工作台」第 2 位展示「集团总览」（单账套用户零干扰）；
  - 4 张汇总大卡 + 2 幅响应式 ECharts 图（6 月趋势 + 各公司对比柱图）+ 多维可排序公司排行榜 + 跨公司风险/逾期预警面板，点击「进入该公司」或预警项通过 `switch_to_ledger_and_navigate` 安全切入对应子公司账套并刷新全端顶栏/角色/套餐徽章；
  - `settings.py` 新增 `billing`（「套餐与卡密」）页签，集企业套餐进度条、卡密自助激活框与管理员专属发卡/台账/作废/手动改套餐后台于一体。

### 1.3 精简 Ubuntu/Debian 2C2G 公网云部署与 2 周种子内测包（严格按 `#321` 零容器冗余）
- `deploy/install_linux_vps.sh`（纯 LF、`bash -n` `rc=0`、`--dry-run` `rc=0`）：Ubuntu 22.04/24.04 & Debian 12 一键部署（内存 `<3.5GB` 自动补 2GB Swap、非 root `nivo` 用户、自动生成 64 位随机 `NIVO_JWT_SECRET` 写 `600` 权限 `.env`、`systemd` 1.6GB 上限守护、Nginx WebSocket/HTTPS 与边缘 404 护敏、每日 03:15 cron）；
- `deploy/backup_to_remote.sh`（纯 LF、`bash -n` `rc=0`、`--dry-run` `rc=0`）：SQLite `.backup` / `pg_dump` 在线热备 + `gzip -9` + `.sha256` + Cloudflare R2/S3 可选异地同步 + 14 天本地轮转；
- `scripts/seed_beta_tenants.py`（`--dry-run` 与隔离实库闭环均通过）：批开 1–5 家种子企业账号、赠 14 天体验版并签发备用正式卡密，输出微信可直接转发的 Markdown 交接单；
- `docs/deploy/cloud_beta_launch_playbook.md`：5 分钟公网云部署清单、套餐运营速查、2 周种子内测 SOP 与《10 项高频痛点反馈收集表》；已确认零创建已取消的 Docker / Cloudflare Tunnel 文件。

---

## 二、Wave 2 全链路烧机发现与闭环缺陷（`3 / 3` 全部清零）

| 编号 | 级别 | 责任方 | 原始问题现象 | 修复措施与复测验证 |
|---|---|---|---|---|
| **`W2-SHELL-01`** | **P1** | `@shell-adapter` | 加入 `.header-plan-pill` 后，原 `.header-grid` `1fr auto 1fr` 在 `1280×800` 下右区压盖年月选择器、在 iPad `768×1024` 下期间胶囊压盖 `2套` 徽章。 | `header.css` 改全端弹性 Flexbox 三栏并补齐 `min-width: 0; overflow: hidden`；`responsive.css` 在 `1200–1380px` 收窄搜索框、`<=1199px` 统一切图标按钮。复测 `1280×800`（体验/到期态）与 `768×1024` 全部 `leftCenterOverlapPx=0 / centerRightOverlapPx=0 / rightClipPx=0`；新增 `!important = 0`（总 `648/735`）。 |
| **`W2-PAGE-01`** | **P2** | `@pages-adapter` | 到期只读态壳层全局红条 `.plan-expired-banner` 与页面内嵌琥珀条 `.billing-expired-banner` 上下重复堆叠。 | 移除 `dashboard.py`、`group_cockpit.py`、`settings.py` 内嵌重复大横幅，全端统一由壳层单条红色 `.plan-expired-banner` 呈现。Chrome/iOS/安卓实屏复测 `dupBillingBanners=0`。 |
| **`W2-PAGE-02`** | **P2** | `@pages-adapter` | 集团总览右侧横向对比柱图 X 轴最右刻度（如 `100,000` / `180,000`）末尾数字轻度裁切。 | `group_cockpit.py` 将右柱图 `grid.right` 由 `18` 放宽至 `38` 并加 `hideOverlap: true`（左趋势图同步加宽至 `24`）。桌面与平板实屏刻度 100% 完整零裁切。 |

---

## 三、全量自动化回归与三端真机实测结果汇总

### 3.1 全量 21 套自动化测试矩阵（`-W error::ResourceWarning` 0 警告）
- **总计**：**`21/21` 套件 `216 passed / 1 skipped / 0 failed / 0 ResourceWarning`**，`node --check app/static/script.js` `rc=0`；
- **新增专项套件**：`tests/test_entitlement_and_group_cockpit.py` **`5/5 OK`**（14 天自动体验 + 到期只读放读放导出 + 三项配额/OCR 上限 + HMAC 卡密 10 线程并发防双兑/续期叠加/非 admin 403 + 集团总览精准聚合零跨租户泄露 + 3-Sheet Excel 导出 + 批开工具与 Shell 脚本 LF/语法校验）；
- **全量核心回归**：`test_security_and_stress_v21`(7)、`test_rbac_multiledger`(7)、`test_human_logic_burnin`(9)、`test_ai_v2_upgrade`(8)、`test_paddleocr_upgrade`(6)、`test_css_modules`(43/1/0，`!important=648/735`)、`test_mobile_tablet_burnin`(4/4，50 SPA + 20 Portal：`max_overflow_px=0`，`avg_nav=150.7ms / P50=141ms / P95=297ms`) 及全部 13 套财务业务单测 100% 全绿。

### 3.2 Chrome `1280×800` & 真 iOS WebKit 27.2（`390×844` & `768×1024`）端到端实测（`#330`）
- **4 大场景 100% PASS**：① 新注册 2 公司老板自动获 14 天体验版、顶栏 `体验版 剩14天`、侧栏第 2 位 `集团总览`；② 集团总览 A+B 实数合并（现金 `¥150,000` / 营收 `¥200,000` / 净利 `¥150,000` / 逾期 `¥50,000`，**0 混入租户账套 1/2**）、一键下钻与纯内存 `.xlsx` 导出；③ 到期红标/红条拦写放读放导出 → `admin` 批量发卡密与作废 → `boss` 自助核销即时升级 `多公司版` 且重放拦截；④ 真 iOS WebKit `390×844` / `768×1024` 均 `0 <16px` 输入框、`0px` 横溢、`0` 模糊、`0` 图表塌陷、`0 console.error / 0 pageerror / 0 Traceback`。

### 3.3 物理安卓平板实测（`CUBE U78-E` / Android 6.0 / `973 MB RAM` / Firefox 143，`#331`）
- 竖屏 `768×1024` 与横屏 `1024×768` 全流程 PASS：老板 `体验版 剩14天` + 抽屉第 2 位 `集团总览` + 4 大 KPI 精准合并（`星辰贸易 + 海湾科技`）+ 2 幅 ECharts 无塌陷/刻度完整 + 一键「进入该公司」下钻至 `海湾科技` 仪表盘 + `admin` 发卡台生成卡密（`PLAINTEXT_IN_SQLITE_FILE=False`）+ 过期 `boss` 竖屏红标与单条到期横幅 + 实机核销即时翻绿 `多公司版`；全程 **`GeckoConsole = 0`**、`8091 Traceback = 0`、`finance_v2.db` 零污染。

---

## 四、基于 `daf76da` 的精准授权改动文件清单（共 34 文件）

- **后端模型/迁移/服务/API/主入口（18 文件）**：`app/models/entitlement.py` [新]、`app/models/__init__.py`、`app/models/schema_upgrade.py`、`database/connection.py`、`app/services/entitlement_service.py` [新]、`app/services/group_cockpit_service.py` [新]、`app/services/__init__.py`、`app/services/registration_service.py`、`app/services/voucher_service.py`、`app/services/ledger_service.py`、`app/services/auth_service.py`、`app/services/ai_copilot_service.py`、`app/services/einvoice_parser.py`、`app/services/ocr_engine.py`、`app/api_v1.py`、`app/api_registration.py`、`app.py`、`tests/test_entitlement_and_group_cockpit.py` [新]。
- **壳层导航与样式（5 文件）**：`app/components/state.py`、`app/components/ui_helpers.py`、`app/static/script.js`、`app/static/style/header.css`、`app/static/style/responsive.css`。
- **业务页面与样式（5 文件）**：`app/pages/group_cockpit.py` [新]、`app/pages/settings.py`、`app/pages/dashboard.py`、`app/pages/auth.py`、`app/static/style/dashboard.css`。
- **精简云部署与内测包 + 报告与索引（6 文件）**：`deploy/install_linux_vps.sh` [新]、`deploy/backup_to_remote.sh` [新]、`scripts/seed_beta_tenants.py` [新]、`docs/deploy/cloud_beta_launch_playbook.md` [新]、`docs/audit-reports/commercial_entitlement_group_cockpit_v21.md` [新]、`docs/TREE_INDEX.md`。
