# Nivo V2.1 分层权限体系（RBAC）与多账套 `user_ledgers` 升级归档总报告

> **审计基准提交**：`0768f24`（分支 `feature/quantum-ui` / `master` 同步）  
> **升级范围**：4 层企业角色体系（`admin` 超级管理员 / `boss` 老板 / `tenant_admin` 全能企业主 / `finance_manager` 财务主管 / `accountant_cashier` 记账会计·出纳一体 / `viewer` 只读顾问 / `client_portal` 外部客户门户）+ 多账套关联表 `user_ledgers` + 灵活单/多账套及角色白名单自助注册 + 制单≠审核内控红线 + AI 经营参谋只读分析模式 + 三端动态导航裁剪  
> **验证流程**：Wave 1 三路契约对齐并行落地 → Wave 2 双浏览器（Chrome CDP `1280×800` + 真 WebKit 27.2 `390×844`）与物理平板（`CUBE U78-E` Android 6.0 Firefox 143）高强度安全烧机并原地清零 5 项实测拦截缺陷 → Wave 3 报告归档、索引幂等刷新与严格只读安全终审  
> **零污染实证**：全程运行于独立 `%TEMP%` 隔离库与离线端口（`8091`/`8092`），启服前生产库 `E:\ClaudeCode\my-project\finance_v2.db` 保持 **`7,692,288 B`**，业务数据 **0 行变动、0 结构变动**（`ledgers=2, users=2, vouchers=40 [max_id=248], invoices=0, counterparties=0, audit_logs=3`）；源码树无 `app/pages/exports/`。

---

## 一、执行结论总览

| 核验维度 | 本轮实测结果 | 达标结论 |
| :--- | :--- | :---: |
| **4 层角色矩阵与多账套隔离** | 完整落地 L0–L3 共 10 个角色编码（100% 兼容 `accountant`/`reviewer`/`poster`/`tenant_admin`）与 `user_ledgers` 多账套绑定，支持同账号跨账套差异化 `role_in_ledger` 鉴权与跨未授权账套 403 硬拦截 | **PASS** |
| **灵活单/多账套与角色注册** | 支持 `account_mode`（`single` / `multi`）、1–10 套账套原子建账并绑定 `user_ledgers` 及 4 角色白名单选择；严格拦截自注册 `admin` / `client_portal` 返回 **HTTP 403**；旧单账套载荷 100% 向后兼容 | **PASS** |
| **内控红线与 AI 只读保护** | `VoucherService` 单事务强制「制单 ≠ 审核」内控锁；仅 `admin`/`boss`/`tenant_admin` 可开关「小微单人自审模式」并记审计日志；`AiCopilotService` 强制 `boss`/`viewer` 只读经营参谋模式（保留 12 工具分析与 12 项风险体检，屏蔽并拦截写凭证） | **PASS** |
| **Wave 2 & 3 实测/终审拦截清零** | 实操烧机与严格只读代码审阅累计拦截并 100% 根治 **6 项真实 P0/P1 安全与交互缺陷**（`#281` `login.css` 遮挡弹窗、`#282` `security.py` 删号/幽灵 Cookie 未 Fail-Closed、`#284` `dashboard.py` 跨租户统计泄露、`#287`/`#288` 空账套仪表盘 `NameError`、`#288` 多账套成员列表隐身、`#294` `auth_service.py` 成员管理严格子集守卫与非空账套约束） | **6 / 6 全部清零** |
| **全量自动化回归矩阵（19 套件）** | `-W error::ResourceWarning` 门禁下 **`204 passed / 1 skipped / 0 failed / 0 ResourceWarning`**（含新建 `tests/test_rbac_multiledger.py` **`7 / 7 OK`**） | **PASS** |
| **双浏览器 + 物理平板真机实测** | Chrome CDP `1280×800` + 真 WebKit 27.2 `390×844`（**`5 / 5 PASS`**）+ 物理平板 `CUBE U78-E`（**`5 / 5 PASS`**），全程 **`0 console.error / 0 pageerror / 0 GeckoConsole / 0 服务端 Traceback`** | **PASS** |
| **代码规范、样式与中文注释红线** | 全仓 **`176 / 176`** 生产 Python + **`1`** 新增测试合计 **`2,005 / 2,005`（100.0%）中文 docstring**；`script.js` 100% 纯 ES5；`test_css_modules` **`43/1/0`**、`!important = 646/735`、`UI_RAW_EXCEPT_LEAKS = 0`、按钮 Emoji = `0` | **PASS** |

---

## 二、4 层角色体系与细粒度权限矩阵

| 角色编码 | 中文标签 | 核心定位与允许范围 | 严格禁止红线 |
| :--- | :---: | :--- | :--- |
| `admin` | 超级管理员 | L0 平台最高运维：全平台账套、全局科目模板、初始化向导、全库备份恢复、全平台健康遥测与成员管理 | — |
| `boss` | 老板 | L1 企业负责人：经营驾驶舱、全报表/账簿/资金/往来/税务/薪酬/固资**只读+导出**、**本企业审计日志必看**、**AI 经营参谋只读分析与 12 项风险体检**、管理名下授权账套下级成员、开关「小微单人自审模式」、`multi` 模式名下新建账套 | 严禁新建/修改/删除/审核/驳回/过账/红冲凭证、期末结账/反结账、AI 直接存凭证草稿、写业务 REST API（403）、提权 `admin`/`boss`/`tenant_admin` 或越权访问未授权账套 |
| `tenant_admin` | 全能企业主 | L1/L2 小微单人老板兼全能财务（100% 兼容既有单测）：具备名下授权账套的老板 + 财务主管全能权限 | 严禁跨未授权账套、平台级全局科目/全库备份/初始化向导及授予 `admin`/`boss`/`tenant_admin` |
| `finance_manager` | 财务主管 | L2-A 主办会计：授权账套全盘做账 + **审核/驳回/过账/红冲**（受「制单 ≠ 审核」约束）+ **期末结账/反结账** + 发票/红章/银行对账/往来/固资/薪酬/税务/预算 + 门户审批转凭证 + AI 规则与知识库管理 + 查看本账套审计日志（`multi` 模式可名下增账套） | 严禁成员账号管理、开关自审模式、删改老板/管理员账号及平台级备份恢复 |
| `accountant_cashier`<br>（兼容 `accountant`） | 会计·出纳 | L2-B 记账会计与出纳一体：制单/改删**本人草稿**/提审、凭证模板与定时草稿、数电票/红章 OCR、**银行账户、扫描版银行流水 PDF 导入、银行对账调节、收付款核销、现金流、回单生草稿**、往来/固资/辅助/税务/薪酬/预算、AI 识票写草稿与全报表查印导出 | 严禁审核/驳回/过账/红冲凭证（含直接过账 `direct_post=True` 返 403）、改删他人草稿、期末结账/反结账、成员管理、系统设置、查看审计日志与门户审批 |
| `viewer` | 只读顾问 | 外部审计/财务顾问：已授权账套报表、账簿、导出与 AI 经营参谋只读问答 | 严禁任何写账、写 REST API（403）、系统设置、成员管理与查看审计日志 |
| `client_portal` | 客户门户 | L3 外部客户自助查账、传票、在线签认对账单与工单协同 | 严禁访问任何内部工作台页面或内部财务接口（403） |

> 平滑保留 `reviewer`（审核员）与 `poster`（过账员）角色以 100% 兼容既有审计与工作流单测。

---

## 三、三路核心实现明细

### 1. 后端 ORM、多账套仓储、服务与安全引擎（`@backend-perf`：18 后端生产文件 + 1 专项测试）
- **多账套模型与幂等迁移（`app/models/user_ledger.py`、`user.py`、`voucher.py`、`__init__.py`、`schema_upgrade.py`、`database/connection.py`）**：
  - 幂等创建 `user_ledgers(id, user_id, ledger_id, role_in_ledger, is_default, created_at)`（`UNIQUE(user_id, ledger_id)`）及索引，新增 `users.account_mode`（`single`/`multi`）与 `vouchers.created_by`；
  - `ensure_customer_backend_schema` 与 `database/connection.init_db` 自动幂等回填存量 `users.ledger_id`（兼容无 `ledger_id` 旧表与 SQLite/PostgreSQL）；升级 `database/connection.py` 连接池按 `DB_PATH` 隔离并新增 `close_pooled_connections()`。
- **核心鉴权与多账套成员管理（`app/repository/auth_repository.py`、`app/services/auth_service.py`）**：
  - 公开 `get_role_label`、`get_effective_role`、`check_permission`、`get_user_ledger_bindings`、`get_authorized_ledger_ids`、`get_authorized_ledgers`、`can_access_ledger`、`create_for_actor`、`set_user_ledgers`、`create_own_ledger`、`update_user_member`（角色/账套/停用/改密即刻递增 `token_version` 踢下线并记审计日志）、`get_members_for_actor`（批量查询零 N+1）；
  - `get_by_id` 与 `authenticate` 输出 `account_mode`、`authorized_ledger_ids`、`role_label`。
- **灵活注册、内控红线与 API 守卫（`registration_service.py`、`api_registration.py`、`ledger_service.py`、`voucher_repository.py`、`voucher_service.py`、`ai_copilot_service.py`、`security.py`、`api_v1.py`、`api_portal.py`、`app.py`）**：
  - `POST /api/v1/auth/register` 支持单/多账套原子建账（1–10 套）与 4 角色白名单，强拦 `admin`/`client_portal` 返回 `403`；
  - `LedgerService.get_self_approval_mode` / `set_self_approval_mode` 控制小微单人自审开关并落审计日志；`VoucherRepository.transition_status` 与 `VoucherService` 在单事务内强制「制单 ≠ 审核」与会计本人草稿归属守卫；
  - `AiCopilotService` `chat`/`process_chat_document`/`save_draft_voucher_from_card` 强制 `boss`/`viewer` 只读分析保护；
  - `app/security.py`、`api_v1.py`、`api_portal.py`、`app.py` 全量接入 `can_access_ledger` 与按账套生效角色 `enforce_permission(..., ledger_id=lid)`，并对已删除/不存在用户或同名异人 Cookie 实施严格 **Fail-Closed** 拒签。

### 2. 应用壳层与动态导航裁剪（`@shell-adapter`：6 文件）
- **`app/components/ui_helpers.py` & `state.py`**：
  - 全覆盖 36 页 `_PAGE_PERMISSIONS` 与合并子页签 `_SUBTAB_PERMISSIONS`，按活动账套 `effective_role` 实时鉴权；
  - `render_sidebar` / `render_mobile_shell` 按角色动态隐藏无权菜单与空分组；顶栏/用户菜单/抽屉展示分色中文角色徽章与 `单账套`/`多账套` 标签；
  - 顶栏与手机上下文条按 `get_authorized_ledgers(user)` 展示多账套下拉切换器，切账套时若 `role_in_ledger` 变化实时刷新角色徽章、侧栏、底栏、待办角标并自动回退无权页；全局搜索与待办通知按角色精准过滤。
- **`app/static/script.js` & `header.css`/`sidebar.css`/`responsive.css`**：支持多账套切角色幂等重绑侧栏滚动与样式零 `!important` 新增。

### 3. 全量业务页与注册/设置界面适配（`@pages-adapter`：24 业务页 + `login.css`）
- **`app/pages/auth.py` & `app/static/style/login.css`**：新增「单一账套 vs 多账套（动态增删 1–10 套）」与 4 角色卡片选择（0 Emoji，全 Material Icons，移动端输入 `>=16px`），注册自动登录并加载全部新账套；释放登录页图层避免遮挡注册弹窗。
- **`app/pages/settings.py`**：按角色裁剪设置页签，升级「成员与权限」支持多账套勾选授权/改角色/重置密码/启停，多账套老板可见名下全部账套成员；「账套与企业」支持 `multi` 模式新建名下账套及开关「小微单人自审模式」。
- **`dashboard.py`、`ai_assistant.py`、`hubs.py`、`journal_*.py` 及全部 15 个业务写页面**：非 `admin` 仪表盘遥测条严格隔离本账套统计（零全库凭证数/库体积泄露）；`ai_assistant.py` 为只读角色呈现「AI 经营参谋 · 只读分析模式」；凭证详情页为制单人呈现琥珀色「制单 ≠ 审核」内控提示；全部业务页按细粒度权限裁剪写按钮与直过入口，多账套审计日志支持查阅名下全部授权账套。

---

## 四、Wave 2 & Wave 3 烧机与安全终审拦截原地清零实录（6 / 6 清零）

| 拦截编号 | 级别与定位 | 实测现象与风险 | 根治落盘 | 复验结果 |
| :---: | :--- | :--- | :--- | :--- |
| **`#281`** | **P0 交互阻塞**<br>`app/static/style/login.css:31` | `.login-page { position: fixed; z-index: 9999 }` 盖死 Quasar `.q-dialog`（`6000`）与 `.q-notifications`（`9500`），点击注册按钮弹窗完全不可见/不可点 | `#283` `@pages-adapter` 将 `.login-page` `z-index` 降至 `100` | `#290` Chrome/WebKit + `#291` 物理平板注册弹窗完全可见可点，`test_css_modules 43/1/0` |
| **`#282`** | **P0 安全漏洞**<br>`app/security.py:493-529, 554-580` | `_check_token_live_async` 与 `_consume_refresh_token_async` 在 `user is None`（账号物理删除或跨库残留 Cookie）时静默放行，幽灵 Cookie 直接以超级管理员登入 | `#285` `@backend-perf` 升级为严格 Fail-Closed：查无 `user_id`、`user_id<=0` 或 `username` 不一致一律即时拒签 401/False，并固化进 `test_rbac_multiledger.test_04` | `#285` 8 套安全回归 `84/84 OK` + `#291` 物理平板删号后刷新即刻踢回登录页 |
| **`#284`** | **P1 跨租户泄露**<br>`app/pages/dashboard.py:105-115, 321` | 新注册多账套老板（名下 0 笔凭证）在仪表盘顶部遥测条看到全平台 `凭证 40 笔 · 账库 7.3 MB`，泄露其他租户汇总数据与物理库体积 | `#286` `@pages-adapter` 仅 `admin` 调用 `_get_system_health()` 并展示全库指标；非 `admin` 仅展示本账套 `VoucherService.count(lid)` 与授权账套数 | `#290` Chrome + `#291` 平板实屏精准显示 `本账套凭证 0 笔 · 授权账套 2 套` |
| **`#287`**<br>**`#288`** | **P0 首屏崩溃**<br>`app/pages/dashboard.py:367` | 新注册 0 凭证租户触发 `_show_guide=True` 分支时引用未定义变量 `_can_create_voucher`，抛 `NameError` 导致首屏「页面加载失败」 | `#289` `@pages-adapter` 修正为 `_can_create_v` 并全扫 41 页 AST 确认 `UNDEFINED_NAMES = 0` | `#290` + `#291` 0 凭证老板登录首屏正常呈现且 `0 Traceback` |
| **`#288`** | **P1 体验缺陷**<br>`app/pages/settings.py:391` | 多账套老板停留在账套 C 给账套 A+B 创建成员后，因列表仅按当前单账套 `lid` 过滤导致新成员“隐身” | `#289` `@pages-adapter` 对多账套负责人调 `get_members_for_actor(actor, ledger_id=None)` 汇总展示名下全部授权账套成员（零跨租户） | `#290` Chrome 3 人立即可见 + `#291` 平板 `accttab` 立即可见 |
| **`#294`** | **P1 跨租户成员越权**<br>`app/services/auth_service.py:496, 528, 713` | `_assert_actor_can_manage_target` 仅校验非空交集且未拦截 `target_lids == []`，存在未绑定孤儿账号劫持与部分交集跨租户停用/改密风险；非 admin 可传空账套制造孤儿账号 | `@backend-perf` 升级为严格 Fail-Closed 子集守卫 `not target_lids or not set(target_lids).issubset(actor_set)`，且非 admin 禁止清空成员账套，补齐 `test_rbac_multiledger.test_04` 3 项安全断言 | `test_rbac_multiledger`（7/7）+ `test_security_p0_fixes`（11/11）+ `test_codex_r2_remediation`（24/24）全绿（`-W error::ResourceWarning`） |

---

## 五、全量验证证据与实拍截图索引

### 1. 19 套自动化测试矩阵（`-W error::ResourceWarning`，`LLM_API_KEY=""`，`OPENAI_API_KEY=""`）
- **`tests/test_rbac_multiledger.py`（新建固化）**：**`7 / 7 OK`**（含删号/幽灵 Cookie/同名异人 Fail-Closed、4 层角色矩阵、多账套差异角色、单/多账套注册与 403 提权拦截、制单≠审核与自审开关、AI 只读、REST 403）；
- **`tests/test_css_modules.py`**：**`43 passed / 1 skipped / 0 failed`**（`!important = 646 / 735`、`vh/dvh = 8/8`、`non-none backdrop-filter = 0`）；
- **`tests/test_mobile_tablet_burnin.py`（隔离端口 `8092`）**：**`4 / 4 OK`**（50 轮 SPA + 20 轮 Portal 压测，`max_overflow_px=0`、8 枚本地 WOFF2 200、`console/page errors=0`、DOM `1154→1179`、Heap `14.37→17.04 MB`、`P50=141ms / P95=296ms`）；
- **其余 16 套核心回归套件**（`test_security_p0_fixes` 11、`test_human_logic_burnin` 9、`test_ai_v2_upgrade` 8、`test_paddleocr_upgrade` 6、`test_p1_p3_upgrade` 7、`test_cross_form_burnin` 12、`test_production_hardening` 7、`test_codex_r2_remediation` 24、`test_chart_analysis` 11、`test_customer_backend` 10、`test_portal_phase2` 11、`test_user_registration` 5、`test_finance_summaries` 5、`test_form_logic_and_merges` 7、`test_invoice_service` 11、`test_accounting_audit_fixes` 6）：**`150 / 150 OK`**；
- **全量总计**：**19 / 19 套件，`204 passed / 1 skipped / 0 failed / 0 ResourceWarning`**；`node --check app/static/script.js` `rc=0`。

### 2. 静态质量与生产库零污染
- **全仓 Python AST 中文 docstring**：追踪生产 Python **`176 / 176` 模块、`1,993 / 1,993` 定义** + 新增 `tests/test_rbac_multiledger.py` **`1 / 1` 模块、`12 / 12` 定义** = **`2,005 / 2,005`（100.0%）**，`MOD_MISS=0 / DEF_MISS=0 / NON_CN=0`；`UI_RAW_EXCEPT_LEAKS = 0`；
- **启服前生产库 `finance_v2.db` 核验（只读 `immutable=1`）**：体积精确 **`7,692,288 B`**，SHA-256 `C1D6C5D9BEC3DBD0A265D5743BFAC44F77EDAB6E954CEC51A324ABDED8E82CC0`（`14:22:27` 因旧 PID `25684` 于 `13:39:58` 收到 `^C` 后的首次只读 WAL checkpoint 更新文件头，实测业务行 `ledgers=2, users=2, vouchers=40, max_id=248, invoices=0, counterparties=0, audit_logs=3` 与表结构 100% 原样完好）。

### 3. 三端真机实屏证据索引（共 17 张闭环截图）
- **Chrome CDP `1280×800` + 真 WebKit 27.2 `iPhone 390×844`（`#290` `@burnin-runner`，6 张）**：
  1. `C:\Users\jimei\.gemini\antigravity\brain\6dcf4bf7-aa41-4370-9e3f-6d5fbac6fd41\rbac_w2_sA_boss_multiledger_dash.png`
  2. `C:\Users\jimei\.gemini\antigravity\brain\6dcf4bf7-aa41-4370-9e3f-6d5fbac6fd41\rbac_w2_sB_boss_ai_readonly.png`
  3. `C:\Users\jimei\.gemini\antigravity\brain\6dcf4bf7-aa41-4370-9e3f-6d5fbac6fd41\rbac_w2_sB_boss_settings_members.png`
  4. `C:\Users\jimei\.gemini\antigravity\brain\6dcf4bf7-aa41-4370-9e3f-6d5fbac6fd41\rbac_w2_sC_ac_voucher_boundary.png`
  5. `C:\Users\jimei\.gemini\antigravity\brain\6dcf4bf7-aa41-4370-9e3f-6d5fbac6fd41\rbac_w2_sD_fm_segregation_block.png`
  6. `C:\Users\jimei\.gemini\antigravity\brain\6dcf4bf7-aa41-4370-9e3f-6d5fbac6fd41\rbac_w2_sE_webkit390_boss_drawer.png`
- **物理平板 `CUBE U78-E` Firefox 143（`#291` `@tablet-tester`，11 张）**：
  1. `C:\Users\jimei\.gemini\antigravity\brain\216a1905-4932-4db4-8c8d-d6c47e634888\rbac_01a_reg_single.png`
  2. `C:\Users\jimei\.gemini\antigravity\brain\216a1905-4932-4db4-8c8d-d6c47e634888\rbac_01c2_dd_check.png`
  3. `C:\Users\jimei\.gemini\antigravity\brain\216a1905-4932-4db4-8c8d-d6c47e634888\rbac_02a_boss_dashboard.png`
  4. `C:\Users\jimei\.gemini\antigravity\brain\216a1905-4932-4db4-8c8d-d6c47e634888\rbac_02b_boss_ledger_switch.png`
  5. `C:\Users\jimei\.gemini\antigravity\brain\216a1905-4932-4db4-8c8d-d6c47e634888\rbac_02c2_boss_drawer_expanded.png`
  6. `C:\Users\jimei\.gemini\antigravity\brain\216a1905-4932-4db4-8c8d-d6c47e634888\rbac_02d_boss_ai_readonly.png`
  7. `C:\Users\jimei\.gemini\antigravity\brain\216a1905-4932-4db4-8c8d-d6c47e634888\rbac_02f_boss_created_member.png`
  8. `C:\Users\jimei\.gemini\antigravity\brain\216a1905-4932-4db4-8c8d-d6c47e634888\rbac_03b2_acct_drawer_expanded.png`
  9. `C:\Users\jimei\.gemini\antigravity\brain\216a1905-4932-4db4-8c8d-d6c47e634888\rbac_03c_acct_journal_entry.png`
  10. `C:\Users\jimei\.gemini\antigravity\brain\216a1905-4932-4db4-8c8d-d6c47e634888\rbac_03g_acct_bank_ocr_ready.png`
  11. `C:\Users\jimei\.gemini\antigravity\brain\216a1905-4932-4db4-8c8d-d6c47e634888\rbac_04_ghost_cookie_kicked.png`

---

## 六、基于 `0768f24` 的精准授权改动文件清单（合计 `52` 文件）

> 严格排除工作区本地 `.claude/settings.local.json` 与 `memory/daily/daily-log.md`。

1. **后端 ORM、仓储、服务、安全引擎与接口（`17` 修改 + `1` 新增）**：
   - `app.py`、`app/security.py`、`app/api_portal.py`、`app/api_registration.py`、`app/api_v1.py`
   - `app/models/{__init__,schema_upgrade,user,voucher}.py` + **新增 `app/models/user_ledger.py`**
   - `app/repository/{auth_repository,voucher_repository}.py`
   - `app/services/{ai_copilot_service,auth_service,ledger_service,registration_service,voucher_service}.py`
   - `database/connection.py`
2. **前端壳层、状态代理、脚本与壳层样式（`6` 修改）**：
   - `app/components/{state,ui_helpers}.py`、`app/static/script.js`、`app/static/style/{header,responsive,sidebar}.css`
3. **前端业务页面与登录页样式（`25` 修改）**：
   - `app/pages/{ai_assistant,audit_log,auth,auxiliary,bank_reconciliation,budget,close_period,counterparties,dashboard,fixed_assets,hubs,import_export,invoices,journal_actions,journal_detail,journal_form,journal_form_v2,journal_list,multi_currency,payroll,scheduled_vouchers,settings,tax,voucher_template}.py`（24 文件）
   - `app/static/style/login.css`
4. **测试、归档报告与目录索引（`2` 新增 + `1` 刷新）**：
   - **新增 `tests/test_rbac_multiledger.py`**
   - **新增 `docs/audit-reports/rbac_multiledger_v21.md`**（本报告）
   - **刷新 `docs/TREE_INDEX.md`**（连续两次运行验证 SHA-256 字节幂等）
