# Nivo V2.1 Codex Round 4 最终闭环复审

**VERDICT: BLOCK**

**2026-12-02（Asia/Shanghai） · 0 项 P0、2 项 P1、1 项 P2 阻断项。** 指定的向导权限、同会话账套隔离、跨组费用对账、单变量启动及基础 XLSX 用例均达到对应预期。独立扩展核验发现收入成环漏计、带参数的 SQLite URL 仍产生启动分裂，以及 XLSX 严格校验缺口。

## Round 3 五项验收

| 项目 | 独立实测与源码核验 | 判定 |
|---|---|---|
| R3-F1 · P1 向导权限 | 真正的 NiceGUI ASGI 登录后，`tenant_admin` 和已绑定 `viewer` 请求 `/?page=setup_wizard` 均以 HTTP 200 回到仪表盘，向导内容未渲染。站内导航提示无权，直调 `_require_wizard_admin()` 拒绝。全局 `admin` 通过守卫并看到向导。前后账套、公共科目、期初余额均新增 0。`ui_helpers.py` 映射 `manage_ledger`，`setup_wizard.py` 同时校验全局角色与两项权限，保护入口和两个写回调。 | 关闭 |
| R3-F2 · P1 导航与重渲染 | 未绑定 `viewer` 从 `/` 进入同一个 NiceGUI Client，依次执行 `journal`、`reports_center`、`dashboard`、`settings`、`setup_wizard`、`general_ledger`，再执行 `refresh_main()`。8 个观察点的 `selected_ledger_id` 均为 `None`，凭证摘要、未分配账套名、合成金额各命中 0。`settings` 与向导显示无权，其余显示未绑定。复核了 `app.py`、统一渲染守卫、`hubs.py` 与 `reports_center.py` 的调用路径。 | 关闭 |
| R3-F3 · P1 利润表跨组去重 | 共享 `seen_exp`、`seen_rev`。`5601`／`5602` 跨组夹具 ¥23＋¥7，试算平衡表、老板简报、利润表的费用／净利润均为 **¥30／−¥30**。三级／四级费用及费用环三表均为 **¥16／−¥16**，费用环对账用时约 0.13 秒。营业收入环另见 R4-N1。 | 指定费用用例通过，收入环未关闭 |
| R3-F4 · P1 启动数据库一致性 | 生产空库仅设数据库变量 `NIVO_DB_PATH`，完整加载 `app.py` 后同步路径、ORM 声明路径及引擎实际文件路径一致且为绝对路径。初始管理员 API **HTTP 200**，`AuthService.authenticate` 成功。缺密码与 11 位密码分别约 1.02、0.97 秒抛出 `RuntimeError`。无参数 SQLite URL 优先级与默认路径通过。带参数 URL 另见 R4-N2。 | 单变量用例通过，URL 参数未关闭 |
| R3-F5 · P2 XLSX 校验 | 经真实 `/api/v1/portal/documents`，空必需 XML、畸形工作簿、惰性 DTD／实体声明、缺工作表部件、畸形工作表、普通 ZIP 改名均 **HTTP 400、0 行、0 文件**。`openpyxl` 工作簿 **HTTP 200、1 行、1 文件**。复核了三个必需部件的 `ET.fromstring` 和根节点检查，编码边界另见 R4-N3。 | 指定样本通过，严格 XML 校验未关闭 |

## 剩余阻断项与签认条件

| 编号 | 证据与影响 | 复验条件 |
|---|---|---|
| R4-N1 · P1 营业收入科目成环后整支漏计 | 合成四级收入树共 ¥60。成环前，三表的收入／净利润均为 ¥60／¥60。仅修改父级关系形成收入环后，试算平衡表和老板简报仍为 **¥60／¥60**，利润表变为 **¥0／¥0**，调用正常返回。`app/repository/report_repository.py:902` 仅从无父级的营业收入科目开始遍历，环内科目全部失去入口。 | 旧数据含收入环时保证已过账收入只计一次，或显式报出层级数据错误并阻止发布错误财报。 |
| R4-N2 · P1 带连接参数的 SQLite URL 导致同步初始化失败 | Windows 生产空库使用带合法 `timeout` 参数的 SQLite `DATABASE_URL`。两模块声明的 `DB_PATH` 字符串相同，均把查询串保留在文件路径中。同步层报 `unable to open database file`，ORM 在剥离参数后的实际路径建库，API **HTTP 401**，直接认证失败。`database/connection.py:17`、`app/models/base.py:14`。 | 两层从同一解析结果得到文件路径，连接参数单独传递。带参数的生产空库引导与两条认证路径通过。 |
| R4-N3 · P2 XLSX 严格 XML 校验边界 | 未知 XML 编码实测 **HTTP 404、0 行、0 文件**，应作为无效上传返回 400。无 DTD 的有效 UTF-16 工作簿实测 **HTTP 200**。源码仅在原始字节中检查 DTD／实体标记，未在支持多编码的解析层统一禁止声明。工作表校验也仅解析排序后的第一个候选。DTD 编码覆盖与候选选择属于静态发现。`app/services/storage_service.py:77`、`app/services/storage_service.py:123`、`app/api_portal.py:162`。 | 在解析层统一禁止 DTD／实体声明，将未知编码映射为 400，并按至少一个有效工作表或图表工作表的规则验收。 |

费用跨组夹具的利润表分类行实际显示销售费用 ¥30、管理费用 ¥0。该夹具把管理费用科目挂在销售费用科目下，现实现把子科目归入先遍历的分组。此处记录分类口径，阻断 R4-N1 的依据是营业收入与净利润漏计。

## Round 1 九项闭环

| 原编号 | 本轮复验依据 | 终审状态 |
|---|---|---|
| P0 | `test_01` 系统设置、审计日志 RBAC 与管理员提权拦截。另复验公共科目写权限和全局向导权限。 | 原范围关闭 |
| P1-1 | `test_02` 的 5xxx 费用去重和独立 ¥30／−¥30 对账通过。 | 原场景通过，R4-N1 阻断利润表完整签认 |
| P1-2 | `test_03` 的 10 路并发过账与冲销分别为 1 成功、9 拒绝，各产生 1 条日志。 | 关闭 |
| P1-3 | `test_04` 的 NaN／Infinity 拒绝及 `test_13` 的固资金额上限、凭证超大整数校验通过。 | 关闭 |
| P1-4 | `test_05` 的未绑定账套与 v3 写权限回归通过，同一 NiceGUI Client 导航与刷新通过。 | 关闭 |
| P1-5 | `test_06` 的 10 路令牌刷新仅 1 成功，邀请码和短信消费各 6 路仅 1 成功。 | 关闭 |
| P1-6 | `test_07` 的生产默认配置、受信代理与 XFF 检查通过，生产密码引导原场景通过。 | 原场景通过，R4-N2 阻断数据库引导完整签认 |
| P2-1 | `test_08` 的附件魔数、413 与 XLSX 公式转义通过。独立流式 413 抽检通过。 | 基础控制通过，R4-N3 阻断 XLSX 完整签认 |
| P2-2 | `test_09` 的 8 条目标查询通过 `EXPLAIN QUERY PLAN` 断言，查询计划无 `SCAN` 或临时 B-Tree。 | 关闭 |

Round 1 编号依据专项套件 `test_01`–`test_09` 与用户提供的历史范围。套件 `test_10`–`test_15` 覆盖公共科目、首屏隔离、多级损益、金额上界、生产启动与流式上传。Round 4 补充的 `test_16`–`test_20` 全部通过。

## 全量回归与流式 413

- **12 个 unittest 模块共 114／114 通过**，0 失败、0 错误、0 跳过，耗时 **183.328 秒**。`test_json_file.py` **5／5 通过**。全量、独立 ASGI 与子进程日志合计 **0 `ResourceWarning`**。
- 文档和工单附件带超限 `Content-Length` 均读取 **0 字节**即返回 **413**。无 `Content-Length` 时，两路均在 **10,748,032／12,583,061 字节**处返回 413。标注接口在 **262,152／1,048,586 字节**处返回 413。五条响应均带 `nosniff`、`SAMEORIGIN`，文档、工单消息和本地附件零增量。
- 直接复核 `app.py`、`ui_helpers.py`、`setup_wizard.py`、`report_repository.py`、`database/connection.py`、`app/models/base.py`、`storage_service.py` 七个核心文件，并沿入口抽查 `hubs.py`、`reports_center.py`、`app/routes.py`、门户 API 与新增测试。
- 使用 Python 3.11.9 的 `-B -W default`，通过 `PYTHONPATH` 加载临时快照和现有依赖。旧财务测试依赖固定断言值，前两次运行各有 1 个合成夹具失败。补足营业收入分类和 ¥5,000 营业外收入后完整重跑，原测试文件保持原样。NiceGUI ASGI 测试记录进程池不可用的环境警告，页面和 API 验证继续完成。

## 源仓库只读核对与交付

| 项目 | 审计前 | 审计后 |
|---|---|---|
| 源仓库 `HEAD` | `651c56429b75b25d800f172e721f0b9a3bb4a15c` | 相同 |
| `git status --short --untracked-files=all` | 39 行 | 39 行，逐行一致 |
| `finance_v2.db` 字节数 | 7,692,288 | 7,692,288 |
| `finance_v2.db` SHA-256 | `0f7f80558f435a654f436ebfd62045e8bbb59adab2a6ce52d6a22c44d28101f5` | `0f7f80558f435a654f436ebfd62045e8bbb59adab2a6ce52d6a22c44d28101f5` |

直接复制了工作树的 224 个追踪文件与 2 个未追踪文件，全部与源文件 SHA-256 一致。复审后源文件逐一复哈希，226 个文件变化数为 0。Git 前后均提示 `.gstack/` 无访问权限。生产数据库仅以共享只读句柄计算大小和哈希，所有 SQL、HTTP 和上传操作均在隔离环境中完成，实际服务 `127.0.0.1:8090` 请求数为 0。

临时快照、测试库、日志与脚本均已清理。当前临时目录只保留中文报告和脱敏 JSON 证据。外部 Obsidian Vault 写入超出本次沙箱范围，AgentChatBus 读取因需要审批而未取得历史原文。本次通过当前对话和两个本地文件交付。
