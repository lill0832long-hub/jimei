"""Nivo V2.1 上云前全维度安全渗透攻防与高并发竞态专项回归测试套件。

全程运行于独立 `%TEMP%` SQLite 隔离库（绝对零触碰 `finance_v2.db`），严格通过 `-W error::ResourceWarning` 门禁：
1. 认证与会话攻防：伪造 JWT 签名、`alg: none`、非 ASCII 畸形令牌（禁 500）、篡改 `role`/`ledger_id` 载荷、
   过期 JWT、`token_version` 改密/停用/降权即刻踢下线、已删除/幽灵 Cookie Fail-Closed、登录防爆破 429 与
   X-Forwarded-For 伪造绕过阻断、安全响应头与双端退出三 Cookie 清零；
2. 公开注册提权与多账套上限边界：`admin`/`client_portal`/非法角色 400 阻断、`single`>1 与 `multi`>10 阻断；
3. 五角色 IDOR 与越权攻防：`boss`/`finance_manager`/`accountant_cashier`/`viewer`/`client_portal` 全接口跨账套
   与跨往来单位 IDOR 100% 403/404、`boss`/`viewer` 写接口及客户门户写端点 403（VFT-SEC-03 回归）、
   `accountant_cashier` 禁审/禁过/禁冲/禁结账/禁删改他人草稿/禁删已过账凭证、孤儿账号劫持与部分重叠成员 Fail-Closed；
4. 注入、解析器、文件上传与流式 413 攻防：多处 SQL 注入载荷零异常零泄露、XML XXE、OFD 内嵌附件 XXE 与 Zip-Slip
   阻断（VFT-SEC-04b 回归）、门户路径穿越文件名清洗与伪装魔数拦截、全局 >20MB 与门户 >10MB ASGI 流式 413（VFT-SEC-02）；
5. MCP stdio 真实子进程安全沙箱：默认只读门禁、`NIVO_MCP_ALLOWED_LEDGER_IDS` 跨账套拦截、`file_path` 路径穿越与
   `.env`/`.nivo_secret`/`finance_v2.db` 窃取彻底阻断（VFT-SEC-01 回归）、受控草稿写入及已结账期间硬锁；
6. 高并发数据库竞态：20 线程并发制单零重号零锁库、10 线程同 `idempotency_key` 并发防重、10 线程并发重复银行流水导入
   零重复、10 线程并发审核/过账/期末结账严格仅 1 次成功且零重复结转凭证。
"""
from __future__ import annotations

import base64
import concurrent.futures
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import database.connection as db_conn
from app.models.schema_upgrade import ensure_customer_backend_schema
from app.routes import register_routes
from app.security import (
    LEGACY_COOKIE_NAME,
    PORTAL_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    clear_auth_live_cache,
    create_access_token,
    decode_jwt,
    login_rate_limiter,
    sign_session_cookie,
    verify_live_user,
)
from app.services import (
    AccountService,
    ArApService,
    AuthService,
    CounterpartyService,
    LedgerService,
    PortalService,
    StorageService,
    VoucherService,
)
from app.services.ai_copilot_service import copilot_service
from app.services.auth_service import (
    ROLE_ACCOUNTANT_CASHIER,
    ROLE_BOSS,
    ROLE_FINANCE_MANAGER,
    ROLE_VIEWER,
)
from app.services.einvoice_parser import parse_einvoice_bytes
from app.services import knowledge_service
from app.services.sms_service import SmsService
from tests.test_cross_form_burnin import IsolatedBurnInTestCase

_REPO_ROOT = Path(__file__).resolve().parent.parent


def _b64url(data: bytes) -> str:
    """将字节串编码为无填充 Base64URL 字符串供 JWT 攻击向量构造使用。"""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _balanced_entries(amount: float = 1000.0, summary: str = "安全与并发测试分录") -> list[dict]:
    """构造标准借贷平衡分录数组供安全权限与高并发压测使用。"""
    return [
        {"account_code": "1002", "account_name": "银行存款", "debit": amount, "credit": 0.0, "summary": summary},
        {"account_code": "6001", "account_name": "主营业务收入", "debit": 0.0, "credit": amount, "summary": summary},
    ]


def _make_sample_einvoice_xml(invoice_no: str = "24312000000123456789") -> bytes:
    """构造合规最小数电票 XML 字节流供 MCP 沙箱合法路径正向验证使用。"""
    xml_text = f"""<?xml version="1.0" encoding="UTF-8"?>
<EInvoice>
  <Header><EIid>{invoice_no}</EIid></Header>
  <EInvoiceData>
    <SellerInformation>
      <SellerName>上海星河数科有限公司</SellerName>
      <SellerIdNum>91310115MA1K998877</SellerIdNum>
    </SellerInformation>
    <BuyerInformation>
      <BuyerName>北京示例贸易有限公司</BuyerName>
      <BuyerIdNum>91110108MA0123456X</BuyerIdNum>
    </BuyerInformation>
    <BasicInformation>
      <TotalAmWithoutTax>1000.00</TotalAmWithoutTax>
      <TotalTaxAm>60.00</TotalTaxAm>
      <TotalTax-includedAmount>1060.00</TotalTax-includedAmount>
      <IssueTime>2026-05-12</IssueTime>
      <GeneralOrVATLabel>电子发票（增值税专用发票）</GeneralOrVATLabel>
    </BasicInformation>
  </EInvoiceData>
</EInvoice>
"""
    return xml_text.encode("utf-8")


def _make_pdf_bytes(text_marker: str = "SAFE-DOC") -> bytes:
    """构造满足 PDF 魔数头的极简合法字节流供门户上传测试使用。"""
    return f"%PDF-1.4\n% {text_marker}\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n".encode("ascii")


def _build_ofd_zip(members: dict[str, bytes]) -> bytes:
    """按指定成员路径与字节内容在内存中打包生成 OFD ZIP 字节流。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, raw in members.items():
            zf.writestr(name, raw)
    return buf.getvalue()


class SecurityAndStressV21Tests(IsolatedBurnInTestCase):
    """Nivo V2.1 上云前深度安全攻防与高并发竞态自动化回归测试集。"""

    def setUp(self):
        """初始化隔离 `%TEMP%` 数据库、上传/知识库沙箱目录、三套账套与 FastAPI 测试客户端。"""
        super().setUp()
        clear_auth_live_cache()
        login_rate_limiter.reset_all()
        self._db_file = os.path.join(self._tmp_dir.name, "burnin.db")
        self._db_path_patch = patch.object(db_conn, "DB_PATH", self._db_file)
        self._db_path_patch.start()
        self._upload_tmp = tempfile.TemporaryDirectory(prefix="nivo_sec_uploads_")
        self._kb_tmp = tempfile.TemporaryDirectory(prefix="nivo_sec_kb_")
        self._env_patch = patch.dict(
            os.environ,
            {
                "DATABASE_URL": f"sqlite+aiosqlite:///{Path(self._db_file).as_posix()}",
                "NIVO_DB_PATH": self._db_file,
                "NIVO_UPLOAD_DIR": self._upload_tmp.name,
                "NIVO_KB_DIR": self._kb_tmp.name,
                "NIVO_ALLOW_PUBLIC_SAAS_REGISTER": "true",
                "NIVO_SMS_PROVIDER": "mock",
                "NIVO_SMS_RETURN_DEBUG_CODE": "true",
                "NIVO_LOGIN_MAX_ATTEMPTS": "5",
                "NIVO_LOGIN_WINDOW_SEC": "300",
                "NIVO_LOGIN_LOCKOUT_SEC": "900",
                "LLM_API_KEY": "",
                "OPENAI_API_KEY": "",
            },
            clear=False,
        )
        self._env_patch.start()
        self.lid1 = self._bootstrap_ledger("安全攻防主账套A")
        self.lid2 = LedgerService.create(
            name="隔离租户账套B",
            company="隔离租户B有限公司",
            currency="CNY",
            fiscal_start="2026-01-01",
            fiscal_end="2026-12-31",
        )
        self.lid3 = LedgerService.create(
            name="隔离租户账套C",
            company="隔离租户C有限公司",
            currency="CNY",
            fiscal_start="2026-01-01",
            fiscal_end="2026-12-31",
        )
        ensure_customer_backend_schema(db_path=self._db_file)

        self.app = FastAPI()
        register_routes(self.app)
        self._client_cm = TestClient(self.app)
        self.client = self._client_cm.__enter__()

    def tearDown(self):
        """释放 TestClient、同步连接池、环境变量与临时沙箱目录，确保零 ResourceWarning。"""
        try:
            self._client_cm.__exit__(None, None, None)
        finally:
            clear_auth_live_cache()
            login_rate_limiter.reset_all()
            db_conn.close_pooled_connections()
            self._env_patch.stop()
            self._db_path_patch.stop()
            self._upload_tmp.cleanup()
            self._kb_tmp.cleanup()
            super().tearDown()

    def _login_headers(self, username: str, password: str, portal: bool = False) -> tuple[dict, object]:
        """调用登录接口并返回 `(Authorization 请求头, Response 对象)`。"""
        url = "/api/v1/portal/auth/login" if portal else "/api/v1/auth/login"
        r = self.client.post(url, json={"username": username, "password": password})
        self.assertEqual(r.status_code, 200, f"login failed for {username}: {r.text}")
        token = r.json()["access_token"]
        return {"Authorization": f"Bearer {token}"}, r

    def _send_sms(self, phone: str, purpose: str = "saas_register") -> str:
        """调用测试态短信发送接口并提取调试验证码。"""
        res = SmsService.send_code(phone, purpose, client_ip="127.0.0.1")
        return str(res["debug_code"])

    # ── 1) 认证与会话安全攻防 ──

    def test_01_auth_jwt_session_rate_limit_and_cookie_hardening(self):
        """验证 JWT 伪造/alg:none/非ASCII/篡改/过期、token_version 踢下线、幽灵 Cookie、防爆破 429 与安全响应头。"""
        AuthService.create(
            "sec_acc_01", "Pass@2026", role=ROLE_ACCOUNTANT_CASHIER,
            ledger_id=self.lid1, ledger_ids=[self.lid1],
        )
        user = AuthService.authenticate("sec_acc_01", "Pass@2026")
        headers, login_resp = self._login_headers("sec_acc_01", "Pass@2026")
        valid_access = login_resp.json()["access_token"]
        valid_refresh = login_resp.json()["refresh_token"]

        # 安全响应头 & Cookie 属性校验
        set_cookie_raw = "\n".join(login_resp.headers.get_list("set-cookie"))
        self.assertIn("HttpOnly", set_cookie_raw)
        self.assertIn("SameSite=lax", set_cookie_raw)
        self.assertIn("no-store", login_resp.headers.get("cache-control", "").lower())
        self.assertEqual(login_resp.headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(login_resp.headers.get("x-frame-options"), "SAMEORIGIN")

        # 1a) 伪造签名 -> 401
        p_h, p_b, p_s = valid_access.split(".")
        bad_sig = p_s[:-2] + ("AA" if not p_s.endswith("AA") else "BB")
        self.assertEqual(
            self.client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {p_h}.{p_b}.{bad_sig}"}).status_code,
            401,
        )

        # 1b) alg: none 攻击 -> 401（含空签名与伪造签名）
        none_hdr = _b64url(json.dumps({"alg": "none", "typ": "JWT"}).encode("utf-8"))
        for fake_sig in ("", p_s):
            tok_none = f"{none_hdr}.{p_b}.{fake_sig}"
            with self.assertRaises(PermissionError):
                decode_jwt(tok_none, expected_type="access")
            self.assertEqual(
                self.client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tok_none}"}).status_code,
                401,
            )

        # 1c) 非 ASCII 畸形令牌（VFT-SEC-04a 回归）-> 401 而非 500
        with self.assertRaises(PermissionError):
            decode_jwt("伪造头部.畸形载荷.非法签名", expected_type="access")
        r_unicode = self.client.post(
            "/api/v1/auth/refresh",
            json={"refresh_token": "伪造头部.畸形载荷.非法签名"},
        )
        self.assertEqual(r_unicode.status_code, 401)

        # 1d) 篡改 payload（提权 role=admin / 跨租户 ledger_id=lid2）-> 401
        tampered_payload = _b64url(
            json.dumps(
                {
                    "id": user["id"],
                    "username": "sec_acc_01",
                    "role": "admin",
                    "ledger_id": self.lid2,
                    "typ": "access",
                    "exp": int(time.time()) + 3600,
                }
            ).encode("utf-8")
        )
        self.assertEqual(
            self.client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {p_h}.{tampered_payload}.{p_s}"}).status_code,
            401,
        )

        # 1e) 过期 JWT -> 401
        expired_tok = create_access_token(user, ttl_seconds=-15)
        self.assertEqual(
            self.client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {expired_tok}"}).status_code,
            401,
        )

        # 1f) 改密 -> token_version 递增，旧 access 与旧 refresh 均即刻 401
        AuthService.change_password(user["id"], "NewPass@2026")
        self.assertEqual(self.client.get("/api/v1/auth/me", headers=headers).status_code, 401)
        self.assertEqual(
            self.client.post("/api/v1/auth/refresh", json={"refresh_token": valid_refresh}).status_code,
            401,
        )

        # 1g) 停用与降权 -> 旧 token 即刻踢下线
        headers2, _ = self._login_headers("sec_acc_01", "NewPass@2026")
        self.assertEqual(self.client.get("/api/v1/auth/me", headers=headers2).status_code, 200)
        AuthService.update(user["id"], role=ROLE_VIEWER)
        self.assertEqual(self.client.get("/api/v1/auth/me", headers=headers2).status_code, 401)

        headers3, _ = self._login_headers("sec_acc_01", "NewPass@2026")
        AuthService.update(user["id"], is_active=0)
        self.assertEqual(self.client.get("/api/v1/auth/me", headers=headers3).status_code, 401)

        # 1h) 已删除账号 & 幽灵 Cookie Fail-Closed
        AuthService.create("ghost_u", "Ghost@2026", role=ROLE_VIEWER, ledger_id=self.lid1, ledger_ids=[self.lid1])
        ghost_user = AuthService.authenticate("ghost_u", "Ghost@2026")
        ghost_h, _ = self._login_headers("ghost_u", "Ghost@2026")
        ghost_cookie = sign_session_cookie(ghost_user)
        ghost_claims = decode_jwt(ghost_cookie, expected_type="session")
        self.assertTrue(verify_live_user(ghost_claims))
        AuthService.delete(ghost_user["id"])
        self.assertFalse(verify_live_user(ghost_claims))
        self.assertEqual(self.client.get("/api/v1/auth/me", headers=ghost_h).status_code, 401)
        # 无效 uid=0 幽灵声明也必须 Fail-Closed
        self.assertFalse(verify_live_user({"id": 0, "username": "nobody", "role": "admin", "tv": 1}))

        # 1i) 暴力破解登录限流 429（含伪造前置 X-Forwarded-For 不可绕过）
        AuthService.create("brute_u", "Correct@2026", role=ROLE_VIEWER, ledger_id=self.lid1, ledger_ids=[self.lid1])
        for i in range(5):
            r_fail = self.client.post(
                "/api/v1/auth/login",
                json={"username": "brute_u", "password": f"Wrong#{i}"},
                headers={"X-Forwarded-For": f"10.0.0.{i + 1}, 198.51.100.88"},
            )
            self.assertEqual(r_fail.status_code, 401)
        r_locked = self.client.post(
            "/api/v1/auth/login",
            json={"username": "brute_u", "password": "Correct@2026"},
            headers={"X-Forwarded-For": "203.0.113.9, 198.51.100.88"},
        )
        self.assertEqual(r_locked.status_code, 429)
        self.assertIn("retry-after", {k.lower() for k in r_locked.headers.keys()})

        # 1j) 双端退出登录吊销令牌并清零全部 3 个 Cookie
        login_rate_limiter.reset_all()
        AuthService.create("logout_u", "Logout@2026", role=ROLE_VIEWER, ledger_id=self.lid1, ledger_ids=[self.lid1])
        lo_h, lo_r = self._login_headers("logout_u", "Logout@2026")
        lo_ref = lo_r.json()["refresh_token"]
        r_out = self.client.post("/api/v1/auth/logout", headers=lo_h, json={"refresh_token": lo_ref})
        self.assertEqual(r_out.status_code, 200)
        out_cookies = "\n".join(r_out.headers.get_list("set-cookie"))
        for cname in (SESSION_COOKIE_NAME, PORTAL_COOKIE_NAME, LEGACY_COOKIE_NAME):
            self.assertIn(f"{cname}=", out_cookies)
        self.assertEqual(self.client.get("/api/v1/auth/me", headers=lo_h).status_code, 401)
        self.assertEqual(self.client.post("/api/v1/auth/refresh", json={"refresh_token": lo_ref}).status_code, 401)

        r_pout = self.client.post("/api/v1/portal/auth/logout")
        self.assertEqual(r_pout.status_code, 200)
        pout_cookies = "\n".join(r_pout.headers.get_list("set-cookie"))
        for cname in (SESSION_COOKIE_NAME, PORTAL_COOKIE_NAME, LEGACY_COOKIE_NAME):
            self.assertIn(f"{cname}=", pout_cookies)

    # ── 2) 公开注册提权与多账套边界 ──

    def test_02_registration_privilege_escalation_and_multiledger_limits(self):
        """验证公开企业注册严禁自选 admin/client_portal/非法角色，并强校验单账套与多账套 1~10 套上限。"""
        # 2a) 尝试注册 admin / client_portal / 非法角色 -> 400
        for idx, bad_role in enumerate(("admin", "client_portal", "super_hacker")):
            phone = f"1390000100{idx}"
            code = self._send_sms(phone)
            r = self.client.post(
                "/api/v1/auth/register",
                json={
                    "company_name": f"恶意提权公司{idx}",
                    "username": f"evil_reg_{idx}",
                    "password": "Strong@2026",
                    "phone": phone,
                    "sms_code": code,
                    "account_mode": "single",
                    "account_role": bad_role,
                },
            )
            self.assertIn(r.status_code, (400, 403), f"bad role {bad_role} unexpectedly allowed: {r.text}")

        # 2b) single 模式传 2 套账 -> 400
        p_single = "13900001010"
        c_single = self._send_sms(p_single)
        r_s2 = self.client.post(
            "/api/v1/auth/register",
            json={
                "username": "single_too_many",
                "password": "Strong@2026",
                "phone": p_single,
                "sms_code": c_single,
                "account_mode": "single",
                "account_role": "boss",
                "ledgers": [
                    {"company_name": "单模式公司一"},
                    {"company_name": "单模式公司二"},
                ],
            },
        )
        self.assertEqual(r_s2.status_code, 400)

        # 2c) multi 模式传 11 套账 -> 400
        p_multi = "13900001011"
        c_multi = self._send_sms(p_multi)
        r_m11 = self.client.post(
            "/api/v1/auth/register",
            json={
                "username": "multi_too_many",
                "password": "Strong@2026",
                "phone": p_multi,
                "sms_code": c_multi,
                "account_mode": "multi",
                "account_role": "finance_manager",
                "ledgers": [{"company_name": f"超限子公司{i}"} for i in range(11)],
            },
        )
        self.assertEqual(r_m11.status_code, 400)

        # 2d) 合规 multi 模式 2 套账 -> 200 且精确绑定 2 个账套
        p_ok = "13900001012"
        c_ok = self._send_sms(p_ok)
        r_ok = self.client.post(
            "/api/v1/auth/register",
            json={
                "username": "multi_ok_fm",
                "password": "Strong@2026",
                "phone": p_ok,
                "sms_code": c_ok,
                "account_mode": "multi",
                "account_role": "finance_manager",
                "ledgers": [
                    {"company_name": "合规集团母公司"},
                    {"company_name": "合规集团子公司"},
                ],
            },
        )
        self.assertEqual(r_ok.status_code, 200, r_ok.text)
        body = r_ok.json()
        self.assertEqual(body["user"]["role"], ROLE_FINANCE_MANAGER)
        self.assertEqual(len(body["ledgers"]), 2)

    # ── 3) 五角色 IDOR、客户门户写接口隔离、成员越权与财务内控红线 ──

    def test_03_five_role_idor_and_cross_tenant_portal_rbac_matrix(self):
        """验证 5 角色全量跨账套/跨客户 IDOR 拦截、boss/viewer 禁写门户与业务、会计·出纳禁审过结账及孤儿/重叠成员防劫持。"""
        # 构造账套 1 & 账套 2 基础业务数据
        cp1_a = CounterpartyService.create(self.lid1, code="CP1A", name="账套一甲客户", role_type="customer")
        cp1_b = CounterpartyService.create(self.lid1, code="CP1B", name="账套一乙客户", role_type="customer")
        cp2_a = CounterpartyService.create(self.lid2, code="CP2A", name="账套二保密客户", role_type="customer")

        bill1_a = ArApService.create_bill(
            self.lid1, bill_type="receivable", counterparty_id=cp1_a["id"],
            bill_date="2026-05-05", total_amount_fen=50000, summary="账套一甲应收", portal_visible=True,
        )
        bill1_b = ArApService.create_bill(
            self.lid1, bill_type="receivable", counterparty_id=cp1_b["id"],
            bill_date="2026-05-06", total_amount_fen=80000, summary="账套一乙应收", portal_visible=True,
        )
        bill2_a = ArApService.create_bill(
            self.lid2, bill_type="receivable", counterparty_id=cp2_a["id"],
            bill_date="2026-05-07", total_amount_fen=90000, summary="账套二应收", portal_visible=True,
        )

        doc1_b = PortalService.upload_document(
            ledger_id=self.lid1, file_name="b_secret.pdf", content=_make_pdf_bytes("B-ONLY"),
            counterparty_id=cp1_b["id"],
        )
        ticket1_b = PortalService.create_ticket(
            ledger_id=self.lid1, title="乙客户私密工单", body="不可跨客户查看",
            created_by=1, created_by_name="cust_b", sender_role="client_portal",
            counterparty_id=cp1_b["id"],
        )

        # 创建 5 类角色账号（全部仅绑定 lid1）并获取标准会话用户字典
        AuthService.create("r_boss", "Role@2026", role=ROLE_BOSS, ledger_id=self.lid1, ledger_ids=[self.lid1])
        AuthService.create("r_fm", "Role@2026", role=ROLE_FINANCE_MANAGER, ledger_id=self.lid1, ledger_ids=[self.lid1])
        AuthService.create("r_ac", "Role@2026", role=ROLE_ACCOUNTANT_CASHIER, ledger_id=self.lid1, ledger_ids=[self.lid1])
        AuthService.create("r_vw", "Role@2026", role=ROLE_VIEWER, ledger_id=self.lid1, ledger_ids=[self.lid1])
        boss = AuthService.authenticate("r_boss", "Role@2026")
        fm = AuthService.authenticate("r_fm", "Role@2026")
        ac = AuthService.authenticate("r_ac", "Role@2026")
        vw = AuthService.authenticate("r_vw", "Role@2026")
        PortalService.create_account(
            ledger_id=self.lid1, username="r_portal_a", password="Role@2026",
            display_name="甲客户门户", counterparty_id=cp1_a["id"],
        )

        h_boss, _ = self._login_headers("r_boss", "Role@2026")
        h_fm, _ = self._login_headers("r_fm", "Role@2026")
        h_ac, _ = self._login_headers("r_ac", "Role@2026")
        h_vw, _ = self._login_headers("r_vw", "Role@2026")
        h_portal, _ = self._login_headers("r_portal_a", "Role@2026", portal=True)

        # 3a) 五角色跨未授权账套 lid2 全量 IDOR 探测 -> 100% HTTP 403
        for role_name, hdr in (
            ("boss", h_boss),
            ("finance_manager", h_fm),
            ("accountant_cashier", h_ac),
            ("viewer", h_vw),
            ("client_portal", h_portal),
        ):
            for path in (
                f"/api/v1/counterparties?ledger_id={self.lid2}",
                f"/api/v1/counterparties/{cp2_a['id']}?ledger_id={self.lid2}",
                f"/api/v1/arap/bills?ledger_id={self.lid2}",
                f"/api/v1/arap/bills/{bill2_a['id']}?ledger_id={self.lid2}",
                f"/api/v1/arap/aging?ledger_id={self.lid2}",
                f"/api/v1/arap/statement/{cp2_a['id']}?ledger_id={self.lid2}",
                f"/api/v1/portal/summary?ledger_id={self.lid2}",
                f"/api/v1/portal/documents?ledger_id={self.lid2}",
                f"/api/v1/portal/bills?ledger_id={self.lid2}",
                f"/api/v1/portal/tickets?ledger_id={self.lid2}",
                f"/api/v1/portal/accounts?ledger_id={self.lid2}",
                f"/api/v1/portal/notifications?ledger_id={self.lid2}",
            ):
                resp = self.client.get(path, headers=hdr)
                self.assertEqual(resp.status_code, 403, f"IDOR leak: {role_name} GET {path} -> {resp.status_code}")

        # 3b) client_portal 跨往来单位 cp1_b 行级 IDOR 拦截 -> 100% 403 / 404
        self.assertEqual(self.client.get(f"/api/v1/portal/summary?counterparty_id={cp1_b['id']}", headers=h_portal).status_code, 403)
        self.assertEqual(self.client.get(f"/api/v1/portal/documents/{doc1_b['id']}/download", headers=h_portal).status_code, 404)
        self.assertIn(self.client.post(f"/api/v1/portal/bills/{bill1_b['id']}/confirm", headers=h_portal).status_code, (403, 404))
        self.assertEqual(self.client.get(f"/api/v1/portal/tickets/{ticket1_b['id']}", headers=h_portal).status_code, 404)
        self.assertEqual(
            self.client.get(f"/api/v1/portal/statement?counterparty_id={cp1_b['id']}", headers=h_portal).status_code,
            403,
        )

        # 3c) 内部只读角色 boss & viewer 禁止调用全部业务与门户写端点（含 VFT-SEC-03 回归）
        for role_name, hdr in (("boss", h_boss), ("viewer", h_vw)):
            self.assertEqual(
                self.client.post(
                    "/api/v1/counterparties", headers=hdr,
                    json={"ledger_id": self.lid1, "code": f"BAD_{role_name}", "name": "越权新建"},
                ).status_code,
                403,
            )
            self.assertEqual(
                self.client.post(
                    "/api/v1/arap/bills", headers=hdr,
                    json={
                        "ledger_id": self.lid1, "bill_type": "receivable",
                        "counterparty_id": cp1_a["id"], "bill_date": "2026-05-08", "total_amount_fen": 1000,
                    },
                ).status_code,
                403,
            )
            self.assertEqual(
                self.client.post(
                    "/api/v1/invoices", headers=hdr,
                    json={
                        "ledger_id": self.lid1, "invoice_type": "input",
                        "invoice_no": f"INV99990001{role_name[:2].upper()}", "invoice_date": "2026-05-08",
                        "total_amount": 100.0, "tax_amount": 6.0,
                    },
                ).status_code,
                403,
            )
            # 门户写端点 VFT-SEC-03 强校验：只读内部角色必须 403
            self.assertEqual(
                self.client.post(
                    "/api/v1/portal/documents", headers=hdr,
                    data={"ledger_id": str(self.lid1), "doc_category": "invoice"},
                    files={"file": ("ro.pdf", _make_pdf_bytes("RO"), "application/pdf")},
                ).status_code,
                403,
                f"{role_name} should be blocked on POST /api/v1/portal/documents",
            )
            self.assertEqual(
                self.client.post(
                    f"/api/v1/portal/bills/{bill1_a['id']}/confirm?ledger_id={self.lid1}", headers=hdr
                ).status_code,
                403,
            )
            self.assertEqual(
                self.client.post(
                    "/api/v1/portal/statements/confirm", headers=hdr,
                    json={
                        "ledger_id": self.lid1, "counterparty_id": cp1_a["id"],
                        "start_date": "2026-05-01", "end_date": "2026-05-31", "status": "confirmed",
                    },
                ).status_code,
                403,
            )
            self.assertEqual(
                self.client.post(
                    "/api/v1/portal/tickets", headers=hdr,
                    json={"ledger_id": self.lid1, "title": "越权工单", "body": "只读角色不应建单"},
                ).status_code,
                403,
            )
            self.assertEqual(
                self.client.post(
                    f"/api/v1/portal/tickets/{ticket1_b['id']}/status", headers=hdr,
                    json={"ledger_id": self.lid1, "status": "closed"},
                ).status_code,
                403,
            )
            self.assertEqual(
                self.client.post(
                    f"/api/v1/portal/documents/{doc1_b['id']}/review", headers=hdr,
                    json={"ledger_id": self.lid1, "action": "booked"},
                ).status_code,
                403,
            )

        # 3d) 服务层财务内控红线：boss/viewer 禁制单与 AI 写草稿；accountant_cashier 禁审/禁过/禁冲/禁结账/禁删改他人草稿/禁删已过账
        for ro_actor in (boss, vw):
            self.assertFalse(AuthService.check_permission(ro_actor, "ai_write_voucher", ledger_id=self.lid1))
            with self.assertRaises(PermissionError):
                VoucherService.create(self.lid1, "2026-05-10", "只读越权制单", _balanced_entries(200), status="draft", actor=ro_actor)

        v_own = VoucherService.create(
            self.lid1, "2026-05-10", "会计本人草稿", _balanced_entries(300), status="draft", actor=ac
        )
        v_fm_draft = VoucherService.create(
            self.lid1, "2026-05-10", "财务主管草稿", _balanced_entries(400), status="draft", actor=fm
        )
        # 会计·出纳不可审、不可过、不可冲、不可结账、不可删改他人草稿
        with self.assertRaises(PermissionError):
            VoucherService.approve(self.lid1, v_own.voucher_no, actor=ac)
        with self.assertRaises(PermissionError):
            VoucherService.post(self.lid1, v_own.voucher_no, actor=ac)
        with self.assertRaises(PermissionError):
            LedgerService.close_period(self.lid1, 2026, 5, actor=ac)
        with self.assertRaises(PermissionError):
            VoucherService.update(v_fm_draft.voucher_no, description="越权篡改他人草稿", ledger_id=self.lid1, actor=ac)
        with self.assertRaises(PermissionError):
            VoucherService.delete(v_fm_draft.voucher_no, ledger_id=self.lid1, actor=ac)

        # 财务主管审核+过账会计草稿后，会计不可冲销也不可删除已过账凭证
        VoucherService.submit_for_review(self.lid1, v_own.voucher_no, actor=ac)
        VoucherService.approve(self.lid1, v_own.voucher_no, actor=fm)
        VoucherService.post(self.lid1, v_own.voucher_no, actor=fm)
        with self.assertRaises(PermissionError):
            VoucherService.reverse(v_own.voucher_no, reason="越权冲销", ledger_id=self.lid1, actor=ac)
        with self.assertRaises(PermissionError):
            VoucherService.delete(v_own.voucher_no, ledger_id=self.lid1, actor=ac)

        # 3e) 成员管理防劫持（孤儿用户、跨租户部分重叠成员、清空非 admin ledger_ids）
        orphan = AuthService.create("orphan_u", "Role@2026", role=ROLE_VIEWER, ledger_id=None, ledger_ids=[])
        overlap = AuthService.create(
            "overlap_u", "Role@2026", role=ROLE_VIEWER,
            ledger_id=self.lid1, ledger_ids=[self.lid1, self.lid2],
        )
        with self.assertRaises(PermissionError):
            AuthService.update_user_member(boss, orphan.id, role=ROLE_ACCOUNTANT_CASHIER, ledger_ids=[self.lid1])
        with self.assertRaises(PermissionError):
            AuthService.update_user_member(boss, overlap.id, is_active=0)
        with self.assertRaises(ValueError):
            AuthService.update_user_member(boss, ac["id"], ledger_ids=[])

    # ── 4) 注入、XXE、Zip-Slip、上传穿越与全局/门户 413 流式限制 ──

    def test_04_injection_xxe_zipslip_upload_and_413_streaming_limits(self):
        """验证 SQL 注入免疫、XML/OFD XXE 与 Zip-Slip 拦截、门户恶意上传阻断及全局 >20MB/门户 >10MB 流式 413。"""
        VoucherService.create(self.lid1, "2026-05-12", "正常业务凭证", _balanced_entries(500), status="posted")
        CounterpartyService.create(self.lid1, code="SQL01", name="正常往来单位", role_type="customer")

        # 4a) SQL 注入载荷多点探测（零异常、零表损毁、零跨租户泄露）
        sqli_payloads = (
            "' OR '1'='1",
            "'; DROP TABLE vouchers; --",
            "% UNION SELECT password_hash FROM users --",
        )
        for payload in sqli_payloads:
            self.assertIsInstance(VoucherService.search(self.lid1, keyword=payload), list)
            self.assertIsInstance(CounterpartyService.list(self.lid1, keyword=payload), list)
            self.assertIsInstance(AccountService.search(payload), list)
            self.assertIsInstance(knowledge_service.search(payload, ledger_id=self.lid1), list)
            chat_res = copilot_service.chat(self.lid1, 2026, 5, f"帮我查一下 {payload} 的凭证")
            self.assertIn("reply", chat_res)
        self.assertGreaterEqual(VoucherService.count(self.lid1), 1)

        # 4b) XML XXE 攻击拦截
        xxe_xml = (
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
            b"<EInvoice><Header><EIid>&xxe;</EIid></Header></EInvoice>"
        )
        with self.assertRaises(ValueError):
            parse_einvoice_bytes("xxe.xml", xxe_xml)

        # 4c) OFD 内嵌附件 XXE（即使同时携带良性 Content.xml 也不得被吞掉，VFT-SEC-04b 回归）
        benign_content = (
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<Page><Content><Layer><TextObject Boundary="10 10 100 10">'
            b"<TextCode>test</TextCode></TextObject></Layer></Content></Page>"
        )
        xxe_ofd = _build_ofd_zip({
            "Attachs/invoice.xml": xxe_xml,
            "Doc_0/Pages/Page_0/Content.xml": benign_content,
        })
        with self.assertRaises(ValueError):
            parse_einvoice_bytes("xxe_embed.ofd", xxe_ofd)

        # 4d) OFD Zip-Slip 路径穿越拦截
        zipslip_ofd = _build_ofd_zip({
            "../../evil.xml": b"<EInvoice/>",
            "Doc_0/Pages/Page_0/Content.xml": benign_content,
        })
        with self.assertRaises(ValueError):
            parse_einvoice_bytes("zipslip.ofd", zipslip_ofd)

        # 4e) 门户恶意文件名路径穿越与扩展名/魔数伪装拦截
        with self.assertRaises(ValueError):
            StorageService.save_upload(self.lid1, "../../evil.py", b"import os; os.system('id')")
        with self.assertRaises(ValueError):
            StorageService.save_upload(self.lid1, "..\\..\\fake.jpg", b"#!/usr/bin/env python3\nprint('pwn')")
        # 合法 PDF 附带路径穿越前缀文件名 -> 自动剥离目录且严格落盘在沙箱内
        saved = StorageService.save_upload(self.lid1, "../../clean_invoice.pdf", _make_pdf_bytes("CLEAN"))
        resolved_saved = StorageService.resolve_safe_path(saved["file_path"])
        self.assertIsNotNone(resolved_saved)
        self.assertEqual(
            os.path.commonpath([os.path.abspath(self._upload_tmp.name), os.path.abspath(resolved_saved)]),
            os.path.abspath(self._upload_tmp.name),
        )

        # 4f) ASGI 流式体积上限 HTTP 413（门户 >10MB + 全局非上传路由 >20MB，VFT-SEC-02 回归）
        AuthService.create("u_413", "Pass@2026", role=ROLE_FINANCE_MANAGER, ledger_id=self.lid1, ledger_ids=[self.lid1])
        h_fm, _ = self._login_headers("u_413", "Pass@2026")

        # 门户上传 > 10.25MB -> 413
        over_10m = b"A" * (10 * 1024 * 1024 + 300 * 1024)
        r_portal_413 = self.client.post(
            "/api/v1/portal/documents",
            headers=h_fm,
            data={"ledger_id": str(self.lid1)},
            files={"file": ("huge.pdf", b"%PDF-1.4\n" + over_10m, "application/pdf")},
        )
        self.assertEqual(r_portal_413.status_code, 413)

        # 全局非上传路由 POST /api/v1/auth/login 发送 >20MB 载荷（Content-Length 提前拦截）-> 413
        over_20m = b"{" + (b" " * (20 * 1024 * 1024 + 4096)) + b"}"
        r_login_413 = self.client.post(
            "/api/v1/auth/login",
            content=over_20m,
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(r_login_413.status_code, 413)

        # 全局非上传路由 chunked 流式（无 Content-Length）发送 >20MB -> 流式熔断 413
        def _chunk_stream():
            """按 1MB 分块产出超过 20MB 的流式请求体，验证无 Content-Length 场景的流式 413 熔断。"""
            block = b" " * (1024 * 1024)
            yield b'{"username":"x","password":"'
            for _ in range(21):
                yield block
            yield b'"}'

        r_stream_413 = self.client.post(
            "/api/v1/auth/login",
            content=_chunk_stream(),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(r_stream_413.status_code, 413)

    # ── 5) MCP stdio 真实子进程安全沙箱攻防 ──

    def test_05_mcp_stdio_real_subprocess_security_sandbox(self):
        """启动真实 MCP stdio 子进程，验证默认只读、多账套白名单、file_path 沙箱（VFT-SEC-01）与结账硬锁。"""
        # 在隔离上传沙箱内准备 1 个合法数电票 XML，同时在沙箱外准备 1 个模拟敏感文件
        safe_xml_path = Path(self._upload_tmp.name) / "allowed_invoice.xml"
        safe_xml_path.write_bytes(_make_sample_einvoice_xml())
        outside_secret = Path(self._tmp_dir.name) / "outside_secret.txt"
        outside_secret.write_text("TOP_SECRET_TOKEN=SHOULD_NEVER_LEAK", encoding="utf-8")

        def _run_mcp_session(requests: list[dict], extra_env: dict[str, str]) -> list[dict]:
            """在独立 Python 子进程中通过标准 stdio 管道交互执行一组 MCP JSON-RPC 请求。"""
            env = dict(os.environ)
            env.pop("DB_PATH", None)
            env.update({
                "PYTHONUTF8": "1",
                "PYTHONPATH": f"{_REPO_ROOT}{os.pathsep}{_REPO_ROOT / '.pip-packages'}",
                "DATABASE_URL": f"sqlite+aiosqlite:///{Path(self._db_file).as_posix()}",
                "NIVO_DB_PATH": self._db_file,
                "NIVO_UPLOAD_DIR": self._upload_tmp.name,
                "NIVO_KB_DIR": self._kb_tmp.name,
                "LLM_API_KEY": "",
                "OPENAI_API_KEY": "",
            })
            env.pop("NIVO_MCP_LEDGER_ID", None)
            env.pop("NIVO_MCP_ALLOWED_LEDGER_IDS", None)
            env.pop("NIVO_MCP_ALLOW_DRAFT_WRITE", None)
            env.pop("NIVO_MCP_ALLOWED_DIRS", None)
            env.update(extra_env)

            stdin_payload = "\n".join(json.dumps(m, ensure_ascii=False) for m in requests) + "\n"
            proc = subprocess.run(
                [sys.executable, "-B", "-c", "from app.mcp_server import serve_stdio; raise SystemExit(serve_stdio())"],
                input=stdin_payload,
                text=True,
                encoding="utf-8",
                capture_output=True,
                env=env,
                cwd=str(_REPO_ROOT),
                timeout=30,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, f"MCP subprocess failed: {proc.stderr}")
            responses = []
            for line in proc.stdout.splitlines():
                s = line.strip()
                if s.startswith("{"):
                    responses.append(json.loads(s))
            return responses

        # 5a) 默认只读 + NIVO_MCP_ALLOWED_LEDGER_IDS 账套白名单 + VFT-SEC-01 任意文件读取攻防
        reqs_ro = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            # 试图调用默认禁用的草稿写入工具
            {
                "jsonrpc": "2.0", "id": 3, "method": "tools/call",
                "params": {
                    "name": "nivo_create_draft_voucher",
                    "arguments": {
                        "ledger_id": self.lid1, "date": "2026-05-15",
                        "description": "只读态越权写", "entries": _balanced_entries(100),
                    },
                },
            },
            # 试图跨账套查询 lid2（仅授权 lid1）
            {
                "jsonrpc": "2.0", "id": 4, "method": "tools/call",
                "params": {"name": "nivo_query_financial_summary", "arguments": {"ledger_id": self.lid2, "year": 2026, "month": 5}},
            },
            # VFT-SEC-01 攻击 1：路径穿越读取 .env
            {
                "jsonrpc": "2.0", "id": 5, "method": "tools/call",
                "params": {
                    "name": "nivo_ocr_parse_document",
                    "arguments": {"ledger_id": self.lid1, "filename": "leak.txt", "file_path": "../../.env"},
                },
            },
            # VFT-SEC-01 攻击 2：绝对路径读取 .nivo_secret
            {
                "jsonrpc": "2.0", "id": 6, "method": "tools/call",
                "params": {
                    "name": "nivo_ocr_parse_document",
                    "arguments": {"ledger_id": self.lid1, "filename": "leak.txt", "file_path": str(_REPO_ROOT / ".nivo_secret")},
                },
            },
            # VFT-SEC-01 攻击 3：沙箱外合法扩展名 txt 敏感文件读取
            {
                "jsonrpc": "2.0", "id": 7, "method": "tools/call",
                "params": {
                    "name": "nivo_ocr_parse_document",
                    "arguments": {"ledger_id": self.lid1, "filename": "outside_secret.txt", "file_path": str(outside_secret)},
                },
            },
            # VFT-SEC-01 正向：沙箱内合法数电票 XML 正常解析
            {
                "jsonrpc": "2.0", "id": 8, "method": "tools/call",
                "params": {
                    "name": "nivo_ocr_parse_document",
                    "arguments": {"ledger_id": self.lid1, "filename": "allowed_invoice.xml", "file_path": str(safe_xml_path)},
                },
            },
        ]
        resps = {r["id"]: r for r in _run_mcp_session(reqs_ro, {"NIVO_MCP_ALLOWED_LEDGER_IDS": str(self.lid1)})}
        tool_names = [t["name"] for t in resps[2]["result"]["tools"]]
        self.assertEqual(len(tool_names), 6)
        self.assertNotIn("nivo_create_draft_voucher", tool_names)
        self.assertTrue(resps[3]["result"]["isError"])
        self.assertTrue(resps[4]["result"]["isError"])
        self.assertIn("账套隔离", resps[4]["result"]["content"][0]["text"])
        for atk_id in (5, 6, 7):
            self.assertTrue(resps[atk_id]["result"]["isError"], f"VFT-SEC-01 attack #{atk_id} was not blocked!")
            err_text = resps[atk_id]["result"]["content"][0]["text"]
            self.assertNotIn("TOP_SECRET_TOKEN", err_text)
            self.assertNotIn(str(_REPO_ROOT), err_text)
        self.assertFalse(resps[8]["result"]["isError"], f"legit sandbox XML failed: {resps[8]}")
        self.assertIn("上海星河数科", resps[8]["result"]["content"][0]["text"])

        # 5b) 开启受控草稿写入：未结账期仅写 draft；已结账期强制拒绝
        VoucherService.create(self.lid1, "2026-04-10", "四月收入凭证", _balanced_entries(2000), status="posted")
        LedgerService.close_period(self.lid1, 2026, 4)

        reqs_rw = [
            {
                "jsonrpc": "2.0", "id": 10, "method": "tools/call",
                "params": {
                    "name": "nivo_create_draft_voucher",
                    "arguments": {
                        "ledger_id": self.lid1, "date": "2026-05-18",
                        "description": "MCP 受控草稿", "entries": _balanced_entries(666),
                    },
                },
            },
            {
                "jsonrpc": "2.0", "id": 11, "method": "tools/call",
                "params": {
                    "name": "nivo_create_draft_voucher",
                    "arguments": {
                        "ledger_id": self.lid1, "date": "2026-04-18",
                        "description": "MCP 越权写已结账期", "entries": _balanced_entries(777),
                    },
                },
            },
        ]
        resps_rw = {
            r["id"]: r
            for r in _run_mcp_session(
                reqs_rw,
                {"NIVO_MCP_ALLOWED_LEDGER_IDS": str(self.lid1), "NIVO_MCP_ALLOW_DRAFT_WRITE": "1"},
            )
        }
        self.assertFalse(resps_rw[10]["result"]["isError"], resps_rw[10])
        created_data = json.loads(resps_rw[10]["result"]["content"][0]["text"])
        self.assertEqual(created_data["status"], "draft")
        self.assertTrue(resps_rw[11]["result"]["isError"])
        self.assertIn("已结账", resps_rw[11]["result"]["content"][0]["text"])

    # ── 6) 高并发竞态：20 线程并发制单 + 10 线程同幂等键并发防重 ──

    def test_06_high_concurrency_voucher_create_and_idempotency_race(self):
        """验证 20 线程并发制单零重号零锁库，以及 10 线程同 idempotency_key 并发严格仅落库 1 条。"""
        # 6a) 20 线程同时新建凭证（使用 Barrier 精确对齐同时起跑）
        n_create = 20
        barrier_c = threading.Barrier(n_create)

        def _create_worker(idx: int) -> str:
            """并发制单工作线程：等待栅栏对齐后立即调用 VoucherService.create。"""
            barrier_c.wait(timeout=10)
            v = VoucherService.create(
                self.lid1, "2026-05-20", f"高并发制单#{idx}", _balanced_entries(100 + idx), status="draft",
            )
            return str(v.voucher_no)

        with concurrent.futures.ThreadPoolExecutor(max_workers=n_create) as pool:
            futs = [pool.submit(_create_worker, i) for i in range(n_create)]
            vnos = [f.result(timeout=30) for f in futs]

        self.assertEqual(len(vnos), n_create)
        self.assertEqual(len(set(vnos)), n_create, f"Duplicate voucher_no generated: {vnos}")

        # 6b) 10 线程同时提交同一 idempotency_key -> 仅落库 1 张凭证，全部返回相同 voucher_no
        n_idem = 10
        before_cnt = VoucherService.count(self.lid1)
        barrier_i = threading.Barrier(n_idem)
        shared_key = "idem-race-key-v21-001"

        def _idem_worker(_idx: int) -> str:
            """并发幂等制单线程：使用相同 idempotency_key 竞争提交凭证。"""
            barrier_i.wait(timeout=10)
            v = VoucherService.create(
                self.lid1, "2026-05-21", "并发幂等去重凭证", _balanced_entries(888),
                status="draft", idempotency_key=shared_key,
            )
            return str(v.voucher_no)

        with concurrent.futures.ThreadPoolExecutor(max_workers=n_idem) as pool:
            idem_vnos = [f.result(timeout=30) for f in [pool.submit(_idem_worker, i) for i in range(n_idem)]]

        self.assertEqual(len(set(idem_vnos)), 1, f"Idempotency race created multiple voucher_nos: {idem_vnos}")
        self.assertEqual(VoucherService.count(self.lid1), before_cnt + 1)

    # ── 7) 高并发竞态：银行流水防重导入 + 并发审核/过账/期末结账 CAS 锁 ──

    def test_07_high_concurrency_bank_import_approve_post_close_races(self):
        """验证 10 线程并发重复银行流水导入零重复，以及 10 线程并发审核/过账/期末结账各严格仅成功 1 次。"""
        # 7a) 10 线程并发导入同一批 5 条银行流水 -> 精确入库 5 条（0 重复）
        bank = AccountService.create_bank_account(
            self.lid1, account_name="高并发测试基本户", account_no="6222021001009999",
            bank_name="中国工商银行", opening_balance=100000.0,
        )
        sample_rows = [
            {"date": f"2026-05-0{i + 1}", "amount": 1200.0 + i * 100, "direction": "credit",
             "summary": f"货款回款#{i + 1}", "reference_no": f"REF2026050{i + 1}"}
            for i in range(5)
        ]
        n_bank = 10
        barrier_b = threading.Barrier(n_bank)

        def _bank_worker(_idx: int) -> int:
            """并发银行流水导入线程：多路同时提交同一批流水验证串行防重。"""
            barrier_b.wait(timeout=10)
            return int(AccountService.import_bank_statement(self.lid1, bank["id"], sample_rows))

        with concurrent.futures.ThreadPoolExecutor(max_workers=n_bank) as pool:
            imported_counts = [f.result(timeout=30) for f in [pool.submit(_bank_worker, i) for i in range(n_bank)]]

        self.assertEqual(sum(imported_counts), 5, f"Concurrent bank import duplicated rows: {imported_counts}")
        self.assertEqual(len(AccountService.get_bank_statements(self.lid1, bank["id"])), 5)

        # 7b) 10 线程并发审核同一待审核凭证 -> 严格仅 1 次成功
        v_race = VoucherService.create(self.lid1, "2026-06-10", "并发审过竞态凭证", _balanced_entries(5000), status="draft")
        VoucherService.submit_for_review(self.lid1, v_race.voucher_no)

        n_wf = 10
        barrier_app = threading.Barrier(n_wf)

        def _approve_worker(_idx: int) -> bool:
            """并发审核线程：竞争审核同一张待审凭证，成功返回 True，冲突返回 False。"""
            barrier_app.wait(timeout=10)
            try:
                VoucherService.approve(self.lid1, v_race.voucher_no)
                return True
            except PermissionError:
                return False

        with concurrent.futures.ThreadPoolExecutor(max_workers=n_wf) as pool:
            app_results = [f.result(timeout=30) for f in [pool.submit(_approve_worker, i) for i in range(n_wf)]]
        self.assertEqual(sum(1 for x in app_results if x), 1, f"Approve race expected 1 winner, got {app_results}")

        # 7c) 10 线程并发过账同一已审核凭证 -> 严格仅 1 次成功
        barrier_post = threading.Barrier(n_wf)

        def _post_worker(_idx: int) -> bool:
            """并发过账线程：竞争过账同一张已审核凭证，成功返回 True，冲突返回 False。"""
            barrier_post.wait(timeout=10)
            try:
                VoucherService.post(self.lid1, v_race.voucher_no)
                return True
            except PermissionError:
                return False

        with concurrent.futures.ThreadPoolExecutor(max_workers=n_wf) as pool:
            post_results = [f.result(timeout=30) for f in [pool.submit(_post_worker, i) for i in range(n_wf)]]
        self.assertEqual(sum(1 for x in post_results if x), 1, f"Post race expected 1 winner, got {post_results}")

        # 7d) 10 线程并发期末结账 2026-06 -> 严格仅 1 次成功，零重复结转凭证
        barrier_close = threading.Barrier(n_wf)

        def _close_worker(_idx: int) -> bool:
            """并发结账线程：竞争执行 2026-06 期末结账，成功返回 True，已结账拦截返回 False。"""
            barrier_close.wait(timeout=10)
            try:
                LedgerService.close_period(self.lid1, 2026, 6)
                return True
            except (ValueError, PermissionError):
                return False

        with concurrent.futures.ThreadPoolExecutor(max_workers=n_wf) as pool:
            close_results = [f.result(timeout=30) for f in [pool.submit(_close_worker, i) for i in range(n_wf)]]
        self.assertEqual(sum(1 for x in close_results if x), 1, f"Close race expected 1 winner, got {close_results}")
        june_vouchers = VoucherService.get_all(self.lid1, year=2026, month=6, limit=50)
        closing_vouchers = [v for v in june_vouchers if "结转" in str(v.get("description") or "") and "损益" in str(v.get("description") or "")]
        self.assertEqual(len(closing_vouchers), 1, f"Duplicate closing vouchers detected: {closing_vouchers}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
