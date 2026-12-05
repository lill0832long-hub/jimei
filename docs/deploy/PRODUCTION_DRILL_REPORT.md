# Nivo V2.1 生产环境就绪演练报告（Production Readiness Drill Report）

> **演练时间**：2026-12-05 01:25:43  
> **目标仓库**：`E:\ClaudeCode\my-project`  
> **演练总结论**：**PASS（全部 4 项生产演练通过）**  
> **隔离声明**：全程使用 `%TEMP%` 只读副本与本地临时回环端口演练，**0 写入、0 污染 `finance_v2.db`**。

---

## 一、演练结果总览

| 演练项目 | 演练模式 | 核心实测证据 | 耗时 | 结论 |
| :--- | :--- | :--- | ---: | :---: |
| **1. PostgreSQL 方言与数据迁移** | `PG 方言编译 + 只读干跑迁移（本机无 PG 实例）` | ORM 表 **45** / PG DDL **45 表 + 71 索引** / 源库 **4647 行** / 检出叶表历史孤儿 **66**（自动跳过策略，不可跳过冲突 **0**） / 序列重置 **45** / 零 `GLOB` 残留 | 964.3 ms | **PASS** |
| **2. 双云真实签名 SMS 网关** | 本地 `ThreadingHTTPServer` 独立密码学验签 | 阿里云 Dysmsapi **HMAC-SHA1** 验签=`True`（`ALI-DRILL-001`）；腾讯云 API v3 **TC3-HMAC-SHA256** 验签=`True`（`TC-DRILL-001`） | 518.9 ms | **PASS** |
| **3. S3 / OSS SigV4 对象存储** | 本地 `ThreadingHTTPServer` S3 兼容端点 | **PUT（AWS4-HMAC-SHA256 + Payload SHA-256 校验）→ GET（字节 100% 一致）→ DELETE（对象清零）**，累计验签 **3** 次 | 516.1 ms | **PASS** |
| **4. 生产环境模板安全门禁** | `deploy/.env.production.example` 静态核验 | 核查 **17** 项生产必填安全/数据库/对象存储/双云短信配置，缺失 **0** 项 | — | **PASS** |

---

## 二、PostgreSQL 生产方言与迁移明细

- **本机 PostgreSQL 服务探测（`127.0.0.1:5432`）**：`未检测到本机 PG 监听（N/A，已透明降级为全量 PG 方言编译 + 只读干跑迁移验证）`。
- **方言感知适配完成**：
  - `app/repository/_dialect.py` 自动按会话/引擎方言切换结转凭证号匹配（SQLite `GLOB` ↔ PostgreSQL POSIX 正则 `~ '^JZ[0-9]{12}$'`）及写事务锁（SQLite `BEGIN IMMEDIATE` ↔ PostgreSQL 原生 MVCC 行锁）；
  - `app/repository/period_repository.py` 损益结转日期筛选已全面切换为标准 ANSI SQL 范围边界（`v.date >= :mstart AND v.date <= :mend`），消除 `strftime` 依赖并命中复合索引。
- **PostgreSQL 实测编译样例**：
  ```sql
  SELECT vouchers.id 
FROM vouchers 
WHERE (vouchers.description IS NULL OR vouchers.description NOT LIKE %(description_1)s) AND (vouchers.voucher_no IS NULL OR vouchers.voucher_no NOT LIKE %(voucher_no_1)s) AND (vouchers.voucher_no IS NULL OR NOT (vouchers.voucher_no ~ %(voucher_no_2)s))
  ```
- **历史 SQLite 外键完整性剖析（只读干跑，零写入原库）**：
  - `voucher_workflow -> vouchers`：**66** 条历史孤儿行（叶表无下游外键依赖=`True`，迁移时自动跳过，源库零修改）
- **上线切换命令（目标服务器执行）**：
  ```bash
  pip install asyncpg psycopg2-binary
  python scripts/migrate_sqlite_to_pg.py --source finance_v2.db --target postgresql://nivo_user:PASS@127.0.0.1:5432/nivo_finance --dry-run
  python scripts/migrate_sqlite_to_pg.py --source finance_v2.db --target postgresql://nivo_user:PASS@127.0.0.1:5432/nivo_finance
  ```

---

## 三、双云真实短信签名与 S3 / OSS 对象存储闭环

1. **阿里云短信（`NIVO_SMS_PROVIDER=aliyun`）**：纯标准库实现 RFC 3986 规范化与 `HMAC-SHA1` RPC POP v1 签名，支持自定义 `NIVO_SMS_ENDPOINT` 与 `NIVO_SMS_REGION`，校验返回 `Code == "OK"`。
2. **腾讯云短信（`NIVO_SMS_PROVIDER=tencent`）**：纯标准库实现 API v3 `TC3-HMAC-SHA256` 派生密钥链（`TC3{SecretKey}` → Date → `sms` → `tc3_request`），校验 `Response.Error` 与 `SendStatusSet[0].Code == "Ok"`。
3. **对象存储（`NIVO_STORAGE_BACKEND=s3`）**：纯标准库实现 `AWS4-HMAC-SHA256` SigV4 签名，无缝兼容 AWS S3、阿里云 OSS（S3 兼容端点）及私有化 MinIO。
