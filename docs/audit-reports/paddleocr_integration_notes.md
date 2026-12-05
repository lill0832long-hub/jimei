# Nivo V2.1 离线中文 OCR 集成研读与实测报告（PaddleOCR Integration Notes）

> **上游研读仓库**：`https://github.com/PaddlePaddle/PaddleOCR`（Apache License 2.0）  
> **许可证留存文件**：`docs/licenses/Apache-2.0-PaddleOCR.txt`  
> **核心落地模块**：`app/services/ocr_engine.py`、`app/services/einvoice_parser.py`、`tests/test_paddleocr_upgrade.py`  
> **运行环境**：Windows + `F:\tools\Python311\python.exe`（Python 3.11.9，纯 CPU 离线推理，0 外部 API Key）

---

## 一、上游仓库研读与架构取舍

本次通过浅克隆上游 `PaddlePaddle/PaddleOCR` 仓库至 `%TEMP%\paddleocr_inspect`，重点研读了 `README.md`、`LICENSE`、`tools/infer/predict_system.py`、`tools/infer/utility.py`、`ppstructure/recovery/recovery_to_doc.py`、`ppstructure/kie/predict_kie_token_ser_re.py` 及 3.x 管线 `paddleocr/_pipelines/{ocr,doc_preprocessor}.py`。

### 1. 离线推理运行栈选型对比
| 维度 | 官方完整 `paddleocr` + `paddlepaddle` + `paddlex` | **选定主后端：`rapidocr-onnxruntime`（官方 Apache-2.0 PP-OCRv4 ONNX 模型）** |
| :--- | :--- | :--- |
| **底层模型权重** | PaddlePaddle PP-OCRv4/v5/v6（Apache-2.0） | **完全一致的官方 PP-OCRv4 导出 ONNX 权重**（`ch_PP-OCRv4_det_infer.onnx` 4.53 MB + `ch_ppocr_mobile_v2.0_cls_infer.onnx` 0.56 MB + `ch_PP-OCRv4_rec_infer.onnx` 10.35 MB = **15.44 MB**） |
| **磁盘与内存占用** | 安装包 ~1.5–2.2 GB，进程常驻 ~800 MB–1.5 GB | ONNX Runtime 轻量 CPU 引擎，模型仅 **15.44 MB**，适配低内存主机与物理平板并发访问 |
| **上游推荐依据** | 适合独立 GPU/大内存微服务 | PaddleOCR 官方 `README.md` 明确推荐使用 **ONNX Runtime** 进行 Windows/Linux 高性能 CPU 本地推理 |
| **切换弹性** | — | `ocr_engine.py` 原生双后端适配：默认自动走 `rapidocr-onnxruntime`，若配置 `NIVO_OCR_BACKEND=paddleocr` 并安装官方包可无缝切换至原生 `PaddleOCR` |
| **Git 仓库洁净度** | — | 模型权重由运行包缓存或 `.ocr-models/` 本地存放，`.gitignore` 已屏蔽 `.ocr-models/`、`*.onnx`、`*.pdmodel`、`*.pdiparams`，**0 字节大权重入库** |

### 2. 从 PaddleOCR 汲取并工程化落地的核心算法
1. **懒加载线程安全单例（Zero Startup Overhead）**：严禁在 `app.py` 启动时初始化 OCR 会话，首次识别照片或扫描 PDF 时才在 `_ENGINE_LOCK` 保护下按需加载模型；推理结束后主动关闭 PIL/PyMuPDF 句柄并释放中间 `ndarray` 缓冲。
2. **图像预处理与大图安全限幅（源自 `tools/infer/utility.py` `resize_img`）**：叠加手机 EXIF 自动旋转、长边 `1600px` 等比限幅防 OOM，以及仅在暗光/低对比度（灰度标准差 `< 32`）场景下施加温和 `autocontrast`（保留白底高清票据锐度）。
3. **页级正向几何 + 0°/90°/180°/270° 自动方向纠偏（思路源自 `doc_preprocessor.py`）**：
   - 解决了「仅靠文字行 0°/180° 分类器把 180° 倒置整页每行都读正，导致页头跑到底部、金额与税额左右倒置」的经典坑点；
   - 结合顶部抬头锚点（`电子发票`/`发票号码`/`电子回单`）与底部汇总锚点（`价税合计`/`合计`/`备注`/`用途`）的纵坐标关系判定页级正向性，正向高置信文档零冗余旋转，歪斜 90°/180°/270° 文档自动扶正。
4. **`sorted_boxes` 二维阅读顺序排序 + 行高自适应视觉行聚排（改编自 `tools/infer/predict_system.py:160-182`）**：将固定 `10px` 容差升级为 `max(10.0, 0.55 * median_box_height)`，兼容手机拍照与 180–200 DPI 扫描件。
5. **中国财务票据 2D 空间键值版面抽取器（Spatial KIE）**：
   - 自动识别 **STA 全电/数电票左右并排购销方分栏** 与 **传统增值税专票上下分栏**，精准分离购方/销方名称与税号；
   - 基于同行右侧邻接、紧邻下方与合计行金额/税额校验提取核心字段，输出逐字段 `field_confidences` 与会计勾稽预警 `ocr_warnings`（如 `不含税 + 税额 ≠ 价税合计` 或置信度 `< 80%`）。
6. **无文字层扫描版 PDF 自动光栅化送检**：当 `pypdf` 文本层为空或未抽取出票号与金额时，自动经 `pymupdf`（次选 `pypdfium2` / `pypdf` 提图）光栅化并送入离线 PaddleOCR。
7. **银行回单与差旅报销小票专用解析（`parse_receipt_bytes` + `create_voucher_from_receipt`）**：提取交易日期、回单编号、银行名称、对方户名/商户、金额与摘要，自动适配账套科目体系生成平衡借贷凭证草稿。

---

## 二、Apache-2.0 开源许可合规声明

- 上游仓库 `PaddlePaddle/PaddleOCR` 采用 **Apache License 2.0** 许可（允许商业使用、修改与分发，要求保留版权声明、许可证全文与修改说明）；
- 完整上游许可证文本已留存于 [`docs/licenses/Apache-2.0-PaddleOCR.txt`](../licenses/Apache-2.0-PaddleOCR.txt)；
- `app/services/ocr_engine.py` 文件头部及对应改编函数 docstring 均明确标注了原作者版权归属（`Copyright (c) 2020-2025 PaddlePaddle Authors`）与改写说明。

---

## 三、本机 Windows Python 3.11 实测精度与耗时基准

测试条件：显式清空 `OPENAI_API_KEY=""`（100% 离线零云端调用），使用仓库内嵌开源字体 `LXGWNeoXiHeiPlus.ttf` 动态渲染真实中国增值税专用发票（1480×920）、旋转 90° 歪斜 JPG、纯图像 0 文字层扫描 PDF 与工商银行电子转账回单（1280×760）。

| 实测场景 | 识别通道（`parse_source`） | 自动纠偏角度 | 平均置信度 | 实测耗时（CPU 并发压测下） | 核心字段还原结果 |
| :--- | :--- | :---: | :---: | ---: | :--- |
| **冷启动懒加载初始化** | `PaddleOCR (PP-OCRv4 ONNX)` | — | — | `1,336.3 ms` | 仅首次识票触发，`app.py` 启动增量 **0 ms** |
| **数电专票 PNG（双栏购销）** | `paddleocr_offline` | `0°` | **99.38%** | `8,059.7 ms`（首帧热身） | 票号/日期/购销名与税号/10000+600=10600 **100% 精准** |
| **数电专票 JPG（手机拍照）** | `paddleocr_offline` | `0°` | **99.11%** | `5,414.7 ms` | 全部核心字段 **100% 精准**，自动一键生凭证 |
| **旋转 90° 歪斜发票 JPG** | `paddleocr_offline` | **`90°`** | **99.15%** | `9,542.4 ms` | 自动扶正并 100% 还原票号与 `10000/600/10600` |
| **0 文字层纯图扫描 PDF** | `paddleocr_pdf_scan` | `0°` | **99.11%** | `6,576.7 ms` | PyMuPDF 自动光栅化 + 离线识别，**100% 精准** |
| **工商银行电子转账回单 PNG** | `paddleocr_receipt` | `0°` | **99.46%** | `3,294.7 ms` | 精准识别工行/日期/对方户名/4500.00 并生成平衡草稿凭证 |

---

## 四、前端统一接口契约（供 `app/pages/invoices.py` 与 `app/pages/portal.py` 对接）

1. **`app.services.einvoice_parser.parse_einvoice_bytes(filename, content, *, ledger_id=None) -> dict`**
   - 支持扩展名：`.xml`、`.pdf`（文字 PDF 直解析 / 扫描 PDF 自动 OCR）、`.ofd`、`.jpg`、`.jpeg`、`.png`、`.webp`、`.bmp`；
   - 新增 OCR 观测字段（与原有字段 100% 向后兼容）：
     - `parse_source`: `"xml_parser"` | `"pdf_parser"` | `"ofd_parser"` | `"paddleocr_offline"` | `"paddleocr_pdf_scan"` | `"paddleocr_plus_vision"` | `"openai_vision"` | `"image_template"`
     - `ocr_engine`: `str`（如 `"PaddleOCR (PP-OCRv4 ONNX)"`，原生 XML/OFD/文字 PDF 为 `""`）
     - `ocr_confidence`: `float`（`0.0–1.0`）
     - `field_confidences`: `dict[str, float]`（键含 `invoice_no`、`invoice_date`、`seller_name`、`seller_tax_no`、`buyer_name`、`buyer_tax_no`、`total_amount`、`tax_amount`、`total_with_tax`）
     - `ocr_warnings`: `list[str]`（低置信度 `< 0.80` 或勾稽偏差的中文人工复核提示）
     - `ocr_elapsed_ms`: `float`
     - `rotated_angle`: `int`（`0` / `90` / `180` / `270`）
     - `needs_manual_fill`: `bool`
2. **`app.services.einvoice_parser.parse_receipt_bytes(filename, content, *, ledger_id=None) -> dict`**
   - 专用于银行电子回单与差旅/费用报销小票（图片或扫描 PDF），返回：`receipt_type`（`bank_slip`/`travel_receipt`/`expense_receipt`）、`receipt_type_label`、`direction`（`inflow`/`outflow`/`expense`）、`transaction_date`、`payer_name`、`payee_name`、`counterparty_name`、`bank_name`、`reference_no`、`amount`、`summary`、`suggested_accounts`（`debit_account_code`/`debit_account_name`/`credit_account_code`/`credit_account_name`）、`preview_entries`、`ocr_engine`、`ocr_confidence`、`field_confidences`、`ocr_warnings`、`ocr_elapsed_ms`、`rotated_angle`、`needs_manual_fill`、`guide_message`。
3. **`app.services.einvoice_parser.create_voucher_from_receipt(ledger_id, receipt_data, *, auto_post=False, user_id=None) -> dict`**
   - 将审核/微调后的回单或小票一键生成平衡记账凭证（严格遵守期末结账硬锁并失效账套缓存），返回 `{voucher_id, voucher_no, voucher_status, amount, date, summary}`。
