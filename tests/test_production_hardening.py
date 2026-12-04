"""Nivo V2.1 生产级基础设施与安全加固测试（Items 6–9）：
- Item 6: Alembic 兼容版本化迁移（upgrade / idempotent / downgrade / re-upgrade + PostgreSQL DDL）
- Item 7: 纯标准库 AWS SigV4 对象存储适配器（MinIO / S3 / 阿里云 OSS 端到端 PUT/GET 闭环）
- Item 8: 登录防爆破限流 (429 + Retry-After) + JWT 黑名单登出即时失效 + 停用/改密实时作废旧 Token
- Item 9: 生产安全响应头 + HTTPS 反代 X-Forwarded-Proto 自动 Secure Cookie & HSTS
（全程使用独立临时数据库与本地 Mock HTTP 服务器，绝不触碰生产库与外网）
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routes import register_routes
from app.security import login_rate_limiter
from app.services import AuthService, CounterpartyService, LedgerService, PortalService
from scripts.migrate_db import (
    dump_postgres_ddl,
    get_current_revision,
    run_downgrade,
    run_upgrade,
)
from tests.test_cross_form_burnin import IsolatedBurnInTestCase


class ProductionSecurityAndStorageTests(IsolatedBurnInTestCase):
    """Items 7 / 8 / 9 端到端安全加固与对象存储测试"""

    def setUp(self):
        super().setUp()
        login_rate_limiter.reset_all()
        self.app = FastAPI()
        register_routes(self.app)
        self.client = TestClient(self.app)

        self.lid1 = self._bootstrap_ledger("安全加固测试账套")
        AuthService.create("admin_sec", "Admin@123", role="admin", ledger_id=None)
        AuthService.create("acc_sec", "Acc@123", role="accountant", ledger_id=self.lid1)
        self.cp_a = CounterpartyService.create(
            self.lid1, code="SEC01", name="安全测试客户", role_type="customer", payment_term_days=30,
        )

    def tearDown(self):
        login_rate_limiter.reset_all()
        try:
            self.client.close()
        finally:
            super().tearDown()

    def test_01_login_rate_limiter_lockout_and_success_reset(self):
        with patch.dict(os.environ, {"NIVO_LOGIN_MAX_ATTEMPTS": "3", "NIVO_LOGIN_LOCKOUT_SEC": "120"}):
            # 连续 3 次错密码 -> 401
            for _ in range(3):
                r = self.client.post("/api/v1/auth/login", json={"username": "admin_sec", "password": "wrong"})
                self.assertEqual(r.status_code, 401)
            # 第 4 次即使用正确密码也被临时锁定 -> 429 + Retry-After
            r_locked = self.client.post("/api/v1/auth/login", json={"username": "admin_sec", "password": "Admin@123"})
            self.assertEqual(r_locked.status_code, 429)
            self.assertIn("retry-after", {k.lower() for k in r_locked.headers.keys()})

            # 不同 IP/用户不受影响；清空后正常登录成功
            login_rate_limiter.reset_all()
            r_ok = self.client.post("/api/v1/auth/login", json={"username": "admin_sec", "password": "Admin@123"})
            self.assertEqual(r_ok.status_code, 200)

    def test_02_jwt_logout_blacklist_and_realtime_invalidation(self):
        # 1. 登录后登出 -> 旧 Access JWT 立即 401（无需等待 2 小时过期）
        r_in = self.client.post("/api/v1/auth/login", json={"username": "admin_sec", "password": "Admin@123"})
        tok = r_in.json()["access_token"]
        h = {"Authorization": f"Bearer {tok}"}
        self.assertEqual(self.client.get("/api/v1/auth/me", headers=h).status_code, 200)

        r_out = self.client.post("/api/v1/auth/logout", headers=h)
        self.assertEqual(r_out.status_code, 200)
        self.assertGreaterEqual(r_out.json()["revoked_tokens"], 1)
        self.assertEqual(self.client.get("/api/v1/auth/me", headers=h).status_code, 401)

        # 2. 客户门户账号被停用 -> 已有 Access Token 立即 401
        acc_tok = self.client.post("/api/v1/auth/login", json={"username": "acc_sec", "password": "Acc@123"}).json()["access_token"]
        acc_h = {"Authorization": f"Bearer {acc_tok}"}
        p_acc = PortalService.create_account(self.lid1, "live_portal_u", "Init@123", counterparty_id=self.cp_a["id"])
        p_login = self.client.post("/api/v1/portal/auth/login", json={"username": "live_portal_u", "password": "Init@123"}).json()
        p_h = {"Authorization": f"Bearer {p_login['access_token']}"}
        self.assertEqual(self.client.get("/api/v1/portal/summary", headers=p_h).status_code, 200)

        self.client.post(
            f"/api/v1/portal/accounts/{p_acc['id']}/toggle?ledger_id={self.lid1}",
            headers=acc_h,
            json={"is_active": False},
        )
        self.assertEqual(self.client.get("/api/v1/portal/summary", headers=p_h).status_code, 401)

        # 重新启用并登录后改密 -> 旧 Access Token 与旧 Refresh Token 全部即时作废
        self.client.post(
            f"/api/v1/portal/accounts/{p_acc['id']}/toggle?ledger_id={self.lid1}",
            headers=acc_h,
            json={"is_active": True},
        )
        p_login2 = self.client.post("/api/v1/portal/auth/login", json={"username": "live_portal_u", "password": "Init@123"}).json()
        p_h2 = {"Authorization": f"Bearer {p_login2['access_token']}"}
        self.assertEqual(
            self.client.post(
                "/api/v1/portal/auth/change-password",
                headers=p_h2,
                json={"old_password": "Init@123", "new_password": "NewPass@999"},
            ).status_code,
            200,
        )
        self.assertEqual(self.client.get("/api/v1/portal/summary", headers=p_h2).status_code, 401)
        self.assertEqual(
            self.client.post("/api/v1/auth/refresh", json={"refresh_token": p_login2["refresh_token"]}).status_code,
            401,
        )

    def test_03_https_secure_cookie_and_security_headers(self):
        # 普通 HTTP：含基础安全头，不含 HSTS
        r_http = self.client.post("/api/v1/auth/login", json={"username": "admin_sec", "password": "Admin@123"})
        self.assertEqual(r_http.headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(r_http.headers.get("x-frame-options"), "SAMEORIGIN")
        self.assertIsNone(r_http.headers.get("strict-transport-security"))

        # HTTPS 反向代理（X-Forwarded-Proto: https）：自动附加 HSTS 且 Cookie 带 Secure 标志
        r_https = self.client.post(
            "/api/v1/auth/login",
            headers={"X-Forwarded-Proto": "https"},
            json={"username": "admin_sec", "password": "Admin@123"},
        )
        self.assertEqual(r_https.status_code, 200)
        self.assertIn("max-age=", r_https.headers.get("strict-transport-security", ""))
        set_cookie = r_https.headers.get("set-cookie", "")
        self.assertIn("HttpOnly", set_cookie)
        self.assertIn("Secure", set_cookie)

    def test_04_s3_oss_sigv4_storage_backend_roundtrip(self):
        store: dict[str, bytes] = {}
        seen_auths: list[str] = []

        class _MockS3Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_PUT(self):
                seen_auths.append(self.headers.get("Authorization", ""))
                length = int(self.headers.get("Content-Length", "0"))
                store[self.path] = self.rfile.read(length)
                self.send_response(200)
                self.end_headers()

            def do_GET(self):
                seen_auths.append(self.headers.get("Authorization", ""))
                data = store.get(self.path)
                if data is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _MockS3Handler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()

        try:
            s3_env = {
                "NIVO_STORAGE_BACKEND": "s3",
                "NIVO_S3_ENDPOINT": f"http://127.0.0.1:{port}",
                "NIVO_S3_BUCKET": "nivo-vault",
                "NIVO_S3_REGION": "cn-shanghai",
                "NIVO_S3_ACCESS_KEY": "AKIA_TEST_KEY",
                "NIVO_S3_SECRET_KEY": "SECRET_TEST_KEY_123456",
                "NIVO_S3_PREFIX": "portal",
            }
            PortalService.create_account(self.lid1, "s3_cust", "Pass@123", counterparty_id=self.cp_a["id"])
            p_tok = self.client.post("/api/v1/portal/auth/login", json={"username": "s3_cust", "password": "Pass@123"}).json()["access_token"]
            p_h = {"Authorization": f"Bearer {p_tok}"}

            with patch.dict(os.environ, s3_env):
                pdf_payload = b"%PDF-1.4\n%NIVO_S3_SIGV4_TEST\n%%EOF"
                r_up = self.client.post(
                    "/api/v1/portal/documents",
                    headers=p_h,
                    files={"file": ("cloud_invoice.pdf", pdf_payload, "application/pdf")},
                    data={"doc_category": "invoice", "client_note": "云端存储测试"},
                )
                self.assertEqual(r_up.status_code, 200, r_up.text)
                doc = r_up.json()["data"]
                self.assertTrue(doc["file_path"].startswith("s3://nivo-vault/portal/"))

                r_dl = self.client.get(f"/api/v1/portal/documents/{doc['id']}/download", headers=p_h)
                self.assertEqual(r_dl.status_code, 200)
                self.assertEqual(r_dl.content, pdf_payload)

            self.assertGreaterEqual(len(seen_auths), 2)
            self.assertTrue(all(a.startswith("AWS4-HMAC-SHA256 Credential=AKIA_TEST_KEY/") for a in seen_auths))
        finally:
            srv.shutdown()
            srv.server_close()


class AlembicVersionedMigrationTests(unittest.TestCase):
    """Item 6 版本化迁移（upgrade / idempotent / downgrade / re-upgrade + PG DDL）"""

    def test_05_alembic_versioned_lifecycle_and_pg_ddl(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "mig_test.db")
            conn = sqlite3.connect(db)
            conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT, password_hash TEXT, role TEXT)")
            conn.execute("CREATE TABLE invoices (id INTEGER PRIMARY KEY, ledger_id INTEGER, invoice_no TEXT)")
            conn.execute("CREATE TABLE documents (id INTEGER PRIMARY KEY, ledger_id INTEGER, file_name TEXT)")
            conn.commit()
            conn.close()

            self.assertIsNone(get_current_revision(db_path=db))

            # 1. 首次升级（依次应用 0001、0002、0003）
            r1 = run_upgrade(db_path=db)
            self.assertEqual(r1["current"], "0003_perf_indexes")
            self.assertEqual(
                r1["applied"],
                ["0001_customer_backend_p1_p2", "0002_user_registration_and_sms", "0003_perf_indexes"],
            )
            self.assertIn("users.token_version", r1["added_columns"])
            self.assertIn("documents.review_note", r1["added_columns"])
            self.assertEqual(get_current_revision(db_path=db), "0003_perf_indexes")

            # 2. 幂等二次升级
            r2 = run_upgrade(db_path=db)
            self.assertEqual(r2["applied"], [])
            self.assertEqual(r2["added_columns"], [])

            # 3. 依次回滚 0003 -> 0002 -> 0001 -> None（保留既有主表）
            rd3 = run_downgrade(db_path=db)
            self.assertEqual(rd3["downgraded"], "0003_perf_indexes")
            self.assertEqual(rd3["current"], "0002_user_registration_and_sms")
            rd2 = run_downgrade(db_path=db)
            self.assertEqual(rd2["downgraded"], "0002_user_registration_and_sms")
            self.assertEqual(rd2["current"], "0001_customer_backend_p1_p2")
            rd1 = run_downgrade(db_path=db)
            self.assertIsNone(rd1["current"])
            self.assertEqual(rd1["downgraded"], "0001_customer_backend_p1_p2")
            self.assertIn("revoked_tokens", rd1["dropped_tables"])
            self.assertIn("counterparties", rd1["dropped_tables"])

            # 4. 重新升级恢复至最新
            r3 = run_upgrade(db_path=db)
            self.assertEqual(r3["current"], "0003_perf_indexes")

        # 5. PostgreSQL 全库 DDL 包含全部新增安全表
        ddl = dump_postgres_ddl()
        for tbl in ("revoked_tokens", "api_idempotency_records", "portal_tickets", "counterparties"):
            self.assertIn(f"CREATE TABLE {tbl}", ddl)

    def test_06_balance_sheet_income_export_and_self_hosted_fonts(self):
        """回归验证资产负债表/利润表导出期初期末准确、同名科目同比不串值、无 Calibri 默认样式、旧 PDF 隔离真值导出与自托管字体"""
        import zipfile
        import openpyxl
        from pypdf import PdfReader
        from unittest.mock import patch as _patch
        import database.connection as db_conn
        from app.components.state import state
        from app.pages.reports_export import (
            _export_balance_sheet,
            _export_balance_sheet_pdf,
            _export_income_statement,
        )
        from app.services import LedgerService, ReportService, VoucherService
        from tests.test_cross_form_burnin import IsolatedBurnInTestCase

        # 1) 校验 app.py 已移除 Google Fonts 外链，前后端字体完成物理隔离且 3 份上游开源协议完整随仓留存
        root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root_dir, "app.py"), encoding="utf-8") as _fh:
            app_py_src = _fh.read()
        self.assertNotIn("fonts.googleapis.com", app_py_src)
        self.assertIn("/static/fonts/fonts.css", app_py_src)

        static_fonts_dir = os.path.join(root_dir, "app", "static", "fonts")
        assets_fonts_dir = os.path.join(root_dir, "app", "assets", "fonts")
        for lic in ("OFL-Inter.txt", "OFL-JetBrainsMono.txt"):
            lic_path = os.path.join(static_fonts_dir, "licenses", lic)
            self.assertTrue(os.path.isfile(lic_path) and os.path.getsize(lic_path) > 500, f"missing {lic}")

        backend_ttf = os.path.join(assets_fonts_dir, "LXGWNeoXiHeiPlus.ttf")
        backend_lic = os.path.join(assets_fonts_dir, "licenses", "IPA_Font_License_v1.0-LXGWNeoXiHei.txt")
        self.assertTrue(os.path.isfile(backend_ttf) and os.path.getsize(backend_ttf) > 1_000_000, "missing backend PDF font")
        self.assertTrue(os.path.isfile(backend_lic) and os.path.getsize(backend_lic) > 500, "missing backend IPA license")

        # 物理隔离断言：9 MB 后端 PDF 字体与 IPA 协议不得留存在对外暴露的 app/static/fonts/ 下
        self.assertFalse(os.path.exists(os.path.join(static_fonts_dir, "LXGWNeoXiHeiPlus.ttf")))
        self.assertFalse(os.path.exists(os.path.join(static_fonts_dir, "licenses", "IPA_Font_License_v1.0-LXGWNeoXiHei.txt")))
        static_woff2 = sorted(f for f in os.listdir(static_fonts_dir) if f.endswith(".woff2"))
        self.assertEqual(
            static_woff2,
            [
                "inter-400-latin.woff2",
                "inter-500-latin.woff2",
                "inter-600-latin.woff2",
                "inter-700-latin.woff2",
                "jetbrains-mono-400-latin.woff2",
                "jetbrains-mono-500-latin.woff2",
                "jetbrains-mono-600-latin.woff2",
                "jetbrains-mono-700-latin.woff2",
            ],
        )
        self.assertEqual([f for f in os.listdir(static_fonts_dir) if f.endswith(".ttf")], [])

        from app.utils.pdf import resolve_commercial_safe_cjk_font
        self.assertEqual(resolve_commercial_safe_cjk_font(), "LXGWNeoXiHeiPlus")

        # 2) 构造隔离账套：期初现金 ¥12,345.00，本期收入现金 ¥5,000.00 -> 期末 ¥17,345.00（期初 != 期末，严防静默导出 0）
        iso = IsolatedBurnInTestCase()
        iso.setUp()
        burnin_db = os.path.join(iso._tmp_dir.name, "burnin.db")
        try:
            lid = iso._bootstrap_ledger("导出精准核验账套")
            LedgerService.set_opening_balance(lid, "1001", 2026, 5, 12345.00)
            LedgerService.set_opening_balance(lid, "4001", 2026, 5, 12345.00)
            VoucherService.create(
                lid, "2026-05-10", "收到服务费现金",
                [
                    {"account_code": "1001", "account_name": "库存现金", "debit": 5000.00, "credit": 0},
                    {"account_code": "5001", "account_name": "主营业务收入", "debit": 0, "credit": 5000.00},
                ],
                status="posted",
            )

            orig_lid, orig_y, orig_m = state.selected_ledger_id, state.selected_year, state.selected_month
            state.selected_ledger_id, state.selected_year, state.selected_month = lid, 2026, 5
            isolated_pool = []
            try:
                with tempfile.TemporaryDirectory() as tmp, \
                     _patch("app.pages.reports_export.show_toast"), \
                     _patch("app.pages.reports_export.refresh_main"), \
                     _patch.object(db_conn, "DB_PATH", burnin_db), \
                     _patch.object(db_conn, "_connection_pool", isolated_pool):
                    db_conn.clear_query_cache()
                    bs_xlsx = os.path.join(tmp, "bs.xlsx")
                    bs_pdf = os.path.join(tmp, "bs.pdf")
                    inc_xlsx = os.path.join(tmp, "inc.xlsx")

                    self.assertEqual(_export_balance_sheet(filepath=bs_xlsx), bs_xlsx)
                    self.assertEqual(_export_balance_sheet_pdf(filepath=bs_pdf), bs_pdf)
                    self.assertEqual(_export_income_statement(filepath=inc_xlsx), inc_xlsx)

                    # 校验 Excel 资产负债表期初=12345.0, 期末=17345.0, 变动=5000.0，且 styles.xml 零 Calibri
                    wb = openpyxl.load_workbook(bs_xlsx)
                    rows = list(wb.active.iter_rows(values_only=True))
                    wb.close()
                    cash_row = next((r for r in rows if r[1] == "库存现金"), None)
                    self.assertIsNotNone(cash_row, f"库存现金 row missing in {rows}")
                    self.assertAlmostEqual(float(cash_row[2]), 12345.00, places=2)
                    self.assertAlmostEqual(float(cash_row[3]), 17345.00, places=2)
                    self.assertAlmostEqual(float(cash_row[4]), 5000.00, places=2)
                    with zipfile.ZipFile(bs_xlsx) as _zf:
                        styles_xml = _zf.read("xl/styles.xml").decode("utf-8")
                    self.assertNotIn("Calibri", styles_xml)

                    # 校验 PDF 资产负债表包含真实期初/期末/变动数值且中文可读
                    pdf_txt = "".join(p.extract_text() or "" for p in PdfReader(bs_pdf).pages)
                    self.assertIn("12,345.00", pdf_txt)
                    self.assertIn("17,345.00", pdf_txt)
                    self.assertIn("5,000.00", pdf_txt)
                    self.assertIn("库存现金", pdf_txt)

                    # 校验利润表 Excel 真实导出非零本年累计与本月金额（5000.00）且零 Calibri
                    wb_inc = openpyxl.load_workbook(inc_xlsx)
                    inc_rows = list(wb_inc.active.iter_rows(values_only=True))
                    wb_inc.close()
                    rev_row = next((r for r in inc_rows if "主营业务收入" in str(r[1] or "")), None)
                    self.assertIsNotNone(rev_row, f"主营业务收入 missing in {inc_rows}")
                    self.assertAlmostEqual(float(rev_row[3]), 5000.00, places=2)
                    self.assertAlmostEqual(float(rev_row[4]), 5000.00, places=2)
                    with zipfile.ZipFile(inc_xlsx) as _zf:
                        inc_styles_xml = _zf.read("xl/styles.xml").decode("utf-8")
                    self.assertNotIn("Calibri", inc_styles_xml)

                    # 校验同名不同科目代码（600101 / 600102）利润表同比严格按代码匹配不串值
                    dup_inc_xlsx = os.path.join(tmp, "inc_dup_yoy.xlsx")
                    curr_mock = {
                        "rows": [
                            {"code": "600101", "name": "同口径服务收入", "type": "rev_item", "ytd": 300.0, "month": 100.0},
                            {"code": "600102", "name": "同口径服务收入", "type": "rev_item", "ytd": 300.0, "month": 200.0},
                            {"code": "", "name": "营业收入合计", "type": "rev_total", "ytd": 600.0, "month": 300.0},
                        ]
                    }
                    prev_mock = {
                        "rows": [
                            {"code": "600101", "name": "同口径服务收入", "type": "rev_item", "ytd": 111.0, "month": 50.0},
                            {"code": "600102", "name": "同口径服务收入", "type": "rev_item", "ytd": 222.0, "month": 80.0},
                            {"code": "", "name": "营业收入合计", "type": "rev_total", "ytd": 333.0, "month": 130.0},
                        ]
                    }
                    with _patch.object(
                        ReportService,
                        "get_income_statement",
                        side_effect=lambda _l, y, _m: curr_mock if y == 2026 else prev_mock,
                    ):
                        self.assertEqual(_export_income_statement(filepath=dup_inc_xlsx), dup_inc_xlsx)
                    wb_dup = openpyxl.load_workbook(dup_inc_xlsx)
                    dup_rows = list(wb_dup.active.iter_rows(values_only=True))
                    wb_dup.close()
                    r601 = next(r for r in dup_rows if str(r[0]) == "600101")
                    r602 = next(r for r in dup_rows if str(r[0]) == "600102")
                    rtot = next(r for r in dup_rows if str(r[1]) == "营业收入合计")
                    self.assertAlmostEqual(float(r601[5]), 111.00, places=2)
                    self.assertEqual(r601[6], "'+170.3%")
                    self.assertAlmostEqual(float(r602[5]), 222.00, places=2)
                    self.assertEqual(r602[6], "'+35.1%")
                    self.assertAlmostEqual(float(rtot[5]), 333.00, places=2)

                    # 校验 database/report.py × 4 + app/services/report_service.py × 4 共 8 个 PDF 导出入口
                    # 全部从隔离的 app/assets/fonts/LXGWNeoXiHeiPlus.ttf 子集嵌入中文字体且真实导出样本数据
                    from database.report import (
                        export_account_balances_pdf,
                        export_balance_sheet_pdf,
                        export_income_statement_pdf,
                        export_vouchers_pdf,
                    )
                    for fn, name, expected_tokens in (
                        (export_balance_sheet_pdf, "db_bs.pdf", ("库存现金", "17,345.00")),
                        (export_income_statement_pdf, "db_inc.pdf", ("主营业务收入", "5,000.00")),
                        (export_account_balances_pdf, "db_ab.pdf", ("库存现金", "12,345.00", "17,345.00")),
                        (export_vouchers_pdf, "db_v.pdf", ("收到服务费现金", "5,000.00")),
                        (ReportService.export_balance_sheet_pdf, "svc_bs.pdf", ("库存现金", "17,345.00")),
                        (ReportService.export_income_statement_pdf, "svc_inc.pdf", ("主营业务收入", "5,000.00")),
                        (ReportService.export_account_balances_pdf, "svc_ab.pdf", ("库存现金", "12,345.00", "17,345.00")),
                        (ReportService.export_vouchers_pdf, "svc_v.pdf", ("收到服务费现金", "5,000.00")),
                    ):
                        out_p = os.path.join(tmp, name)
                        fn(lid, 2026, 5, out_p)
                        self.assertTrue(os.path.getsize(out_p) > 500, f"{name} too small")
                        with open(out_p, "rb") as _pf:
                            raw_pdf = _pf.read()
                        self.assertTrue(raw_pdf.startswith(b"%PDF-"))
                        self.assertIn(b"LXGWNeoXiHeiPlus", raw_pdf, f"{name} did not embed LXGWNeoXiHeiPlus")
                        extracted = "".join(p.extract_text() or "" for p in PdfReader(out_p).pages)
                        for tok in expected_tokens:
                            self.assertIn(tok, extracted, f"{name} missing {tok}; got: {extracted[:300]}")
            finally:
                for _c in isolated_pool:
                    try:
                        _c.close()
                    except Exception:
                        pass
                isolated_pool.clear()
                db_conn.clear_query_cache()
                state.selected_ledger_id, state.selected_year, state.selected_month = orig_lid, orig_y, orig_m
        finally:
            iso.tearDown()

    def test_07_closed_period_lock_subaccount_bs_and_portal_timestamps(self):
        """回归验证已结账期间防篡改硬锁、database/report 资产负债表子科目汇总对齐与门户工单消息时间戳非空。"""
        from unittest.mock import patch as _patch
        import database.connection as db_conn
        import database.report as db_rep
        from app.services import LedgerService, ReportService, VoucherService
        from app.services.portal_service import PortalService
        from tests.test_cross_form_burnin import IsolatedBurnInTestCase

        iso = IsolatedBurnInTestCase()
        iso.setUp()
        burnin_db = os.path.join(iso._tmp_dir.name, "burnin.db")
        isolated_pool = []
        try:
            lid = iso._bootstrap_ledger("终检BUG回归账套")
            LedgerService.set_opening_balance(lid, "1001", 2026, 4, 10000.00)
            LedgerService.set_opening_balance(lid, "100201", 2026, 4, 250000.00)
            LedgerService.set_opening_balance(lid, "3001", 2026, 4, 260000.00)

            entries = [
                {"account_code": "100201", "account_name": "银行存款-基本户", "debit": 50000.00, "credit": 0.0},
                {"account_code": "5001", "account_name": "主营业务收入", "debit": 0.0, "credit": 50000.00},
            ]
            v1 = VoucherService.create(lid, "2026-04-12", "收到客户货款", entries, status="posted")
            v1_no = v1.voucher_no
            v_draft = VoucherService.create(lid, "2026-05-08", "次月草稿凭证", entries, status="draft")
            v_draft_no = v_draft.voucher_no

            # 1) BUG-6: database/report.py 资产负债表必须汇总子科目 100201 且与 ReportService 逐行一致
            with _patch.object(db_conn, "DB_PATH", burnin_db), \
                 _patch.object(db_conn, "_connection_pool", isolated_pool):
                db_conn.clear_query_cache()
                bs_db = db_rep.get_balance_sheet(lid, 2026, 4)
                bs_svc = ReportService.get_balance_sheet(lid, 2026, 4)
                self.assertEqual(bs_db["assets"], bs_svc["assets"])
                self.assertEqual(bs_db["liabilities"], bs_svc["liabilities"])
                self.assertEqual(bs_db["equity"], bs_svc["equity"])
                bank_row = next(r for r in bs_db["assets"] if r["code"] == "1002")
                self.assertAlmostEqual(bank_row["end"], 300000.00, places=2)
                self.assertAlmostEqual(bs_db["total_assets"], 310000.00, places=2)

            # 2) BUG-5: 结账 2026-04 后严禁新建、移入、修改、删除、过账或冲销（含禁止直接冲销结转凭证）
            close_vno = LedgerService.close_period(lid, 2026, 4)
            self.assertTrue(close_vno)
            with self.assertRaises(PermissionError):
                VoucherService.create(lid, "2026-04-20", "已结账期间违规新增", entries, status="posted")
            with self.assertRaises(PermissionError):
                VoucherService.update(v_draft_no, date_str="2026-04-25", ledger_id=lid)
            with self.assertRaises(PermissionError):
                VoucherService.reverse(v1_no, reason="已结账期间违规冲销", ledger_id=lid)
            with self.assertRaises(PermissionError):
                VoucherService.reverse(close_vno, reason="绕过反结账冲销结转", ledger_id=lid)
            with self.assertRaises(PermissionError):
                VoucherService.delete(close_vno, ledger_id=lid)

            # 反结账后应立即恢复正常冲销与补录能力
            reopen_res = LedgerService.reverse_close_period(lid, 2026, 4)
            self.assertTrue(reopen_res.get("success"))
            VoucherService.reverse(v1_no, reason="反结账后合法冲销", ledger_id=lid)

            # 3) BUG-3: PortalTicket 与 PortalMessage 均自动持久化非空 created_at 字符串
            tk = PortalService.create_ticket(
                ledger_id=lid,
                title="时间戳回归工单",
                body="首条工单消息",
                created_by=1,
                created_by_name="回归客户",
                sender_role="client_portal",
            )
            self.assertIsInstance(tk["created_at"], str)
            self.assertGreaterEqual(len(tk["created_at"]), 19)
            detail = PortalService.get_ticket_detail(lid, tk["id"], viewer_role="client_portal")
            self.assertEqual(len(detail["messages"]), 1)
            self.assertIsInstance(detail["messages"][0]["created_at"], str)
            self.assertGreaterEqual(len(detail["messages"][0]["created_at"]), 19)

            reply = PortalService.post_message(
                ledger_id=lid,
                ticket_id=tk["id"],
                body="会计回复消息",
                sender_id=1,
                sender_name="专属会计",
                sender_role="admin",
            )
            self.assertIsInstance(reply["created_at"], str)
            self.assertGreaterEqual(len(reply["created_at"]), 19)
        finally:
            for _c in isolated_pool:
                try:
                    _c.close()
                except Exception:
                    pass
            isolated_pool.clear()
            db_conn.clear_query_cache()
            iso.tearDown()


if __name__ == "__main__":
    unittest.main()
