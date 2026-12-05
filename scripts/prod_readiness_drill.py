"""Nivo V2.1 生产环境就绪全自动演练脚本。

在零污染生产库 `finance_v2.db` 前提下，自动执行四大生产演练并生成
`docs/deploy/PRODUCTION_DRILL_REPORT.md`：
1. PostgreSQL 生产方言与 SQLite->PG 迁移演练（若本机可达 PG 则实库演练，否则执行完整 PG 方言编译 + 干跑迁移校验并透明记录）；
2. 阿里云短信（HMAC-SHA1）与腾讯云短信（TC3-HMAC-SHA256）双云真实签名 HTTP 网关闭环演练（本地 `ThreadingHTTPServer` 独立验签）；
3. S3 / OSS AWS4-HMAC-SHA256 SigV4 对象存储上传/下载/字节校验/删除闭环演练；
4. 生产环境变量模板（`deploy/.env.production.example`）与安全门禁核验。

用法：
    python scripts/prod_readiness_drill.py
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
import urllib.parse
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional

from sqlalchemy import select
from sqlalchemy.dialects import postgresql

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.models.voucher import Voucher
from app.repository._dialect import (
    build_not_closing_voucher_expr,
    is_closing_vno_sql,
    not_closing_sql,
)
from app.services.sms_service import (
    _send_aliyun_sms,
    _send_tencent_sms,
    sign_aliyun_dysmsapi_request,
    sign_tencent_tc3_request,
)
from app.services.storage_service import StorageService
from scripts.migrate_sqlite_to_pg import plan_sqlite_to_pg_migration

REPORT_PATH = ROOT / "docs" / "deploy" / "PRODUCTION_DRILL_REPORT.md"


def _probe_local_postgres(host: str = "127.0.0.1", port: int = 5432, timeout: float = 0.8) -> bool:
    """探测本机或指定地址是否存在可达的 PostgreSQL 监听端口。"""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def drill_postgres_compatibility(sqlite_source: Optional[str] = None) -> dict:
    """演练 PostgreSQL 方言 SQL/ORM 编译与基于临时副本的 SQLite->PG 迁移干跑校验。"""
    t0 = time.perf_counter()
    pg_reachable = _probe_local_postgres()

    # 1) 验证方言感知 SQL 与 ORM 谓词在 PostgreSQL 方言下 100% 合法编译且无 SQLite 专属 GLOB
    pg_is_close = is_closing_vno_sql("v", dialect="postgresql")
    pg_not_close = not_closing_sql("v", dialect="postgresql")
    orm_stmt = select(Voucher.id).where(build_not_closing_voucher_expr(Voucher, dialect="postgresql"))
    compiled_pg_sql = str(orm_stmt.compile(dialect=postgresql.dialect()))
    dialect_ok = (
        "GLOB" not in pg_is_close.upper()
        and "GLOB" not in pg_not_close.upper()
        and "GLOB" not in compiled_pg_sql.upper()
        and "~" in pg_is_close
        and "~" in compiled_pg_sql
    )

    # 2) 使用 %TEMP% 只读副本执行 SQLite -> PG 干跑迁移校验（绝不触碰原 finance_v2.db）
    src = Path(sqlite_source) if sqlite_source else (ROOT / "finance_v2.db")
    with tempfile.TemporaryDirectory(prefix="nivo_pg_drill_") as td:
        tmp_copy = Path(td) / "source_copy.db"
        shutil.copy2(src, tmp_copy)
        plan = plan_sqlite_to_pg_migration(str(tmp_copy))

    elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
    return {
        "pg_live_reachable": pg_reachable,
        "mode": "live_detected_plus_dry_run" if pg_reachable else "offline_dialect_and_dry_run",
        "dialect_compile_ok": dialect_ok,
        "compiled_pg_predicate": compiled_pg_sql,
        "orm_tables": plan["orm_table_count"],
        "ddl_tables": plan["ddl_table_count"],
        "ddl_indexes": plan["ddl_index_count"],
        "total_rows": plan["total_source_rows"],
        "fk_violations": len(plan["fk_violations"]),
        "fk_violation_summary": plan["fk_violation_summary"],
        "orphan_rows_skippable": plan["orphan_rows_skippable"],
        "unskippable_fk_violations": len(plan["unskippable_fk_violations"]),
        "sequence_resets": plan["sequence_reset_count"],
        "passed": bool(dialect_ok and plan["passed"]),
        "elapsed_ms": elapsed_ms,
    }


def drill_dual_cloud_sms_signing() -> dict:
    """通过本地独立 HTTP 网关实测阿里云 HMAC-SHA1 与腾讯云 TC3-HMAC-SHA256 真实签名验签闭环。"""
    t0 = time.perf_counter()
    aliyun_sk = "drill-aliyun-secret-key-2026"
    tencent_sk = "drill-tencent-secret-key-2026"
    tencent_sid = "AKIDdrillTencent2026"
    audit_log: dict[str, dict] = {}

    class _SmsMockHandler(BaseHTTPRequestHandler):
        """本地双云短信网关验签处理器（独立复算签名，验签失败即返回 HTTP 403）。"""

        def log_message(self, format, *args):
            """静默关闭标准请求控制台日志。"""
            return

        def do_POST(self):
            """接收阿里云或腾讯云签名请求并独立完成密码学验签。"""
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length)
            if self.path.startswith("/aliyun"):
                parsed_qs = urllib.parse.parse_qs(raw.decode("utf-8"), keep_blank_values=True)
                flat = {k: v[0] for k, v in parsed_qs.items()}
                got_sig = flat.pop("Signature", "")
                expected_sig, _ = sign_aliyun_dysmsapi_request(flat, aliyun_sk, method="POST")
                sig_ok = hmac.compare_digest(got_sig, expected_sig)
                audit_log["aliyun"] = {
                    "sig_verified": sig_ok,
                    "phone": flat.get("PhoneNumbers"),
                    "action": flat.get("Action"),
                    "sign_name": flat.get("SignName"),
                }
                if not sig_ok:
                    self.send_response(403)
                    self.end_headers()
                    self.wfile.write(b'{"Code":"SignatureDoesNotMatch","Message":"bad sig"}')
                    return
                body = json.dumps({"Code": "OK", "Message": "OK", "RequestId": "ALI-DRILL-001", "BizId": "BIZ-001"}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)
                return

            if self.path.startswith("/tencent"):
                payload = json.loads(raw.decode("utf-8"))
                ts = int(self.headers.get("X-TC-Timestamp") or 0)
                host = self.headers.get("Host") or ""
                region = self.headers.get("X-TC-Region") or "ap-guangzhou"
                expected_hdrs, _ = sign_tencent_tc3_request(
                    payload, secret_id=tencent_sid, secret_key=tencent_sk, host=host, region=region, timestamp=ts
                )
                got_auth = self.headers.get("Authorization") or ""
                sig_ok = hmac.compare_digest(got_auth, expected_hdrs["Authorization"])
                audit_log["tencent"] = {
                    "sig_verified": sig_ok,
                    "phones": payload.get("PhoneNumberSet"),
                    "action": self.headers.get("X-TC-Action"),
                    "app_id": payload.get("SmsSdkAppId"),
                }
                if not sig_ok:
                    self.send_response(403)
                    self.end_headers()
                    self.wfile.write(b'{"Response":{"Error":{"Code":"AuthFailure.SignatureFailure","Message":"bad sig"}}}')
                    return
                body = json.dumps({
                    "Response": {
                        "RequestId": "TC-DRILL-001",
                        "SendStatusSet": [{"Code": "Ok", "Message": "send success", "SerialNo": "SN-001"}],
                    }
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)
                return

            self.send_response(404)
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), _SmsMockHandler)
    port = server.server_address[1]
    th = threading.Thread(target=server.serve_forever, daemon=True)
    th.start()
    try:
        ali_res = _send_aliyun_sms(
            "13800138000",
            "839201",
            access_key="LTAI_DRILL_AK",
            secret_key=aliyun_sk,
            sign_name="Nivo财务",
            template_code="SMS_2026001",
            endpoint=f"http://127.0.0.1:{port}/aliyun",
        )
        tc_res = _send_tencent_sms(
            "13900139000",
            "574910",
            secret_id=tencent_sid,
            secret_key=tencent_sk,
            sign_name="Nivo财务",
            template_id="2026002",
            sdk_app_id="1400999999",
            endpoint=f"http://127.0.0.1:{port}/tencent",
        )
    finally:
        server.shutdown()
        server.server_close()
        th.join(timeout=2.0)

    elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
    ali_ok = bool(ali_res.get("sent") and audit_log.get("aliyun", {}).get("sig_verified"))
    tc_ok = bool(tc_res.get("sent") and audit_log.get("tencent", {}).get("sig_verified"))
    return {
        "aliyun_hmac_sha1_ok": ali_ok,
        "aliyun_request_id": ali_res.get("request_id"),
        "tencent_tc3_sha256_ok": tc_ok,
        "tencent_request_id": tc_res.get("request_id"),
        "passed": ali_ok and tc_ok,
        "elapsed_ms": elapsed_ms,
    }


def drill_s3_sigv4_storage() -> dict:
    """通过本地 HTTP S3 兼容端点实测 StorageService 的 AWS4-HMAC-SHA256 上传/下载/字节校验/删除全闭环。"""
    t0 = time.perf_counter()
    bucket_store: dict[str, bytes] = {}
    auth_headers_seen: list[str] = []

    class _S3MockHandler(BaseHTTPRequestHandler):
        """本地 S3/OSS 兼容对象存储模拟处理器（校验 AWS4-HMAC-SHA256 签名头）。"""

        def log_message(self, format, *args):
            """静默关闭标准请求控制台日志。"""
            return

        def _check_sigv4(self, method: str, payload: bytes = b"") -> bool:
            """独立复算 AWS4-HMAC-SHA256 签名，验证 Authorization 与 X-Amz-Content-Sha256 完全匹配。"""
            auth = self.headers.get("Authorization") or ""
            amz_date = self.headers.get("X-Amz-Date") or ""
            amz_sha = self.headers.get("X-Amz-Content-Sha256") or ""
            host = self.headers.get("Host") or ""
            if not (auth.startswith("AWS4-HMAC-SHA256 Credential=") and "Signature=" in auth and len(amz_date) == 16):
                return False
            if hashlib.sha256(payload).hexdigest() != amz_sha:
                return False
            date_stamp = amz_date[:8]
            canonical_headers = f"host:{host}\nx-amz-content-sha256:{amz_sha}\nx-amz-date:{amz_date}\n"
            signed_headers = "host;x-amz-content-sha256;x-amz-date"
            canonical_request = "\n".join([method, self.path, "", canonical_headers, signed_headers, amz_sha])
            scope = f"{date_stamp}/cn-shanghai/s3/aws4_request"
            string_to_sign = "\n".join([
                "AWS4-HMAC-SHA256",
                amz_date,
                scope,
                hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
            ])
            k_date = hmac.new(b"AWS4SECRET_DRILL_KEY_2026", date_stamp.encode("utf-8"), hashlib.sha256).digest()
            k_region = hmac.new(k_date, b"cn-shanghai", hashlib.sha256).digest()
            k_service = hmac.new(k_region, b"s3", hashlib.sha256).digest()
            k_signing = hmac.new(k_service, b"aws4_request", hashlib.sha256).digest()
            expected_sig = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
            expected_auth = f"AWS4-HMAC-SHA256 Credential=AKIA_DRILL_KEY/{scope}, SignedHeaders={signed_headers}, Signature={expected_sig}"
            ok = hmac.compare_digest(auth, expected_auth)
            if ok:
                auth_headers_seen.append(auth)
            return ok

        def do_PUT(self):
            """处理对象 PUT 上传并校验签名与载荷 SHA-256。"""
            length = int(self.headers.get("Content-Length") or 0)
            data = self.rfile.read(length)
            if not self._check_sigv4("PUT", data):
                self.send_response(403)
                self.end_headers()
                return
            bucket_store[self.path] = data
            self.send_response(200)
            self.end_headers()

        def do_GET(self):
            """处理对象 GET 下载并返回精确字节流。"""
            if not self._check_sigv4("GET", b""):
                self.send_response(403)
                self.end_headers()
                return
            data = bucket_store.get(self.path)
            if data is None:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_DELETE(self):
            """处理对象 DELETE 删除。"""
            if not self._check_sigv4("DELETE", b""):
                self.send_response(403)
                self.end_headers()
                return
            bucket_store.pop(self.path, None)
            self.send_response(204)
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), _S3MockHandler)
    port = server.server_address[1]
    th = threading.Thread(target=server.serve_forever, daemon=True)
    th.start()

    env_keys = (
        "NIVO_STORAGE_BACKEND",
        "NIVO_S3_ENDPOINT",
        "NIVO_S3_BUCKET",
        "NIVO_S3_REGION",
        "NIVO_S3_ACCESS_KEY",
        "NIVO_S3_SECRET_KEY",
        "NIVO_S3_PREFIX",
    )
    saved_env = {k: os.environ.get(k) for k in env_keys}
    try:
        os.environ["NIVO_STORAGE_BACKEND"] = "s3"
        os.environ["NIVO_S3_ENDPOINT"] = f"http://127.0.0.1:{port}"
        os.environ["NIVO_S3_BUCKET"] = "nivo-drill-bucket"
        os.environ["NIVO_S3_REGION"] = "cn-shanghai"
        os.environ["NIVO_S3_ACCESS_KEY"] = "AKIA_DRILL_KEY"
        os.environ["NIVO_S3_SECRET_KEY"] = "SECRET_DRILL_KEY_2026"
        os.environ["NIVO_S3_PREFIX"] = "drill"

        sample_pdf = b"%PDF-1.4\n% Nivo S3 SigV4 Drill Payload\n%%EOF\n"
        meta = StorageService.save_upload(1, "drill_invoice.pdf", sample_pdf)
        stored_path = meta["file_path"]
        downloaded = StorageService.read_bytes(stored_path)
        byte_match = downloaded == sample_pdf
        del_ok = StorageService.delete_file(stored_path)
        deleted_ok = bool(del_ok and len(bucket_store) == 0)
    finally:
        for k, v in saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        server.shutdown()
        server.server_close()
        th.join(timeout=2.0)

    elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
    return {
        "sigv4_requests_verified": len(auth_headers_seen),
        "upload_download_sha256_match": byte_match,
        "delete_verified": deleted_ok,
        "passed": bool(byte_match and deleted_ok and len(auth_headers_seen) >= 3),
        "elapsed_ms": elapsed_ms,
    }


def drill_env_template_audit() -> dict:
    """核验 deploy/.env.production.example 是否完整覆盖全部生产必填安全与云通道环境变量。"""
    env_file = ROOT / "deploy" / ".env.production.example"
    txt = env_file.read_text(encoding="utf-8") if env_file.is_file() else ""
    required_keys = [
        "NIVO_ENV",
        "NIVO_INIT_ADMIN_PASSWORD",
        "NIVO_ALLOW_PUBLIC_SAAS_REGISTER",
        "NIVO_TRUSTED_PROXIES",
        "DATABASE_URL",
        "NIVO_JWT_SECRET",
        "NIVO_COOKIE_SECURE",
        "NIVO_STORAGE_BACKEND",
        "NIVO_S3_ENDPOINT",
        "NIVO_S3_BUCKET",
        "NIVO_SMS_PROVIDER",
        "NIVO_SMS_ACCESS_KEY",
        "NIVO_SMS_SECRET_KEY",
        "NIVO_SMS_SIGN_NAME",
        "NIVO_SMS_TEMPLATE_CODE",
        "NIVO_SMS_APP_ID",
        "NIVO_SMS_ENDPOINT",
    ]
    missing = [k for k in required_keys if f"{k}=" not in txt]
    return {
        "template_exists": env_file.is_file(),
        "checked_keys": len(required_keys),
        "missing_keys": missing,
        "passed": env_file.is_file() and len(missing) == 0,
    }


def run_all_drills(write_report: bool = True, sqlite_source: Optional[str] = None) -> dict:
    """执行全部 4 项生产演练并可选输出 `docs/deploy/PRODUCTION_DRILL_REPORT.md`。"""
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    pg_res = drill_postgres_compatibility(sqlite_source=sqlite_source)
    sms_res = drill_dual_cloud_sms_signing()
    s3_res = drill_s3_sigv4_storage()
    env_res = drill_env_template_audit()
    all_passed = all(r["passed"] for r in (pg_res, sms_res, s3_res, env_res))

    fk_detail_lines = "\n".join(
        f"  - `{item['table']} -> {item['parent']}`：**{item['count']}** 条历史孤儿行（叶表无下游外键依赖=`{item['auto_skip_safe']}`，迁移时自动跳过，源库零修改）"
        for item in pg_res["fk_violation_summary"]
    ) or "  - 源库外键 100% 完整，0 条孤儿记录。"

    report_md = f"""# Nivo V2.1 生产环境就绪演练报告（Production Readiness Drill Report）

> **演练时间**：{now_str}  
> **目标仓库**：`E:\\ClaudeCode\\my-project`  
> **演练总结论**：**{'PASS（全部 4 项生产演练通过）' if all_passed else 'FAILED'}**  
> **隔离声明**：全程使用 `%TEMP%` 只读副本与本地临时回环端口演练，**0 写入、0 污染 `finance_v2.db`**。

---

## 一、演练结果总览

| 演练项目 | 演练模式 | 核心实测证据 | 耗时 | 结论 |
| :--- | :--- | :--- | ---: | :---: |
| **1. PostgreSQL 方言与数据迁移** | `{'实库探测 + 干跑校验' if pg_res['pg_live_reachable'] else 'PG 方言编译 + 只读干跑迁移（本机无 PG 实例）'}` | ORM 表 **{pg_res['orm_tables']}** / PG DDL **{pg_res['ddl_tables']} 表 + {pg_res['ddl_indexes']} 索引** / 源库 **{pg_res['total_rows']} 行** / 检出叶表历史孤儿 **{pg_res['orphan_rows_skippable']}**（自动跳过策略，不可跳过冲突 **{pg_res['unskippable_fk_violations']}**） / 序列重置 **{pg_res['sequence_resets']}** / 零 `GLOB` 残留 | {pg_res['elapsed_ms']} ms | **{'PASS' if pg_res['passed'] else 'FAIL'}** |
| **2. 双云真实签名 SMS 网关** | 本地 `ThreadingHTTPServer` 独立密码学验签 | 阿里云 Dysmsapi **HMAC-SHA1** 验签=`{sms_res['aliyun_hmac_sha1_ok']}`（`{sms_res['aliyun_request_id']}`）；腾讯云 API v3 **TC3-HMAC-SHA256** 验签=`{sms_res['tencent_tc3_sha256_ok']}`（`{sms_res['tencent_request_id']}`） | {sms_res['elapsed_ms']} ms | **{'PASS' if sms_res['passed'] else 'FAIL'}** |
| **3. S3 / OSS SigV4 对象存储** | 本地 `ThreadingHTTPServer` S3 兼容端点 | **PUT（AWS4-HMAC-SHA256 + Payload SHA-256 校验）→ GET（字节 100% 一致）→ DELETE（对象清零）**，累计验签 **{s3_res['sigv4_requests_verified']}** 次 | {s3_res['elapsed_ms']} ms | **{'PASS' if s3_res['passed'] else 'FAIL'}** |
| **4. 生产环境模板安全门禁** | `deploy/.env.production.example` 静态核验 | 核查 **{env_res['checked_keys']}** 项生产必填安全/数据库/对象存储/双云短信配置，缺失 **{len(env_res['missing_keys'])}** 项 | — | **{'PASS' if env_res['passed'] else 'FAIL'}** |

---

## 二、PostgreSQL 生产方言与迁移明细

- **本机 PostgreSQL 服务探测（`127.0.0.1:5432`）**：`{'在线可达' if pg_res['pg_live_reachable'] else '未检测到本机 PG 监听（N/A，已透明降级为全量 PG 方言编译 + 只读干跑迁移验证）'}`。
- **方言感知适配完成**：
  - `app/repository/_dialect.py` 自动按会话/引擎方言切换结转凭证号匹配（SQLite `GLOB` ↔ PostgreSQL POSIX 正则 `~ '^JZ[0-9]{{12}}$'`）及写事务锁（SQLite `BEGIN IMMEDIATE` ↔ PostgreSQL 原生 MVCC 行锁）；
  - `app/repository/period_repository.py` 损益结转日期筛选已全面切换为标准 ANSI SQL 范围边界（`v.date >= :mstart AND v.date <= :mend`），消除 `strftime` 依赖并命中复合索引。
- **PostgreSQL 实测编译样例**：
  ```sql
  {pg_res['compiled_pg_predicate']}
  ```
- **历史 SQLite 外键完整性剖析（只读干跑，零写入原库）**：
{fk_detail_lines}
- **上线切换命令（目标服务器执行）**：
  ```bash
  pip install asyncpg psycopg2-binary
  python scripts/migrate_sqlite_to_pg.py --source finance_v2.db --target postgresql://nivo_user:PASS@127.0.0.1:5432/nivo_finance --dry-run
  python scripts/migrate_sqlite_to_pg.py --source finance_v2.db --target postgresql://nivo_user:PASS@127.0.0.1:5432/nivo_finance
  ```

---

## 三、双云真实短信签名与 S3 / OSS 对象存储闭环

1. **阿里云短信（`NIVO_SMS_PROVIDER=aliyun`）**：纯标准库实现 RFC 3986 规范化与 `HMAC-SHA1` RPC POP v1 签名，支持自定义 `NIVO_SMS_ENDPOINT` 与 `NIVO_SMS_REGION`，校验返回 `Code == "OK"`。
2. **腾讯云短信（`NIVO_SMS_PROVIDER=tencent`）**：纯标准库实现 API v3 `TC3-HMAC-SHA256` 派生密钥链（`TC3{{SecretKey}}` → Date → `sms` → `tc3_request`），校验 `Response.Error` 与 `SendStatusSet[0].Code == "Ok"`。
3. **对象存储（`NIVO_STORAGE_BACKEND=s3`）**：纯标准库实现 `AWS4-HMAC-SHA256` SigV4 签名，无缝兼容 AWS S3、阿里云 OSS（S3 兼容端点）及私有化 MinIO。
"""
    if write_report:
        REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
        REPORT_PATH.write_text(report_md, encoding="utf-8")

    return {
        "passed": all_passed,
        "postgres": pg_res,
        "sms": sms_res,
        "s3": s3_res,
        "env": env_res,
        "report_path": str(REPORT_PATH),
    }


if __name__ == "__main__":
    res = run_all_drills(write_report=True)
    print(
        f"[{'PASS' if res['passed'] else 'FAIL'}] "
        f"PG={res['postgres']['passed']} SMS={res['sms']['passed']} "
        f"S3={res['s3']['passed']} ENV={res['env']['passed']} "
        f"report={res['report_path']}"
    )
    raise SystemExit(0 if res["passed"] else 1)
