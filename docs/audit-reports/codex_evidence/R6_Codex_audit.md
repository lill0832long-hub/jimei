# Nivo V2.1 · Codex Round 6 最终签认复审

**VERDICT: PASS WITH NOTES**

**剩余阻断项为 0 项 P0、0 项 P1、0 项 P2。** Round 5 唯一 P2 阻断 `R4-N3` 已关闭。两种指定 SQLite 配置的实际锁等待均已对齐。补充边界检查发现一项非阻断配置备注，涉及小数秒取整和无效的非有限超时值。

审计窗口为 **2026-12-02 23:59:05 至 2026-12-03 00:10:19（Asia/Shanghai）**。复审对象为 `E:\ClaudeCode\my-project` 当前未提交工作树，基线 `651c56429b75b25d800f172e721f0b9a3bb4a15c`。

## Round 5 残余验收

| 项目 | 本轮独立实测与代码核查 | 判定 |
|---|---|---|
| **R4-N3 · XLSX 解析器兼容，原 P2 阻断** | `app/services/storage_service.py:89–104` 使用公开 `xml.parsers.expat.ParserCreate()`，注册 `StartDoctypeDeclHandler`、`EntityDeclHandler`、`UnparsedEntityDeclHandler`、`ExternalEntityRefHandler`、`NotationDeclHandler`。按顺序执行 `Parse(raw_xml, True)` 和 `ET.fromstring(raw_xml)`。源码 AST 中 `.parser` 属性访问为 **0**。真实 TCP 上传 **33/33** 符合预期，**0 次 HTTP 500**。 | **关闭** |
| **SQLite `busy_timeout` · 原非阻断备注** | `app/models/base.py:41` 使用共享的 `_SQLITE_TIMEOUT`，设置 `PRAGMA busy_timeout={int(round(_SQLITE_TIMEOUT * 1000))}`。显式 URL `?timeout=25&check_same_thread=false` 的实际值为同步 **25,000 ms**／ORM **25,000 ms**。仅设 `NIVO_DB_PATH` 时为 **30,000 ms**／**30,000 ms**。两种配置下，两层 `PRAGMA database_list` 均指向各自预期的临时库。 | **两项指定验收通过**。配置边界见下文。 |

### 真实上传矩阵

上传经真实 TCP 请求进入已注册的 `POST /api/v1/portal/documents`，使用独立门户账号、SQLite 库和上传目录。每个请求均核对 `documents` 表及磁盘文件的增量。合法样本还核对归属、文件元数据和落盘内容的 SHA-256。

| 样本 | 默认 Python 3.11.9 | 真实 C 解析器辅助进程 | 单次新增行／文件 |
|---|---:|---:|---:|
| 合法 `openpyxl` 工作簿 | 200 | 200 | 1／1 |
| 无 DTD 的 UTF-16，覆盖 LE 工作簿和 BE 工作表 | 200 | 200 | 1／1 |
| 首候选为良性非工作表，次候选为有效工作表 | 200 | 200 | 1／1 |
| 仅图表工作表 | 200 | 200 | 1／1 |
| 工作簿／次工作表未知编码，各一例 | 400 | 400 | 0／0 |
| UTF-16LE 工作簿 DTD／UTF-16BE 次工作表惰性实体声明，各一例 | 400 | 400 | 0／0 |
| 图表工作表 DTD | 400 | 400 | 0／0 |
| 空必需 XML | 400 | 400 | 0／0 |
| 畸形工作簿／畸形次工作表，各一例 | 400 | 400 | 0／0 |
| 缺工作表部件／缺工作表声明，各一例 | 400 | 400 | 0／0 |
| 普通 ZIP | 400 | 400 | 0／0 |

两套完整矩阵各为 **4 次 200、11 次 400**。模拟无 `.parser` 的公开 `feed/close` 接口复验三例，合法 `openpyxl` 为 **200、1／1**，未知编码和 UTF-16LE DTD 均为 **400、0／0**。

指定 Python 3.11.9 使用纯 Python ElementTree。本机 CPython 3.10.11 的 `ET.XMLParser` 与原生 `_elementtree.XMLParser` 为同一类型，且无 `.parser` 属性。该解释器缺少项目匹配的 `pydantic_core` 扩展，本轮由 3.11.9 运行 HTTP 应用和 Expat 校验，将 `ET.fromstring` 步骤交给 3.10.11 的真实 C 解析器处理。三个 Uvicorn 实例均正常退出。

### 非阻断备注 R6-N1 · 超时配置边界

| 补充输入 | 同步 `busy_timeout` | 异步 ORM | 实测结论 |
|---|---:|---:|---|
| `timeout=1.234` | 1,234 ms | 1,234 ms | 对齐。 |
| `timeout=1.2346` | 1,234 ms | 1,235 ms | SQLite 驱动截断小数毫秒，ORM 四舍五入，差 1 ms。 |
| `timeout=inf` | 0 ms | `OverflowError`，1 条 `ResourceWarning` | 共享解析接受了非有限值。ORM 建连回调在转换时抛出异常，`aiosqlite` 报告连接销毁前未关闭。 |

对 `timeout=inf` 做单行对照，只在内存中恢复 Round 5 的固定 `15000` PRAGMA，其余快照代码保持原样。同步仍为 **0 ms**，ORM 成功读取 **15,000 ms**，资源警告 **0**。该对照确认建连异常和资源警告来自本轮的转换路径。影响限于无效非有限值和小数毫秒边界，本轮判为非阻断。

## Round 1 九项终审总闭环

| 原编号 | 闭环证据 | 终审 |
|---|---|---|
| **P0** 设置、审计 RBAC 与管理员提权 | 本轮 `test_01`、`test_10`、`test_16` 通过，覆盖设置、审计、公共科目写入和全局向导权限。 | 关闭 |
| **P1-1** 5xxx 损益重复计入 | 本轮 `test_02`、`test_12`、`test_18`、`test_21` 通过。Round 5 独立三表对账覆盖正常树、收入成环、父科目缺失和停用。 | 关闭 |
| **P1-2** 凭证并发过账／冲销 CAS | 本轮 `test_03` 通过，两组各 10 路并发，每组 1 次成功、9 次拒绝、1 条流程记录。 | 关闭 |
| **P1-3** 非有限金额与上限 | 本轮 `test_04`、`test_13` 通过，覆盖 NaN、无穷大、固资金额上限和凭证超大整数。 | 关闭 |
| **P1-4** 未绑定账套、租户隔离与 v3 写权限 | 本轮 `test_05`、`test_11`、`test_17` 通过，覆盖 API、页面和站内导航入口。 | 关闭 |
| **P1-5** 刷新令牌、邀请码和短信原子消费 | 本轮 `test_06` 通过，刷新令牌 10 路仅 1 次成功，邀请码和短信各 6 路仅 1 次成功。 | 关闭 |
| **P1-6** 生产默认配置、受信代理与 SQLite 引导 | 本轮 `test_07`、`test_14`、`test_19`、`test_22`、`test_24` 通过。Round 5 两种生产空库配置的真实 HTTP 登录均为 200，本轮两层实际 PRAGMA 对齐。 | 关闭 |
| **P2-1** 附件签名、413 与导出公式转义 | 本轮 `test_08`、`test_15`、`test_20`、`test_23`、`test_24` 通过，真实 HTTP XLSX 矩阵补齐跨解析器证据。 | 关闭 |
| **P2-2** 热读查询计划 | 本轮 `test_09` 的 8 条目标 SQL 均通过 `EXPLAIN QUERY PLAN`，无 `SCAN` 或临时 B-Tree。C20／C40 吞吐和延迟沿用既往复核范围，本轮未重新压测。 | 查询计划关闭 |

## 全量回归与资源核验

- **12 套 unittest，118／118 通过**，耗时 **175.863 秒**，**0 失败、0 错误、0 跳过**。专项 `test_01` 至新增 `test_24` 全通过。`test_24` 的 SQLite 子进程以退出码 0 返回 `BUSY_TIMEOUT_UNIFIED_25000`。
- **`test_json_file.py` 5／5 通过**，退出码 0。unittest、其四次捕获到的子进程、JSON 测试、上传矩阵和两项指定 SQLite 探针共 **0 条 `ResourceWarning`**。额外的 `timeout=inf` 探针产生 **1 条**，见 R6-N1。
- 使用 `F:\tools\Python311\python.exe -B -W default`，子进程继承 `PYTHONWARNINGS=default`。`PYTHONPATH` 使用隔离快照和源仓库的 `.pip-packages`。会计对账使用两个独立预置的合成账套，其余套件使用各自的临时库。
- 抽检 `storage_service.py`、`models/base.py` 和 `test_codex_r2_remediation.py:1294` 起的 `test_24`。有效配置及上传路径通过，超时配置边界的异常和资源警告已定位至 R6-N1。

## 只读核验与交付

| 核验 | 审计前 | 清理后复核 |
|---|---|---|
| `HEAD` | `651c56429b75b25d800f172e721f0b9a3bb4a15c` | 相同 |
| `git status --short` | 39 行 | 39 行，原始输出 SHA-256 相同 |
| `git status --short` 输出 SHA-256 | `da8180c76a161d2b144bd93e30852784677256d5ae633e123fb1f22dcffae12a` | 相同 |
| `finance_v2.db` 字节数 | 7,692,288 | 7,692,288 |
| `finance_v2.db` SHA-256 | `0f7f80558f435a654f436ebfd62045e8bbb59adab2a6ce52d6a22c44d28101f5` | `0f7f80558f435a654f436ebfd62045e8bbb59adab2a6ce52d6a22c44d28101f5` |

从当前工作树直接复制 **224 个追踪文件、2 个未追踪文件**，逐文件 SHA-256 不匹配数为 **0**。清理前复哈希源文件及快照对应文件，变化数均为 **0**。Git 前后均报告 `.gstack/` 无访问权限。源库仅通过共享只读文件句柄核对大小与 SHA-256。SQL、上传和测试服务均使用独立夹具，发往 `127.0.0.1:8090` 的请求为 **0**。

临时快照、测试库、上传文件、脚本和日志均已清理，当前目录只保留本报告及 `Nivo-V2.1-Codex-R6-evidence.json`。沙箱写权限仅覆盖本工作区，Obsidian 检查点和 AgentChatBus 均未写入。
