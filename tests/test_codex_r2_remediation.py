"""Codex Round 1 独立审计全部 P0/P1/P2 缺陷闭环回归测试套件。"""
import asyncio
import concurrent.futures
import logging
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from types import SimpleNamespace

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient


class TestCodexR2Remediation(unittest.TestCase):
    """在完全隔离临时 SQLite 数据库中端到端回归验证 Codex 检出的全部 9 项缺陷。"""

    @classmethod
    def setUpClass(cls):
        cls._tmpdir = tempfile.mkdtemp(prefix="nivo_codex_r2_test_")
        cls._db_path = os.path.join(cls._tmpdir, "codex_r2.db")
        cls._upload_dir = os.path.join(cls._tmpdir, "uploads")
        os.makedirs(cls._upload_dir, exist_ok=True)
        cls._old_env = {
            k: os.environ.get(k)
            for k in (
                "DATABASE_URL",
                "NIVO_UPLOAD_DIR",
                "NIVO_STORAGE_BACKEND",
                "NIVO_SMS_PROVIDER",
                "NIVO_SMS_COOLDOWN_SEC",
                "NIVO_ENV",
                "NIVO_ALLOW_PUBLIC_SAAS_REGISTER",
                "NIVO_HIDE_MOCK_SMS_CODE",
                "NIVO_INIT_ADMIN_PASSWORD",
                "NIVO_TRUSTED_PROXIES",
            )
        }
        os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{cls._db_path.replace(os.sep, '/')}"
        os.environ["NIVO_UPLOAD_DIR"] = cls._upload_dir
        os.environ["NIVO_STORAGE_BACKEND"] = "local"
        os.environ["NIVO_SMS_PROVIDER"] = "mock"
        os.environ["NIVO_SMS_COOLDOWN_SEC"] = "1"
        os.environ.pop("NIVO_ENV", None)
        os.environ.pop("NIVO_ALLOW_PUBLIC_SAAS_REGISTER", None)
        os.environ.pop("NIVO_HIDE_MOCK_SMS_CODE", None)

        from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
        import app.models.base as models_base
        from app.models.schema_upgrade import ensure_customer_backend_schema
        from app.services._utils import run_async

        cls._orig_engine = models_base.engine
        cls._orig_factory = models_base._async_session_factory
        models_base.engine = create_async_engine(
            os.environ["DATABASE_URL"],
            echo=False,
            connect_args={"check_same_thread": False},
        )
        models_base._async_session_factory = async_sessionmaker(
            models_base.engine, class_=AsyncSession, expire_on_commit=False
        )
        run_async(models_base.init_db())
        ensure_customer_backend_schema(db_path=cls._db_path)

        from app.security import clear_auth_live_cache, login_rate_limiter
        clear_auth_live_cache()
        login_rate_limiter.reset_all()

        from app.services.auth_service import AuthService
        from app.services.ledger_service import LedgerService

        cls.lid1 = LedgerService.create("CodexR2小企业账套", "小企业测试公司")
        cls.lid2 = LedgerService.create("CodexR2二号账套", "二号公司")

        cls.admin_u = AuthService.create("r2_admin", "Admin@1234", role="admin", ledger_id=cls.lid1)
        cls.tenant_u = AuthService.create("r2_tadmin", "Tenant@1234", role="tenant_admin", ledger_id=cls.lid1)
        cls.acc_u = AuthService.create("r2_acc", "Acc@1234", role="accountant", ledger_id=cls.lid1)
        cls.viewer_u = AuthService.create("r2_viewer", "View@1234", role="viewer", ledger_id=cls.lid1)
        cls.unbound_u = AuthService.create("r2_unbound", "Unbound@1234", role="accountant", ledger_id=None)

        from app.routes import register_routes
        cls.app = FastAPI()
        register_routes(cls.app)
        cls.client = TestClient(cls.app)

    @classmethod
    def tearDownClass(cls):
        import app.models.base as models_base
        from app.services._utils import run_async
        try:
            run_async(models_base.engine.dispose())
        except Exception:
            pass
        models_base.engine = cls._orig_engine
        models_base._async_session_factory = cls._orig_factory
        for k, v in cls._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(cls._tmpdir, ignore_errors=True)

    def _login(self, username: str, password: str) -> dict:
        r = self.client.post("/api/v1/auth/login", json={"username": username, "password": password})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    # ── P0: 系统设置与审计日志 RBAC + 管理员提权拦截 ──

    def test_01_p0_settings_audit_rbac_and_admin_elevation_blocked(self):
        from app.services.auth_service import AuthService
        from app.components.state import state
        from app.pages import settings as settings_page
        from app.pages import audit_log as audit_page

        viewer = {"id": self.viewer_u.id, "username": "r2_viewer", "role": "viewer", "ledger_id": self.lid1}
        acc = {"id": self.acc_u.id, "username": "r2_acc", "role": "accountant", "ledger_id": self.lid1}
        tadmin = {"id": self.tenant_u.id, "username": "r2_tadmin", "role": "tenant_admin", "ledger_id": self.lid1}
        admin = {"id": self.admin_u.id, "username": "r2_admin", "role": "admin", "ledger_id": self.lid1}

        # 1) 服务层：低权限角色一律禁止建号；tenant_admin 禁止授予 admin/tenant_admin 或跨账套建号
        for bad_actor in (None, viewer, acc, {"id": 99, "role": "client_portal", "ledger_id": self.lid1}):
            with self.assertRaises(PermissionError):
                AuthService.create_for_actor(bad_actor, "pwn_admin_1", "Pass@1234", role="admin", ledger_id=self.lid1)

        with self.assertRaises(PermissionError):
            AuthService.create_for_actor(tadmin, "pwn_admin_2", "Pass@1234", role="admin", ledger_id=self.lid1)
        with self.assertRaises(PermissionError):
            AuthService.create_for_actor(tadmin, "pwn_admin_3", "Pass@1234", role="tenant_admin", ledger_id=self.lid1)
        with self.assertRaises(PermissionError):
            AuthService.create_for_actor(tadmin, "cross_user", "Pass@1234", role="accountant", ledger_id=self.lid2)

        # tenant_admin 在本账套创建普通会计合法
        ok_acc = AuthService.create_for_actor(tadmin, "r2_tadmin_sub", "Pass@1234", role="accountant", ledger_id=self.lid1)
        self.assertEqual(ok_acc.role, "accountant")
        self.assertEqual(ok_acc.ledger_id, self.lid1)

        # admin 创建管理员合法
        ok_adm = AuthService.create_for_actor(admin, "r2_adm_sub", "Pass@1234", role="admin", ledger_id=self.lid1)
        self.assertEqual(ok_adm.role, "admin")

        # 2) settings / audit_log 页面与回调守卫
        old_user = state.current_user
        old_lid = state.selected_ledger_id
        try:
            state.current_user = viewer
            state.selected_ledger_id = self.lid1
            self.assertIsNone(settings_page._require_settings_actor("manage_settings"))
            self.assertIsNone(settings_page._require_settings_actor("manage_users"))
            self.assertEqual(audit_page._resolve_audit_ledger_id(self.lid1), (None, False))

            # 尝试直接触发 _do_add_user 回调提权，必须被拒绝且库中无此用户
            closed = []
            dummy_dialog = SimpleNamespace(close=lambda: closed.append(True))
            orig_toast = settings_page.show_toast
            settings_page.show_toast = lambda *a, **kw: None
            try:
                settings_page._do_add_user(dummy_dialog, "viewer_elevated_admin", "Pass@1234", "admin", self.lid1)
            finally:
                settings_page.show_toast = orig_toast
            self.assertFalse(closed)
            self.assertIsNone(AuthService.authenticate("viewer_elevated_admin", "Pass@1234"))

            # tenant_admin 仅能查询自身账套审计日志，跨账套拒绝
            state.current_user = tadmin
            self.assertEqual(audit_page._resolve_audit_ledger_id(self.lid1), (self.lid1, True))
            self.assertEqual(audit_page._resolve_audit_ledger_id(self.lid2), (None, False))
        finally:
            state.current_user = old_user
            state.selected_ledger_id = old_lid

    # ── P1-1: 利润表 5xxx 小企业账套严禁重复汇总费用 ──

    def test_02_p1_income_statement_no_double_counting_5xxx(self):
        from app.services.voucher_service import VoucherService
        from app.services.report_service import ReportService

        # 在隔离账套仅写入小企业准则 5xxx 科目（不含 6602/6401/6601/6603）
        conn = sqlite3.connect(self._db_path)
        try:
            cur = conn.cursor()
            for code, name, cat, sub in (
                ("1002", "银行存款", "资产", "流动资产"),
                ("5001", "主营业务收入", "收入", "营业收入"),
                ("5401", "主营业务成本", "费用", "营业成本"),
                ("5601", "销售费用", "费用", "期间费用"),
                ("5602", "管理费用", "费用", "期间费用"),
                ("5603", "财务费用", "费用", "期间费用"),
            ):
                cur.execute(
                    "INSERT OR IGNORE INTO accounts (code, name, category, sub_category, is_active) VALUES (?,?,?,?,1)",
                    (code, name, cat, sub),
                )
            conn.commit()
        finally:
            conn.close()

        VoucherService.create(
            self.lid1,
            "2026-03-10",
            "小企业单笔管理费用测试",
            [
                {"account_code": "5602", "account_name": "管理费用", "debit": 100.0, "credit": 0.0, "summary": "办公费"},
                {"account_code": "1002", "account_name": "银行存款", "debit": 0.0, "credit": 100.0, "summary": "付款"},
            ],
            status="posted",
        )

        inc = ReportService.get_income_statement(self.lid1, 2026, 3)
        self.assertAlmostEqual(inc["total_expense"], 100.0, places=2)
        self.assertAlmostEqual(inc["net_profit"], -100.0, places=2)
        ma_row = next(r for r in inc["rows"] if r["name"] == "管理费用")
        self.assertAlmostEqual(ma_row["month"], 100.0, places=2)
        self.assertAlmostEqual(ma_row["ytd"], 100.0, places=2)

    # ── P1-2: 凭证并发过账与冲销严格原子防重（10 并发仅 1 成功 + 1 日志） ──

    def test_03_p1_voucher_concurrent_post_and_reverse_atomic_cas(self):
        from app.services.voucher_service import VoucherService

        v = VoucherService.create(
            self.lid2,
            "2026-04-01",
            "并发状态机防重测试凭证",
            [
                {"account_code": "5602", "account_name": "管理费用", "debit": 500.0, "credit": 0.0},
                {"account_code": "1002", "account_name": "银行存款", "debit": 0.0, "credit": 500.0},
            ],
            status="approved",
        )
        vno = v.voucher_no
        vid = v.id

        def _try_post(_):
            try:
                VoucherService.post(self.lid2, vno, user_id=self.admin_u.id)
                return "ok"
            except PermissionError:
                return "denied"

        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
            post_results = list(ex.map(_try_post, range(10)))
        self.assertEqual(post_results.count("ok"), 1, f"expected 1 post ok, got {post_results}")
        self.assertEqual(post_results.count("denied"), 9)

        def _try_reverse(_):
            try:
                VoucherService.reverse(vno, reason="并发冲销测试", user_id=self.admin_u.id, ledger_id=self.lid2)
                return "ok"
            except PermissionError:
                return "denied"

        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
            rev_results = list(ex.map(_try_reverse, range(10)))
        self.assertEqual(rev_results.count("ok"), 1, f"expected 1 reverse ok, got {rev_results}")
        self.assertEqual(rev_results.count("denied"), 9)

        conn = sqlite3.connect(self._db_path)
        try:
            cur = conn.cursor()
            post_logs = cur.execute(
                "SELECT COUNT(*) FROM voucher_workflow WHERE voucher_id = ? AND action = 'post'", (vid,)
            ).fetchone()[0]
            rev_logs = cur.execute(
                "SELECT COUNT(*) FROM voucher_workflow WHERE voucher_id = ? AND action = 'reverse'", (vid,)
            ).fetchone()[0]
            self.assertEqual(post_logs, 1)
            self.assertEqual(rev_logs, 1)
        finally:
            conn.close()

    # ── P1-3: 非有限金额 NaN / Infinity 严格拒绝 ──

    def test_04_p1_nonfinite_amounts_rejected(self):
        from app.services.voucher_service import VoucherService
        from app.repository.voucher_repository import VoucherRepository
        from app.services._utils import run_async

        for bad_val in (float("nan"), float("inf"), float("-inf"), 1e15, True):
            entries = [
                {"account_code": "5602", "account_name": "管理费用", "debit": bad_val, "credit": 0},
                {"account_code": "1002", "account_name": "银行存款", "debit": 0, "credit": bad_val},
            ]
            with self.assertRaises(ValueError):
                VoucherService.create(self.lid2, "2026-04-02", "坏值测试", entries, status="draft")
            with self.assertRaises(ValueError):
                run_async(VoucherRepository().create_with_entries(self.lid2, "2026-04-02", "坏值仓库测试", entries))

        tok = self._login("r2_admin", "Admin@1234")["access_token"]
        r_nan = self.client.post(
            f"/api/v3/fa/create?ledger_id={self.lid1}&asset_code=FA-NAN&asset_name=Bad&original_value=nan&useful_life_months=12",
            headers={"Authorization": f"Bearer {tok}"},
        )
        self.assertEqual(r_nan.status_code, 400)

    # ── P1-4: 未绑定账套非管理员默认拒绝 + v3 写路由功能权限 + 早退安全响应头 ──

    def test_05_p1_unbound_ledger_fail_closed_and_v3_write_permissions(self):
        from app.security import enforce_ledger_access

        with self.assertRaises(HTTPException) as ctx:
            enforce_ledger_access({"id": self.unbound_u.id, "role": "accountant", "ledger_id": None}, self.lid1)
        self.assertEqual(ctx.exception.status_code, 403)

        # 未登录早退分支仍携带统一安全响应头（使用无 Cookie 的干净客户端）
        self.client.cookies.clear()
        r_unauth = self.client.get(f"/api/v3/fa/list?ledger_id={self.lid1}")
        self.assertEqual(r_unauth.status_code, 401)
        self.assertEqual(r_unauth.headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(r_unauth.headers.get("x-frame-options"), "SAMEORIGIN")

        # viewer 调用 v3 写路由一律 403
        v_tok = self._login("r2_viewer", "View@1234")["access_token"]
        v_h = {"Authorization": f"Bearer {v_tok}"}
        for url in (
            f"/api/v3/fa/create?ledger_id={self.lid1}&asset_code=FA-V1&asset_name=Desk&original_value=1000&useful_life_months=12",
            f"/api/v3/bank/create?ledger_id={self.lid1}&account_no=6222021234567890&bank_name=ICBC",
            f"/api/v3/aux/create?ledger_id={self.lid1}&name=DeptX&aux_type=department",
            f"/api/v3/period/close?ledger_id={self.lid1}&year=2026&month=3",
            f"/api/v3/period/reverse?ledger_id={self.lid1}&year=2026&month=3",
        ):
            r = self.client.post(url, headers=v_h)
            self.assertEqual(r.status_code, 403, f"{url} returned {r.status_code}: {r.text}")
            self.assertEqual(r.headers.get("x-content-type-options"), "nosniff")

    # ── P1-5: 刷新令牌并发轮换与邀请码/短信原子消费 ──

    def test_06_p1_atomic_refresh_rotation_and_invite_sms_quota(self):
        from app.services.registration_service import RegistrationService
        from app.services.sms_service import SmsService

        # 1) 10 并发刷新同一 refresh_token：严格仅 1 次 200，其余 9 次 401
        login_res = self._login("r2_acc", "Acc@1234")
        rtok = login_res["refresh_token"]

        def _try_refresh(_):
            return self.client.post("/api/v1/auth/refresh", json={"refresh_token": rtok}).status_code

        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
            statuses = list(ex.map(_try_refresh, range(10)))
        self.assertEqual(statuses.count(200), 1, f"expected 1 refresh 200, got {statuses}")
        self.assertEqual(statuses.count(401), 9)

        # 2) 单次邀请码 10 并发注册：严格仅 1 次成功，且失败请求不提前消耗其短信验证码
        inv = RegistrationService.create_portal_invite(self.lid1, max_uses=1, created_by=self.admin_u.id)
        code = inv["invite_code"]
        sms_pairs = []
        for i in range(6):
            phone = f"1380013890{i}"
            sent = SmsService.send_code(phone, "portal_invite", bypass_cooldown=True)
            sms_pairs.append((i, phone, sent["debug_code"]))

        def _try_inv_reg(item):
            i, phone, scode = item
            try:
                RegistrationService.register_via_portal_invite(
                    invite_code=code,
                    username=f"inv_conc_{i}",
                    password="User@12345",
                    phone=phone,
                    sms_code=scode,
                )
                return ("ok", phone, scode)
            except Exception as exc:
                return ("err", phone, scode, str(exc))

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
            reg_results = list(ex.map(_try_inv_reg, sms_pairs))
        ok_items = [r for r in reg_results if r[0] == "ok"]
        err_items = [r for r in reg_results if r[0] == "err"]
        self.assertEqual(len(ok_items), 1, f"expected 1 invite success, got {reg_results}")
        self.assertEqual(len(err_items), 5)

        # 失败方的短信验证码未被提前消费（仍可通过非消费校验）
        failed_phone, failed_code = err_items[0][1], err_items[0][2]
        self.assertTrue(SmsService.verify_code(failed_phone, "portal_invite", failed_code, consume=False))

        # 3) 同一短信验证码 6 并发消费：严格仅 1 次成功
        c_phone = "13900139999"
        c_code = SmsService.send_code(c_phone, "saas_register", bypass_cooldown=True)["debug_code"]

        def _try_consume(_):
            try:
                SmsService.verify_code(c_phone, "saas_register", c_code, consume=True)
                return "ok"
            except Exception:
                return "err"

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
            c_res = list(ex.map(_try_consume, range(6)))
        self.assertEqual(c_res.count("ok"), 1, f"expected 1 sms consume ok, got {c_res}")
        self.assertEqual(c_res.count("err"), 5)

    # ── P1-6: 生产默认配置收紧 + XFF 右向左防伪造 ──

    def test_07_p1_production_defaults_and_xff_anti_spoof(self):
        from app.security import get_client_ip, is_secure_request
        from app.services.sms_service import SmsService
        import database.connection as db_conn

        # 1) XFF 右向左剥离可信代理，客户端前置伪造 IP 无法欺骗
        req_spoof = SimpleNamespace(
            client=SimpleNamespace(host="127.0.0.1"),
            headers={"X-Forwarded-For": "1.2.3.4, 203.0.113.9", "X-Forwarded-Proto": "http, https"},
            url=SimpleNamespace(scheme="http"),
        )
        self.assertEqual(get_client_ip(req_spoof), "203.0.113.9")
        self.assertTrue(is_secure_request(req_spoof))

        # 2) NIVO_HIDE_MOCK_SMS_CODE=true 时既隐藏 debug_code 也不在日志输出明文验证码
        os.environ["NIVO_HIDE_MOCK_SMS_CODE"] = "true"
        try:
            with self.assertLogs("app.services.sms_service", level=logging.INFO) as cm:
                res = SmsService.send_code("13700137777", "saas_register", bypass_cooldown=True)
            self.assertIsNone(res["debug_code"])
            self.assertTrue(any("******" in line for line in cm.output))
        finally:
            os.environ.pop("NIVO_HIDE_MOCK_SMS_CODE", None)

        # 3) NIVO_ENV=production 严格默认收紧
        os.environ["NIVO_ENV"] = "production"
        os.environ.pop("NIVO_ALLOW_PUBLIC_SAAS_REGISTER", None)
        os.environ.pop("NIVO_INIT_ADMIN_PASSWORD", None)
        try:
            # 生产禁用 mock 短信
            with self.assertRaises(RuntimeError):
                SmsService.send_code("13700137778", "saas_register", bypass_cooldown=True)
            # 生产默认关闭公开注册
            r_reg = self.client.post(
                "/api/v1/auth/register",
                json={
                    "company_name": "ProdTestCo",
                    "username": "prod_reg_user",
                    "password": "Password123",
                    "phone": "13700137778",
                    "sms_code": "123456",
                },
            )
            self.assertEqual(r_reg.status_code, 403)
            # 生产空库无 NIVO_INIT_ADMIN_PASSWORD 拒绝使用固定开发凭据
            prod_db = os.path.join(self._tmpdir, "prod_empty.db")
            orig_db_path = db_conn.DB_PATH
            orig_pool = list(db_conn._connection_pool)
            db_conn._connection_pool.clear()
            try:
                db_conn.DB_PATH = prod_db
                with self.assertRaises(RuntimeError):
                    db_conn.init_db()
            finally:
                for c in db_conn._connection_pool:
                    try:
                        c.close()
                    except Exception:
                        pass
                db_conn._connection_pool.clear()
                db_conn._connection_pool.extend(orig_pool)
                db_conn.DB_PATH = orig_db_path
        finally:
            os.environ.pop("NIVO_ENV", None)

    # ── P2-1: 附件魔数校验、大包早期 413、XLSX 公式注入转义 ──

    def test_08_p2_magic_bytes_early_413_and_xlsx_formula_escape(self):
        from app.services.storage_service import StorageService
        from app.pages.import_export import sanitize_spreadsheet_cell

        # 伪装扩展名（HTML/EXE 冒充 PDF/PNG）必须拒绝
        with self.assertRaises(ValueError):
            StorageService.save_upload(self.lid1, "fake.pdf", b"<html><script>alert(1)</script></html>")
        with self.assertRaises(ValueError):
            StorageService.save_upload(self.lid1, "fake.png", b"MZ\x90\x00\x03\x00not_a_png")
        with self.assertRaises(ValueError):
            StorageService.save_upload(self.lid1, "fake.xlsx", b"not a zip archive")

        # 真实魔数文件正常保存
        ok_pdf = StorageService.save_upload(self.lid1, "real_invoice.pdf", b"%PDF-1.4\n%ok\n%%EOF")
        self.assertEqual(ok_pdf["file_type"], "pdf")

        # 超大标注（>256KB）直接 413 拒绝
        admin_tok = self._login("r2_admin", "Admin@1234")["access_token"]
        big_payload = '{"pad":"' + ("A" * (270 * 1024)) + '"}'
        r_big = self.client.post(
            "/api/v1/annotations/test_page",
            content=big_payload.encode("utf-8"),
            headers={"Authorization": f"Bearer {admin_tok}", "Content-Type": "application/json"},
        )
        self.assertEqual(r_big.status_code, 413)

        # XLSX 公式注入字符转义
        for dangerous in ("=CMD|' /C calc'!A0", "+1+1", "-2+3", "@SUM(A1:A2)", "  =HYPERLINK(\"http://x\")", "\t=1+1"):
            escaped = sanitize_spreadsheet_cell(dangerous)
            self.assertTrue(escaped.startswith("'"), f"failed to escape {dangerous!r} -> {escaped!r}")
        self.assertEqual(sanitize_spreadsheet_cell("管理费用-办公费"), "管理费用-办公费")
        self.assertEqual(sanitize_spreadsheet_cell(123.45), 123.45)

    # ── P2-2: 消除残余过滤扫描与临时 B-Tree 排序/分组（EXPLAIN QUERY PLAN 核验） ──

    def test_09_p2_explain_query_plan_no_residual_scans_or_temp_btrees(self):
        conn = sqlite3.connect(self._db_path)
        try:
            cur = conn.cursor()
            checks = [
                (
                    "portal_accounts",
                    "SELECT id, username FROM users WHERE ledger_id = ? AND role = ? ORDER BY id DESC",
                    (self.lid1, "client_portal"),
                ),
                (
                    "fa_depreciation_dup",
                    "SELECT id FROM fa_changes WHERE asset_id = ? AND change_type = ? LIMIT 1",
                    (1, "depreciation_2026-03"),
                ),
                (
                    "arap_bills_list",
                    "SELECT id FROM ar_ap_bills WHERE ledger_id = ? ORDER BY bill_date DESC, id DESC LIMIT 50",
                    (self.lid1,),
                ),
                (
                    "arap_bills_cp_list",
                    "SELECT id FROM ar_ap_bills WHERE ledger_id = ? AND counterparty_id = ? ORDER BY bill_date DESC, id DESC LIMIT 50",
                    (self.lid1, 1),
                ),
                (
                    "arap_settlements_detail",
                    "SELECT id FROM ar_ap_settlements WHERE bill_id = ? ORDER BY settlement_date ASC, id ASC",
                    (1,),
                ),
                (
                    "portal_tickets_list",
                    "SELECT id FROM portal_tickets WHERE ledger_id = ? ORDER BY id DESC LIMIT 50",
                    (self.lid1,),
                ),
                (
                    "portal_registrations_list",
                    "SELECT id FROM portal_registration_requests WHERE ledger_id = ? ORDER BY id DESC",
                    (self.lid1,),
                ),
                (
                    "portal_notifications_over_credit",
                    """
                    SELECT COUNT(c.id)
                    FROM counterparties c
                    WHERE c.ledger_id = ?
                      AND c.credit_limit_fen > 0
                      AND (
                          SELECT COALESCE(SUM(b.remaining_amount_fen), 0)
                          FROM ar_ap_bills b
                          WHERE b.ledger_id = ?
                            AND b.counterparty_id = c.id
                            AND b.bill_type = 'receivable'
                            AND b.status IN ('open', 'partial')
                            AND b.remaining_amount_fen > 0
                      ) > c.credit_limit_fen
                    """,
                    (self.lid1, self.lid1),
                ),
            ]
            for label, sql, params in checks:
                rows = cur.execute(f"EXPLAIN QUERY PLAN {sql}", params).fetchall()
                plan_text = " | ".join(str(r[-1]) for r in rows)
                self.assertNotIn("SCAN ", plan_text, f"[{label}] unexpected SCAN: {plan_text}")
                self.assertNotIn("TEMP B-TREE", plan_text, f"[{label}] unexpected TEMP B-TREE: {plan_text}")
        finally:
            conn.close()

        # auth/me 非管理员仅返回自身绑定账套，不扫描全部账套
        acc_tok = self._login("r2_acc", "Acc@1234")["access_token"]
        r_me = self.client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {acc_tok}"})
        self.assertEqual(r_me.status_code, 200)
        self.assertEqual([l["id"] for l in r_me.json()["ledgers"]], [self.lid1])

    # ── R3-P1-1: 全局科目写权限收归全局 admin，严禁 tenant_admin 跨账套污染 ──

    def test_10_r3_global_account_write_restricted_to_global_admin(self):
        from app.components.state import state
        from app.pages import settings as settings_page
        from app.services.account_service import AccountService

        orig_user = state.current_user
        orig_lid = state.selected_ledger_id
        orig_toast = settings_page.show_toast
        orig_refresh = settings_page.refresh_main
        toasts = []
        settings_page.show_toast = lambda msg, typ="info", **kw: toasts.append((msg, typ))
        settings_page.refresh_main = lambda: None
        try:
            # tenant_admin 尝试新增全局科目必须被拒绝，且两账套均不可见
            state.current_user = {"id": 910, "username": "r2_tadmin1", "role": "tenant_admin", "ledger_id": self.lid1}
            state.selected_ledger_id = self.lid1
            settings_page.do_add_account("998801", "租户探测科目", "费用")
            codes_l1 = {a["code"] for a in AccountService.get_all(self.lid1)}
            codes_l2 = {a["code"] for a in AccountService.get_all(self.lid2)}
            self.assertNotIn("998801", codes_l1)
            self.assertNotIn("998801", codes_l2)
            self.assertTrue(any(t[1] == "error" for t in toasts))

            # 全局 admin 可以正常新增全局科目
            toasts.clear()
            state.current_user = {"id": 901, "username": "r2_admin", "role": "admin", "ledger_id": None}
            state.selected_ledger_id = self.lid1
            settings_page.do_add_account("998802", "全局标准科目", "费用")
            codes_after = {a["code"] for a in AccountService.get_all(self.lid1)}
            self.assertIn("998802", codes_after)
            self.assertTrue(any(t[1] == "success" for t in toasts))
        finally:
            settings_page.show_toast = orig_toast
            settings_page.refresh_main = orig_refresh
            state.current_user = orig_user
            state.selected_ledger_id = orig_lid

    # ── R3-P1-2: 未绑定非管理员在 NiceGUI 顶栏/状态/仪表盘默认拒绝，严禁泄露任意账套名 ──

    def test_11_r3_unbound_user_nicegui_ledger_isolation(self):
        from app.components.state import state
        from app.services import LedgerService

        orig_user = state.current_user
        orig_lid = state.selected_ledger_id
        try:
            # 先设置一个残留账套 ID，再切换为未绑定 viewer
            state.selected_ledger_id = self.lid1
            state.current_user = {"id": 915, "username": "r2_unbound", "role": "viewer", "ledger_id": None}
            self.assertIsNone(state.ledger)
            self.assertIsNone(state.selected_ledger_id)

            # 模拟 render_header 的账套筛选逻辑与实际代码一致：未绑定非管理员绝不查询或回退任何账套
            from app.components import ui_helpers
            orig_get_ledgers = ui_helpers.get_ledgers
            called_all = []
            ui_helpers.get_ledgers = lambda: (called_all.append(True), orig_get_ledgers())[1]
            try:
                # 若调用 search_vouchers，未选账套时直接返回空列表
                self.assertEqual(ui_helpers.search_vouchers("测试"), [])
            finally:
                ui_helpers.get_ledgers = orig_get_ledgers
            self.assertEqual(called_all, [])
            # 验证已绑定用户只获取自身账套
            state.current_user = {"id": 911, "username": "r2_acc", "role": "accountant", "ledger_id": self.lid1}
            lg = state.ledger
            self.assertIsNotNone(lg)
            self.assertEqual(lg["id"], self.lid1)
            self.assertEqual(state.selected_ledger_id, self.lid1)
            self.assertIsNotNone(LedgerService.get_by_id(self.lid2))
        finally:
            state.current_user = orig_user
            state.selected_ledger_id = orig_lid

    # ── R3-P1-3: 利润表递归汇总任意层级（三级/四级）损益明细科目，杜绝漏计 ──

    def test_12_r3_income_statement_multilevel_descendants(self):
        from app.services.voucher_service import VoucherService
        from app.services.report_service import ReportService
        from app.services.ledger_service import LedgerService

        lid_ml = LedgerService.create("多级损益隔离账套", "多级测试公司")
        conn = sqlite3.connect(self._db_path)
        try:
            cur = conn.cursor()
            for code, name, cat, sub, parent in [
                ("560299", "管理费用-二级测试", "费用", "期间费用", "5602"),
                ("56029901", "管理费用-三级测试", "费用", "期间费用", "560299"),
                ("5602990101", "管理费用-四级测试", "费用", "期间费用", "56029901"),
            ]:
                cur.execute(
                    "INSERT OR IGNORE INTO accounts (code, name, category, sub_category, parent_code, is_active) "
                    "VALUES (?, ?, ?, ?, ?, 1)",
                    (code, name, cat, sub, parent),
                )
            conn.commit()
        finally:
            conn.close()

        for code, amt in [("5602", 100.0), ("560299", 50.0), ("56029901", 15.0), ("5602990101", 5.0)]:
            VoucherService.create(
                lid_ml, "2026-07-10", f"多级费用 {code}",
                [
                    {"account_code": code, "account_name": code, "debit": amt, "credit": 0.0},
                    {"account_code": "1002", "account_name": "银行存款", "debit": 0.0, "credit": amt},
                ],
                status="posted",
            )

        inc = ReportService.get_income_statement(lid_ml, 2026, 7)
        self.assertAlmostEqual(inc["total_expense"], 170.0, places=2)
        self.assertAlmostEqual(inc["total_expense_ytd"], 170.0, places=2)
        self.assertAlmostEqual(inc["net_profit"], -170.0, places=2)
        row_codes = {r["code"] for r in inc["rows"] if r.get("code")}
        self.assertIn("56029901", row_codes)
        self.assertIn("5602990101", row_codes)

    # ── R3-P1-4: 固资金额上限（防止 200 落库 / 500 溢出）+ 凭证超大整数 OverflowError 转 ValueError ──

    def test_13_r3_fixed_asset_upper_bound_and_voucher_overflow_guard(self):
        from app.services.fixed_asset_service import FixedAssetService
        from app.services.voucher_service import VoucherService
        from app.repository.voucher_repository import VoucherRepository

        acc_tok = self._login("r2_acc", "Acc@1234")["access_token"]
        headers = {"Authorization": f"Bearer {acc_tok}"}

        # 固资 API 拒绝 > 1e12 元与 1e100 有限大数（必须 400，严禁 200 落库或 500 崩溃）
        for bad_val in ("1000000000001", "1e100", "1e308", "999999999999999999999"):
            r = self.client.post(
                f"/api/v3/fa/create?ledger_id={self.lid1}&asset_code=FA_BIG&asset_name=Big&original_value={bad_val}&useful_life_months=12",
                headers=headers,
            )
            self.assertEqual(r.status_code, 400, f"original_value={bad_val} got {r.status_code}: {r.text}")

        # 正常固资创建后，处置收入超界也必须返回 400
        r_ok = self.client.post(
            f"/api/v3/fa/create?ledger_id={self.lid1}&asset_code=FA_OK_R3&asset_name=NormalAsset&original_value=12000&useful_life_months=36",
            headers=headers,
        )
        self.assertEqual(r_ok.status_code, 200)
        aid = r_ok.json()["id"]
        r_disp_bad = self.client.post(
            f"/api/v3/fa/{aid}/dispose?dispose_type=sale&proceeds=1e100",
            headers=headers,
        )
        self.assertEqual(r_disp_bad.status_code, 400)

        # 服务层直接调用也拒绝超界原值/处置收入
        with self.assertRaises(ValueError):
            FixedAssetService.create(self.lid1, "FA_DIRECT", "DirectBig", 10**14 + 1, 12)
        with self.assertRaises(ValueError):
            FixedAssetService.dispose(aid, "sale", proceeds=10**400)

        # 凭证服务层与仓储层对超大 Python int（10**400）必须抛出 ValueError 而非 OverflowError
        huge_int = 10**400
        with self.assertRaises(ValueError):
            VoucherService.create(
                self.lid1, "2026-07-12", "超大整数测试",
                [
                    {"account_code": "1002", "account_name": "银行存款", "debit": huge_int, "credit": 0},
                    {"account_code": "6001", "account_name": "主营业务收入", "debit": 0, "credit": huge_int},
                ],
            )
        repo = VoucherRepository()
        with self.assertRaises(ValueError):
            asyncio.run(repo.create_with_entries(
                self.lid1, "2026-07-12", "仓储超大整数测试",
                [
                    {"account_code": "1002", "account_name": "银行存款", "debit": huge_int, "credit": 0},
                    {"account_code": "6001", "account_name": "主营业务收入", "debit": 0, "credit": huge_int},
                ],
            ))

    # ── R3-P1-5: 生产空库无 NIVO_INIT_ADMIN_PASSWORD 时 app.py 启动必须快速失败 ──

    def test_14_r3_production_empty_db_app_startup_fails_fast(self):
        import subprocess
        prod_empty_db = os.path.join(self._tmpdir, "prod_app_failfast.db")
        env = os.environ.copy()
        env["NIVO_ENV"] = "production"
        env["NIVO_DB_PATH"] = prod_empty_db
        env["DATABASE_URL"] = f"sqlite+aiosqlite:///{prod_empty_db.replace(os.sep, '/')}"
        pip_pkgs = os.path.join(PROJECT_ROOT, ".pip-packages")
        env["PYTHONPATH"] = os.pathsep.join([p for p in (pip_pkgs, PROJECT_ROOT, env.get("PYTHONPATH", "")) if p])
        env.pop("NIVO_INIT_ADMIN_PASSWORD", None)
        app_entry = os.path.join(PROJECT_ROOT, "app.py")
        loader_code = (
            "import importlib.util; "
            f"spec = importlib.util.spec_from_file_location('nivo_app_entry', {app_entry!r}); "
            "mod = importlib.util.module_from_spec(spec); "
            "spec.loader.exec_module(mod)"
        )
        res = subprocess.run(
            [sys.executable, "-B", "-c", loader_code],
            cwd=PROJECT_ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertNotEqual(res.returncode, 0, f"app.py unexpectedly booted in prod without admin pwd: {res.stdout}")
        self.assertIn("RuntimeError", res.stderr)

    # ── R3-P2-1: 严格 XLSX OOXML 校验 + /messages/upload 与无 Content-Length 解析前流式 413 ──

    def test_15_r3_pre_multipart_streaming_413_and_strict_xlsx_ooxml(self):
        import io
        import zipfile
        from app.services.storage_service import StorageService
        from app.services.portal_service import PortalService
        from app.services.counterparty_service import CounterpartyService

        # 1) 普通 ZIP 伪装 .xlsx 必须被拒绝
        plain_zip_buf = io.BytesIO()
        with zipfile.ZipFile(plain_zip_buf, "w") as zf:
            zf.writestr("hello.txt", "plain zip pretending to be xlsx")
        with self.assertRaises(ValueError):
            StorageService.save_upload(self.lid1, "disguised.xlsx", plain_zip_buf.getvalue())

        # 2) 合法真实 OOXML .xlsx 工作簿通过校验
        import openpyxl
        valid_xlsx_buf = io.BytesIO()
        wb = openpyxl.Workbook()
        ws = wb.active
        ws["A1"] = "科目"
        ws["B1"] = 100.0
        wb.save(valid_xlsx_buf)
        ok_xlsx = StorageService.save_upload(self.lid1, "valid_sheet.xlsx", valid_xlsx_buf.getvalue())
        self.assertEqual(ok_xlsx["file_type"], "xlsx")

        # 准备门户身份与工单用于测试真实上传路由
        cp = CounterpartyService.create(self.lid1, code="CP-R3-UP", name="R3UploadCorp", role_type="customer")
        cp_id = cp["id"] if isinstance(cp, dict) else cp.id
        p_acc = PortalService.create_account(
            self.lid1,
            username="r3_portal_up",
            password="Portal@1234",
            display_name="上传测试客户",
            counterparty_id=cp_id,
        )
        tk = PortalService.create_ticket(
            self.lid1,
            title="大文件限流工单",
            body="测试",
            created_by=p_acc["id"],
            created_by_name="上传测试客户",
            sender_role="client_portal",
            counterparty_id=cp_id,
        )
        ticket_id = tk["id"] if isinstance(tk, dict) else tk.id
        p_login = self.client.post("/api/v1/portal/auth/login", json={"username": "r3_portal_up", "password": "Portal@1234"})
        self.assertEqual(p_login.status_code, 200)
        p_tok = p_login.json()["access_token"]
        admin_tok = self._login("r2_admin", "Admin@1234")["access_token"]

        async def _raw_asgi_stream_post(path: str, token: str, content_type: str, chunks: list[bytes], content_length: int | None):
            headers = [
                (b"host", b"testserver"),
                (b"authorization", f"Bearer {token}".encode("latin-1")),
                (b"content-type", content_type.encode("latin-1")),
            ]
            if content_length is not None:
                headers.append((b"content-length", str(content_length).encode("latin-1")))
            scope = {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": "POST",
                "scheme": "http",
                "path": path,
                "raw_path": path.encode("latin-1"),
                "query_string": b"",
                "headers": headers,
                "client": ("127.0.0.1", 54321),
                "server": ("testserver", 80),
            }
            idx = 0
            bytes_read = 0

            async def receive():
                nonlocal idx, bytes_read
                if idx < len(chunks):
                    chunk = chunks[idx]
                    idx += 1
                    bytes_read += len(chunk)
                    return {"type": "http.request", "body": chunk, "more_body": idx < len(chunks)}
                return {"type": "http.request", "body": b"", "more_body": False}

            resp_status = None
            resp_headers = {}
            resp_body = bytearray()

            async def send(msg):
                nonlocal resp_status
                if msg["type"] == "http.response.start":
                    resp_status = msg["status"]
                    resp_headers.update({k.decode("latin-1").lower(): v.decode("latin-1") for k, v in msg.get("headers", [])})
                elif msg["type"] == "http.response.body":
                    resp_body.extend(msg.get("body", b""))

            await self.app(scope, receive, send)
            return resp_status, resp_headers, bytes_read

        boundary = "----NivoR3Boundary"
        mp_ct = f"multipart/form-data; boundary={boundary}"
        mp_head = (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="file"; filename="huge.pdf"\r\n'
            "Content-Type: application/pdf\r\n\r\n%PDF-1.4\n"
        ).encode("utf-8")
        mp_tail = f"\r\n--{boundary}--\r\n".encode("utf-8")
        chunk_64k = b"A" * (64 * 1024)
        chunks_12m = [mp_head] + [chunk_64k] * 192 + [mp_tail]  # ~12 MiB
        total_12m = sum(len(c) for c in chunks_12m)

        # 3) 工单附件 /messages/upload 带 Content-Length 时：读取 0 字节即返回 413 + 安全响应头
        st, hdrs, read_n = asyncio.run(
            _raw_asgi_stream_post(f"/api/v1/portal/tickets/{ticket_id}/messages/upload", p_tok, mp_ct, chunks_12m, total_12m)
        )
        self.assertEqual(st, 413)
        self.assertEqual(read_n, 0)
        self.assertEqual(hdrs.get("x-content-type-options"), "nosniff")
        self.assertEqual(hdrs.get("x-frame-options"), "SAMEORIGIN")

        # 4) 文档上传无 Content-Length（chunked/streaming）：在解析前于 ~10.25 MiB 中止，严禁读完 12 MiB
        st2, hdrs2, read_n2 = asyncio.run(
            _raw_asgi_stream_post("/api/v1/portal/documents", p_tok, mp_ct, chunks_12m, None)
        )
        self.assertEqual(st2, 413)
        self.assertLess(read_n2, 11 * 1024 * 1024, f"read {read_n2} bytes instead of stopping early")
        self.assertEqual(hdrs2.get("x-content-type-options"), "nosniff")

        # 5) 工单附件 /messages/upload 无 Content-Length（chunked/streaming）：同样提前中止
        st3, hdrs3, read_n3 = asyncio.run(
            _raw_asgi_stream_post(f"/api/v1/portal/tickets/{ticket_id}/messages/upload", p_tok, mp_ct, chunks_12m, None)
        )
        self.assertEqual(st3, 413)
        self.assertLess(read_n3, 11 * 1024 * 1024, f"read {read_n3} bytes instead of stopping early")
        self.assertEqual(hdrs3.get("x-content-type-options"), "nosniff")

        # 6) 标注接口无 Content-Length（chunked/streaming）：在 ~256 KiB 处中止，不读完 1 MiB
        annot_chunks = [b'{"pad":"'] + [chunk_64k] * 16 + [b'"}']
        st4, hdrs4, read_n4 = asyncio.run(
            _raw_asgi_stream_post("/api/v1/annotations/dashboard", admin_tok, "application/json", annot_chunks, None)
        )
        self.assertEqual(st4, 413)
        self.assertLess(read_n4, 384 * 1024, f"annotation read {read_n4} bytes")
        self.assertEqual(hdrs4.get("x-content-type-options"), "nosniff")

    # ── R4-F1: 初始化向导（setup_wizard）权限收归全局 admin，严禁 tenant_admin 写公共科目/建账套 ──

    def test_16_r4_setup_wizard_restricted_to_global_admin(self):
        from app.components.state import state
        from app.components.ui_helpers import can_access_page
        from app.pages import setup_wizard

        tadmin = {"id": 910, "username": "r2_tadmin1", "role": "tenant_admin", "ledger_id": self.lid1}
        viewer = {"id": 912, "username": "r2_viewer", "role": "viewer", "ledger_id": self.lid1}
        gadmin = {"id": 901, "username": "r2_admin", "role": "admin", "ledger_id": None}

        self.assertFalse(can_access_page(tadmin, "setup_wizard"))
        self.assertFalse(can_access_page(viewer, "setup_wizard"))
        self.assertTrue(can_access_page(gadmin, "setup_wizard"))

        orig_user = state.current_user
        try:
            for actor in (tadmin, viewer, None):
                state.current_user = actor
                self.assertIsNone(setup_wizard._require_wizard_admin())
            state.current_user = gadmin
            self.assertEqual(setup_wizard._require_wizard_admin()["username"], "r2_admin")
        finally:
            state.current_user = orig_user

    # ── R4-F2: 站内导航 _rebuild_tab_content / ensure_user_ledger_id 与入口守卫严格一致 ──

    def test_17_r4_in_app_navigation_enforces_unbound_ledger_and_rbac_guard(self):
        from app.components.state import state
        from app.components import ui_helpers

        orig_user = state.current_user
        orig_lid = state.selected_ledger_id
        orig_page = state.current_page
        try:
            state.selected_ledger_id = self.lid1
            state.current_user = {"id": 915, "username": "r2_unbound", "role": "viewer", "ledger_id": None}
            # 未绑定非管理员调用 ensure_user_ledger_id 必须返回 None 并清空残留 selected_ledger_id
            self.assertIsNone(ui_helpers.ensure_user_ledger_id())
            self.assertIsNone(state.selected_ledger_id)

            # 已绑定非管理员强制锁定为自身账套
            state.selected_ledger_id = self.lid2
            state.current_user = {"id": 911, "username": "r2_acc", "role": "accountant", "ledger_id": self.lid1}
            self.assertEqual(ui_helpers.ensure_user_ledger_id(), self.lid1)
            self.assertEqual(state.selected_ledger_id, self.lid1)
        finally:
            state.current_user = orig_user
            state.selected_ledger_id = orig_lid
            state.current_page = orig_page

    # ── R4-F3: 利润表跨费用/收入分组全局去重（防止跨组层级重复计费） ──

    def test_18_r4_income_statement_cross_group_dedup(self):
        from app.services.voucher_service import VoucherService
        from app.services.report_service import ReportService
        from app.services.ledger_service import LedgerService

        lid_cg = LedgerService.create("跨组去重测试账套", "跨组公司")
        conn = sqlite3.connect(self._db_path)
        orig_parent = None
        try:
            cur = conn.cursor()
            row = cur.execute("SELECT parent_code FROM accounts WHERE code = '5602'").fetchone()
            orig_parent = row[0] if row else None
            # 人为构造跨组层级：将 5602 挂在 5601（销售费用）下，验证销售费用组与管理费用组不会重复计入 5602 的 ¥7
            cur.execute("UPDATE accounts SET parent_code = '5601' WHERE code = '5602'")
            conn.commit()
        finally:
            conn.close()

        try:
            for code, amt in [("5601", 23.0), ("5602", 7.0)]:
                VoucherService.create(
                    lid_cg, "2026-08-10", f"跨组费用 {code}",
                    [
                        {"account_code": code, "account_name": code, "debit": amt, "credit": 0.0},
                        {"account_code": "1002", "account_name": "银行存款", "debit": 0.0, "credit": amt},
                    ],
                    status="posted",
                )
            inc = ReportService.get_income_statement(lid_cg, 2026, 8)
            self.assertAlmostEqual(inc["total_expense"], 30.0, places=2)
            self.assertAlmostEqual(inc["total_expense_ytd"], 30.0, places=2)
            self.assertAlmostEqual(inc["net_profit"], -30.0, places=2)
        finally:
            conn = sqlite3.connect(self._db_path)
            try:
                conn.execute("UPDATE accounts SET parent_code = ? WHERE code = '5602'", (orig_parent,))
                conn.commit()
            finally:
                conn.close()

    # ── R4-F4: 仅设置 NIVO_DB_PATH 单环境变量时，同步引导与异步 ORM 指向同一数据库且管理员可登录 ──

    def test_19_r4_nivo_db_path_single_env_unified_sync_and_orm(self):
        import subprocess
        single_env_db = os.path.join(self._tmpdir, "single_env_prod.db")
        env = os.environ.copy()
        env["NIVO_ENV"] = "production"
        env["NIVO_DB_PATH"] = single_env_db
        env["NIVO_INIT_ADMIN_PASSWORD"] = "StrongProdPass#2026"
        env.pop("DATABASE_URL", None)
        pip_pkgs = os.path.join(PROJECT_ROOT, ".pip-packages")
        env["PYTHONPATH"] = os.pathsep.join([p for p in (pip_pkgs, PROJECT_ROOT, env.get("PYTHONPATH", "")) if p])
        app_entry = os.path.join(PROJECT_ROOT, "app.py")
        check_code = (
            "import importlib.util, os; "
            f"spec = importlib.util.spec_from_file_location('nivo_app_single_env', {app_entry!r}); "
            "mod = importlib.util.module_from_spec(spec); "
            "spec.loader.exec_module(mod); "
            "import database.connection as dc, app.models.base as mb; "
            "from app.services.auth_service import AuthService; "
            "assert os.path.abspath(dc.DB_PATH) == os.path.abspath(mb.DB_PATH), (dc.DB_PATH, mb.DB_PATH); "
            "u = AuthService.authenticate('admin', 'StrongProdPass#2026'); "
            "assert u is not None and u.get('role') == 'admin', f'auth failed: {u}'; "
            "from app.services._utils import run_async; run_async(mb.engine.dispose()); "
            "print('SINGLE_ENV_OK')"
        )
        res = subprocess.run(
            [sys.executable, "-B", "-c", check_code],
            cwd=PROJECT_ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(res.returncode, 0, f"stdout={res.stdout}\nstderr={res.stderr}")
        self.assertIn("SINGLE_ENV_OK", res.stdout)

    # ── R4-F5: 严格 XLSX 内容校验（拒绝空 XML 成员、畸形 XML、DTD/XXE 及缺工作表部件） ──

    def test_20_r4_strict_xlsx_rejects_empty_xml_and_xxe_accepts_real_workbook(self):
        import io
        import zipfile
        import openpyxl
        from app.services.storage_service import StorageService

        # 1) 空 XML 成员伪装 .xlsx 必须拒绝
        empty_xml_buf = io.BytesIO()
        with zipfile.ZipFile(empty_xml_buf, "w") as zf:
            zf.writestr("[Content_Types].xml", b"")
            zf.writestr("xl/workbook.xml", b"")
            zf.writestr("xl/worksheets/sheet1.xml", b"")
        with self.assertRaises(ValueError):
            StorageService.save_upload(self.lid1, "empty_xml.xlsx", empty_xml_buf.getvalue())

        # 2) 非法 XML 文本伪装必须拒绝
        bad_xml_buf = io.BytesIO()
        with zipfile.ZipFile(bad_xml_buf, "w") as zf:
            zf.writestr("[Content_Types].xml", b"<Types><unclosed>")
            zf.writestr("xl/workbook.xml", b"<workbook/>")
            zf.writestr("xl/worksheets/sheet1.xml", b"<worksheet/>")
        with self.assertRaises(ValueError):
            StorageService.save_upload(self.lid1, "bad_xml.xlsx", bad_xml_buf.getvalue())

        # 3) 含 DTD/ENTITY 声明的 XML 必须拒绝
        xxe_buf = io.BytesIO()
        with zipfile.ZipFile(xxe_buf, "w") as zf:
            zf.writestr(
                "[Content_Types].xml",
                b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><Types><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/></Types>',
            )
            zf.writestr("xl/workbook.xml", b'<workbook><sheets><sheet name="S1" sheetId="1"/></sheets></workbook>')
            zf.writestr("xl/worksheets/sheet1.xml", b"<worksheet/>")
        with self.assertRaises(ValueError):
            StorageService.save_upload(self.lid1, "xxe.xlsx", xxe_buf.getvalue())

        # 4) 缺少 worksheet 部件必须拒绝
        no_sheet_buf = io.BytesIO()
        with zipfile.ZipFile(no_sheet_buf, "w") as zf:
            zf.writestr(
                "[Content_Types].xml",
                b'<?xml version="1.0"?><Types><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/></Types>',
            )
            zf.writestr("xl/workbook.xml", b'<workbook><sheets><sheet name="S1" sheetId="1"/></sheets></workbook>')
        with self.assertRaises(ValueError):
            StorageService.save_upload(self.lid1, "no_sheet.xlsx", no_sheet_buf.getvalue())

        # 5) 真实 openpyxl 工作簿通过校验
        real_buf = io.BytesIO()
        wb = openpyxl.Workbook()
        wb.active["A1"] = "OK"
        wb.save(real_buf)
        saved = StorageService.save_upload(self.lid1, "real_r4.xlsx", real_buf.getvalue())
        self.assertEqual(saved["file_type"], "xlsx")

    # ── R5-N1: 营业收入科目成环时利润表仍准确汇总全部已过账收入（不漏计、不死循环） ──

    def test_21_r5_income_statement_revenue_cycle_no_omission(self):
        from app.services.voucher_service import VoucherService
        from app.services.report_service import ReportService
        from app.services.ledger_service import LedgerService

        lid_rc = LedgerService.create("收入成环测试账套", "收入环公司")
        conn = sqlite3.connect(self._db_path)
        try:
            cur = conn.cursor()
            # 构造 4 级营业收入成环树（所有节点均有 parent_code，形成 600901 -> 600902 -> 600903 -> 600904 -> 600901 闭环）
            for code, name, parent in [
                ("600901", "环收入-1", "600904"),
                ("600902", "环收入-2", "600901"),
                ("600903", "环收入-3", "600902"),
                ("600904", "环收入-4", "600903"),
            ]:
                cur.execute(
                    "INSERT OR REPLACE INTO accounts (code, name, category, sub_category, parent_code, is_active) "
                    "VALUES (?, ?, '收入', '营业收入', ?, 1)",
                    (code, name, parent),
                )
            conn.commit()
        finally:
            conn.close()

        for code, amt in [("600901", 10.0), ("600902", 15.0), ("600903", 20.0), ("600904", 15.0)]:
            VoucherService.create(
                lid_rc, "2026-09-10", f"收入环 {code}",
                [
                    {"account_code": "1002", "account_name": "银行存款", "debit": amt, "credit": 0.0},
                    {"account_code": code, "account_name": code, "debit": 0.0, "credit": amt},
                ],
                status="posted",
            )

        inc = ReportService.get_income_statement(lid_rc, 2026, 9)
        self.assertAlmostEqual(inc["total_revenue"], 60.0, places=2)
        self.assertAlmostEqual(inc["total_revenue_ytd"], 60.0, places=2)
        self.assertAlmostEqual(inc["net_profit"], 60.0, places=2)

    # ── R5-N2: 带连接参数的 SQLite DATABASE_URL（如 ?timeout=30）同步与异步指向同一文件且管理员可登录 ──

    def test_22_r5_sqlite_database_url_with_query_params_unified(self):
        import subprocess
        qs_db = os.path.join(self._tmpdir, "prod_qs_param.db")
        env = os.environ.copy()
        env["NIVO_ENV"] = "production"
        env["DATABASE_URL"] = f"sqlite+aiosqlite:///{qs_db.replace(os.sep, '/')}?timeout=25&check_same_thread=false"
        env.pop("NIVO_DB_PATH", None)
        env["NIVO_INIT_ADMIN_PASSWORD"] = "StrongQsPass#2026"
        pip_pkgs = os.path.join(PROJECT_ROOT, ".pip-packages")
        env["PYTHONPATH"] = os.pathsep.join([p for p in (pip_pkgs, PROJECT_ROOT, env.get("PYTHONPATH", "")) if p])
        app_entry = os.path.join(PROJECT_ROOT, "app.py")
        check_code = (
            "import importlib.util, os; "
            f"spec = importlib.util.spec_from_file_location('nivo_app_qs', {app_entry!r}); "
            "mod = importlib.util.module_from_spec(spec); "
            "spec.loader.exec_module(mod); "
            "import database.connection as dc, app.models.base as mb; "
            "from fastapi.testclient import TestClient; "
            "from app.services.auth_service import AuthService; "
            "assert '?' not in dc.DB_PATH and '?' not in mb.DB_PATH, (dc.DB_PATH, mb.DB_PATH); "
            "assert os.path.abspath(dc.DB_PATH) == os.path.abspath(mb.DB_PATH), (dc.DB_PATH, mb.DB_PATH); "
            "assert dc._DB_TIMEOUT == 25.0, dc._DB_TIMEOUT; "
            "u = AuthService.authenticate('admin', 'StrongQsPass#2026'); "
            "assert u is not None and u.get('role') == 'admin'; "
            "cli = TestClient(mod.app); "
            "r = cli.post('/api/v1/auth/login', json={'username': 'admin', 'password': 'StrongQsPass#2026'}); "
            "assert r.status_code == 200, (r.status_code, r.text); "
            "from app.services._utils import run_async; run_async(mb.engine.dispose()); "
            "print('QS_URL_UNIFIED_OK')"
        )
        res = subprocess.run(
            [sys.executable, "-B", "-c", check_code],
            cwd=PROJECT_ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(res.returncode, 0, f"stdout={res.stdout}\nstderr={res.stderr}")
        self.assertIn("QS_URL_UNIFIED_OK", res.stdout)

    # ── R5-N3: XLSX 解析层统一禁 DTD（含 UTF-16）、未知编码返回 HTTP 400、多候选工作表验收 ──

    def test_23_r5_xlsx_parser_utf16_dtd_unknown_encoding_400_and_multisheet(self):
        import io
        import zipfile
        from app.services.portal_service import PortalService
        from app.services.counterparty_service import CounterpartyService

        cp = CounterpartyService.create(self.lid1, code="CP-R5-XLSX", name="R5XlsxCorp", role_type="customer")
        cp_id = cp["id"] if isinstance(cp, dict) else cp.id
        PortalService.create_account(
            self.lid1, username="r5_portal_xlsx", password="Portal@1234", display_name="XLSX客户", counterparty_id=cp_id
        )
        p_tok = self.client.post(
            "/api/v1/portal/auth/login", json={"username": "r5_portal_xlsx", "password": "Portal@1234"}
        ).json()["access_token"]
        headers = {"Authorization": f"Bearer {p_tok}"}

        def _make_zip(entries: dict[str, bytes]) -> bytes:
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zf:
                for k, v in entries.items():
                    zf.writestr(k, v)
            return buf.getvalue()

        ct_ok = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '</Types>'
        ).encode("utf-8")
        wb_ok = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<sheets><sheet name="Sheet1" sheetId="1"/></sheets></workbook>'
        ).encode("utf-8")
        ws_ok = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData/></worksheet>'
        ).encode("utf-8")

        # 1) 未知 XML 编码必须返回 HTTP 400（绝不能映射成 404）
        unk_zip = _make_zip({
            "[Content_Types].xml": b'<?xml version="1.0" encoding="bogus-unknown-enc-999"?><Types/>',
            "xl/workbook.xml": wb_ok,
            "xl/worksheets/sheet1.xml": ws_ok,
        })
        r_unk = self.client.post(
            "/api/v1/portal/documents",
            files={"file": ("unk_enc.xlsx", unk_zip, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            headers=headers,
        )
        self.assertEqual(r_unk.status_code, 400, f"unknown encoding returned {r_unk.status_code}: {r_unk.text}")

        # 2) UTF-16 编码携带 <!DOCTYPE / <!ENTITY 必须在解析层被拦截返回 HTTP 400
        u16_dtd_wb = (
            '<?xml version="1.0" encoding="utf-16"?>'
            '<!DOCTYPE wb [<!ENTITY x "y">]>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<sheets><sheet name="S1" sheetId="1"/></sheets></workbook>'
        ).encode("utf-16")
        u16_dtd_zip = _make_zip({
            "[Content_Types].xml": ct_ok,
            "xl/workbook.xml": u16_dtd_wb,
            "xl/worksheets/sheet1.xml": ws_ok,
        })
        r_u16_dtd = self.client.post(
            "/api/v1/portal/documents",
            files={"file": ("u16_dtd.xlsx", u16_dtd_zip, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            headers=headers,
        )
        self.assertEqual(r_u16_dtd.status_code, 400, f"UTF-16 DTD returned {r_u16_dtd.status_code}: {r_u16_dtd.text}")

        # 3) 合法无 DTD 的 UTF-16 工作簿 + 多候选工作表（首项为良性非 worksheet XML，次项为有效 worksheet）返回 HTTP 200
        u16_ws_ok = (
            '<?xml version="1.0" encoding="utf-16"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData/></worksheet>'
        ).encode("utf-16")
        u16_valid_zip = _make_zip({
            "[Content_Types].xml": ct_ok,
            "xl/workbook.xml": wb_ok,
            "xl/worksheets/a_extra.xml": b'<?xml version="1.0"?><metadata/>',
            "xl/worksheets/sheet1.xml": u16_ws_ok,
        })
        r_u16_ok = self.client.post(
            "/api/v1/portal/documents",
            files={"file": ("u16_valid.xlsx", u16_valid_zip, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            headers=headers,
        )
        self.assertEqual(r_u16_ok.status_code, 200, f"valid UTF-16 xlsx returned {r_u16_ok.status_code}: {r_u16_ok.text}")

    # ── R6: 公开 Expat API（兼容 C 加速 _elementtree 无私有 .parser 属性）+ 同步/异步 busy_timeout 对齐 ──

    def test_24_r6_public_expat_compatible_with_c_elementtree_and_unified_busy_timeout(self):
        import io
        import subprocess
        import zipfile
        import openpyxl
        from unittest.mock import patch
        from app.services import storage_service
        from app.services.portal_service import PortalService
        from app.services.counterparty_service import CounterpartyService

        cp = CounterpartyService.create(self.lid1, code="CP-R6-CXML", name="R6CXmlCorp", role_type="customer")
        cp_id = cp["id"] if isinstance(cp, dict) else cp.id
        PortalService.create_account(
            self.lid1, username="r6_portal_cxml", password="Portal@1234", display_name="CXML客户", counterparty_id=cp_id
        )
        p_tok = self.client.post(
            "/api/v1/portal/auth/login", json={"username": "r6_portal_cxml", "password": "Portal@1234"}
        ).json()["access_token"]
        headers = {"Authorization": f"Bearer {p_tok}"}

        _orig_xml_parser = storage_service.ET.XMLParser

        class _NoPrivateParserCStyleXMLParser:
            """模拟 CPython C 加速 _elementtree.XMLParser（仅公开 feed/close，不暴露私有 .parser 属性）。"""
            def __init__(self, *args, **kwargs):
                self._inner = _orig_xml_parser(*args, **kwargs)

            def feed(self, data):
                return self._inner.feed(data)

            def close(self):
                return self._inner.close()

        real_buf = io.BytesIO()
        wb = openpyxl.Workbook()
        wb.active["A1"] = "C-Compat"
        wb.save(real_buf)

        def _mk_zip(entries):
            b = io.BytesIO()
            with zipfile.ZipFile(b, "w") as zf:
                for k, v in entries.items():
                    zf.writestr(k, v)
            return b.getvalue()

        ct_ok = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '</Types>'
        ).encode("utf-8")
        ws_ok = b'<?xml version="1.0" encoding="UTF-8"?><worksheet><sheetData/></worksheet>'
        u16_dtd_wb = (
            '<?xml version="1.0" encoding="utf-16"?><!DOCTYPE x [<!ENTITY a "b">]>'
            '<workbook><sheets><sheet name="S1" sheetId="1"/></sheets></workbook>'
        ).encode("utf-16")
        unk_zip = _mk_zip({
            "[Content_Types].xml": b'<?xml version="1.0" encoding="unknown-cxml-999"?><Types/>',
            "xl/workbook.xml": b'<workbook><sheets><sheet name="S1" sheetId="1"/></sheets></workbook>',
            "xl/worksheets/sheet1.xml": ws_ok,
        })
        u16_dtd_zip = _mk_zip({
            "[Content_Types].xml": ct_ok,
            "xl/workbook.xml": u16_dtd_wb,
            "xl/worksheets/sheet1.xml": ws_ok,
        })

        with patch.object(storage_service.ET, "XMLParser", _NoPrivateParserCStyleXMLParser):
            r_ok = self.client.post(
                "/api/v1/portal/documents",
                files={"file": ("c_compat.xlsx", real_buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
                headers=headers,
            )
            self.assertEqual(r_ok.status_code, 200, f"c_compat ok got {r_ok.status_code}: {r_ok.text}")

            r_unk = self.client.post(
                "/api/v1/portal/documents",
                files={"file": ("c_unk.xlsx", unk_zip, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
                headers=headers,
            )
            self.assertEqual(r_unk.status_code, 400, f"c_unk got {r_unk.status_code}: {r_unk.text}")

            r_dtd = self.client.post(
                "/api/v1/portal/documents",
                files={"file": ("c_dtd.xlsx", u16_dtd_zip, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
                headers=headers,
            )
            self.assertEqual(r_dtd.status_code, 400, f"c_dtd got {r_dtd.status_code}: {r_dtd.text}")

        # 同步层与异步 ORM PRAGMA busy_timeout 均精确遵循 URL ?timeout=25（25000 ms）
        bt_db = os.path.join(self._tmpdir, "prod_busy_timeout.db")
        env = os.environ.copy()
        env["DATABASE_URL"] = f"sqlite+aiosqlite:///{bt_db.replace(os.sep, '/')}?timeout=25&check_same_thread=false"
        env.pop("NIVO_DB_PATH", None)
        pip_pkgs = os.path.join(PROJECT_ROOT, ".pip-packages")
        env["PYTHONPATH"] = os.pathsep.join([p for p in (pip_pkgs, PROJECT_ROOT, env.get("PYTHONPATH", "")) if p])
        probe = (
            "import asyncio\n"
            "from sqlalchemy import text\n"
            "import database.connection as dc, app.models.base as mb\n"
            "c = dc.get_conn()\n"
            "sync_bt = c.execute('PRAGMA busy_timeout').fetchone()[0]\n"
            "c.close()\n"
            "async def get_orm_bt():\n"
            "    async with mb.get_read_db() as s:\n"
            "        return (await s.execute(text('PRAGMA busy_timeout'))).scalar()\n"
            "orm_bt = asyncio.run(get_orm_bt())\n"
            "asyncio.run(mb.engine.dispose())\n"
            "assert sync_bt == 25000 and orm_bt == 25000, (sync_bt, orm_bt)\n"
            "print('BUSY_TIMEOUT_UNIFIED_25000')\n"
        )
        res = subprocess.run(
            [sys.executable, "-B", "-c", probe],
            cwd=PROJECT_ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(res.returncode, 0, f"stdout={res.stdout}\nstderr={res.stderr}")
        self.assertIn("BUSY_TIMEOUT_UNIFIED_25000", res.stdout)


if __name__ == "__main__":
    unittest.main()
