# Nivo V2.1 AI 板块全面升级与 PaddleOCR 深度融合落地报告（Phase 1–3）

> **目标仓库与分支**：`E:\ClaudeCode\my-project`（`feature/quantum-ui`）  
> **上游研读基准**：`PaddlePaddle/PaddleOCR`（Apache License 2.0，许可证全文留存 [`docs/licenses/Apache-2.0-PaddleOCR.txt`](../licenses/Apache-2.0-PaddleOCR.txt)）  
> **运行验证环境**：Windows + `F:\tools\Python311\python.exe -B`（Python 3.11.9，纯 CPU 离线推理，隔离 `%TEMP%` SQLite 副本与知识库，生产库 `finance_v2.db` 零污染）  
> **验证门禁**：`unittest` `-W error::ResourceWarning` 全绿 + AST 100% 中文 docstring + 仓库 0 模型权重文件入库

---

## 一、升级背景与三阶段总体架构

本次升级围绕「**100% 离线可用、无云端 Key 零降级体验、有云端 Key 精准增效、严守账套隔离与已结账硬锁**」四大工程原则，全面重构 Nivo V2.1 AI 财务助手、OCR 票据/流水/文档理解、混合知识库与外部 Agent 生态接入能力：

| 阶段 | 核心能力模块 | 主要落地文件 | 核心价值 |
| :--- | :--- | :--- | :--- |
| **Phase 1（立竿见影的 AI 副驾驶基座）** | 现代 LLM/VLM 网关 + 12 工具 AI 副驾驶 + 12 项深度风险体检 + 轻量红章核验 + 动态 DB_PATH 修复 | `app/services/llm_service.py`（657 行）<br>`app/services/ai_copilot_service.py`（1381 行）<br>`app/services/analysis_service.py`（414 行）<br>`app/services/ocr_engine.py`（2204 行）<br>`app/repository/ai_repository.py`（795 行） | 零 `LLM_API_KEY` 下即可执行全部 12 项本地真实查账工具、12 项风险体检、自然语言平衡草稿生成与一键入库；消除生产库硬编码与上传假回显 |
| **Phase 2（财税专属深度护城河）** | 扫描版银行流水表格 2D 抽取 + 账套级 Few-Shot 历史凭证学习 + 混合 RAG 知识库（CJK BM25 + 页码切片 + 可选 Embedding）+ 文档转 Markdown | `app/services/ocr_engine.py`<br>`app/services/einvoice_parser.py`（1216 行）<br>`app/services/knowledge_service.py`（558 行）<br>`app/repository/ai_repository.py` | 0 文字层扫描银行流水 PDF 一键转结构化对账单入库；越记账越懂企业习惯科目；3 页以上长制度/合同 PDF 精准切片溯源 `[来源: 文档名 · 第N页]` |
| **Phase 3（置信度门控 VLM 融合 & MCP 开放生态）** | PP-ChatOCRv4 置信度门控 VLM 融合（`>=0.85` 零 Token 直出 vs `<0.85` 融合补强）+ 纯标准库 Finance MCP Server（JSON-RPC 2.0 stdio） | `app/services/einvoice_parser.py`<br>`app/services/llm_service.py`<br>`app/mcp_server.py`（468 行）<br>`scripts/nivo_mcp_server.py`（44 行）<br>`docs/integrations/nivo_mcp_server.md`（81 行） | 高清发票/扫描件 0 云端 Token 成本秒出；模糊/残缺件按字段置信度门控择优补强；外部 Claude Desktop / Cursor / Antigravity 可安全只读查账或受控创建草稿凭证 |

---

## 二、核心算法与 PaddleOCR 上游工程化汲取

本次深入吸收 `PaddlePaddle/PaddleOCR`（Apache-2.0）多项核心管线设计，并在**零重型框架依赖（0 字节模型权重入 Git，沿用 15.44 MB PP-OCRv4 ONNX）**约束下完成纯 CPU 轻量化工程落地：

### 1. 轻量红色印章检测与防篡改核验（借鉴 PaddleOCR `SealRecognition`）
- **核心函数**：`app/services/ocr_engine.py:detect_and_read_seal(image_bytes, expected_seller=None, expected_tax_no=None)`
- **工程攻坚点（真实中国增值税发票红表线粘连问题）**：
  - 真实中国增值税专用/普通发票普遍带**红色表格外框与分割线**，发票专用章盖在右下角备注/销方区内。常规 `RETR_EXTERNAL` 轮廓检测会导致红章与红表框粘连为整页大轮廓而漏检；
  - 本次在 HSV 双区间红墨掩膜（`H ∈ [0,12] ∪ [162,180]`）之后，采用**水平/垂直长结构元开运算剥离红色表线**，将纯红章印泥渲染到纯白底板（彻底消除黑色票面文字与红表框干扰），再送入 PP-OCR 识别印文与税号，并与票面销方核心字号及 18 位税号交叉比对；
  - 精准区分 `verified`（核验通过）、`mismatch`（红章税号/销方与票面不符高危预警）、`unreadable`（检测到红章轮廓建议目视复核）与 `missing`（未检测到红章）。

### 2. 扫描版多行银行流水 2D 表格聚类抽取（借鉴 `PP-StructureV3`）
- **核心函数**：`app/services/ocr_engine.py:extract_bank_statement_table(filename, content, *, max_pages=10)`
- **核心机制**：
  - 支持 0 文字层扫描 PDF 与 JPG/PNG/WEBP/BMP 图片，识别中资主流银行标准表头（交易日期、摘要、对方户名、收入/贷方、支出/借方、余额、流水号）并建立 2D 列中心 X 坐标映射；
  - 逐行归桶聚类、自动过滤分页重复表头与页脚合计行、自动合并多行折行摘要/户名续行；
  - 返回 `rows`、`row_count`、`total_income`、`total_expense` 与逐行 `confidence`，前端可勾选核对并一键元转分写入 `AccountService.import_bank_statement()`。

### 3. 统一文档转 Markdown 与页码锚点（借鉴 `PaddleOCR-VL`）
- **核心函数**：`app/services/ocr_engine.py:doc_to_markdown(filename, content, *, max_pages=10)`
- **核心机制**：
  - 逐页混合处理：优先使用 PyMuPDF `get_text("text")` 毫秒级还原含中文 `Identity-H` 嵌入字体的原生 PDF（次选 `pypdf`），仅对纯图扫描页触发 PyMuPDF + PP-OCR；
  - 每页强制注入 `<!-- page: N -->` 锚点，自动识别标题层级与 `>=3` 列对齐区域生成标准 GFM Markdown 表格，并附首页红章核验摘要；
  - 同步优化 `einvoice_parser._parse_einvoice_pdf_bytes` 与 `ai_copilot_service.process_chat_document`：对原生文本丰富且无发票特征词的制度/合同 PDF 直通 Markdown 解析，**将 3 页制度 PDF 解析从 ~45s 降至 224.3 ms（约 200 倍提速）**。

### 4. Phase 3 置信度门控 VLM 融合与 Hybrid BM25 长文档 RAG（借鉴 `PP-ChatOCRv4`）
- **置信度门控融合**（`einvoice_parser.py` + `llm_service.py`）：
  - 离线 PP-OCR 整票与全部核心字段置信度 `>= 0.85` 时，严格 **0 云端 Token 直出**（`ocr_fusion_source="offline_ppocr"`, `vlm_fusion_triggered=False`）；
  - 当任一核心字段缺失或置信度 `< 0.85` 且配置了视觉网关（支持 `NIVO_PADDLEOCR_VL_URL`、OpenAI/Qwen-VL 或现代 Anthropic `/v1/messages`）时，仅针对低置信或缺失字段做择优融合补强（`ocr_fusion_source="ppocr_vlm_fusion"`, `parse_source="paddleocr_plus_vision"`），高置信离线字段不被覆写。
- **Hybrid RAG 长文档切片检索**（`knowledge_service.py`）：
  - 沿用 `PP-ChatOCRv4` 滑窗分块参数（`min_characters=3500`、`block_size=300`、`overlap=50`），尊重 `<!-- page: N -->` 页码锚点并在句号/段落边界软断句；
  - 零依赖 CJK 2-gram/3-gram + 会计科目数字 Okapi BM25（`k1=1.5, b=0.75`），配置 `NIVO_EMBEDDING_API_KEY` / `NIVO_EMBEDDING_ENABLED=1` 时自动启用 Top-15 余弦相似度融合重排；
  - 全部检索结果强制携带 `[来源: 文档名 · 第N页]` 精确页码溯源，按 `ledger_{id}_kb.json` 严格账套隔离（测试支持 `NIVO_KB_DIR` 隔离）。

### 5. 账套级 Few-Shot 历史凭证学习 & 12 项深度风险体检
- **`ai_repository.py` 动态数据库路径修复**：彻底移除旧代码硬编码 `finance_v2.db`，按「活动 `app.models.base.engine.url.database` → `NIVO_DB_PATH` → `database.connection.DB_PATH`」动态解析，严格限制 `query_db` 只读 `SELECT` 并拦截一切写 SQL；
- **账套 Few-Shot 学习闭环**：扫描本账套已过账历史凭证，按销方/往来户与摘要分词统计高频借贷科目对，并激活 `ai_rules_complex` 规则命中计数（`usage_count`）；在发票解析、回单识别、AI 对话草稿生成与 LLM System Prompt 少样本注入中自动复用，过账/建凭证时精准失效本账套记忆缓存；
- **`analysis_service.py` 12 项深度风险规则**：全面扩展至 12 项结构化体检规则（高资产负债率、本期亏损、低净利率、负现金流、应收占比过高、试算不平衡、草稿凭证积压、增值税税负率异常、发票重复/未核销积压、红章核验异常、往来客户/供应商集中度过高、连续利润下滑），返回标准化 `{code, severity, level, title, detail, suggestion, metric_value}` 与 `rules_checked=12`。

### 6. 纯标准库 Nivo Finance MCP Server（JSON-RPC 2.0 over stdio）
- **落地文件**：`app/mcp_server.py`、`scripts/nivo_mcp_server.py`、`docs/integrations/nivo_mcp_server.md`
- **零重依赖与严格安全门禁**：
  - 完整实现 `initialize`、`notifications/initialized`、`ping`、`tools/list`、`tools/call`，日志严格输出至 `stderr`，保持 `stdout` JSON-RPC 流 100% 洁净；
  - **强账套隔离**：设置 `NIVO_MCP_LEDGER_ID` 后，跨账套请求立即拒绝并返回友好提示；
  - **默认只读**：默认仅暴露 6 项只读查账/OCR/知识库/科目推荐工具；仅当显式开启 `NIVO_MCP_ALLOW_DRAFT_WRITE=1` 时才暴露 `nivo_create_draft_voucher`，且强制写入 `status="draft"`（绝不自动过账）并受期末已结账硬锁保护。

---

## 三、本机实测性能基准与全链路测试验证结果

### 1. 核心接口实测延迟基准（隔离 `%TEMP%` 库，纯 CPU 离线模式 `LLM_API_KEY=""`）

| 能力模块 | 实测指标 | 实测耗时 | 准确率 / 置信度 |
| :--- | :--- | ---: | :--- |
| **12 项本地工具离线 Copilot** | 12 项工具意图路由 + 真实查账平均耗时 | **8.1 ms**（`0.6–22.6 ms`） | 12/12 工具路由 100% 命中，0 云端 Key |
| **账套级 Few-Shot 学习与推荐** | `learn_from_posted_vouchers` / `recommend_accounts_for_document` | **13.0 ms** / **5.2 ms** | `history_few_shot` 置信度 **92.4%** |
| **12 项深度财务风险体检** | `analysis_service.analyze_period`（`rules_checked=12`） | **2.8 ms** | 12/12 规则结构化全量核检 |
| **轻量红章检测与销方/税号核验** | `detect_and_read_seal`（含红表线剥离 + PP-OCR） | **798.3 ms** | 合规章 `verified`（**99.74%**），错销方章 `mismatch` |
| **扫描版多行银行流水表格抽取** | `extract_bank_statement_table`（0 文字层 PDF，4 笔流水） | **4,733.5 ms** | `4/4` 行精准提取，置信度 **99.97%** |
| **3 页长制度 PDF 解析 + RAG 检索** | `doc_to_markdown`（4,328 字）/ `import_document`（18 片）/ `BM25 search` | **224.3 ms** / **196.5 ms** / **23.5 ms** | 精确命中 `[来源: company_policy · 第2页]` 与第 3 页 |

### 2. 全链路自动化测试与门禁校验结果

| 测试/门禁项 | 执行命令 / 范围 | 实测结果 | 备注 |
| :--- | :--- | :--- | :--- |
| **AI v2 Phase 1–3 全链路集成测试** | `python -B -W error::ResourceWarning -m unittest tests.test_ai_v2_upgrade -v` | **8 / 8 PASS（52.786s）** | **0 `ResourceWarning`**，含真实子进程 MCP stdio 往返、Mock Anthropic `/v1/messages`、门控 VLM、红章正反例、扫描流水入库、长文档 RAG |
| **核心后端回归测试矩阵** | `test_paddleocr_upgrade`（6）+ `test_p1_p3_upgrade`（7）+ `test_invoice_service`（11）+ `test_production_hardening`（7）+ `test_accounting_audit_fixes`（6）+ `test_cross_form_burnin`（12） | **49 / 49 PASS（135.422s）** | 全部运行于独立 `%TEMP%` 隔离库，合计 **57 / 57 全绿** |
| **AST 中文 docstring 与语法卫生** | 全部 10 份新增/改造后端、脚本与测试 `.py` 文件 | **158 / 158（100%）** | `MISSING_DOCS=0`、`NON_CN_DOCS=0`、`py_compile=10/10` |
| **仓库洁净度与合规检查** | 模型权重扫描（`.onnx`/`.pdmodel`/`.pdiparams`/`.pt`/`.safetensors`） | **0 个模型权重入库** | 完整保留 `docs/licenses/Apache-2.0-PaddleOCR.txt` |
| **生产数据库零污染核对** | `E:\ClaudeCode\my-project\finance_v2.db` | **7,692,288 B（完好未动）** | SHA-256: `82384C91B5C2E5A816CE06556A1FAD2729883976ADD92CC443682AB48247816B` |
| **线上服务存活核对** | `http://127.0.0.1:8090/`（PID `28848`） | **HTTP 200** | 升级期间全程零中断、零触碰 |
