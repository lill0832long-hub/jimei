# Nivo V2.1 人为使用逻辑全功能进入/退出高强度烧机排查与闭环总报告

> **审计基准提交**：`36af94e`（分支 `feature/quantum-ui`）  
> **测试模式**：五路并行混沌建账（Wave 1）→ 三路严格独占根治（Wave 2）→ 双浏览器 + 物理平板真机二轮验尸与拦截原地清零（Wave 3A）→ 归档、索引幂等刷新与严格只读终审（Wave 3B）  
> **覆盖范围**：全功能页面进入/退出、浏览器前进/后退与 F5 刷新、账套/期间切换、多 Tab 关闭保护、表单防连点幂等、并发与跨账套状态机、客户门户双角色 Cookie 与只读预览、移动端/平板横竖屏旋转与焦点管理  
> **零污染红线**：全程运行于独立 `%TEMP%` WAL 快照库与隔离测试端口（`8091`/`8092`），生产库 `E:\ClaudeCode\my-project\finance_v2.db` 保持 **`7,692,288 B`** / SHA-256 `82384C91B5C2E5A816CE06556A1FAD2729883976ADD92CC443682AB48247816B` 零变动；源码树不存在 `app/pages/exports/`。

---

## 一、执行结论总览

| 评估维度 | 本轮实测结果 | 达标结论 |
| :--- | :--- | :---: |
| **五路混沌发现缺陷总量（去重）** | 汇总后端 `HLB-BE-01`–`12`、壳层 `HLB-SH-01`–`12`、页面 `HLB-PG-01`–`14`、双浏览器 `HLB-BR-01`–`10`、物理平板 `HLB-TAB-01`–`07` 共 **42 项真实 P0/P1/P2 缺陷** + Wave 3A 二轮真机拦截 **4 项残余/回归瑕疵（`#259` 2 项 + `#262` 2 项）** | **46 / 46 全部清零** |
| **全量自动化回归矩阵（18 套件）** | `-W error::ResourceWarning` 门禁下 **`197 passed / 1 skipped / 0 failed / 0 ResourceWarning`**（含新建 `tests/test_human_logic_burnin.py` **`9 / 9 OK`**） | **PASS** |
| **双浏览器真实交互验尸** | Chrome CDP `1280×800` + 真 WebKit 27.2 `390×844`（隔离端口 `8092`）：**`14 / 14 PASS`**，`console.error = 0`、`pageerror = 0`、服务端 `Traceback = 0` | **PASS** |
| **物理平板真机实屏验尸** | `CUBE U78-E`（Android 6.0 / Firefox 143，`683×910dp` 竖屏 + `910×683dp` 横屏，隔离端口 `8091`）：**`9 / 9 PASS`**，`GeckoConsole = 0`、服务端 `Traceback = 0` | **PASS** |
| **代码质量、样式与中文注释红线** | 全仓 **`175 / 175`** 生产 Python + **`1`** 专项测试合计 **`1,926 / 1,926`（100.0%）中文 docstring**；`script.js` `node --check` 100% 纯 ES5 + **`81 / 81` 中文注释**；`test_css_modules` **`43/1/0`**、`!important = 646/735`、`vh/dvh = 8/8`、`non-none backdrop-filter = 0`、`UI_RAW_EXCEPT_LEAKS = 0` | **PASS** |
| **生产库零污染与现网存活** | `finance_v2.db` 保持 **`7,692,288 B`** / SHA-256 `82384C91B5C2E5A816CE06556A1FAD2729883976ADD92CC443682AB48247816B` 零改动；现网 `8090` 零扰动 | **PASS** |

---

## 二、Wave 1 建账与 Wave 2 三路根治全量闭环清单

### 1. 服务端、仓储、路由与主入口闭环（`@backend-perf`：16 后端文件 + 1 新建烧机套件）

| 缺陷编号 | 缺陷现象与根因 | 根治方案与落盘文件 | 闭环验证 |
| :--- | :--- | :--- | :--- |
| **`HLB-BE-01`**<br>**`HLB-BE-12`** | 凭证与发票生凭证使用 `COUNT(*)+1` 生成凭证号，删除任意草稿后新建必爆 `UNIQUE constraint failed: vouchers.voucher_no` | `app/repository/voucher_repository.py` 新增 `next_voucher_no_in_session(session, ledger_id)` 按 `MAX(seq)+1` 发号并带碰撞检测；`app/repository/invoice_repository.py` 两个生成入口全面复用 | `test_human_logic_burnin.test_01` + `#261` UI 删草稿 `PZ01000030` 后顺延 `PZ01000032` |
| **`HLB-BR-01`**<br>**`HLB-BE-09`** | 连点保存草稿/直接过账并发落库多张重复凭证；省略 `ledger_id` 调用 `update`/`delete` 会绕过草稿状态锁 | `app/services/voucher_service.py` 为 `create` 增加可选 `idempotency_key`（按 `(db_scope, ledger_id, key)` 单飞锁 + 30s 幂等重放，不传键 100% 向后兼容）；`update`/`delete` 默认强制草稿/驳回状态锁 | `test_human_logic_burnin.test_02` + `#261` 0ms 三连击仅入库 1 张 `PZ01000031` |
| **`HLB-BE-02`** | 银行流水重复导入/连点产生双倍脏流水，而简单主键去重又会误杀同日真实等额多笔转账 | `app/repository/account_repository.py` 升级 `get_write_db()` 并按 `(bank_account_id, transaction_date, debit, credit, summary, reference_no)` 频次差集精准去重 | `test_human_logic_burnin.test_03`（首次 3 条含同日双笔，重导 0 条，增量补 1 条） |
| **`HLB-BE-03`** | 客户门户传票可被并发/重复一键转凭证或转发票；已结账期间转发票失败时残留孤儿发票 | `app/services/portal_service.py` 增按 `(ledger_id, doc_id)` 互斥锁并严拒已 `booked`/`linked_voucher_no` 重复转换；`convert_document_to_invoice(..., auto_voucher=True)` 切至 `create_invoice_and_voucher_atomic` 保证零孤儿发票 | `test_human_logic_burnin.test_04`（结账期失败 0 孤儿且保持 `pending`，开放期二次转换拦截） |
| **`HLB-BE-04`** | 固定资产处置未校验重复处置与跨账套归属，折旧与处置未使用独占写事务 | `app/repository/fixed_asset_repository.py` + `app/services/fixed_asset_service.py` 切 `get_write_db()`，拦截已处置重复操作并支持 `ledger_id` 越权校验 | `test_human_logic_burnin.test_05` |
| **`HLB-BE-05`** | 应收应付确认/核销 `_create_linked_voucher` 绕过已结账期间硬锁；`void_bill` 未使用独占写锁 | `app/repository/counterparty_repository.py` 在 `_create_linked_voucher` 强制 `_is_period_closed_in_session` 拦截，并切 `void_bill` 至 `get_write_db()` | `test_human_logic_burnin.test_06` |
| **`HLB-BE-08`** | 未结账期间反结账返回误导性成功；存在未过账草稿时仍允许期末结账 | `app/repository/period_repository.py` 切 `get_write_db()`，结账前强拦同月未过账草稿及重复结账，开放期反结账明确返回 `{"success": False, ...}` | `test_human_logic_burnin.test_07` |
| **`HLB-BE-10`**<br>**`HLB-BE-11`** | AI 副驾驶草稿卡、银行回单生凭证连点易重入；定时凭证绕过 `VoucherService.create` 结账硬锁且存在 SQLite 嵌套写锁 | `app/services/ai_copilot_service.py` 与 `app/services/einvoice_parser.py` 落地 5s DB-scoped 内容指纹/幂等键单飞防重（返回 `deduplicated`）及学习记忆失效；`app/services/voucher_service.py` + `database/voucher.py` 统一经 `VoucherService.create` 落库 + 10s 单飞防重 | `test_human_logic_burnin.test_08` + `test_ai_v2_upgrade` 8/8 |
| **`HLB-BE-06`**<br>**`HLB-BE-07`**<br>**`HLB-SH-01`** | 门户登出未清净 3 枚 Cookie、会计登录残留门户 Cookie；API 响应缺 `no-store` 存在后退缓存隐患；主入口缺断连注销、`/?page=&subtab=` 启动恢复、`nivo-popstate` 回放及直达 302 路由 | `app/api_portal.py` + `app/api_v1.py` 双角色登出/登录交叉清扫 Cookie；`app/routes.py` 对非 `/static/*` 附加 `Cache-Control: no-store, no-cache, must-revalidate` + `Pragma: no-cache`；`app.py` 接入 `on_disconnect -> state.drop_client`、未登录 `state.reset_current`、`get_page_render` + `_can_access_page` 强校验恢复、`nivo-popstate` 无压栈回放及 `/login` `/ai` `/journal` `/invoices` `/bank-reconciliation` `/portal` 302 直达 | `test_human_logic_burnin.test_09`（含真实加载 `app.py` 捕获并修复 `PAGE_REGISTRY → get_page_render`）+ `#261` `HLB-BR-04` |

### 2. 应用壳层、状态代理与交互脚本闭环（`@shell-adapter`：4 独占文件）

| 缺陷编号 | 缺陷现象与根因 | 根治方案与落盘文件 | 闭环验证 |
| :--- | :--- | :--- | :--- |
| **`HLB-SH-01`**<br>**`HLB-BR-04`**<br>**`HLB-TAB-06`** | SPA 切页未同步 URL 与浏览器历史栈，导致 F5 退回仪表盘、浏览器/Firefox 返回键直接踢出应用 | `app/static/script.js` 落地 `window.nivoRouter`（`syncUrl`/`parseLocation`/首屏 `replaceState`/`popstate` 派发 `nivo-popstate`）；`app/components/ui_helpers.py` 升级 `navigate(page, subtab=None, push_history=True)` + `sync_url_subtab()` | `#261` `HLB-BR-04`（Back×4 / Forward×2 / F5 全准）+ `#265` `HLB-TAB-06`（Firefox `←` 顺滑回退） |
| **`HLB-SH-02`**<br>**`HLB-SH-11`** | `State` 瞬态字段未显式声明、登出未清空旧会话态、脱栈回调污染 `_default` 导致跨客户端串台 | `app/components/state.py` 显式声明全部瞬态字段，落地 `bump_nav_generation()`、`clear_page_transient()`、`clear_ledger_scoped()`、`reset_current()`、`drop_client(cid)` 与只读 `_init_snapshot` | `#254` 10 组壳层状态机断言 + `test_cross_form_burnin` 12/12 |
| **`HLB-SH-03`**<br>**`HLB-SH-04`**<br>**`HLB-TAB-05`** | 切账套残留脏钻取/选中凭证、空账套年月异常、红点不刷新；长页切页未归零 `scrollTop` 呈现假白屏 | `app/components/ui_helpers.py` 落地 `_prepare_route_exit()`、`_apply_ledger_change()`、`resolve_active_ledger_id()`、`sync_shell_selectors()`、`refresh_ledger_selector()`、`refresh_notif_badge()`；`script.js` 落地 `window.nivoResponsive.resetScroll()` 立即+rAF 双阶段归零滚动条 | `#261` `HLB-BR-06` + `#265` `HLB-TAB-05`（`scrollTop=0` 零假白屏） |
| **`HLB-SH-05`**<br>**`HLB-SH-06`**<br>**`HLB-BR-07`**<br>**`HLB-BR-08`** | 桌面/移动搜索跳转子页不统一且不清空搜索框；同 Hub 待办跳转被吞；主菜单重进合并工作台死粘旧子页 | `ui_helpers.py` 统一凭证→`journal/list`、科目→`general_ledger/detail`（跳前清桌面搜索框、待办先关窗延迟传 `subtab`、`drill_down_to_voucher` 强制 `list`、主菜单重进复位首子页） | `#261` `HLB-BR-07` / `HLB-BR-08` |
| **`HLB-SH-07`**<br>**`HLB-TAB-01`**<br>**`HLB-TAB-03`** | 关闭非激活 Tab 会重建当前内容区毁掉未保存表单；钻取 `reports_center`/`voucher_detail` 后侧栏高亮丢失或回弹仪表盘 | `ui_helpers.py` 区分非激活/激活关闭（关闭非激活 Tab 仅重绘 `_rebuild_tab_bar()`）；服务端+前端双端归一化全部 22 个合并别名与归属分组同步展开高亮 | `#261` `HLB-SH-07` + `#265` `HLB-TAB-01` / `HLB-TAB-03` |
| **`HLB-SH-08`**–**`10`**<br>**`HLB-BR-09`**<br>**`HLB-PG-02`**（JS） | 旋转时 `closeDrawer()` 误破活动 `.q-dialog`、Escape 穿透弹窗、离屏残留 `ios-keyboard-open` 与浮层、WebKit `ResizeObserver loop` 噪音、`_getActiveVcTable()` 错命中保活隐藏表 | `app/static/script.js`（1,802 行纯 ES5，`81/81` 中文注释，`console.*=0`）幂等重绑抽屉遮罩、护航 `.q-dialog` 与 `Escape`、增加 `ResizeObserver` 噪音护栏、优先定位可见 `.q-dialog .vc-editor-root #vcTable`；`app/static/style/responsive.css` 收紧横屏 `@media (max-height: 720px)` AI 聊天区高度（`#264`） | `#261` `HLB-BR-09` / `HLB-PG-02` + `#265` `HLB-TAB-07` |

### 3. 全量业务页面与模块样式闭环（`@pages-adapter`：36 业务页 + 2 业务 CSS）

| 缺陷编号 | 缺陷现象与根因 | 根治方案与落盘文件 | 闭环验证 |
| :--- | :--- | :--- | :--- |
| **`HLB-PG-01`** | `audit_log.py` 使用进程级全局 `_audit_tables`，多会话并发串改并引发 `is_deleted` 异常 | `app/pages/audit_log.py` 改为 `render_audit_log()` 局部闭包持有 `table_ref` 并校验 `is_deleted` | `#257` AST/回归验证 |
| **`HLB-PG-02`** | 移动端/平板编辑凭证弹窗点「添加分录行」错改保活录入页的隐藏表 | `journal_form.py` + `journal_form_v2.py` 落地 `addRowOrCard()` 与 `v5rebuildTable` 可见根优先精准定位 | `#261` 真 WebKit 390（弹窗 `2→3`、保活页 `2→2`）+ `#265` 平板实增第 7 行 |
| **`HLB-BR-01`**<br>**`HLB-PG-07`**<br>**`HLB-PG-09`** | 凭证表单及 9 个核心业务写页面缺少前端防连点锁与安全延迟跳页；驳回/删除状态迁移不连贯 | `journal_form.py` / `journal_form_v2.py` 落地单飞 `submit_lock` + 立即禁用双按钮 + `idempotency_key` 透传 + `ui.timer(0.05)` 跳页；`journal_actions.py`、`invoices.py` 等全部写入口补齐 `busy` 锁与删除自动退回列表 | `#261` `HLB-BR-01` + `test_human_logic_burnin` |
| **`HLB-BR-02`** | 顶栏切换 `2023` 年进入 `经营分析 → 期间对比` 爆 `ValueError` | `app/pages/compare.py` + `app/pages/portal.py` 动态生成 `min(2020, cur_sel)..max(2031, cur_year+3)` 年份选项 | `#261` `HLB-BR-02`（0 `ValueError`） |
| **`HLB-BR-03`**<br>**`HLB-PG-14`** | 初始化向导按 ESC 留白屏、无退出入口、回退 Step 2 制造孤儿账套、完成不刷新账套下拉 | `app/pages/setup_wizard.py` 增加顶栏「退出向导」+ `hide`/ESC 回调回落仪表盘 + 底层兜底卡 + 5 步进度条实时重绘 + 复用已建 `ledger_id` + `refresh_ledger_selector()` | `#261` `HLB-BR-03`（点退出/ESC 均平稳回仪表盘，0 白屏） |
| **`HLB-PG-03`**<br>**`HLB-PG-08`**<br>**`HLB-TAB-04`**<br>**`HLB-TAB-07`** | AI 聊天缓存无界且未按用户隔离；8 处异步回调缺离页代数校验；「去凭证页编辑」丢失分录；竖屏工具箱无返回出口；横屏占位符折行 | `app/pages/ai_assistant.py` 改有界 `OrderedDict(64)` 按 `(user_id, ledger_id)` 隔离并导出 `clear_user_chat_cache`；8 处回调补 `is_deleted` + `ledger_id` + `nav_generation` 校验；草稿经 `state._pending_ai_voucher_draft` 完整回填；`doc_context` 持久化；竖屏加「↑ 返回对话」条与平滑滚回；上传弹窗 `no-refocus`；占位符精简单行 | `#261` `HLB-BR-05` / `HLB-BR-09` + `#265` `HLB-TAB-04` / `HLB-TAB-07` |
| **`HLB-PG-04`** | 会计端「预览客户视图」未禁用写控件，存在误写生产库隐患且样式外溢 | `app/pages/portal.py` + `app/pages/counterparties.py` 严格限定 `.portal-shell`/`.portal-preview-scope` 作用域，`embedded_preview=True` 挂只读警示条并禁用/拦截全部写入 | `#261` `HLB-PG-04`（只读保护横幅与禁写实测通过） |
| **`HLB-PG-05`**<br>**`HLB-BR-05`**<br>**`HLB-BR-06`**<br>**`HLB-TAB-02`**<br>**`HLB-PG-10`** | 凭证详情无返回出口且空态半屏空白；窄屏点详情被挤出屏幕；桌面 1280 列表「套打」列裁切；明细账/总账缺一键清筛选 | `journal_detail.py` 补「返回凭证列表」与规范 `EmptyState` + 三段式详情弹窗；`journal_list.py` 窄屏直弹详情弹窗、草稿卡增直达「编辑」、钻取自动切 `all`、`table-layout: fixed` 防右缘裁切；明细账/总账加「清除筛选」 | `#261` `HLB-BR-06`（`a4ClippedPx=0`）+ `#265` `HLB-TAB-02` |
| **`HLB-PG-06`**<br>**`HLB-PG-11`**–**`13`**<br>**`HLB-BR-10`** | 报表切期间未同步壳层选择器；`import_export.py` 在源码树建 `app/pages/exports`；24 页账套兜底分散且存在非管理员越权回落首账套风险 | 6 报表页同步 `sync_shell_selectors()`，4 Hub 同步 `sync_url_subtab()`；`import_export.py` 导出改用 `%TEMP%\nivo_exports`；`charts.py` 改有界 `OrderedDict(256)`；24 页统一收敛至 `resolve_active_ledger_id()` 并清零 13 处冗余 `LedgerService` 导入 | `#261` `HLB-BR-10`（`app/pages/exports` 不存在）+ `#257` 41 页 AST 0 缺陷 |

---

## 三、Wave 3A 二轮对抗验尸拦截与原地清零实录

| 轮次与来源 | 拦截问题与级别 | 根因定位 | 修复落盘 | 复验结论 |
| :--- | :--- | :--- | :--- | :--- |
| **拦截 #1（`#259` `@burnin-runner`）** | **P0 回归**：桌面/平板列表点击凭证号抛 `TypeError: Cannot read properties of undefined (reading 'innerWidth')` | `app/pages/journal_list.py:226` `add_slot("body-cell-voucher_no")` 使用了 Vue 3 编译模板不可见的裸 `window.innerWidth` | `#260` `@pages-adapter` 改用 Quasar 原生 ES5 表达式 `($q && $q.screen && $q.screen.width ? $q.screen.width : 1280) <= 1024`，全仓 `add_slot` 扫描 `bad_slots = 0` | `#261` Chrome + `#265` 物理平板横屏点 `PZ-202605-CLOSE` 均零报错弹详情 |
| **拦截 #2（`#259` `@burnin-runner`）** | **P2 残余**：桌面 `1280×800` 左侧凭证列表「套打 / A4」按钮右缘裁切 `19px`（`a4BtnRight=882 > cardRight=863`） | 表格未启用固定列宽布局，摘要列撑宽导致最右操作列溢出卡片 | `#260` `@pages-adapter` 在 `journal_list.py` 与 `journal.css` 落地 `table-layout: fixed` + 固定 5 列总宽 `394px` + 摘要截断悬浮提示 + 紧凑 `A4` 按钮 | `#261` 复测 **`a4ClippedPx = 0`**（`a4BtnRight=840 <= cardRight=863`）+ `#265` 平板横屏 6 列完整无裁切 |
| **拦截 #3（`#262` `@tablet-tester`）** | **P1 真机残余**：`CUBE U78-E` 竖屏 `683×910dp` `/ai` 点「工具箱」触发横向折列露边 `8–10px` | `dashboard.css:962-972`（`.ai-split-layout`）与 `journal.css:440-450`（`.journal-split-row`）使用 `flex-direction: column; flex-wrap: wrap;` + `flex: 0 0 100%` | `#263` `@pages-adapter` 改为 `flex-wrap: nowrap;` + 子列 `flex: 0 0 auto;` | `#265` 真机复测竖屏工具箱与对话区均纯纵向堆叠、零横向折列露边 |
| **拦截 #4（`#262` `@tablet-tester`）** | **P2 真机残余**：`CUBE U78-E` 横屏 `910×683dp`（含 Firefox 地址栏有效高 `~564dp`）`/ai` 长对话下底部输入栏被下缘裁切一半 | `@media (max-height: 720px)` 下 `.chat-messages` `max-height: calc(100dvh - 300px)` 偏高约 `35–45dp` | `#263`（`dashboard.css:878-884`）+ `#264`（`responsive.css:543-550`）同步收紧至 `min-height: 130px; max-height: calc(100vh - 348px); max-height: calc(100dvh - 348px);` | `#265` 真机复测长对话 `scrollTop=0` 下输入栏与发送按钮 100% 完整落屏、占位符单行清晰 |

---

## 四、可复现测试矩阵与三端真机实证汇总

### 1. 全量 18 套自动化测试矩阵（`-W error::ResourceWarning`，`LLM_API_KEY=""`，`OPENAI_API_KEY=""`）

| 测试套件 | 用例数 | 结果 | 关键覆盖点 |
| :--- | :---: | :---: | :--- |
| `tests/test_human_logic_burnin.py`（**新建固化**） | 9 | **9/9 OK** | `HLB-BE-01`–`12`、`HLB-BR-01`、双角色 Cookie 清扫、`no-store`、`app.py` 真实加载与 6 路直达 302 |
| `tests/test_css_modules.py` | 44 | **43 passed / 1 skipped** | `!important = 646/735`（`responsive.css = 17/22`）、`vh/dvh = 8/8`、`non-none backdrop-filter = 0` |
| `tests/test_mobile_tablet_burnin.py`（隔离端口 `8092`） | 4 | **4/4 OK** | 50 轮 SPA + 20 轮 Portal 烧机、`max_overflow_px=0`、8 枚本地 WOFF2 200、`console/page errors=0`、DOM `1146→1171`、Heap `14.35→17.14 MB`、`P50=141ms / P95=281ms` |
| `tests/test_ai_v2_upgrade.py` | 8 | **8/8 OK** | 12 本地工具、红章 HSV 核验、Few-Shot、扫描流水、长 PDF RAG、VLM 门控、12 项风险、MCP stdio |
| `tests/test_paddleocr_upgrade.py` | 6 | **6/6 OK** | 离线 PP-OCRv4 + Spatial KIE 与真实发票回单 |
| 其余 13 套核心后端回归套件（`test_p1_p3_upgrade` 7、`test_cross_form_burnin` 12、`test_production_hardening` 7、`test_security_p0_fixes` 11、`test_codex_r2_remediation` 24、`test_chart_analysis` 11、`test_customer_backend` 10、`test_portal_phase2` 11、`test_user_registration` 5、`test_finance_summaries` 5、`test_form_logic_and_merges` 7、`test_invoice_service` 11、`test_accounting_audit_fixes` 6） | 127 | **127/127 OK** | 全业务账务勾稽、跨表烧机、安全红线、生产加固、客户门户与报表核对 |
| **合计（18 套件）** | **198** | **`197 passed / 1 skipped / 0 failed`** | **`0 ResourceWarning`，`node --check app/static/script.js` `rc=0`** |

### 2. 静态质量、中文注释与安全红线实扫

- **全仓生产 Python 源码（`app.py`、`app/`、`database/`、`migrations/`、`scripts/`）**：**`175 / 175` 模块、`1,912 / 1,912` 类/函数/方法/嵌套函数 100.0% 中文 docstring**（`MOD_MISS = 0`、`DEF_MISS = 0`、`NON_CN = 0`）；
- **新建烧机测试套件 `tests/test_human_logic_burnin.py`**：**`1 / 1` 模块、`14 / 14` 类/函数/方法/嵌套函数 100.0% 中文 docstring**（合计 **`176` 文件 / `1,926` 定义零缺失**）；
- **前端脚本 `app/static/script.js`**：`1,802` 行，`node --check` 通过，**100% 纯 ES5**，`console.* = 0`，**`81 / 81` 命名函数/方法/导出 100% 中文注释**；
- **安全与卫生红线**：`UI_RAW_EXCEPT_LEAKS = 0`、`app/pages/exports` 不存在、零模型权重入库。

### 3. 三端真机闭环证明截图索引（共 15 张实屏证据）

- **Chrome CDP `1280×800` + 真 WebKit 27.2 `390×844`（`#261` `@burnin-runner`，6 张）**：
  1. `C:\Users\jimei\.gemini\antigravity\brain\6dcf4bf7-aa41-4370-9e3f-6d5fbac6fd41\wave3a_pass_br01_single_voucher.png`（`HLB-BR-01`：0ms 三连击仅入库 1 张 ¥888 凭证，A4 零裁切）
  2. `C:\Users\jimei\.gemini\antigravity\brain\6dcf4bf7-aa41-4370-9e3f-6d5fbac6fd41\wave3a_pass_br02_year2023_compare.png`（`HLB-BR-02`：2023 年期间对比零 `ValueError`）
  3. `C:\Users\jimei\.gemini\antigravity\brain\6dcf4bf7-aa41-4370-9e3f-6d5fbac6fd41\wave3a_pass_br04_history_f5.png`（`HLB-BR-04`：Back/Forward 及 F5 精准保页与子标签）
  4. `C:\Users\jimei\.gemini\antigravity\brain\6dcf4bf7-aa41-4370-9e3f-6d5fbac6fd41\wave3a_pass_br05_ai_prefill.png`（`HLB-BR-05`：AI 发票草稿点「去凭证页编辑」完整回填）
  5. `C:\Users\jimei\.gemini\antigravity\brain\6dcf4bf7-aa41-4370-9e3f-6d5fbac6fd41\wave3a_pass_br06_ledger_switch_clean.png`（`HLB-BR-06`：切账套 1→2 规范空态卡且 1280 套打列零裁切）
  6. `C:\Users\jimei\.gemini\antigravity\brain\6dcf4bf7-aa41-4370-9e3f-6d5fbac6fd41\wave3a_pass_br09_webkit_rotate.png`（`HLB-BR-09`：真 WebKit 390 AI 上传弹窗横竖屏旋转完好保留且零报错）
- **物理平板 `CUBE U78-E` Firefox 143（`#265` `@tablet-tester`，9 张）**：
  1. `C:\Users\jimei\.gemini\antigravity\brain\216a1905-4932-4db4-8c8d-d6c47e634888\w3_01_tab01_sidebar_synced.png`（`HLB-TAB-01`：KPI 钻取报表中心侧栏同步展开高亮）
  2. `C:\Users\jimei\.gemini\antigravity\brain\216a1905-4932-4db4-8c8d-d6c47e634888\w3_02_tab06_back_to_ai.png`（`HLB-TAB-06`：Firefox 返回键顺滑回退 AI 助手）
  3. `C:\Users\jimei\.gemini\antigravity\brain\216a1905-4932-4db4-8c8d-d6c47e634888\w3_03_pg02_edit_row_added.png`（`HLB-PG-02`：编辑弹窗内添加分录行实增第 7 行）
  4. `C:\Users\jimei\.gemini\antigravity\brain\216a1905-4932-4db4-8c8d-d6c47e634888\w3_04_tab03_form_preserved.png`（`HLB-TAB-03`：关闭非激活 Tab 保留未保存摘要 `HLB-UNSAVED-999`）
  5. `C:\Users\jimei\.gemini\antigravity\brain\216a1905-4932-4db4-8c8d-d6c47e634888\w3_r2_01_tab04_toolbox_clean.png`（`HLB-TAB-04`：竖屏工具箱纵向堆叠零露边且含返回对话条）
  6. `C:\Users\jimei\.gemini\antigravity\brain\216a1905-4932-4db4-8c8d-d6c47e634888\w3_r2_02_tab04_chat_clean.png`（`HLB-TAB-04`：点 12 项风险体检平滑滚回对话区零露边）
  7. `C:\Users\jimei\.gemini\antigravity\brain\216a1905-4932-4db4-8c8d-d6c47e634888\w3_06_tab05_scrolltop_zero.png`（`HLB-TAB-05`：底部导航切回 AI 归零顶部零假白屏）
  8. `C:\Users\jimei\.gemini\antigravity\brain\216a1905-4932-4db4-8c8d-d6c47e634888\w3_r2_03c_tab07_landscape_ai_top.png`（`HLB-TAB-07`：横屏三栏 AI 输入栏完整落屏占位符单行）
  9. `C:\Users\jimei\.gemini\antigravity\brain\216a1905-4932-4db4-8c8d-d6c47e634888\w3_r2_04b_vno_retry.png`（`#260` 复核：横屏点击凭证号无报错弹出三段式详情弹窗）

---

## 五、本轮精准授权改动文件清单（合计 `61` 文件）

> **说明**：工作区另有 `.claude/settings.local.json` 与 `memory/daily/daily-log.md` 两份本地辅助配置/日志，不属于本次产品代码改动，提交时严格排除；`finance_v2.db` 保持零变动。

1. **后端主入口、路由、仓储、服务与底层库（`16` 修改）**：
   - `app.py`、`app/routes.py`、`app/api_portal.py`、`app/api_v1.py`
   - `app/repository/{account,counterparty,fixed_asset,invoice,period,voucher}_repository.py`（6 文件）
   - `app/services/{ai_copilot_service,einvoice_parser,fixed_asset_service,portal_service,voucher_service}.py`（5 文件）
   - `database/voucher.py`
2. **前端壳层、状态代理与交互脚本（`4` 修改）**：
   - `app/components/{state,ui_helpers}.py`、`app/static/script.js`、`app/static/style/responsive.css`
3. **前端业务页面与模块样式（`38` 修改）**：
   - `app/pages/{account_ledger,ai_assistant,audit_log,auth,auxiliary,bank_reconciliation,budget,cash_flow,cash_flow_statement,charts,close_period,compare,counterparties,fixed_assets,general_ledger,hubs,import_export,invoices,journal_actions,journal_detail,journal_form,journal_form_v2,journal_list,multi_currency,payroll,portal,reports,reports_balance_sheet,reports_center,reports_income_statement,scheduled_vouchers,settings,setup_wizard,tax,trial_balance,voucher_template}.py`（36 文件）
   - `app/static/style/{dashboard,journal}.css`（2 文件）
4. **新增固化烧机回归测试、审计归档与目录索引（`3` 新增/刷新）**：
   - `tests/test_human_logic_burnin.py`（新增）
   - `docs/audit-reports/human_logic_burnin_closure_v21.md`（本报告，新增）
   - `docs/TREE_INDEX.md`（经 `scripts/generate_tree_index.py` 连续两次运行校验 SHA-256 字节幂等刷新）
