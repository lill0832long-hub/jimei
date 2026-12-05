# Nivo V2.1 上云前全维度安全攻防、多端适配与稳定性深度验证总报告

> **验证基线**：Git HEAD `182aa30`（`feature/quantum-ui` / `master`）+ 本轮安全与云主机内存加固（8 份核心后端文件 + 新增 `tests/test_security_and_stress_v21.py`）  
> **隔离与红线原则**：全程在 `%TEMP%` SQLite 副本与隔离端口（`8091` / `8092` / `8093`）执行，零污染生产库 `finance_v2.db`（`7,692,288 B`，SHA-256 `C1D6C5D9BEC3DBD0A265D5743BFAC44F77EDAB6E954CEC51A324ABDED8E82CC0`，`ledgers=2 / users=2 / vouchers=40 / max_id=248`），现网 `0.0.0.0:8090` 全程不受干扰。  
> **核心结论**：本轮五维深度对抗验证**真查并当场闭环根治 5 项真实后端隐患**（1 P0 + 2 P1 + 1 P2 + 1 项 PyMuPDF 256MB C 级缓存滞留导致云主机内存暴涨隐患），优化后 **20 轮连续 AI + 红章 JPG OCR + 0 文字扫描流水 PDF + Hybrid BM25 RAG 压测常驻内存从 `516.75 MB` 直降至 `250.11 MB`（`-266.64 MB / -51.6%`），峰值从 `861.26 MB` 降至 `599.12 MB`（`-262.14 MB`），R5→R20 稳态漂移仅 `+0.68 MB`（Private `+0.08 MB`，彻底零泄漏）**；真机 Android 6.0 平板（`973 MB RAM`）、真 iOS WebKit 27.2（4 视口）及 Chrome DOM XSS / 多角色并发隔离均达 **0 P0 / 0 P1 / 0 P2**。

---

## 一、总览仪表盘（五维验收核心指标）

| 验证维度 | 承载环境 / 工具 | 核心实测结果 | 缺陷闭环状态 |
|---|---|---|---|
| **1. OWASP / 多租户 SaaS / 财务内控渗透** | 隔离 `%TEMP%` DB + FastAPI + 真实 MCP stdio 子进程 + 端口 `8093` 原始 HTTP 探测 | 认证/JWT/Cookie/限流、注册提权、5 角色跨套跨客户 IDOR、SQLi/XXE/Zip-Slip/413、MCP 沙箱、9/9 敏感路径 `HTTP 404`、DOM XSS `window.__xss === undefined` | 发现并修复 **4 项真实安全漏洞**（`VFT-SEC-01`~`04`），全部固化至 `tests/test_security_and_stress_v21.py`（7/7 OK） |
| **2. 高并发 API + 数据库竞态 + 20 轮 AI/OCR 内存稳态** | 隔离端口 `8093`（50 并发×10=500 req）+ 多线程 Barrier 竞态 + 64-bit `K32GetProcessMemoryInfo` | 50 并发 **`QPS=77.50` / `5xx=0`**；20 并发制单 0 重号 0 锁库；10 并发幂等/银行流水/审过/结账严格防重；20 轮 AI/OCR 准确率 `20/20`，稳态 WS **`250.11 MB`**（Peak `599.12 MB`，漂移 `+0.68 MB`） | 发现并根治 **1 项云主机内存瓶颈**（`VFT-STR-01` PyMuPDF 256MB store 滞留，`-51.6%` 常驻内存） |
| **3. 真实物理安卓平板全适配 + 30 轮低内存压测** | `CUBE U78-E`（Android 6.0 / `973 MB RAM` / Firefox 143，竖屏 `768×1024` & 横屏 `1024×768`，端口 `8091`） | 财务主管/会计出纳/客户门户全链路 + 红章发票/扫描流水 PDF 实传 + A4 PDF 实屏渲染；30 轮高速切页+旋转+后退：`0` 闪退/`0` ANR/`0` LMK/`GeckoConsole=0`，`Total PSS 278.6 → 231.3 MB (-47.3 MB)`，`gfxinfo P95=65ms` | **0 P0 / 0 P1 / 0 P2**（100% PASS） |
| **4. 真 iOS WebKit 27.2 4 视口 + 业务闭环 + 3 角色并发** | 真实 Playwright WebKit 27.2（`iPhone SE 375×667` / `iPhone 14 390×844` / `横屏 844×390` / `iPad 768×1024`）+ Chrome 70 轮烧机 | 4 视口×14 页面弹窗：`0` `<16px` 输入框、`0px` 溢出、`0` `backdrop-filter`、`0` 裁切；SPA 50+20 轮 `avg_nav=196.9ms / JS Heap +2.75 MB`；3 角色并发跨账套 10 轮 `0` 串态 | **0 P0 / 0 P1 / 0 P2**（100% PASS） |
| **5. 全量自动化测试与代码规范门禁** | Python 3.11 `-B -W error::ResourceWarning` + Node JS 语法 + AST 静态审计 | 新增 `test_security_and_stress_v21`（7/7）连同受影响 5 套件 **54/54 OK**（全仓 20 套件矩阵由 `@burnin-runner` Wave 2 复跑核验）；9 份修改/新增文件 `py_compile=True`、`doc_missing=0` | **0 回归 / 0 `ResourceWarning`** |

---

## 二、真实发现的 5 项安全与内存隐患及修复闭环详情

| 编号 | 级别 | 位置 | 原始漏洞 / 隐患成因 | 修复措施 | 自动化防回归锁 |
|---|---|---|---|---|---|
| **`VFT-SEC-01`** | **P0** | `app/mcp_server.py` | `nivo_ocr_parse_document` 接收 `file_path` 后直接 `Path(fpath).resolve().read_bytes()`，无沙箱目录限制、无 `..` 穿越拦截、无扩展名/敏感文件黑名单、无体积上限，可直接窃取 `.env`、`.nivo_secret`、`finance_v2.db` 并在 `action_cards[0]["preview"]` 中明文回显；且未支持 `NIVO_MCP_ALLOWED_LEDGER_IDS` 逗号多账套白名单。 | 新增 `_validate_mcp_file_path` / `_validate_mcp_filename`：以 `os.path.commonpath` 强锁 `NIVO_MCP_ALLOWED_DIRS`（默认 `NIVO_UPLOAD_DIR` / `data/portal_uploads`）、拦截 `..`/NUL/`.env*`/`.nivo_secret`/`*.db*`/`*.py`、强制 10 类票据扩展名白名单与 20MB 文件/Base64 双重上限；新增 `_parse_allowed_ledger_ids` 统一支持 `NIVO_MCP_LEDGER_ID` 与 `NIVO_MCP_ALLOWED_LEDGER_IDS` 交集拦截。 | `test_05_mcp_stdio_real_subprocess_security_sandbox`（真实子进程 stdio 攻击 `.env`/`.nivo_secret`/沙箱外 txt 均拦截且零路径/密钥泄露） |
| **`VFT-SEC-02`** | **P1** | `app/routes.py` | `_match_body_size_limit` 仅对 `/api/v1/portal/documents` 与 `/api/v1/portal/tickets/*/messages*` 返回限流上限，其余 `POST/PUT/PATCH` 路由（含未认证 `/api/v1/auth/login`）返回 `None`，攻击者可发送 >20MB 巨型请求体触发低内存主机 OOM。 | 保留门户上传 `10MB+256KB` 上限，将全局 `_MAX_GLOBAL_HTTP_BYTES = 20MB` 覆盖全部其他 `POST/PUT/PATCH` 路由（同时覆盖 `Content-Length` 0 字节早期拒绝与 chunked 流式逐块熔断 HTTP `413`）。 | `test_04_injection_xxe_zipslip_upload_and_413_streaming_limits`（含 `Content-Length` 与无长度流式 chunked >20MB 双测均返 `413`） |
| **`VFT-SEC-03`** | **P1** | `app/api_portal.py` | 客户门户 7 处写端点（上传票据、单据确认、对账单签认、建工单、发消息、带附件发消息、改工单状态）仅调用 `enforce_portal_scope`，未校验非 `client_portal` 内部角色的写权限，导致只读 `boss` 与 `viewer` 可越权修改客户门户业务状态。 | 新增 `_enforce_portal_write_access(user, ledger_id)`：对 `role != "client_portal"` 的内部用户强校验 `manage_arap` 权限，`boss`/`viewer` 100% 返回 HTTP `403`，同时完整兼容 `client_portal` 行级隔离与会计协同。 | `test_03_five_role_idor_and_cross_tenant_portal_rbac_matrix`（`boss` 与 `viewer` 调用全部门户写端点均断言 `403`） |
| **`VFT-SEC-04`** | **P2** | `app/security.py`、`app/services/einvoice_parser.py`、`app/api_v1.py`、`app/api_portal.py`、`app/api_registration.py` | ① `decode_jwt` 未校验 `header["alg"] == "HS256"`，且非 ASCII 令牌在 `.encode("ascii")` 处抛未捕获 `UnicodeEncodeError` 致 HTTP 500；② OFD ZIP 解析未拦截 `..`/绝对路径 Zip-Slip、未对解压流做实际字节限流且 `except Exception: continue` 会吞掉内嵌附件 XML 的 XXE/DTD 异常；③ 三处 REST 500 兜底直接拼接 `{exc}`。 | ① `decode_jwt` 捕获编码异常统一转 `PermissionError`（401）并强制 `header["alg"] == "HS256"`；② 新增 `_validate_ofd_member_name` 与 `_read_ofd_member_bounded`，附件解析命中 DTD/实体/安全限制/穿越异常立即抛出；③ 3 处 API 500 兜底改用 `friendly_error` 脱敏。 | `test_01_*`（`alg: none` + 非 ASCII 令牌均 401）、`test_04_*`（OFD 嵌套 XXE + 良性 Content.xml 与 Zip-Slip 均抛 `ValueError`） |
| **`VFT-STR-01`** | **高优性能/稳定性** | `app/services/ocr_engine.py`、`app/services/einvoice_parser.py` | 20 轮连续扫描 PDF OCR 压测暴露 R1→R15 每轮 WorkingSet 净增 `~17.5 MB`（`265.09 → 516.75 MB`，Peak `861.26 MB`），第 16 轮触顶 256MB 平台期。经二分定位为 PyMuPDF（MuPDF 默认 256MB）C 级全局渲染对象缓存池不随 `doc.close()` 和 `gc.collect()` 释放。 | 新增 `shrink_pymupdf_store()`（调用 `pymupdf.TOOLS.store_shrink(100)`），在全部 5 处 `pymupdf.open` 出口的 `finally` 中强制收缩释放 C 级缓存。 | 20 轮同条件复测：稳态 WS `516.75 → 250.11 MB`（`-51.6%`），Peak `861.26 → 599.12 MB`（`-30.4%`），R5→R20 漂移 `+0.68 MB` |

---

## 三、深度安全攻防渗透矩阵（战场一实测记录）

### 3.1 认证、JWT、Cookie、防爆破与敏感路径暴露
- **JWT 与会话安全**：伪造签名、`alg: none`（空签名与伪造签名）、非 ASCII 畸形令牌（`POST /api/v1/auth/refresh` 返回 `401` 而非 `500`）、篡改 `role=admin` / `ledger_id=lid2` 载荷、过期令牌均 **100% HTTP `401`**。
- **即时踢下线与 Fail-Closed**：改密、角色降权、账号停用均立即递增 `token_version` 并清除进程内微缓存，旧 Access/Refresh 即刻 `401`；已删除账号与 `uid=0` 幽灵 Cookie 在 `verify_live_user` 及 `/api/v1/auth/me` 严格 Fail-Closed。
- **登录防爆破与安全响应头**：5 次错误触发 HTTP `429` + `Retry-After`，前置伪造 `X-Forwarded-For` 无法绕过；Cookie 具备 `HttpOnly` + `SameSite=lax`，非静态响应带 `Cache-Control: no-store`、`X-Content-Type-Options: nosniff`、`X-Frame-Options: SAMEORIGIN`；双端退出均吊销令牌并清零 `nivo_sess` / `nivo_portal_sess` / `sess` 三个 Cookie。
- **实时端口 `8093` 原始 HTTP 敏感文件暴露探测（9/9 阻断）**：
  - `/.env` → `404`、`/.nivo_secret` → `404`、`/finance_v2.db` → `404`、`/app.py` → `404`
  - `/static/../.env` → `404`、`/static/..%2F.env` → `404`、`/static/../../.nivo_secret` → `404`
  - `/static/fonts/LXGWNeoXiHeiPlus.ttf` → `404`、`/app/assets/fonts/LXGWNeoXiHeiPlus.ttf` → `404`
  - 正向对照：`/static/fonts/fonts.css` → `200`（`public, max-age=31536000, immutable`），`/` → `200`（安全响应头齐全）。

### 3.2 多租户 IDOR、RBAC 与财务内控红线
- **公开注册防提权**：自选 `admin` / `client_portal` 返回 `403`、非法角色返回 `400` 拦截；`single` 模式超 1 套、`multi` 模式超 10 套（11 套）均 `400` 拦截；合规 `multi` 2 套原子建账与 `user_ledgers` 绑定通过。
- **5 角色全量 IDOR 矩阵**：`boss`、`finance_manager`、`accountant_cashier`、`viewer`、`client_portal` 访问未授权 `lid2` 全部 12 组业务/门户端点 **100% HTTP `403`**；`client_portal` 跨往来单位 `cp1_b` 下载/查账/签认/工单 **100% HTTP `403`/`404`**。
- **财务内控与成员防劫持**：`boss`/`viewer` 禁止业务写、门户写、制单及 AI 保存凭证草稿；`accountant_cashier` 严禁审核、过账、冲销、期末结账、删改他人草稿与删除已过账凭证；`boss` 严禁劫持孤儿账号（`ledger_ids=[]`）或跨企业部分重叠成员（`[lid1, lid2]`），严禁清空非 `admin` 授权账套列表。
- **注入与 DOM XSS**：SQLi 载荷多点探测零异常零泄密零表损毁；Chrome `1280×800` + WebKit `390×844` 实屏向凭证/往来/AI/知识库注入 `<img>`/`<script>`/`<svg>` 载荷均安全纯文本转义，全程 **`window.__xss === undefined`**。

---

## 四、高并发压测、20 轮 AI/OCR 内存稳态与云主机规格选型（战场二实测）

### 4.1 隔离端口 `8093` 50 并发混合 HTTP API 压测（500 请求）
- **压测配比**：50 并发线程同步起跑 × 每线程 10 请求 = **500 请求**（45% 认证读 `/auth/me`、`/counterparties`、`/arap/bills`、`/arap/aging`、`/portal/notifications` + 20% 认证写账单/往来 + 20% 跨租户与只读越权 403 + 15% 静态/首页）。
- **核心性能数据**：
  - 总耗时：`6.452 s` | **吞吐量 `QPS = 77.50 req/s`**
  - 延迟分位：**`P50 = 296.12 ms`** | **`P95 = 1834.05 ms`** | **`P99 = 3026.70 ms`** | `Max = 3392.39 ms`
  - 可靠性：`HTTP 200 = 400`、`HTTP 403 = 100`、**`5xx = 0`**、**`非预期状态码 = 0`**
  - 服务端常驻内存（纯 Web + SQLite，未加载 OCR 模型）：压测前 `105.61 MB WS`（`89.50 MB Private`）→ 压测后 `138.25 MB WS`（Peak **`148.88 MB WS`** / `126.22 MB Private`）。

### 4.2 数据库高并发竞态实测（`test_06` & `test_07`）
- **20 线程并发制单**：`20/20` 全部成功，产出 `20` 个严格不重复 `voucher_no`，`0` `UNIQUE constraint`，`0` `database is locked`。
- **10 线程同 `idempotency_key` 并发**：严格仅落库 `1` 张凭证，10 线程返回完全一致的 `voucher_no`。
- **10 线程并发重复银行流水导入**：5 条测试流水严格入库 `5` 条，`0` 重复记录。
- **10 线程并发审核 / 过账 / 期末结账**：每项均严格仅 **`1` 线程成功**、其余 `9` 线程由原子 CAS 锁拦截，期末结账仅生成 **`1` 张损益结转凭证**。

### 4.3 20 轮连续混合 AI + 红章 JPG OCR + 0 文字扫描流水 PDF + Hybrid BM25 RAG 内存曲线
每轮连续执行 4 项重负载（12 项风险体检 + 3 页制度 PDF Hybrid BM25 RAG + 红章发票 JPG 离线 PP-OCR/HSV 核验 + 0 文字层扫描银行流水 PDF PyMuPDF 光栅化+表格 OCR），使用 64-bit Windows `K32GetProcessMemoryInfo` 实采：

| 采样节点 | 修复前 WorkingSet | 修复后 WorkingSet（`VFT-STR-01`） | 修复前 Peak WS | 修复后 Peak WS | 修复后 Private | 单项任务 P50 耗时（修后） |
|---|---:|---:|---:|---:|---:|---|
| **Baseline** | `179.15 MB` | `179.48 MB` | `214.77 MB` | `215.09 MB` | `515.97 MB` | 12 项风险体检：**`51.6 ms`** |
| **R1** | `265.09 MB` | **`242.79 MB`** | `609.57 MB` | **`597.19 MB`** | `567.01 MB` | Hybrid BM25 RAG：**`11.8 ms`** |
| **R5** | `337.06 MB` | **`249.43 MB`** | `681.50 MB` | **`598.57 MB`** | `574.22 MB` | 红章发票 JPG OCR：**`4.82 s`** |
| **R10** | `424.54 MB` | **`249.57 MB`** | `769.04 MB` | **`598.70 MB`** | `574.29 MB` | 0 文字扫描流水 PDF：**`10.48 s`** |
| **R15** | `511.60 MB` | **`249.86 MB`** | `856.09 MB` | **`598.89 MB`** | `574.20 MB` | 全轮 4 任务合计：`15.17 s` |
| **R20** | `516.75 MB` | **`250.11 MB`（-51.6%）** | `861.26 MB` | **`599.12 MB`（-30.4%）** | `574.30 MB` | 4 项准确率：**`20/20`（100%）** |
| **稳态漂移（R20-R5）** | `+179.69 MB` | **`+0.68 MB`（零泄漏）** | `+179.76 MB` | **`+0.55 MB`** | **`+0.08 MB`** | 连续稳态完全走平 |

### 4.4 免费云主机容量硬结论（1C1G vs 2C2G）
1. **1C1G 免费云主机（1 vCPU / 1 GB RAM）**：
   - **纯 Web + SQLite + 离线 AI 文本/RAG/数电 XML·OFD 模式（`NIVO_OCR_BACKEND=disabled` 或使用云端 VLM）**：50 并发峰值仅 **`148.88 MB`**，剩余 `> 650 MB` 内存，**可直接稳定部署**。
   - **开启本地离线 PaddleOCR（JPG/扫描 PDF）**：即使经 `VFT-STR-01` 优化压降 `262 MB` 后，单次 ONNX + PDF 推理瞬时峰值仍达 **`599 MB`**，叠加 Web 基座与 Linux OS（`~180 MB`）合计约 **`780 MB`**。若要在 1C1G 上开启离线 OCR，**必须强制配置 `>= 1 GB swap` + `NIVO_OCR_THREADS=1` + 单 worker 进程**，否则多用户同时传图有触及 OOM 风险。
2. **2C2G 云主机（2 vCPU / 2 GB RAM · 强烈推荐生产默认规格）**：
   - 全量开启本地离线 PaddleOCR（红章 JPG + 0 文字扫描银行流水 PDF）+ Hybrid BM25 RAG + 12 项风险引擎 + 50 并发 API 混合压测，总峰值内存 `< 800 MB`，预留 **`> 1.1 GB`** 安全余量，且 20 轮稳态漂移仅 `+0.08 MB Private`，**完全具备免运维长期在线能力**。

---

## 五、全端适配与长稳烧机汇总（`#305` 安卓真机 + `#306` 真 iOS WebKit + Chrome）

### 5.1 物理安卓平板实测（`CUBE U78-E` / Android 6.0 / `973 MB RAM` / Firefox 143，`#305`）
- **新增业务真机闭环**：财务主管多账套仪表盘与「制单 ≠ 审核」琥珀色弹窗/红色 Toast 双重拦截、异人审核过账 + A4 双联凭证 PDF Firefox 实屏中文套打（`陆佰陆拾陆圆整`）、期末损益结转预览；记账会计·出纳卡片流录单 + Android 6 DocumentsUI 实选上传红章发票 JPG（`[✓ 印章已核验]`、`¥10,600.00`）+ 0 文字扫描银行流水 PDF（`4.0s` 提取 `4` 笔、`置信度 100%` 一键入库）；外部客户门户 `/portal` 竖屏 `683dp`（底栏 4 Tab + 2×2 KPI）与横屏 `910dp`（顶栏 4 Tab + 4 列 KPI）无缝切换。
- **30 轮低内存高速触控压测（`145s` + 6 次抽屉 + 2 次弹窗横竖屏旋转 + 2 次浏览器前进后退）**：
  - 主进程 PID `29242` 全程 `0` 重启、`0` 闪退、`FATAL_ANR=0`、`LMK_FX=0`、`GeckoConsole=0`、`8091 Traceback=0`；
  - `Total PSS`：**`R0 278.6 MB → R15 263.7 MB → R30 231.3 MB`（`-47.3 MB`，零内存泄漏）**，`Total RSS 561.7 → 556.2 MB`，系统 `MemAvailable` 稳守 `125.8–191.8 MB`；
  - `gfxinfo` 帧耗时：`P90 57ms / P95 65ms / P99 85ms`。

### 5.2 真 iOS WebKit 27.2 4 视口深度适配 & 70 轮烧机 + 3 角色并发（`#306`）
- **真 iOS WebKit 27.2（`375×667` / `390×844` / `844×390` / `768×1024` × 14 页面弹窗）**：`<16px` 输入框 `0` 个、横向溢出 `0px`、`<=1199px` `backdrop-filter: blur` `0` 处、全部弹窗 `dlgOpen=True` 且底栏裁切 `0` 处、`ios-keyboard-open` 切页 100% 自动清零、`0` 控制台/页内异常。
- **新增后端管线与 A4 PDF**：A4 双半联凭证 PDF（`28,194 B` / 2 页）与 A4 三栏式明细账 PDF（`20,727 B` / 1 页）均为合法内嵌中文字体 `%PDF-`，`app/pages/exports/` 不存在；数电 XML + 税局 OFD + 红章核验 + 扫描银行流水 PDF + 3 页制度 PDF Hybrid RAG + VLM 置信度门控 + Few-Shot 历史学习全链路通过。
- **SPA 50+20 轮长稳烧机 & 3 角色并发跨账套**：`max_overflow_px=0`、`DOM 1154→1179 (+2.2%)`、`JS Heap 14.39→17.14 MB (+2.75 MB)`、`avg_nav=196.9ms (P50 172ms / P95 391ms)`、`8/8` 自托管字体 `HTTP 200` / `legacy_ttf_http_404=True`；3 角色隔离 `BrowserContext` 并发 10 轮交错导航 **`0` 串态违规**。

---

## 六、本轮变更与最终核验清单

- **生产源码加固（8 文件）**：`app/mcp_server.py`、`app/routes.py`、`app/security.py`、`app/api_portal.py`、`app/api_v1.py`、`app/api_registration.py`、`app/services/einvoice_parser.py`、`app/services/ocr_engine.py`。
- **新增安全与并发自动化回归（1 文件）**：`tests/test_security_and_stress_v21.py`（7/7 OK，`-W error::ResourceWarning` 0 警告）。
- **文档与索引（2 文件）**：`docs/audit-reports/full_v21_security_compat_stress_report.md`、`docs/TREE_INDEX.md`（由 `scripts/generate_tree_index.py` 双次运行 SHA-256 幂等验证）。
- **隔离收尾核验**：`PORT_8091=0 / PORT_8092=0 / PORT_8093=0`，`%TEMP%` 临时库已全清，`app/pages/exports/` 不存在，生产库 `finance_v2.db` 保持 `7,692,288 B` 零污染。
