# Nivo V2.1 再次全链路深度功能烧机与 6 项隐藏缺陷闭环验收报告（Round 2）

- **基线版本**：`feature/quantum-ui` / `master` @ `a98f4c5`
- **归档日期**：2026-12-05
- **品牌与标识**：`Nivo`（`VERSION = "2.1.0"`），`BRAND_NAME` 与 `finance-logo.svg` 零改动
- **授权变更规模**：精确 **10 个授权文件**（9 修改 + 1 新增，严格排除本地 `.claude/settings.local.json` 与 `memory/daily/daily-log.md`）
- **核心成果**：通过「从 0 开户到月末结账/反结账/热备还原一镜到底分厘级烧机」+「全 37 页 × 32 子页签 Chrome/真 iOS WebKit 交互点击烧机」+「物理安卓平板四角色完整工作日烧机」，**精准抓获并原地根治 6 处隐藏真实 P0/P1 缺陷（4 处 P0 + 2 处 P1）**，终轮全部维度 **0 P0 / 0 P1 / 0 P2**，生产库 `finance_v2.db` 100% 零污染（`7,692,288 B`，SHA-256 `846B1655FA8F3FF066B8CB8EB90DDA8B5B9418DF4F5F899D95652FB88199A265`）。

---

## 一、深度烧机抓获并原地闭环的 6 项隐藏真实缺陷

| 缺陷编号 | 级别 | 发现途径与定位 | 真实根因与危害 | 修复落点与复测结果 |
|---|---|---|---|---|
| **`FBI-BR-01`** | **P0** | Chrome `1280×800` 实点「固定资产 → 新增资产」 | `app/pages/fixed_assets.py:175-180` `_show_add_dialog` 向 NiceGUI `ui.select` 传入 `list[dict]` 而非 `dict` 映射，点击按钮当场抛出 `ValueError: Invalid value: straight_line`，弹窗完全打不开（死按钮） | 改为标准字典 `{"straight_line": "直线法", ...}` 并清理 toast 冗余 Emoji；全仓 42 页 AST 核实仅此 1 处；Chrome 实点弹窗并成功新建 `FA-FBI-99` |
| **`FBI-BE-01`** | **P1** | 全新隔离库一镜到底建凭证模板 | `database/connection.py:656` `CREATE TABLE voucher_templates` 漏建 ORM 所需的 `category` 与 `is_system` 两列，导致全新云主机初始化库调用 `VoucherService.create_template` 必报 `sqlite3.OperationalError` 崩溃（全仓 ORM 对表结构核实仅此 1 表漂移） | `database/connection.py` 补齐两列 DDL + `app/models/schema_upgrade.py` `_COLUMN_MIGRATIONS` 增加幂等补列；新增 `test_07` 回归锁定 |
| **`FBI-BE-02`** | **P0** | AI 资产负债表工具与正式报表分厘级勾稽 | `app/services/ai_copilot_service.py:436` 误读 `bs.get("total_liabilities")` 而非正式报表键 `"total_liab"`，导致 AI 与 MCP `nivo_query_financial_summary` 对有负债账套恒报 `负债合计 ¥0.00 / 负债率 0.0% / 恒等式差额 ¥21,940.00` | 优先读取 `bs.get("total_liab")`（兼容回落 `total_liabilities`）；复测 AI/正式报表负债差额 **`¥0.0000`** |
| **`FBI-BE-03`** | **P0** | AI 应收/应付账龄工具与正式 AR 报表勾稽 | `app/services/ai_copilot_service.py:557-558` 从顶层读取不存在的 `total_unpaid_fen` / `overdue_fen` 而非 `rep["summary"]["total_remaining_fen"]` / `summary["overdue_fen"]`，导致 `¥60,000` 逾期应收在 AI 侧恒返回 `¥0.00` | 精准读取 `summary.total_remaining_fen` / `summary.overdue_fen`、聚合 `rows` 六档账龄并透传 `as_of_date`；复测未结/逾期均与正式报表 **`¥0.0000`** 偏差 |
| **`FBI-BE-04`** | **P0** | 12 项风险体检与集团总览联动勾稽 | `app/services/analysis_service.py:106` 同样误读 `bs.get("total_liabilities")`，导致规则 1 负债率失效、规则 6 对 100% 平衡账套误报高危 `TRIAL_BALANCE_IMBALANCE`（`risk_score` 误扣至 `78` 并级联触发集团总览将健康公司误标「预警」） | 修正读取 `bs.get("total_liab")` 并全仓核查 0 处残余字段错配；复测平衡账套 `total_liab = ¥21,940.00`、`risk_score = 100`、`anomalies = []` |
| **`FBI-TAB-01`** | **P1** | 物理安卓平板实屏巡检「系统设置 → 审计日志」 | `app/models/mixins.py:7,13`（及 `app/models/exchange_rate.py:33`）缺少 Python-side 默认值，SQLAlchemy 插入 ORM 记录时显式写 `NULL` 覆盖列默认时间戳，导致全部新建审计日志（注册/成员/改密/发卡密/期初/热备）时间列空白且日期区间筛选全部漏查 | `app/models/mixins.py` 新增 `local_now_str()` 并为 `CreatedAtMixin`/`TimestampMixin` 补齐 `default`/`onupdate`/`server_default`，`ExchangeRateV3` 同步继承 `CreatedAtMixin`；物理平板热启实测审计日志精准呈现 `2026-12-05 21:54:01` 且命中日期筛选 |

---

## 二、一镜到底真实月度全业务周期分厘级对账表（`2026-06`，`79/79 PASS`）

全程在独立 `%TEMP%` SQLite 隔离库（`-W error::ResourceWarning` 0 告警）串联执行两家企业（星辰智能主账 + 星辰供应链子公司）完整月度周期：

| 业务环节 / 账表维度 | 实测数值 | 勾稽基准 | 偏差 |
|---|---|---|---|
| **阶段 1 · 多公司注册与期初批量导入**（拦截只读 boss） | 公司 A 资产 `¥620,000.00` / 试算借 `¥620,000.00` | 负债+权益 `¥620,000.00` / 贷 `¥620,000.00` | **`¥0.00`** |
| **阶段 2 · 票据/OCR/扫描银行流水对账**（XML + 2020-OFD + 红章 JPG OCR + 0 文字银行 PDF） | 红章 `verified` / 销项 `¥31,800.00` / 进项税 `¥920.00` / 银行流水 `auto_match=2/2` | 银行调节表 `diff = 0`；预算 `6602` 实耗 `¥59,900.00` | **`¥0.00`** |
| **阶段 2 · 往来 AR/AP vs 总账/明细账 & `/portal` 闭环** | 应收账龄 `¥60,000.00` / 应付账龄 `¥20,000.00`；门户转凭证 `PZ02000008` / 转发票 `PZ02000009` + 签认 + 工单附件 | 总账 & 明细账 `1122 = ¥60,000.00` / `2202 = ¥20,000.00` | **`¥0.00`** |
| **阶段 2 · 全专业模块实跑** | 固资折旧 `¥1,900.00`、薪酬 `¥15,000.00`、应交增值税 `¥880.00`、辅助 `¥1,900.00`、多币种 `USD=7.25`、模板+定时凭证 `PZ02000012` | 全部真实入账并汇总入本期账表 | **`100% PASS`** |
| **阶段 2 · AI 12 项离线工具 + 3 页 PDF Hybrid RAG** | BS `¥713,540` / 负债 `¥21,940` / 权益 `¥691,600`；IS 收入 `¥135,000` / 净利 `¥71,600`；CF 直接/间接 `¥35,440`；AR 未结/逾期 `¥60,000`；风险 `100/100`；RAG 精准命中第 2 页 | 正式资产负债表 / 利润表 / 现金流量表 / AR 账龄 | **`¥0.00`** |
| **阶段 3 · SoD 内控 & 结账 5 通道硬锁** | 自制单拦审 → 老板开自审过账 → 期末结转 `JZ202606300001`；5 通道（凭证/Excel 导入/ARAP/AI/MCP）5/5 拦截 | 全部 5 通道结账期硬拦截 | **`5/5 拦截`** |
| **阶段 3 · 结账后全报表 / A4 PDF / 多公司集团总览** | BS `¥713,540 == ¥713,540`；IS `¥135,000 - ¥63,400 == ¥71,600`（结账前后 0 漂移）；CF `¥500,000 + ¥35,440 == ¥535,440`（与 `1002` 总/明细账一致）；试算 `¥716,360 == ¥716,360`；A4 双联凭证 PDF `49,018 B` & 三栏明细账 PDF `25,390 B`；集团合并现金 `¥815,440` / 营收 `¥215,000` / 净利 `¥151,600` / 逾期 `¥60,000` + 3-Sheet Excel `7,635 B` | 全链路交叉勾稽 | **`¥0.00`** |
| **阶段 3/4 · 反结账 / 到期只读→卡密恢复 / 改密找回 / 热备还原** | 反结账恢复可写；到期只读 3/3 拦写且读/导出全放行 → HMAC 卡密核销恢复写权；改密 & 短信找回旧 JWT 即刻 `401`；热备 `.db.gz`（`30,668 B`）解压至新库 `PRAGMA integrity_check == 'ok'`，18 张业务表行数 100% 完整无损 | 源库逐表比对 | **`100% 完整`** |

---

## 三、全 37 页三端真机交互实测实证

1. **Chrome `1280×800` + 真 iOS WebKit 27.2（`390×844`）全交互遍历（隔离端口 `8092`，合计 146 次活页渲染）**：
   - 双端完成全部 **37/37 注册页面 + 32/32 核心 Hub 子页签 + `/portal` 4 页签** 实点遍历；
   - 7 大核心弹窗与业务流全通（含修复后固定资产实建 `FA-FBI-99`、集团 3-Sheet Excel 导出、热备 `.db.gz` 下载、切期间/前进后退/F5 保页）；
   - 双端 **`0` 白屏、`0` 死按钮、`0` 图表塌陷、`0px` 横溢、`0` `<16px` iOS 输入框、`0` 模糊、`0 console.error / 0 pageerror / 0 Traceback`**；
   - 50 SPA + 20 Portal 压测：`DOM 1212→1237`、`Heap 14.60→17.26 MB`、`avg_nav = 145.0ms / P50 = 141ms / P95 = 280ms`。
2. **物理安卓平板真机（`CUBE U78-E` · Android 6.0 / 973 MB RAM · Firefox 143 竖横屏，隔离端口 `8091`）**：
   - 四角色连贯实操：**老板**（集团总览 2 公司合并 + 下钻 + 三大报表 + 44ms 离线 AI 12 项体检 100 分 + 套餐卡密 + 审计日志）→ **会计·出纳**（手机卡片流 3 行借贷凭证提审 + 实传红章发票 JPG 离线 OCR + 4.2s 抽取 0 文字扫描银行 PDF 4 笔导入 + 抽屉改密不掉线且 `token_version 1→2`）→ **财务主管**（跨角色审过 + Firefox 高清预览 A4 双联凭证 PDF + 期末结转 3 项全绿检查 + 复验 `FBI-TAB-01` 审计日志时间戳）→ **外部客户门户**（`/portal` 自助工作台 + 登出按返回键 Fail-Closed 防回退验证）；
   - **`GeckoConsole = 0`、`8091 Traceback = 0`、0 豆腐块、0 溢出、0 截断**。
3. **自动化测试回归**：
   - `tests/test_precloud_launch_polish.py` 新增 `test_07_fbi_voucher_template_schema_and_ai_copilot_reconciliation` 永久锁定 `FBI-BE-01..04` 与 `FBI-TAB-01`（**7/7 OK**）；
   - 修复后全量 **22/22 测试套件**复跑（见 `@burnin-runner` 终轮复测结果，含新增 `test_07` 共 **`223 passed / 1 skipped / 0 failed / 0 ResourceWarning`**）。

---

## 四、精确授权变更文件清单（10 个文件，基于 `a98f4c5`）

1. `app/pages/fixed_assets.py`（修改 · 修复 `FBI-BR-01`）
2. `database/connection.py`（修改 · 修复 `FBI-BE-01`）
3. `app/models/schema_upgrade.py`（修改 · 修复 `FBI-BE-01` 存量库幂等补列）
4. `app/services/ai_copilot_service.py`（修改 · 修复 `FBI-BE-02`、`FBI-BE-03`）
5. `app/services/analysis_service.py`（修改 · 修复 `FBI-BE-04`）
6. `app/models/mixins.py`（修改 · 修复 `FBI-TAB-01`）
7. `app/models/exchange_rate.py`（修改 · 修复 `FBI-TAB-01` 同步统一 `ExchangeRateV3`）
8. `tests/test_precloud_launch_polish.py`（修改 · 新增 `test_07` 锁定全部 5 项后端/ORM 回归）
9. `docs/audit-reports/functional_burnin_r2_closure_v21.md`（新建 · 本验收报告）
10. `docs/TREE_INDEX.md`（修改 · 幂等刷新收敛）
