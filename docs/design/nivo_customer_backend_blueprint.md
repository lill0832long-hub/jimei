# Nivo V5.1 客户系统后端设计蓝图（一期 + 二期）

> 本方案经 `/grill-me` 逐层决策对齐，基于现有 Nivo V5.1（FastAPI + NiceGUI + SQLAlchemy Async ORM + Repository/Service）平滑演进，**不推倒重写，零返工预留二期能力**。

---

## 1. 核心架构决策汇总

| 维度 | 已确认决策 |
|---|---|
| **产品定位** | **两期渐进演进**：一期做「企业往来客户与应收应付（业财一体）」+ 后端安全底座；二期做「外部客户自助门户（传票据/进度、经营与纳税简报、对账单确认、工单沟通、H5 移动适配）」。 |
| **部署形态** | **模块化单体**：同进程 FastAPI（端口 `8090`）挂载标准 `/api/v1/*` REST API，内部严守模块边界（`models / repository / services / api_v1`），二期可无痛拆分独立门户。 |
| **数据存储** | 一期沿用 **SQLite**（开启 `WAL` + `busy_timeout=5000` + `DATABASE_URL` 环境变量化），严守标准 SQLAlchemy 类型；二期高并发时一键切换 **PostgreSQL + Alembic**。 |
| **往来主档** | 统一 **往来单位 (`Counterparty`)** 主档（支持 `customer / supplier / both` 三种角色），增改自动双向同步 `auxiliary_categories` 辅助核算。 |
| **一期业务深度** | **轻量业财闭环**：往来主档 + 应收/应付单（含合同号/账期/到期日）+ 收付款核销 + 6 档账龄分析 + 往来对账单，不做重型库存/WMS。 |
| **业财生单策略** | **审慎自动生草稿**：确认应收/应付单或登记收付款核销时，自动生成 `draft` 凭证并挂载往来辅助核算；支持勾选「直接过账」（复用 `approve_and_post`），单据 ↔ 凭证双向防重关联。 |
| **认证与隔离** | **双模安全认证**：现有 NiceGUI Cookie 升级为 **HMAC-SHA256 签名 HttpOnly**；`/api/v1/*` 与二期门户统一走 **Bearer JWT（Access + Refresh）** + 新增 `client_portal` 角色 + `TenantGuard` 强行级 `ledger_id` 隔离 + `Idempotency-Key` 幂等防重。 |
| **前端融合** | 在「财务管理」分组新增 1 个一体化工作台 **「客户与往来」**（4 Tab：`往来主档 \| 应收应付 \| 账龄分析 \| 往来对账单`），并升级「发票录入」支持往来主档下拉自动填充抬头与税号。 |

---

## 2. 系统总体架构

```mermaid
flowchart TB
    subgraph Clients["多端接入层"]
        UI_Acc["Nivo 会计端 (NiceGUI · 8090)"]
        UI_Portal["二期客户自助门户 (Web / H5 /portal)"]
        Ext_API["外部系统 / 移动端 REST 调用"]
    end

    subgraph Security["统一安全与网关层 (FastAPI)"]
        Auth["双模鉴权: HMAC Cookie / Bearer JWT"]
        Guard["TenantGuard: ledger_id + 角色越权拦截"]
        Idem["Idempotency-Key 幂等防重中间件"]
    end

    subgraph Domain["模块化业务服务层"]
        S_CP["CounterpartyService<br/>往来主档 + 辅助核算双向同步"]
        S_ARAP["ArApService<br/>应收应付单 + 核销 + 账龄 + 对账单"]
        S_Post["VoucherPostingEngine<br/>统一生单引擎(草稿/直过账)"]
        S_Portal["PortalService (二期)<br/>传票进度 / 简报 / 对账确认 / 工单"]
        S_Core["Nivo 核心财务服务<br/>Voucher / Invoice / Report / Tax / Bank"]
    end

    subgraph Storage["数据与附件存储层"]
        DB[("SQLAlchemy Async ORM<br/>一期 SQLite WAL -> 二期 PostgreSQL")]
        FS["StorageService<br/>本地附件目录 -> 二期 OSS/MinIO"]
    end

    UI_Acc --> Auth
    UI_Portal --> Auth
    Ext_API --> Auth
    Auth --> Guard --> Idem
    Idem --> S_CP & S_ARAP & S_Portal
    S_CP --> S_Core
    S_ARAP --> S_Post --> S_Core
    S_Portal --> S_ARAP & S_Core
    S_CP & S_ARAP & S_Core & S_Portal --> DB
    S_Portal --> FS
```

---

## 3. 核心数据模型设计（一期落地 + 二期零返工预留）

> 金额字段统一遵循 Nivo 规范（**整数分**存储或精确 `Decimal` 计算，避免浮点误差），所有业务表强制带 `ledger_id` 索引。

```mermaid
erDiagram
    LEDGERS ||--o{ COUNTERPARTIES : owns
    LEDGERS ||--o{ AR_AP_BILLS : owns
    COUNTERPARTIES ||--o| AUXILIARY_CATEGORIES : syncs_to
    COUNTERPARTIES ||--o{ AR_AP_BILLS : has
    AR_AP_BILLS ||--o{ AR_AP_SETTLEMENTS : settled_by
    AR_AP_BILLS ||--o| VOUCHERS : generates
    AR_AP_SETTLEMENTS ||--o| VOUCHERS : generates
    INVOICES }o--o| COUNTERPARTIES : references
    USERS }o--o| COUNTERPARTIES : portal_binds
    LEDGERS ||--o{ PORTAL_TICKETS : owns
    PORTAL_TICKETS ||--o{ PORTAL_MESSAGES : contains
```

### 3.1 一期新增核心表（3 张）

1. **`counterparties`（往来单位主档）**
   - `id`, `ledger_id` (FK, indexed)
   - `code`（编码，同账套唯一，如 `C001` / `S001`）, `name`（单位全称）, `short_name`
   - `role_type`：`customer` | `supplier` | `both`
   - `tax_no`（纳税人识别号/社会信用代码）, `invoice_title`（开票抬头）, `bank_name`, `bank_account`
   - `contact_name`, `contact_phone`, `contact_email`, `address`
   - `credit_limit_fen`（信用额度，分）, `payment_term_days`（默认账期天数，默认 `30`）
   - `aux_customer_id`, `aux_supplier_id`（自动绑定 `auxiliary_categories.id`，保证辅助核算 100% 一致）
   - `status` (`active` / `inactive`), `remark`, `created_at`, `updated_at`, `is_deleted`

2. **`ar_ap_bills`（应收 / 应付单）**
   - `id`, `ledger_id` (FK, indexed), `bill_no`（单据号，如 `AR2026050001` / `AP2026050001`）
   - `bill_type`：`receivable`（应收） | `payable`（应付）
   - `counterparty_id` (FK → `counterparties.id`)
   - `contract_no`（合同/订单号，选填）, `invoice_id`（关联发票 ID，选填）
   - `bill_date`（业务日期 `YYYY-MM-DD`）, `due_date`（到期日，默认 `bill_date + payment_term_days`）
   - `total_amount_fen`（应收/应付总额，分）, `settled_amount_fen`（已核销金额，分）, `remaining_amount_fen`（未核销余额，分）
   - `status`：`draft` | `open`（待核销） | `partial`（部分核销） | `settled`（已结清） | `void`（已作废）
   - `voucher_no`（生成的记账凭证号，防重复生单）
   - `subject_code`（对应收入/费用科目，如 `5001` / `5602`）, `ar_ap_subject_code`（应收 `1122` / 应付 `2202`）
   - `summary`（摘要）, `created_by`
   - **二期预留字段**：`portal_visible` (bool, default True), `portal_confirmed_at` (Text), `portal_confirmed_by` (Int)

3. **`ar_ap_settlements`（收付款核销记录）**
   - `id`, `ledger_id`, `settlement_no`, `bill_id` (FK → `ar_ap_bills.id`), `counterparty_id`
   - `settlement_date` (`YYYY-MM-DD`), `amount_fen`（本次核销金额，分，严禁超 `remaining_amount_fen`）
   - `payment_method`：`bank` | `cash` | `other`, `bank_account_id`（关联银行账户，选填）
   - `voucher_no`（收付款凭证号）, `idempotency_key`（唯一防重键）, `remark`, `created_by`, `created_at`

### 3.2 现有表轻量增强（向后兼容，可空列）

- **`invoices`**：新增可空 `counterparty_id`（关联往来主档，兼容旧手填文本）。
- **`users`**：新增可空 `counterparty_id`、`display_name`、`phone`（二期外部客户账号绑定所属企业/往来主体）。
- **`documents`**：新增 `doc_category`（`invoice / bank_slip / contract / other`）、`review_status`（`pending / booked / rejected`）、`uploaded_by`、`linked_voucher_no`、`client_note`（二期客户传票进度追踪）。
- **二期新增 2 张工单表**：`portal_tickets`（工单主题、关联发票/单据、状态、专属会计）与 `portal_messages`（消息流、附件、已读状态）。

---

## 4. `/api/v1/*` 后端接口契约（一期 + 二期规划）

### 认证与安全基座（一期首批落地）
- `POST /api/v1/auth/login` — 用户名密码登录，签发 `access_token`（短期 JWT）+ `refresh_token`
- `POST /api/v1/auth/refresh` — 刷新 Access Token
- `GET /api/v1/auth/me` — 获取当前用户信息、角色与授权 `ledger_id` 列表
- **统一安全中间件**：
  - 所有 `/api/v1/*`（除 `/auth/login`）与 `/api/v3/*` 强制校验登录态；
  - `TenantGuard` 拦截一切跨 `ledger_id` 请求（非 `admin` 仅可访问所属 `ledger_id`，`client_portal` 仅可访问被授权的门户端点）；
  - 写操作（生单、核销、开票）支持 `Idempotency-Key` 请求头防重复提交。

### 一期业务 API（往来主档 + 应收应付）
- `GET / POST / PUT / DELETE /api/v1/counterparties` — 往来单位 CRUD（自动同步辅助核算）
- `GET / POST /api/v1/arap/bills` — 应收/应付单查询与创建
- `POST /api/v1/arap/bills/{id}/confirm` — 确认单据（可选 `auto_voucher=true`, `direct_post=false`）
- `POST /api/v1/arap/bills/{id}/settle` — 登记收款/付款核销（校验金额 ≤ 未核销余额，支持自动生收付款凭证）
- `POST /api/v1/arap/bills/{id}/void` — 作废未核销单据
- `GET /api/v1/arap/aging` — 应收/应付 6 档账龄分析（按往来单位汇总 + 逾期预警）
- `GET /api/v1/arap/statement/{counterparty_id}` — 生成指定期间「往来对账单」（期初、本期发生、本期核销、期末余额明细）

### 二期客户自助门户 API（`/api/v1/portal/*`，严格限 `client_portal` 隔离）
- `POST / GET /api/v1/portal/documents` — 客户上传票据（发票/回单）+ 查看入账进度（待审/已入账/退回原因）
- `GET /api/v1/portal/summary` — 月度经营与纳税预估简报（营收、利润、现金流、应交增值税预估）
- `GET / POST /api/v1/portal/statements/{id}/confirm` — 在线查看并签认往来对账单
- `GET / POST /api/v1/portal/tickets` & `/tickets/{id}/messages` — 在线工单与专属会计沟通
- **独立 H5 轻量路由**：`/portal`（移动端响应式布局，与会计端 `/` 彻底隔离）。

---

## 5. 推荐分阶段落地计划

> [!IMPORTANT]
> 建议按以下 **3 个里程碑** 推进，每个里程碑均可独立验收、运行自动化测试并在 `http://127.0.0.1:8090/` 实时体验：

1. **Milestone 1（安全底座 + SQLite WAL + 往来主档）**
   - [base.py](file:///E:/ClaudeCode/my-project/app/models/base.py) 支持 `DATABASE_URL` 环境变量 + SQLite `WAL` 模式；
   - 落地 **HMAC 签名 Cookie + Bearer JWT + `TenantGuard`**，加固 `/api/v1/*` 与 `/api/v3/*`；
   - 新增 `counterparties` 模型/仓库/服务（含与 `auxiliary_categories` 自动同步）+ `/api/v1/counterparties`；
   - 升级「发票录入」对话框支持从往来主档下拉选择并自动填充名称与税号。
2. **Milestone 2（应收应付 AR/AP + 业财生单 +「客户与往来」4-Tab 工作台）**
   - 新增 `ar_ap_bills`、`ar_ap_settlements` 模型/仓库/服务；
   - 实现确认生单（自动生成草稿凭证并挂载往来辅助核算，支持勾选直过账）、分期/部分核销、6 档账龄分析、往来对账单；
   - 上线侧边栏「财务管理 → 客户与往来」4-Tab 工作台与完整单元测试（独立临时 SQLite 烧机验证）。
3. **Milestone 3（二期外部客户自助门户 + H5 移动端）**
   - 扩展 `documents` 审核流、`portal_tickets / portal_messages` 与 `client_portal` 角色隔离；
   - 上线 `/portal` 响应式 H5 客户自助端（传票追踪、经营纳税简报、对账单在线确认、工单对话）；
   - 引入 Alembic 迁移脚本并验证 PostgreSQL 切换兼容性。
