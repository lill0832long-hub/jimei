"""Nivo V2.1 P0-P2 安全漏洞修复与防御回归测试套件

覆盖全部 11 项漏洞与 P2 安全增强：
1. /api/v1/annotations/* 强制管理员鉴权 + 256KB 体积上限
2. /api/v3/* 4 处对象级 IDOR（bank reconciliation/reconcile, fa depreciate/dispose）跨账套阻断
3. 移除明文未签名 sess Cookie 回退 + 首页会话实时黑名单/改密/停用校验
4. 一次性 cookie_exchange 令牌服务端换取 HttpOnly Cookie（防重放、拒绝普通 JWT）
5. X-Forwarded-For 可信代理白名单 + 纯 username 二级防爆破桶
6. 实时校验 DB 故障 Fail-Closed (503) + 认证微缓存瞬时主动失效
7. 分块流式上传限流 (413) + commonpath 兄弟目录穿越防护 + RFC 5987 Content-Disposition 防注入
8. 遗留 SHA-256 密码登录自动透明升级 bcrypt
9. Refresh Token Rotation 防重放 + Logout 同步吊销 Refresh Token
10. /api/v1/auth/me 非管理员空 ledger_id 返回空账套 + SaaS 公开注册开关 + Mock SMS 隐藏开关
11. 报表与凭证页 XSS HTML 转义校验
（全程隔离临时 SQLite 与临时目录，绝不触碰生产库）
"""
import hashlib
import os
import tempfile
import unittest
from unittest.mock import patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.api_portal import _content_disposition_attachment
from app.routes import register_routes
from app.security import (
    _verify_live_claims,
    clear_auth_live_cache,
    create_access_token,
    create_cookie_exchange_token,
    login_rate_limiter,
    revoke_token,
    sign_session_cookie,
    verify_live_user,
    verify_session_cookie,
)
from app.services import (
    AccountService,
    AuthService,
    CounterpartyService,
    FixedAssetService,
    LedgerService,
    PortalService,
)
from app.services._utils import run_async
from app.services.storage_service import StorageService
from tests.test_cross_form_burnin import IsolatedBurnInTestCase


class SecurityP0ToP2RegressionTests(IsolatedBurnInTestCase):
    """P0-P2 全量安全修复回归验证"""

    def setUp(self):
        super().setUp()
        login_rate_limiter.reset_all()
        clear_auth_live_cache()
        self._upload_tmp = tempfile.TemporaryDirectory()
        self._annot_tmp = tempfile.TemporaryDirectory()
        self._env_patch = patch.dict(
            os.environ,
            {
                "NIVO_UPLOAD_DIR": self._upload_tmp.name,
                "ANNOTATIONS_DIR": self._annot_tmp.name,
            },
        )
        self._env_patch.start()

        self.app = FastAPI()
        register_routes(self.app)
        self.client = TestClient(self.app)

        self.lid1 = self._bootstrap_ledger("安全回归账套一")
        self.lid2 = LedgerService.create(
            name="安全回归账套二",
            company="隔离测试公司二",
            currency="CNY",
            fiscal_start="2026-01-01",
            fiscal_end="2026-12-31",
        )
        AuthService.create("sec_admin", "Admin@1234", role="admin", ledger_id=None)
        AuthService.create("sec_acc1", "Acc1@1234", role="accountant", ledger_id=self.lid1)
        AuthService.create("sec_acc2", "Acc2@1234", role="accountant", ledger_id=self.lid2)
        AuthService.create("sec_viewer_unbound", "View@1234", role="viewer", ledger_id=None)

        self.cp1 = CounterpartyService.create(
            self.lid1, code="CP-SEC1", name="账套一客户", role_type="customer", payment_term_days=30,
        )
        PortalService.create_account(self.lid1, "sec_portal1", "Port@1234", counterparty_id=self.cp1["id"])

    def tearDown(self):
        login_rate_limiter.reset_all()
        clear_auth_live_cache()
        try:
            self.client.close()
        finally:
            self._env_patch.stop()
            self._upload_tmp.cleanup()
            self._annot_tmp.cleanup()
            super().tearDown()

    def _login(self, username: str, password: str, portal: bool = False) -> dict:
        path = "/api/v1/portal/auth/login" if portal else "/api/v1/auth/login"
        r = self.client.post(path, json={"username": username, "password": password})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def _headers(self, username: str, password: str, portal: bool = False) -> dict:
        data = self._login(username, password, portal=portal)
        return {"Authorization": f"Bearer {data['access_token']}"}

    def test_01_annotations_require_admin_and_bound_size(self):
        # 未认证 -> 401
        self.assertEqual(self.client.get("/api/v1/annotations/test_sec").status_code, 401)
        self.assertEqual(self.client.post("/api/v1/annotations/test_sec", json={"a": 1}).status_code, 401)

        # 非管理员（会计 / 门户客户）-> 403
        acc_h = self._headers("sec_acc1", "Acc1@1234")
        portal_h = self._headers("sec_portal1", "Port@1234", portal=True)
        self.assertEqual(self.client.get("/api/v1/annotations/test_sec", headers=acc_h).status_code, 403)
        self.assertEqual(self.client.post("/api/v1/annotations/test_sec", headers=acc_h, json={"a": 1}).status_code, 403)
        self.assertEqual(self.client.get("/api/v1/annotations/test_sec", headers=portal_h).status_code, 403)

        # 管理员读写 -> 200
        adm_h = self._headers("sec_admin", "Admin@1234")
        r_save = self.client.post(
            "/api/v1/annotations/test_sec",
            headers=adm_h,
            json={"page": "test_sec", "annotations": [{"id": 1, "note": "ok"}]},
        )
        self.assertEqual(r_save.status_code, 200, r_save.text)
        r_get = self.client.get("/api/v1/annotations/test_sec", headers=adm_h)
        self.assertEqual(r_get.status_code, 200)
        self.assertEqual(r_get.json()["data"]["annotations"][0]["note"], "ok")

        # 超过 256KB -> 413
        huge = {"blob": "x" * (270 * 1024)}
        r_huge = self.client.post("/api/v1/annotations/test_sec", headers=adm_h, json=huge)
        self.assertEqual(r_huge.status_code, 413)

    def test_02_v3_object_level_idor_blocked(self):
        bank2 = AccountService.create_bank_account(
            self.lid2, account_no="6222021001122334455", bank_name="账套二银行", opening_balance=100000,
        )
        bank2_id = bank2["id"] if isinstance(bank2, dict) else bank2.id
        fa2 = FixedAssetService.create(
            self.lid2, "FA-L2-001", "账套二设备", 1200000, 36, purchase_date="2026-01-01",
        )
        fa2_id = fa2["id"] if isinstance(fa2, dict) else fa2.id

        acc1_h = self._headers("sec_acc1", "Acc1@1234")
        acc2_h = self._headers("sec_acc2", "Acc2@1234")

        # 账套一会计试图越权操作账套二的对象 ID -> 全部 403
        self.assertEqual(
            self.client.get(f"/api/v3/bank/{bank2_id}/reconciliation", headers=acc1_h).status_code, 403
        )
        self.assertEqual(
            self.client.post(f"/api/v3/bank/{bank2_id}/reconcile", headers=acc1_h).status_code, 403
        )
        self.assertEqual(
            self.client.post(f"/api/v3/fa/{fa2_id}/depreciate?year=2026&month=5", headers=acc1_h).status_code, 403
        )
        self.assertEqual(
            self.client.post(
                f"/api/v3/fa/{fa2_id}/dispose?dispose_type=scrap&proceeds=0", headers=acc1_h
            ).status_code,
            403,
        )

        # 账套二自身会计正常访问 -> 200
        self.assertEqual(
            self.client.get(f"/api/v3/bank/{bank2_id}/reconciliation", headers=acc2_h).status_code, 200
        )
        self.assertEqual(
            self.client.post(f"/api/v3/bank/{bank2_id}/reconcile", headers=acc2_h).status_code, 200
        )
        self.assertEqual(
            self.client.post(f"/api/v3/fa/{fa2_id}/depreciate?year=2026&month=5", headers=acc2_h).status_code, 200
        )
        self.assertEqual(
            self.client.post(
                f"/api/v3/fa/{fa2_id}/dispose?dispose_type=scrap&proceeds=0", headers=acc2_h
            ).status_code,
            200,
        )

    def test_03_plaintext_sess_cookie_rejected_and_live_cookie_checked(self):
        # 1) 伪造明文 JSON sess Cookie 不可通过验签
        forged_json = '{"id":1,"username":"sec_admin","role":"admin"}'
        self.assertIsNone(verify_session_cookie(forged_json))

        # 2) app.py 中彻底移除明文 sess 自动签发升级逻辑，并调用实时校验
        app_py = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app.py")
        with open(app_py, "r", encoding="utf-8") as fh:
            src = fh.read()
        self.assertNotIn("_upgrade_legacy_session", src)
        self.assertIn("_verify_live_user", src)

        # 3) verify_live_user 在吊销或改密后瞬时返回 False
        u = AuthService.authenticate("sec_acc1", "Acc1@1234")
        sess_tok = sign_session_cookie(u)
        claims = verify_session_cookie(sess_tok)
        self.assertTrue(verify_live_user(claims))
        revoke_token(sess_tok, reason="test_revoke")
        self.assertFalse(verify_live_user(claims))

        # 4) 改密后，新旧会话实时失效（包含认证微缓存瞬时失效）
        sess_tok2 = sign_session_cookie(u)
        claims2 = verify_session_cookie(sess_tok2)
        self.assertTrue(verify_live_user(claims2))
        AuthService.change_password(u["id"], "Acc1New@5678")
        self.assertFalse(verify_live_user(claims2))

    def test_04_httponly_cookie_exchange_single_use_and_no_replay(self):
        u = AuthService.authenticate("sec_admin", "Admin@1234")
        ex_tok = create_cookie_exchange_token(u, ttl_seconds=30)

        r1 = self.client.post("/api/v1/auth/exchange-cookie", json={"token": ex_tok})
        self.assertEqual(r1.status_code, 200, r1.text)
        set_cookies = [v for k, v in r1.headers.multi_items() if k.lower() == "set-cookie"]
        nivo_hdr = next((h for h in set_cookies if h.startswith("nivo_sess=")), "")
        self.assertIn("HttpOnly", nivo_hdr)
        self.assertIn("samesite=lax", nivo_hdr.lower())

        # 重放同一个一次性令牌 -> 401
        r_replay = self.client.post("/api/v1/auth/exchange-cookie", json={"token": ex_tok})
        self.assertEqual(r_replay.status_code, 401)

        # 普通 access JWT 不可用于 cookie exchange -> 401
        acc_tok = create_access_token(u)
        r_wrong_typ = self.client.post("/api/v1/auth/exchange-cookie", json={"token": acc_tok})
        self.assertEqual(r_wrong_typ.status_code, 401)

    def test_05_xff_spoofing_ignored_and_username_rate_limit_enforced(self):
        # 1) 非可信代理直连伪造不同 X-Forwarded-For -> 仍按真实来源锁定 (429)
        with patch.dict(
            os.environ,
            {"NIVO_TRUSTED_PROXIES": "127.0.0.1", "NIVO_LOGIN_MAX_ATTEMPTS": "3", "NIVO_LOGIN_LOCKOUT_SEC": "120"},
        ):
            login_rate_limiter.reset_all()
            for i in range(3):
                r = self.client.post(
                    "/api/v1/auth/login",
                    headers={"X-Forwarded-For": f"203.0.113.{i + 1}"},
                    json={"username": "sec_admin", "password": "wrong"},
                )
                self.assertEqual(r.status_code, 401)
            r_lock = self.client.post(
                "/api/v1/auth/login",
                headers={"X-Forwarded-For": "203.0.113.99"},
                json={"username": "sec_admin", "password": "Admin@1234"},
            )
            self.assertEqual(r_lock.status_code, 429)

        # 2) 即使经由可信反代持续更换真实 IP，纯 username 二级桶在 max_attempts*3 次后锁定
        with patch.dict(
            os.environ,
            {"NIVO_TRUSTED_PROXIES": "testclient", "NIVO_LOGIN_MAX_ATTEMPTS": "2", "NIVO_LOGIN_LOCKOUT_SEC": "120"},
        ):
            login_rate_limiter.reset_all()
            for idx in range(6):  # 6 = 2 * 3 across 6 distinct IPs
                r = self.client.post(
                    "/api/v1/auth/login",
                    headers={"X-Forwarded-For": f"198.51.100.{idx + 1}"},
                    json={"username": "sec_acc1", "password": "wrong"},
                )
                self.assertEqual(r.status_code, 401)
            # 第 7 个全新 IP 仍被纯账号维度限流拦截 -> 429
            r_user_lock = self.client.post(
                "/api/v1/auth/login",
                headers={"X-Forwarded-For": "198.51.100.250"},
                json={"username": "sec_acc1", "password": "Acc1@1234"},
            )
            self.assertEqual(r_user_lock.status_code, 429)

    def test_06_fail_closed_on_db_error(self):
        clear_auth_live_cache()
        fake_claims = {"jti": "test-fail-closed-jti", "id": 1, "tv": 1}

        async def _boom(*_args, **_kwargs):
            raise RuntimeError("database is locked / disk I/O error")

        with patch("app.security._check_token_live_async", side_effect=_boom):
            with self.assertRaises(HTTPException) as ctx:
                _verify_live_claims(fake_claims)
            self.assertEqual(ctx.exception.status_code, 503)

    def test_07_bounded_upload_413_commonpath_and_content_disposition(self):
        # 1) 超过 10MB 流式分块读取立即 413
        portal_h = self._headers("sec_portal1", "Port@1234", portal=True)
        oversized = b"A" * (10 * 1024 * 1024 + 128 * 1024)
        r_big = self.client.post(
            "/api/v1/portal/documents",
            headers=portal_h,
            files={"file": ("huge.pdf", oversized, "application/pdf")},
            data={"doc_category": "invoice"},
        )
        self.assertEqual(r_big.status_code, 413)

        # 2) commonpath 阻止兄弟目录前缀穿越（如 uploads_evil/secret.txt）
        sibling_dir = self._upload_tmp.name + "_evil"
        os.makedirs(sibling_dir, exist_ok=True)
        try:
            secret_file = os.path.join(sibling_dir, "secret.txt")
            with open(secret_file, "wb") as fh:
                fh.write(b"TOP_SECRET")
            rel_escape = os.path.join("..", os.path.basename(sibling_dir), "secret.txt")
            self.assertIsNone(StorageService.resolve_safe_path(rel_escape))
        finally:
            if os.path.exists(os.path.join(sibling_dir, "secret.txt")):
                os.remove(os.path.join(sibling_dir, "secret.txt"))
            if os.path.isdir(sibling_dir):
                os.rmdir(sibling_dir)

        # 3) RFC 5987 Content-Disposition 过滤 CRLF/双引号并编码中文文件名
        cd = _content_disposition_attachment('发票"test\r\nX-Evil: 1.pdf')
        self.assertNotIn("\r", cd)
        self.assertNotIn("\n", cd)
        self.assertIn("filename*=UTF-8''", cd)

    def test_08_legacy_sha256_auto_rehash_to_bcrypt_on_login(self):
        from app.repository.auth_repository import AuthRepository

        legacy_hash = hashlib.sha256(b"Legacy@123").hexdigest()
        repo = AuthRepository()
        created = run_async(repo.create(username="legacy_sha_u", password_hash=legacy_hash, role="viewer"))
        self.assertFalse(created.password_hash.startswith("$2"))

        authed = AuthService.authenticate("legacy_sha_u", "Legacy@123")
        self.assertIsNotNone(authed)
        reloaded = run_async(repo.get_by_id(created.id))
        self.assertTrue(reloaded.password_hash.startswith("$2"), f"Expected bcrypt hash, got {reloaded.password_hash}")
        # 升级后再次登录仍成功
        self.assertIsNotNone(AuthService.authenticate("legacy_sha_u", "Legacy@123"))

    def test_09_refresh_token_rotation_and_logout_refresh_revocation(self):
        login_res = self._login("sec_admin", "Admin@1234")
        refresh_1 = login_res["refresh_token"]

        # Refresh Token Rotation：返回全新 refresh_2 并立即吊销 refresh_1
        r_ref = self.client.post("/api/v1/auth/refresh", json={"refresh_token": refresh_1})
        self.assertEqual(r_ref.status_code, 200, r_ref.text)
        body = r_ref.json()
        access_2 = body["access_token"]
        refresh_2 = body["refresh_token"]
        self.assertNotEqual(refresh_1, refresh_2)

        # 重放已轮换的 refresh_1 -> 401
        self.assertEqual(
            self.client.post("/api/v1/auth/refresh", json={"refresh_token": refresh_1}).status_code, 401
        )

        # Logout 同时提交 refresh_2 -> access_2 与 refresh_2 双双立即失效
        r_out = self.client.post(
            "/api/v1/auth/logout",
            headers={"Authorization": f"Bearer {access_2}"},
            json={"refresh_token": refresh_2},
        )
        self.assertEqual(r_out.status_code, 200)
        self.assertGreaterEqual(r_out.json()["revoked_tokens"], 2)
        self.assertEqual(
            self.client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {access_2}"}).status_code, 401
        )
        self.assertEqual(
            self.client.post("/api/v1/auth/refresh", json={"refresh_token": refresh_2}).status_code, 401
        )

    def test_10_auth_me_unbound_non_admin_and_env_feature_gates(self):
        # 1) 非管理员且 ledger_id=None -> /api/v1/auth/me 不可泄露其他账套名称
        vh = self._headers("sec_viewer_unbound", "View@1234")
        r_me = self.client.get("/api/v1/auth/me", headers=vh)
        self.assertEqual(r_me.status_code, 200)
        self.assertEqual(r_me.json()["ledgers"], [])

        # 2) NIVO_ALLOW_PUBLIC_SAAS_REGISTER=false 关闭公开企业注册 -> 403
        with patch.dict(os.environ, {"NIVO_ALLOW_PUBLIC_SAAS_REGISTER": "false"}):
            r_reg = self.client.post(
                "/api/v1/auth/register",
                json={
                    "company_name": "测试关闭注册公司",
                    "username": "blocked_reg_u",
                    "password": "Pass@1234",
                    "phone": "13800138999",
                    "sms_code": "123456",
                },
            )
            self.assertEqual(r_reg.status_code, 403)

        # 3) NIVO_HIDE_MOCK_SMS_CODE=true 时 mock 模式响应隐藏 debug_code
        with patch.dict(os.environ, {"NIVO_HIDE_MOCK_SMS_CODE": "true"}):
            r_sms = self.client.post(
                "/api/v1/auth/sms/send",
                json={"phone": "13800138998", "purpose": "saas_register"},
            )
            self.assertEqual(r_sms.status_code, 200)
            self.assertIsNone(r_sms.json()["data"]["debug_code"])

    def test_11_xss_html_escaping_present_in_report_and_voucher_pages(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for rel, token in (
            ("app/pages/reports_balance_sheet.py", "_html.escape"),
            ("app/pages/reports_income_statement.py", "_html.escape"),
            ("app/pages/trial_balance.py", "_html.escape"),
            ("app/pages/journal_form_v2.py", "_v5EscAttr"),
        ):
            with open(os.path.join(root, rel), "r", encoding="utf-8") as fh:
                content = fh.read()
            self.assertIn(token, content, f"Missing XSS escape guard {token} in {rel}")


if __name__ == "__main__":
    unittest.main()
