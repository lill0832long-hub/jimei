"""Nivo V2.1 上云临门一脚「6 项必补加固包」专项回归测试。

全程运行于独立 `%TEMP%` SQLite 隔离库（显式覆盖 `DATABASE_URL` / `NIVO_DB_PATH`，绝不触碰 `finance_v2.db`），
严格通过 `-W error::ResourceWarning` 门禁，全覆盖验证：
1. 个人自助改密（任意内部角色）与旧设备 Token 即刻 401、本端 Cookie 续期不掉线及审计日志；
2. 忘记密码短信找回（多账号同号消歧不耗码、防刷限流、关闭公开注册后依然可用、重置后旧 Token 即刻 401）；
3. 批量导入凭证到期只读拦截与走 `VoucherService.create` 的已结账期硬锁、`created_by` 归属及明细错误收集；
4. 轻量 `GET /healthz` 探针（200 正常 / 503 脱敏零泄露、`Cache-Control: no-store`）、`get_vault_display_tag()`、
   `NIVO_PUBLIC_REGISTER_MODE=closed` 注册开关拦截与 ICP 页脚配置；
5. 期初余额 `.xlsx` 模板生成、`.xlsx`/`.csv` 预览借贷自动试算（含备抵科目折算）、平衡原子落库与不平衡硬拦截；
6. 平台管理员一键热备下载合法 `SQLite format 3` `.db.gz` 快照、PG 模式友好提示与非 admin 100% 403 拦截。
"""
from __future__ import annotations

import gzip
import io
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import openpyxl

import database.connection as db_conn
from app.models.schema_upgrade import ensure_customer_backend_schema
from app.routes import get_vault_display_tag, register_routes
from app.security import (
    SESSION_COOKIE_NAME,
    clear_auth_live_cache,
    create_cookie_exchange_token,
    login_rate_limiter,
)
from app.services import (
    AccountService,
    AuthService,
    EntitlementService,
    LedgerService,
    RegistrationService,
    SmsService,
    VoucherService,
    create_hot_backup_gz_bytes,
)
from app.services.auth_service import (
    ROLE_ACCOUNTANT_CASHIER,
    ROLE_ADMIN,
    ROLE_BOSS,
    ROLE_CLIENT_PORTAL,
    ROLE_FINANCE_MANAGER,
    ROLE_TENANT_ADMIN,
    ROLE_VIEWER,
)
from app.version import VERSION
from tests.test_cross_form_burnin import IsolatedBurnInTestCase

_REPO_ROOT = Path(__file__).resolve().parent.parent


class PrecloudLaunchPolishTests(IsolatedBurnInTestCase):
    """上云前 6 项核心加固包全链路自动化回归测试套件。"""

    def setUp(self):
        """初始化隔离 SQLite 库、环境隔离补丁、默认测试角色与 FastAPI TestClient。"""
        super().setUp()
        clear_auth_live_cache()
        login_rate_limiter.reset_all()
        self._db_file = os.path.join(self._tmp_dir.name, "burnin.db")
        self._db_path_patch = patch.object(db_conn, "DB_PATH", self._db_file)
        self._db_path_patch.start()
        self._upload_tmp = tempfile.TemporaryDirectory(prefix="nivo_polish_up_")
        self._kb_tmp = tempfile.TemporaryDirectory(prefix="nivo_polish_kb_")
        self._env_patch = patch.dict(
            os.environ,
            {
                "DATABASE_URL": f"sqlite+aiosqlite:///{Path(self._db_file).as_posix()}",
                "NIVO_DB_PATH": self._db_file,
                "NIVO_UPLOAD_DIR": self._upload_tmp.name,
                "NIVO_KB_DIR": self._kb_tmp.name,
                "NIVO_PUBLIC_REGISTER_MODE": "open",
                "NIVO_ALLOW_PUBLIC_SAAS_REGISTER": "true",
                "NIVO_SMS_PROVIDER": "mock",
                "NIVO_SMS_RETURN_DEBUG_CODE": "true",
                "NIVO_SMS_RESET_IP_LIMIT": "50",
                "LLM_API_KEY": "",
                "OPENAI_API_KEY": "",
            },
            clear=False,
        )
        self._env_patch.start()

        self.lid1 = self._bootstrap_ledger("加固测试主账套")
        self.lid2 = LedgerService.create(
            name="加固测试隔离账套",
            company="隔离企业有限公司",
            currency="CNY",
            fiscal_start="2026-01-01",
            fiscal_end="2026-12-31",
        )
        ensure_customer_backend_schema(db_path=self._db_file)

        AuthService.create("p_admin", "Admin@2026", role=ROLE_ADMIN, ledger_id=None, phone="13800000001")
        AuthService.create("p_boss", "Boss@2026", role=ROLE_BOSS, ledger_id=self.lid1, phone="13800000002")
        AuthService.create("p_fm", "FmPass@2026", role=ROLE_FINANCE_MANAGER, ledger_id=self.lid1, phone="13800000003")
        AuthService.create("p_cashier", "Cash@2026", role=ROLE_ACCOUNTANT_CASHIER, ledger_id=self.lid1, phone="13800000004")
        AuthService.create("p_viewer", "View@2026", role=ROLE_VIEWER, ledger_id=self.lid1, phone="13800000005")
        AuthService.create("p_portal", "Port@2026", role=ROLE_CLIENT_PORTAL, ledger_id=self.lid1, phone="13800000006")

        self.admin_user = AuthService.authenticate("p_admin", "Admin@2026")
        self.boss_user = AuthService.authenticate("p_boss", "Boss@2026")
        self.fm_user = AuthService.authenticate("p_fm", "FmPass@2026")
        self.cashier_user = AuthService.authenticate("p_cashier", "Cash@2026")
        self.viewer_user = AuthService.authenticate("p_viewer", "View@2026")

        self.app = FastAPI()
        register_routes(self.app)
        self._client_cm = TestClient(self.app)
        self.client = self._client_cm.__enter__()

    def tearDown(self):
        """释放 HTTP 客户端、连接池、环境补丁与临时目录，确保 0 ResourceWarning。"""
        try:
            self._client_cm.__exit__(None, None, None)
        except Exception:
            pass
        db_conn.close_pooled_connections()
        clear_auth_live_cache()
        login_rate_limiter.reset_all()
        self._env_patch.stop()
        self._db_path_patch.stop()
        self._upload_tmp.cleanup()
        self._kb_tmp.cleanup()
        super().tearDown()

    def _login_tokens(self, username: str, password: str) -> dict:
        """通过 REST 登录接口获取访问令牌及响应详情。"""
        r = self.client.post("/api/v1/auth/login", json={"username": username, "password": password})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    # ── 第 1 项：个人自助改密 & 旧设备即刻 401 & Cookie 续期 ──

    def test_01_change_own_password_cookie_refresh_and_old_token_401(self):
        """验证任意内部角色自助改密、旧密码/弱密码拦截、旧设备 Token 即刻 401 与本端新 Cookie 持续有效。"""
        # 1) 模拟设备 A 与设备 B 同时登录 p_viewer（低权限只读角色也须可改本人密码）
        dev_a = self._login_tokens("p_viewer", "View@2026")
        dev_b = self._login_tokens("p_viewer", "View@2026")
        hdr_a = {"Authorization": f"Bearer {dev_a['access_token']}"}
        hdr_b = {"Authorization": f"Bearer {dev_b['access_token']}"}

        # 旧密码错误 -> 400
        r_bad_old = self.client.post(
            "/api/v1/auth/password/change",
            headers=hdr_b,
            json={"old_password": "WrongOld123", "new_password": "NewView@2026"},
        )
        self.assertEqual(r_bad_old.status_code, 400)

        # 新密码强度不足（纯数字）-> 400
        r_weak = self.client.post(
            "/api/v1/auth/password/change",
            headers=hdr_b,
            json={"old_password": "View@2026", "new_password": "12345678"},
        )
        self.assertEqual(r_weak.status_code, 400)

        # 新密码与当前密码相同 -> 400
        r_same = self.client.post(
            "/api/v1/auth/password/change",
            headers=hdr_b,
            json={"old_password": "View@2026", "new_password": "View@2026"},
        )
        self.assertEqual(r_same.status_code, 400)

        # 2) 设备 B 成功改密：返回新 JWT、递增 token_version 且写入新 HttpOnly Session Cookie
        r_ok = self.client.post(
            "/api/v1/auth/password/change",
            headers=hdr_b,
            json={"old_password": "View@2026", "new_password": "NewView@2026"},
        )
        self.assertEqual(r_ok.status_code, 200, r_ok.text)
        body = r_ok.json()
        self.assertTrue(body["success"])
        self.assertGreaterEqual(body["token_version"], 2)
        new_cookie = r_ok.cookies.get(SESSION_COOKIE_NAME)
        self.assertTrue(new_cookie, "改密成功后必须下发新的 Session Cookie 保持当前端不掉线")

        # 3) 设备 A 的旧 Bearer Token 即刻 401（token_version 已过期）
        r_old_me = self.client.get("/api/v1/auth/me", headers=hdr_a)
        self.assertEqual(r_old_me.status_code, 401)

        # 4) 设备 B 凭新 Bearer Token 与新 Cookie 均可正常访问 /auth/me
        r_new_me = self.client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {body['access_token']}"},
        )
        self.assertEqual(r_new_me.status_code, 200)

        # 用独立 client 仅携带新 Cookie 访问（无 Authorization 头）同样 200
        with TestClient(self.app) as cookie_client:
            cookie_client.cookies.set(SESSION_COOKIE_NAME, new_cookie)
            r_ck_me = cookie_client.get("/api/v1/auth/me")
            self.assertEqual(r_ck_me.status_code, 200)
            self.assertEqual(r_ck_me.json()["user"]["username"], "p_viewer")

        # 5) 旧密码登录失败、新密码登录成功
        self.assertIsNone(AuthService.authenticate("p_viewer", "View@2026"))
        self.assertIsNotNone(AuthService.authenticate("p_viewer", "NewView@2026"))

        # 6) 模拟 NiceGUI 侧直调 AuthService.change_own_password + exchange-cookie 刷新 Cookie
        res_ui = AuthService.change_own_password(self.cashier_user, "Cash@2026", "NewCash@2026")
        self.assertGreaterEqual(res_ui["token_version"], 2)
        ex_tok = create_cookie_exchange_token(res_ui["user"])
        r_ex = self.client.post("/api/v1/auth/exchange-cookie", json={"token": ex_tok})
        self.assertEqual(r_ex.status_code, 200, r_ex.text)
        self.assertTrue(r_ex.cookies.get(SESSION_COOKIE_NAME))

        # 7) 客户门户账号禁止走内部改密路由（403）
        portal_tok = self._login_tokens("p_portal", "Port@2026")["access_token"]
        r_portal = self.client.post(
            "/api/v1/auth/password/change",
            headers={"Authorization": f"Bearer {portal_tok}"},
            json={"old_password": "Port@2026", "new_password": "NewPort@2026"},
        )
        self.assertEqual(r_portal.status_code, 403)

        # 8) 审计日志已记录
        logs = AuthService.get_audit_logs(self.lid1, limit=20, action="change_own_password")
        self.assertGreaterEqual(len(logs), 2)

    # ── 第 1 项（下）+ 第 4 项：短信找回密码、公网内测注册开关与 ICP 备案配置 ──

    def test_02_sms_password_reset_disambiguation_and_public_register_closed_mode(self):
        """验证关闭公开注册时注册接口与注册短信必返 403，而找回密码与邀请码放行；验证同号多账号消歧与旧 Token 401。"""
        shared_phone = "13912345678"
        AuthService.create("dup_u1", "InitPass@1", role=ROLE_FINANCE_MANAGER, ledger_id=self.lid1, phone=shared_phone)
        AuthService.create("dup_u2", "InitPass@2", role=ROLE_ACCOUNTANT_CASHIER, ledger_id=self.lid1, phone=shared_phone)

        old_tok_u1 = self._login_tokens("dup_u1", "InitPass@1")["access_token"]

        with patch.dict(os.environ, {"NIVO_PUBLIC_REGISTER_MODE": "closed"}, clear=False):
            self.assertEqual(RegistrationService.get_public_register_mode(), "closed")
            self.assertFalse(RegistrationService.is_public_register_enabled())

            # 1) 关闭公开注册时，register 与 saas_register 短信及 /auth/register 全部返回 403
            r_sms_reg1 = self.client.post(
                "/api/v1/auth/sms/send",
                json={"phone": "13988887777", "purpose": "register"},
            )
            self.assertEqual(r_sms_reg1.status_code, 403)
            self.assertIn("定向内测", r_sms_reg1.json()["detail"])

            r_sms_reg2 = self.client.post(
                "/api/v1/auth/sms/send",
                json={"phone": "13988887777", "purpose": "saas_register"},
            )
            self.assertEqual(r_sms_reg2.status_code, 403)

            r_reg = self.client.post(
                "/api/v1/auth/register",
                json={
                    "company_name": "内测拦截公司",
                    "username": "blocked_beta_u",
                    "password": "BetaPass@1",
                    "phone": "13988887777",
                    "sms_code": "123456",
                },
            )
            self.assertEqual(r_reg.status_code, 403)
            self.assertIn("定向内测", r_reg.json()["detail"])

            # 2) 客户邀请码短信依然放行
            r_inv_sms = self.client.post(
                "/api/v1/auth/sms/send",
                json={"phone": "13977776666", "purpose": "portal_invite"},
            )
            self.assertEqual(r_inv_sms.status_code, 200)

            # 3) 即使关闭公开注册，忘记密码短信验证码依然放行
            r_rst_sms = self.client.post(
                "/api/v1/auth/sms/send",
                json={"phone": shared_phone, "purpose": "reset_password"},
            )
            self.assertEqual(r_rst_sms.status_code, 200, r_rst_sms.text)
            sms_code = r_rst_sms.json()["data"]["debug_code"]
            self.assertEqual(len(sms_code), 6)

            # 60 秒同号冷却限流 -> 429
            r_cd = self.client.post(
                "/api/v1/auth/sms/send",
                json={"phone": shared_phone, "purpose": "reset_password"},
            )
            self.assertEqual(r_cd.status_code, 429)

            # 4) 同号绑定多账号未传 username -> 400 提示消歧，且不提前消耗短信码
            r_ambig = self.client.post(
                "/api/v1/auth/password/reset-sms",
                json={"phone": shared_phone, "sms_code": sms_code, "new_password": "ResetOk@2026"},
            )
            self.assertEqual(r_ambig.status_code, 400)
            self.assertIn("多个账号", r_ambig.json()["detail"])

            # 5) 传入 username=dup_u1 后使用同一短信码一次成功重置
            r_ok = self.client.post(
                "/api/v1/auth/password/reset-sms",
                json={
                    "phone": shared_phone,
                    "sms_code": sms_code,
                    "new_password": "ResetOk@2026",
                    "username": "dup_u1",
                },
            )
            self.assertEqual(r_ok.status_code, 200, r_ok.text)
            self.assertGreaterEqual(r_ok.json()["data"]["token_version"], 2)

            # 6) 重放同一验证码 -> 400
            r_replay = self.client.post(
                "/api/v1/auth/password/reset-sms",
                json={
                    "phone": shared_phone,
                    "sms_code": sms_code,
                    "new_password": "ResetOk2@2026",
                    "username": "dup_u1",
                },
            )
            self.assertEqual(r_replay.status_code, 400)

        # 7) 旧设备 Token 即刻 401，新密码可登录，且 dup_u2 未受影响
        r_old_check = self.client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {old_tok_u1}"})
        self.assertEqual(r_old_check.status_code, 401)
        self.assertIsNone(AuthService.authenticate("dup_u1", "InitPass@1"))
        self.assertIsNotNone(AuthService.authenticate("dup_u1", "ResetOk@2026"))
        self.assertIsNotNone(AuthService.authenticate("dup_u2", "InitPass@2"))

        # 8) IP 窗口频控验证（收紧阈值至 2 次后第 3 次返回 429）
        with patch.dict(os.environ, {"NIVO_SMS_RESET_IP_LIMIT": "2"}, clear=False):
            r_ip1 = self.client.post("/api/v1/auth/sms/send", json={"phone": "13966660001", "purpose": "reset_password"})
            r_ip2 = self.client.post("/api/v1/auth/sms/send", json={"phone": "13966660002", "purpose": "reset_password"})
            r_ip3 = self.client.post("/api/v1/auth/sms/send", json={"phone": "13966660003", "purpose": "reset_password"})
            self.assertIn(r_ip3.status_code, (429,))
            self.assertIn(r_ip1.status_code, (200, 429))
            self.assertIn(r_ip2.status_code, (200, 429))

    # ── 第 2 项：批量导入凭证到期只读与已结账期硬锁闭环 ──

    def test_03_voucher_excel_import_entitlement_readonly_and_closed_period_lock(self):
        """验证批量导入凭证走 VoucherService.create：拦截过期只读租户、拦截已结账期间并归集错误、放行未结账期间。"""
        # 1) 注册一个独立试用企业主
        sms = SmsService.send_code("13955551111", "saas_register", bypass_cooldown=True)
        reg = RegistrationService.register_saas_enterprise(
            company_name="批量导入测试公司",
            username="imp_owner",
            password="ImpPass@2026",
            phone="13955551111",
            sms_code=sms["debug_code"],
            account_role=ROLE_TENANT_ADMIN,
        )
        owner = reg["user"]
        lid = reg["ledger"]["id"]

        # 2) 先在 2026-01 过账一张凭证并结账锁定 2026-01
        v_jan = VoucherService.create(
            lid,
            "2026-01-10",
            "一月初始收入",
            [
                {"account_code": "1002", "account_name": "银行存款", "debit": 1000.0, "credit": 0.0, "summary": "收款"},
                {"account_code": "5001", "account_name": "主营业务收入", "debit": 0.0, "credit": 1000.0, "summary": "收入"},
            ],
            status="posted",
            actor=owner,
        )
        self.assertIsNotNone(v_jan)
        LedgerService.close_period(lid, 2026, 1, actor=owner)

        # 3) 构造包含「已结账期 2026-01-15」+「未结账期 2026-02-10」的测试 Excel
        xlsx_path = os.path.join(self._tmp_dir.name, "vouchers_import.xlsx")
        wb = openpyxl.Workbook()
        try:
            ws = wb.active
            ws.append(["日期", "摘要", "科目代码", "科目名称", "借方金额", "贷方金额"])
            ws.append(["2026-01-15", "误入已结账期凭证", "1002", "银行存款", 500.0, 0.0])
            ws.append(["2026-01-15", "误入已结账期凭证", "5001", "主营业务收入", 0.0, 500.0])
            ws.append(["2026-02-10", "二月正常导入凭证", "1002", "银行存款", 800.0, 0.0])
            ws.append(["2026-02-10", "二月正常导入凭证", "5001", "主营业务收入", 0.0, 800.0])
            wb.save(xlsx_path)
        finally:
            wb.close()

        # 4) 未授权跨租户调用 -> PermissionError
        with self.assertRaises(PermissionError):
            VoucherService.import_from_excel(lid, xlsx_path, actor=self.fm_user)

        # 5) 正常租户导入：一月已结账被硬锁归入 errors，二月成功落库且记录 created_by
        res = VoucherService.import_from_excel(lid, xlsx_path, actor=owner)
        self.assertEqual(res["imported"], 1, res)
        self.assertEqual(len(res["voucher_nos"]), 1)
        self.assertEqual(len(res["errors"]), 1)
        self.assertIn("结账", res["errors"][0])
        detail = VoucherService.get_detail(lid, res["voucher_nos"][0])
        self.assertEqual(detail["created_by"], owner["id"])

        # 6) 将企业主套餐置为到期只读后再次批量导入 -> 立即 PermissionError，零新增凭证
        EntitlementService.admin_assign_plan(
            self.admin_user,
            owner["id"],
            "trial",
            duration_days=-3,
            status="expired_readonly",
        )
        with self.assertRaises(PermissionError):
            VoucherService.import_from_excel(lid, xlsx_path, actor=owner)

    # ── 第 3 项 + 第 4 项（下）：/healthz 探针、Vault 标签与 ICP 页脚配置 ──

    def test_04_healthz_probe_vault_tag_and_icp_footer(self):
        """验证 /healthz 返回 200/503 且无路径密钥泄露、get_vault_display_tag() 与 ICP 备案页脚配置。"""
        # 1) 正常探活：200 + Cache-Control: no-store + 零敏感路径泄露
        r_ok = self.client.get("/healthz")
        self.assertEqual(r_ok.status_code, 200, r_ok.text)
        self.assertEqual(r_ok.headers.get("cache-control"), "no-store")
        data = r_ok.json()
        self.assertEqual(data["status"], "ok")
        self.assertEqual(data["db"], "ok")
        self.assertEqual(data["version"], VERSION)
        self.assertGreaterEqual(float(data["uptime_seconds"]), 0.0)
        raw_txt = r_ok.text.lower()
        for forbidden in (".db", "sqlite", "secret", "password", "burnin", ":\\"):
            self.assertNotIn(forbidden, raw_txt)

        # 2) 数据库异常时返回 503 且不泄露原始异常信息
        class _BrokenDbCtx:
            """模拟数据库连接异常的异步上下文管理器。"""

            async def __aenter__(self):
                """进入上下文即抛出带敏感字样的模拟数据库连接错误。"""
                raise RuntimeError("INTERNAL_SECRET_PATH_C:/secret/nivo.db")

            async def __aexit__(self, exc_type, exc, tb):
                """退出模拟异常上下文。"""
                return False

        with patch("app.models.base.get_read_db", return_value=_BrokenDbCtx()):
            r_err = self.client.get("/healthz")
            self.assertEqual(r_err.status_code, 503)
            self.assertEqual(r_err.headers.get("cache-control"), "no-store")
            err_body = r_err.json()
            self.assertEqual(err_body["status"], "error")
            self.assertEqual(err_body["db"], "unavailable")
            self.assertNotIn("INTERNAL_SECRET_PATH", r_err.text)

        # 3) Vault 展示标签随环境动态切换
        with patch.dict(os.environ, {"NIVO_ENV": "", "DATABASE_URL": f"sqlite+aiosqlite:///{Path(self._db_file).as_posix()}"}, clear=False):
            self.assertEqual(get_vault_display_tag(), "LOCAL VAULT · ENCRYPTED")
        with patch.dict(os.environ, {"NIVO_ENV": "production", "DATABASE_URL": f"sqlite+aiosqlite:///{Path(self._db_file).as_posix()}"}, clear=False):
            self.assertEqual(get_vault_display_tag(), "CLOUD VAULT · ENCRYPTED")
        with patch.dict(os.environ, {"DATABASE_URL": "postgresql+asyncpg://u:p@127.0.0.1:5432/nivo"}, clear=False):
            self.assertEqual(get_vault_display_tag(), "CLOUD VAULT · POSTGRESQL")

        # 4) ICP 备案页脚配置读取
        with patch.dict(os.environ, {"NIVO_ICP_RECORD": "", "NIVO_PSB_RECORD": ""}, clear=False):
            info_empty = RegistrationService.get_icp_footer_info()
            self.assertFalse(info_empty["has_record"])
            self.assertEqual(info_empty["icp_record"], "")
            self.assertEqual(info_empty["psb_record"], "")
            self.assertEqual(info_empty["icp_url"], "")
        with patch.dict(
            os.environ,
            {"NIVO_ICP_RECORD": "京ICP备2026012345号-1", "NIVO_PSB_RECORD": "京公网安备11010502012345号"},
            clear=False,
        ):
            info_set = RegistrationService.get_icp_footer_info()
            self.assertTrue(info_set["has_record"])
            self.assertEqual(info_set["icp_record"], "京ICP备2026012345号-1")
            self.assertEqual(info_set["psb_record"], "京公网安备11010502012345号")
            self.assertEqual(info_set["icp_url"], "https://beian.miit.gov.cn/")

    # ── 第 5 项：期初余额 Excel 批量导入 + 自动试算借贷平衡 ──

    def test_05_opening_balance_excel_template_preview_and_atomic_import(self):
        """验证期初模板生成、含备抵科目的借贷试算平衡预览、原子写入落库、不平衡硬拦截与角色/只读权限门禁。"""
        # 1) 生成期初导入模板并校验列头与预填科目
        tpl_bytes = AccountService.generate_opening_balance_template_bytes(self.lid1)
        self.assertGreater(len(tpl_bytes), 2000)
        wb = openpyxl.load_workbook(io.BytesIO(tpl_bytes))
        try:
            ws = wb.active
            headers = [ws.cell(row=1, column=c).value for c in range(1, 6)]
            self.assertEqual(headers, ["科目编码", "科目名称", "科目类别", "余额方向", "期初余额(元)"])
            self.assertGreater(ws.max_row, 20)

            # 在模板中填写平衡的 5 条期初（含 1602 累计折旧改为「贷」方向填正数 10000 折算贷方）
            fill_map = {
                "1002": ("借", 100000.00),
                "1601": ("借", 50000.00),
                "1602": ("贷", 10000.00),
                "2202": ("贷", 40000.00),
                "3001": ("贷", 100000.00),
            }
            for r in range(2, ws.max_row + 1):
                code = str(ws.cell(row=r, column=1).value or "").strip()
                if code in fill_map:
                    ws.cell(row=r, column=4).value = fill_map[code][0]
                    ws.cell(row=r, column=5).value = fill_map[code][1]
            out_buf = io.BytesIO()
            wb.save(out_buf)
            balanced_xlsx = out_buf.getvalue()
        finally:
            wb.close()

        # 2) 预览校验：借方 150,000 == 贷方 150,000，balanced=True
        prev = AccountService.preview_opening_balances_excel(self.lid1, balanced_xlsx, "opening_2026.xlsx")
        self.assertTrue(prev["balanced"], prev)
        self.assertEqual(prev["valid_count"], 5)
        self.assertEqual(prev["error_count"], 0)
        self.assertAlmostEqual(prev["total_debit"], 150000.0)
        self.assertAlmostEqual(prev["total_credit"], 150000.0)
        self.assertAlmostEqual(prev["diff"], 0.0)

        # 3) 无权角色（只读老板 boss / 会计·出纳 / 只读顾问）禁止导入 -> PermissionError
        for denied_actor in (self.boss_user, self.cashier_user, self.viewer_user):
            with self.assertRaises(PermissionError):
                AccountService.batch_import_opening_balances(
                    self.lid1, 2026, 1, prev["valid_rows"], actor=denied_actor
                )

        # 4) 财务主管正式原子导入 -> 成功落库且 1602 按自然方向存为 -10000.0
        imp = AccountService.batch_import_opening_balances(
            self.lid1, 2026, 1, prev["valid_rows"], actor=self.fm_user
        )
        self.assertTrue(imp["balanced"])
        self.assertEqual(imp["imported_count"], 5)
        self.assertAlmostEqual(LedgerService.get_opening_balance(self.lid1, "1002", 2026, 1), 100000.0)
        self.assertAlmostEqual(LedgerService.get_opening_balance(self.lid1, "1602", 2026, 1), -10000.0)
        self.assertAlmostEqual(LedgerService.get_opening_balance(self.lid1, "3001", 2026, 1), 100000.0)

        logs = AuthService.get_audit_logs(self.lid1, limit=10, action="batch_import_opening_balances")
        self.assertGreaterEqual(len(logs), 1)

        # 5) CSV 不平衡 + 非法科目编码预览与导入硬拦截
        bad_csv = (
            "科目编码,科目名称,科目类别,余额方向,期初余额(元)\n"
            "1002,银行存款,资产,借,12000.00\n"
            "3001,实收资本,权益,贷,10000.00\n"
            "9999,不存在科目,资产,借,500.00\n"
        ).encode("utf-8-sig")
        bad_prev = AccountService.preview_opening_balances_excel(self.lid1, bad_csv, "bad.csv")
        self.assertFalse(bad_prev["balanced"])
        self.assertEqual(bad_prev["valid_count"], 2)
        self.assertEqual(bad_prev["error_count"], 1)
        self.assertAlmostEqual(bad_prev["diff"], 2000.0)

        with self.assertRaises(ValueError) as ctx:
            AccountService.batch_import_opening_balances(
                self.lid1, 2026, 2, bad_prev["valid_rows"], actor=self.fm_user
            )
        self.assertIn("借贷不平衡", str(ctx.exception))
        # 确认拒绝后未写入 2026-02
        self.assertEqual(LedgerService.get_opening_balance(self.lid1, "1002", 2026, 2), 0)

        # 6) 到期只读租户禁止批量写入期初余额 -> PermissionError
        EntitlementService.admin_assign_plan(
            self.admin_user,
            self.boss_user["id"],
            "trial",
            duration_days=-2,
            status="expired_readonly",
        )
        with self.assertRaises(PermissionError):
            AccountService.batch_import_opening_balances(
                self.lid1, 2026, 3, prev["valid_rows"], actor=self.fm_user
            )

    # ── 第 6 项：管理员一键热备下载 .db.gz 与严格 RBAC ──

    def test_06_admin_hot_backup_gz_download_rbac_and_deploy_configs(self):
        """验证平台 admin 下载合法 SQLite format 3 .db.gz 快照、非 admin 403、PG 模式提示及部署配置更新。"""
        admin_tok = self._login_tokens("p_admin", "Admin@2026")["access_token"]
        boss_tok = self._login_tokens("p_boss", "Boss@2026")["access_token"]
        fm_tok = self._login_tokens("p_fm", "FmPass@2026")["access_token"]

        # 1) 非 admin 访问下载接口 -> 100% 403
        for tok in (boss_tok, fm_tok):
            r_deny = self.client.get(
                "/api/v1/admin/backup/download",
                headers={"Authorization": f"Bearer {tok}"},
            )
            self.assertEqual(r_deny.status_code, 403)
        with self.assertRaises(PermissionError):
            create_hot_backup_gz_bytes(self.boss_user)

        # 2) 平台 admin 下载热备 .db.gz -> 200 + 合法 SQLite format 3 头 + PRAGMA integrity_check == ok
        r_ok = self.client.get(
            "/api/v1/admin/backup/download",
            headers={"Authorization": f"Bearer {admin_tok}"},
        )
        self.assertEqual(r_ok.status_code, 200, r_ok.text)
        self.assertIn(".db.gz", r_ok.headers.get("content-disposition", ""))
        self.assertEqual(r_ok.headers.get("cache-control"), "no-store")

        raw_sqlite = gzip.decompress(r_ok.content)
        self.assertTrue(raw_sqlite.startswith(b"SQLite format 3\x00"))

        restore_path = os.path.join(self._tmp_dir.name, "restored_verify.db")
        with open(restore_path, "wb") as f:
            f.write(raw_sqlite)
        conn = sqlite3.connect(restore_path)
        try:
            ic = conn.execute("PRAGMA integrity_check").fetchone()[0]
            self.assertEqual(ic, "ok")
            u_cnt = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            self.assertGreaterEqual(u_cnt, 6)
        finally:
            conn.close()

        # 3) PostgreSQL 模式下返回清晰运维脚本提示
        with patch.dict(os.environ, {"DATABASE_URL": "postgresql+asyncpg://u:p@127.0.0.1:5432/nivo"}, clear=False):
            with self.assertRaises(ValueError) as pg_ctx:
                create_hot_backup_gz_bytes(self.admin_user)
            self.assertIn("backup_to_remote.sh", str(pg_ctx.exception))

        # 4) 核验部署脚本与配置文件已纳入 /healthz、NIVO_PUBLIC_REGISTER_MODE、NIVO_ICP_RECORD 且 .sh 纯 LF
        vps_sh = (_REPO_ROOT / "deploy" / "install_linux_vps.sh").read_bytes()
        self.assertEqual(vps_sh.count(b"\r\n"), 0)
        vps_txt = vps_sh.decode("utf-8")
        self.assertIn("/healthz", vps_txt)
        self.assertIn("NIVO_PUBLIC_REGISTER_MODE", vps_txt)
        self.assertIn("NIVO_ICP_RECORD", vps_txt)

        nginx_txt = (_REPO_ROOT / "deploy" / "nginx.conf").read_text(encoding="utf-8")
        self.assertIn("/healthz", nginx_txt)

        env_ex = (_REPO_ROOT / "deploy" / ".env.production.example").read_text(encoding="utf-8")
        self.assertIn("NIVO_PUBLIC_REGISTER_MODE", env_ex)
        self.assertIn("NIVO_ICP_RECORD", env_ex)
        self.assertIn("NIVO_PSB_RECORD", env_ex)

    # ── 烧机深挖回归：FBI-BE-01 ~ FBI-BE-04 ──

    def test_07_fbi_voucher_template_schema_and_ai_copilot_reconciliation(self):
        """回归验证 FBI-BE-01..04：全新库凭证模板列完备、AI资产负债表/应收账龄与12项风险体检总负债分厘级勾稽无误报。"""
        from app.services import ArApService, CounterpartyService, ReportService
        from app.services.ai_copilot_service import copilot_service
        from app.services import analysis_service

        # 1) FBI-BE-01：全新隔离库创建自定义凭证模板不因缺少 category/is_system 崩溃
        tpl = VoucherService.create_template(
            self.lid1,
            "烧机回归模板",
            description="月度网络费",
            entries=[
                {"account_code": "5602", "account_name": "管理费用", "debit": 1000.0, "credit": 0.0, "summary": "网络费"},
                {"account_code": "1002", "account_name": "银行存款", "debit": 0.0, "credit": 1000.0, "summary": "付款"},
            ],
        )
        self.assertIsNotNone(tpl)
        self.assertEqual(tpl["name"], "烧机回归模板")

        # 2) 建立带负债与逾期应收的平衡账务（1002=100,000 / 3001=100,000 + 应付 20,000 + 逾期应收 60,000）
        AccountService.batch_import_opening_balances(
            self.lid1,
            2026,
            6,
            [
                {"account_code": "1002", "balance": 100000.0},
                {"account_code": "3001", "balance": 100000.0},
            ],
            actor=self.fm_user,
        )
        cust = CounterpartyService.create(self.lid1, code="C-FBI", name="回归客户", role_type="customer")
        supp = CounterpartyService.create(self.lid1, code="S-FBI", name="回归供应商", role_type="supplier")
        ar = ArApService.create_bill(
            self.lid1, bill_type="receivable", counterparty_id=cust["id"],
            bill_date="2026-06-01", due_date="2026-06-05", total_amount_fen=6000000,
            subject_code="5001", ar_ap_subject_code="1122", summary="测试应收",
        )
        ArApService.confirm_bill(self.lid1, ar["id"], auto_voucher=True, direct_post=True, user_id=self.fm_user["id"])
        ap = ArApService.create_bill(
            self.lid1, bill_type="payable", counterparty_id=supp["id"],
            bill_date="2026-06-02", due_date="2026-06-28", total_amount_fen=2000000,
            subject_code="5602", ar_ap_subject_code="2202", summary="测试应付",
        )
        ArApService.confirm_bill(self.lid1, ap["id"], auto_voucher=True, direct_post=True, user_id=self.fm_user["id"])

        bs = ReportService.get_balance_sheet(self.lid1, 2026, 6)
        self.assertAlmostEqual(float(bs["total_liab"]), 20000.0, places=2)

        # 3) FBI-BE-02：AI Copilot query_balance_sheet 与正式资产负债表负债合计 0.00 偏差且恒等式平衡
        ai_bs, _, _ = copilot_service.execute_tool("query_balance_sheet", {"year": 2026, "month": 6}, ledger_id=self.lid1, year=2026, month=6)
        self.assertAlmostEqual(float(ai_bs["total_liabilities"]), float(bs["total_liab"]), places=2)
        self.assertTrue(ai_bs["balanced"])
        self.assertGreater(float(ai_bs["debt_ratio"]), 0.0)

        # 4) FBI-BE-03：AI Copilot query_arap_aging 精准读取 summary.total_remaining_fen 与 overdue_fen
        ai_ar, _, _ = copilot_service.execute_tool(
            "query_arap_aging", {"bill_type": "both", "as_of_date": "2026-06-30"}, ledger_id=self.lid1, year=2026, month=6
        )
        self.assertAlmostEqual(float(ai_ar["aging"]["receivable"]["total"]), 60000.0, places=2)
        self.assertAlmostEqual(float(ai_ar["aging"]["receivable"]["overdue"]), 60000.0, places=2)
        self.assertAlmostEqual(float(ai_ar["aging"]["payable"]["total"]), 20000.0, places=2)

        # 5) FBI-BE-04：analysis_service 12项体检精准读取 total_liab 且平衡账套绝不误报 TRIAL_BALANCE_IMBALANCE
        risk = analysis_service.analyze_period(self.lid1, 2026, 6)
        self.assertAlmostEqual(float(risk["kpi"]["total_liab"]), float(bs["total_liab"]), places=2)
        anomaly_codes = [a["code"] for a in (risk.get("anomalies") or [])]
        self.assertNotIn("TRIAL_BALANCE_IMBALANCE", anomaly_codes)

        # 6) FBI-TAB-01：ORM 写入的审计日志及模板记录自动填充本地标准时间戳 YYYY-MM-DD HH:MM:SS 且命中日期筛选
        from datetime import date as _date

        today_s = _date.today().isoformat()
        AuthService.log_audit(
            self.lid1,
            action="fbi_tab_01_timestamp_check",
            module="auth",
            detail="验证 ORM 默认时间戳非空",
            user_id=self.fm_user["id"],
            operator_name=self.fm_user["username"],
        )
        filtered_logs = AuthService.get_audit_logs(
            self.lid1,
            limit=10,
            action="fbi_tab_01_timestamp_check",
            start_date=today_s,
            end_date=today_s,
        )
        self.assertEqual(len(filtered_logs), 1, filtered_logs)
        ts_val = str(filtered_logs[0].get("created_at") or "")
        self.assertRegex(ts_val, r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
        self.assertRegex(str(tpl.get("created_at") or ""), r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
        self.assertRegex(str(tpl.get("updated_at") or ""), r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")


if __name__ == "__main__":
    unittest.main()
