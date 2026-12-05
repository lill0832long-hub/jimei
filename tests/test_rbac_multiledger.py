"""Nivo V2.1 完整分层权限体系与多账套 `user_ledgers` 专项回归测试套件。

全程运行于独立 `%TEMP%` SQLite 隔离库（零触碰 `finance_v2.db`），严格通过 `-W error::ResourceWarning` 门禁，
全面覆盖：
1. 4 层角色体系（`admin`/`boss`/`tenant_admin`/`finance_manager`/`accountant_cashier`/`accountant`/`viewer`/`reviewer`/`poster`/`client_portal`）细粒度权限矩阵；
2. 多账套 `user_ledgers` 强隔离、单账号多账套差异化 `role_in_ledger` 生效角色及存量 `users.ledger_id` 幂等回填；
3. 灵活单/多账套 + 白名单角色企业自助注册（含 `admin`/`client_portal` 提权 403 拦截与 1-10 套原子建账）；
4. 老板名下新建账套（`multi` 允许、`single` 拦截）、团队成员多账套授权管理与改密/停用/降权 `token_version` 即刻踢下线；
5. 内控红线（制单≠审核）、老板开关「小微单人自审模式」及会计·出纳本人草稿归属守卫；
6. AI 副驾驶只读经营参谋模式保护（`boss`/`viewer` 禁存草稿凭证且屏蔽写卡，保留全部分析/风险体检）；
7. REST API v1 多账套合法跨套访问、跨未授权账套 403 与 `boss`/`viewer` 写接口 403 拦截。
"""
from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import database.connection as db_conn
from app.models.schema_upgrade import ensure_customer_backend_schema
from app.routes import register_routes
from app.security import (
    clear_auth_live_cache,
    login_rate_limiter,
    sign_session_cookie,
    verify_live_user,
    verify_session_cookie,
)
from app.services import (
    AuthService,
    LedgerService,
    VoucherService,
)
from app.services.ai_copilot_service import copilot_service
from app.services.auth_service import (
    ROLE_ACCOUNTANT,
    ROLE_ACCOUNTANT_CASHIER,
    ROLE_ADMIN,
    ROLE_BOSS,
    ROLE_CLIENT_PORTAL,
    ROLE_FINANCE_MANAGER,
    ROLE_LABELS,
    ROLE_POSTER,
    ROLE_REVIEWER,
    ROLE_TENANT_ADMIN,
    ROLE_VIEWER,
)
from app.services.sms_service import SmsService
from tests.test_cross_form_burnin import IsolatedBurnInTestCase


def _balanced_entries(amount: float = 1000.0, summary: str = "权限测试分录") -> list[dict]:
    """构造一组标准平衡借贷分录供权限与制单审核测试使用。"""
    return [
        {"account_code": "1002", "account_name": "银行存款", "debit": amount, "credit": 0.0, "summary": summary},
        {"account_code": "6001", "account_name": "主营业务收入", "debit": 0.0, "credit": amount, "summary": summary},
    ]


class RbacMultiLedgerTests(IsolatedBurnInTestCase):
    """覆盖多层 RBAC、多账套 `user_ledgers`、灵活注册、制单≠审核、AI 只读与 REST 403 守卫的集成回归测试。"""

    def setUp(self):
        """初始化隔离 SQLite 库、三套测试账套与免外部密钥测试环境。"""
        super().setUp()
        clear_auth_live_cache()
        login_rate_limiter.reset_all()
        self._db_file = os.path.join(self._tmp_dir.name, "burnin.db")
        self._db_path_patch = patch.object(db_conn, "DB_PATH", self._db_file)
        self._db_path_patch.start()
        self._upload_tmp = tempfile.TemporaryDirectory(prefix="nivo_rbac_uploads_")
        self._env_patch = patch.dict(
            os.environ,
            {
                "NIVO_DB_PATH": self._db_file,
                "NIVO_UPLOAD_DIR": self._upload_tmp.name,
                "NIVO_ALLOW_PUBLIC_SAAS_REGISTER": "true",
                "NIVO_SMS_PROVIDER": "mock",
                "NIVO_SMS_RETURN_DEBUG_CODE": "true",
                "LLM_API_KEY": "",
                "OPENAI_API_KEY": "",
            },
            clear=False,
        )
        self._env_patch.start()
        self.lid1 = self._bootstrap_ledger("集团总公司账套")
        self.lid2 = LedgerService.create(
            name="华东子公司账套", company="华东子公司", currency="CNY",
            fiscal_start="2026-01-01", fiscal_end="2026-12-31",
        )
        self.lid3 = LedgerService.create(
            name="外部隔离客户账套", company="外部隔离客户", currency="CNY",
            fiscal_start="2026-01-01", fiscal_end="2026-12-31",
        )

    def tearDown(self):
        """清理隔离临时目录、连接池、限流器、认证缓存与隔离数据库。"""
        try:
            db_conn.close_pooled_connections()
            clear_auth_live_cache()
            login_rate_limiter.reset_all()
            self._env_patch.stop()
            self._upload_tmp.cleanup()
            self._db_path_patch.stop()
        finally:
            super().tearDown()

    def _login_headers(self, client: TestClient, username: str, password: str) -> dict[str, str]:
        """辅助通过 REST 登录并组装 Bearer 鉴权请求头。"""
        r = client.post("/api/v1/auth/login", json={"username": username, "password": password})
        self.assertEqual(r.status_code, 200, r.text)
        tok = r.json()["access_token"]
        return {"Authorization": f"Bearer {tok}"}

    def test_01_four_tier_role_permission_matrix(self):
        """验证 L0-L3 全部角色的细粒度权限矩阵边界与中文角色标签。"""
        for rk in (
            ROLE_ADMIN, ROLE_BOSS, ROLE_TENANT_ADMIN, ROLE_FINANCE_MANAGER,
            ROLE_ACCOUNTANT_CASHIER, ROLE_ACCOUNTANT, ROLE_REVIEWER, ROLE_POSTER,
            ROLE_VIEWER, ROLE_CLIENT_PORTAL,
        ):
            self.assertIn(rk, ROLE_LABELS)

        boss = {"id": 0, "role": ROLE_BOSS, "ledger_id": self.lid1}
        fm = {"id": 0, "role": ROLE_FINANCE_MANAGER, "ledger_id": self.lid1}
        ac = {"id": 0, "role": ROLE_ACCOUNTANT_CASHIER, "ledger_id": self.lid1}
        acc_legacy = {"id": 0, "role": ROLE_ACCOUNTANT, "ledger_id": self.lid1}
        viewer = {"id": 0, "role": ROLE_VIEWER, "ledger_id": self.lid1}
        tadmin = {"id": 0, "role": ROLE_TENANT_ADMIN, "ledger_id": self.lid1}
        admin = {"id": 0, "role": ROLE_ADMIN, "ledger_id": None}

        # 老板：经营只读+导出+必看审计+管人+自审开关+名下多账套；严禁做账审过结账
        for p in ("view_reports", "view_arap", "export_data", "ai_chat", "view_audit_log", "manage_users", "manage_settings", "manage_self_approval", "manage_own_ledgers"):
            self.assertTrue(AuthService.check_permission(boss, p), f"boss 应具备 {p}")
        for p in ("create_voucher", "edit_voucher", "delete_voucher", "approve_voucher", "post_voucher", "reverse_voucher", "manage_period", "close_period", "ai_write_voucher", "manage_invoice", "manage_arap", "manage_counterparty", "manage_ledger", "backup_restore"):
            self.assertFalse(AuthService.check_permission(boss, p), f"boss 禁止具备 {p}")

        # 财务主管：全盘做账+审过红冲+结账+AI规则+审计日志；禁止管成员/全局备份
        for p in ("create_voucher", "approve_voucher", "reject_voucher", "post_voucher", "reverse_voucher", "manage_period", "close_period", "manage_invoice", "manage_bank_account", "manage_ai_rules", "view_audit_log", "manage_settings", "review_portal", "ai_write_voucher"):
            self.assertTrue(AuthService.check_permission(fm, p), f"finance_manager 应具备 {p}")
        for p in ("manage_users", "manage_self_approval", "manage_ledger", "manage_global_accounts", "backup_restore"):
            self.assertFalse(AuthService.check_permission(fm, p), f"finance_manager 禁止具备 {p}")

        # 会计·出纳一体与旧 accountant 同权：制单/发票/银行流水对账/往来/固资/税务/AI写草稿；严禁审过/结账/系统设置/审计日志/管人
        for actor in (ac, acc_legacy):
            for p in ("create_voucher", "edit_voucher", "delete_voucher", "submit_review", "manage_invoice", "manage_bank_account", "manage_cash_flow", "manage_counterparty", "manage_arap", "manage_fixed_asset", "manage_tax", "ai_write_voucher", "view_reports", "export_data"):
                self.assertTrue(AuthService.check_permission(actor, p), f"{actor['role']} 应具备 {p}")
            for p in ("approve_voucher", "reject_voucher", "post_voucher", "reverse_voucher", "manage_period", "close_period", "manage_users", "manage_settings", "view_audit_log", "manage_ai_rules", "manage_self_approval", "manage_own_ledgers"):
                self.assertFalse(AuthService.check_permission(actor, p), f"{actor['role']} 禁止具备 {p}")

        # 只读顾问：仅看报表/导出/AI 只读问答
        for p in ("view_reports", "view_arap", "export_data", "ai_chat"):
            self.assertTrue(AuthService.check_permission(viewer, p))
        for p in ("create_voucher", "ai_write_voucher", "view_audit_log", "manage_settings", "manage_users"):
            self.assertFalse(AuthService.check_permission(viewer, p))

        # 全能企业主兼容老板+财务主管，严禁平台超级权限；admin 全通
        self.assertTrue(AuthService.check_permission(tadmin, "approve_voucher"))
        self.assertTrue(AuthService.check_permission(tadmin, "manage_users"))
        self.assertFalse(AuthService.check_permission(tadmin, "manage_ledger"))
        self.assertFalse(AuthService.check_permission(tadmin, "backup_restore"))
        self.assertTrue(AuthService.check_permission(admin, "backup_restore"))

    def test_02_multi_ledger_bindings_per_ledger_roles_and_backfill(self):
        """验证 `user_ledgers` 多账套强隔离、跨账套差异角色及存量 `users.ledger_id` 幂等回填。"""
        admin = AuthService.create("rbac_admin", "Admin@2026", role=ROLE_ADMIN)
        admin_dict = AuthService.get_by_id(admin.id)

        # 新建绑定 lid1 & lid2 的多账套用户，且在 lid1 为财务主管、在 lid2 为只读顾问
        u = AuthService.create(
            "rbac_dual_role",
            "DualRole@2026",
            role=ROLE_FINANCE_MANAGER,
            account_mode="multi",
            ledger_bindings=[
                {"ledger_id": self.lid1, "role_in_ledger": ROLE_FINANCE_MANAGER, "is_default": True},
                {"ledger_id": self.lid2, "role_in_ledger": ROLE_VIEWER, "is_default": False},
            ],
        )
        u_dict = AuthService.get_by_id(u.id)
        self.assertEqual(u_dict["account_mode"], "multi")
        self.assertEqual(u_dict["authorized_ledger_ids"], [self.lid1, self.lid2])
        self.assertTrue(AuthService.can_access_ledger(u_dict, self.lid1))
        self.assertTrue(AuthService.can_access_ledger(u_dict, self.lid2))
        self.assertFalse(AuthService.can_access_ledger(u_dict, self.lid3))

        # 同账号在不同账套按 role_in_ledger 精准鉴权
        self.assertEqual(AuthService.get_effective_role(u_dict, self.lid1), ROLE_FINANCE_MANAGER)
        self.assertEqual(AuthService.get_effective_role(u_dict, self.lid2), ROLE_VIEWER)
        self.assertTrue(AuthService.check_permission(u_dict, "approve_voucher", ledger_id=self.lid1))
        self.assertFalse(AuthService.check_permission(u_dict, "approve_voucher", ledger_id=self.lid2))
        self.assertFalse(AuthService.check_permission(u_dict, "create_voucher", ledger_id=self.lid2))
        self.assertTrue(AuthService.check_permission(u_dict, "view_reports", ledger_id=self.lid2))

        # 解绑全部账套后旧字典也不能越权访问
        AuthService.set_user_ledgers(admin_dict, u.id, [])
        self.assertEqual(AuthService.get_authorized_ledger_ids(u_dict), [])
        self.assertFalse(AuthService.can_access_ledger(u_dict, self.lid1))

        # 验证幂等结构升级（不重复、不报错）
        mig = ensure_customer_backend_schema(self._db_file)
        self.assertIsInstance(mig, dict)

    def test_03_flexible_single_and_multi_saas_register_and_anti_escalation(self):
        """验证灵活单/多账套及身份自注册：向后兼容老载荷、多账套原子建账并强拦 admin/client_portal 提权。"""
        fa = FastAPI()
        register_routes(fa)
        with TestClient(fa) as client:
            # 1) 旧版载荷完全向后兼容 -> single + tenant_admin
            c1 = SmsService.send_code("13800140001", "saas_register")["debug_code"]
            r_legacy = client.post(
                "/api/v1/auth/register",
                json={
                    "company_name": "老版本兼容科技",
                    "username": "reg_legacy_ta",
                    "password": "RegPass@2026",
                    "phone": "13800140001",
                    "sms_code": c1,
                },
            )
            self.assertEqual(r_legacy.status_code, 200, r_legacy.text)
            b1 = r_legacy.json()
            self.assertEqual(b1["user"]["role"], ROLE_TENANT_ADMIN)
            self.assertEqual(b1["user"]["account_mode"], "single")
            self.assertEqual(len(b1["ledgers"]), 1)

            # 2) 多账套老板注册（一次性原子建 3 套账套）
            c2 = SmsService.send_code("13800140002", "saas_register")["debug_code"]
            r_multi = client.post(
                "/api/v1/auth/register",
                json={
                    "username": "reg_multi_boss",
                    "password": "BossPass@2026",
                    "phone": "13800140002",
                    "sms_code": c2,
                    "account_mode": "multi",
                    "account_role": ROLE_BOSS,
                    "ledgers": [
                        {"company_name": "星辰控股母公司", "ledger_name": "星辰母公司账套", "accounting_standard": "enterprise"},
                        {"company_name": "星辰贸易子公司", "ledger_name": "星辰贸易账套", "accounting_standard": "small_enterprise"},
                        {"company_name": "星辰研发子公司", "ledger_name": "星辰研发账套", "accounting_standard": "small_business"},
                    ],
                },
            )
            self.assertEqual(r_multi.status_code, 200, r_multi.text)
            b2 = r_multi.json()
            self.assertEqual(b2["user"]["role"], ROLE_BOSS)
            self.assertEqual(b2["user"]["account_mode"], "multi")
            self.assertEqual(len(b2["ledgers"]), 3)
            self.assertEqual(len(b2["user"]["authorized_ledger_ids"]), 3)

            # /api/v1/auth/me 精准返回该老板名下全部 3 套账套，绝不泄露隔离账套
            me_r = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {b2['access_token']}"})
            self.assertEqual(me_r.status_code, 200)
            me_lids = [l["id"] for l in me_r.json()["ledgers"]]
            self.assertEqual(len(me_lids), 3)
            self.assertNotIn(self.lid3, me_lids)

            # 3) 单一账套模式提交 2 套账套 -> 400
            c3 = SmsService.send_code("13800140003", "saas_register")["debug_code"]
            r_bad_mode = client.post(
                "/api/v1/auth/register",
                json={
                    "username": "reg_single_err",
                    "password": "SinglePass@2026",
                    "phone": "13800140003",
                    "sms_code": c3,
                    "account_mode": "single",
                    "account_role": ROLE_ACCOUNTANT_CASHIER,
                    "ledgers": [
                        {"company_name": "公司A", "ledger_name": "账套A"},
                        {"company_name": "公司B", "ledger_name": "账套B"},
                    ],
                },
            )
            self.assertEqual(r_bad_mode.status_code, 400)

            # 4) 公开注册尝试提权 admin / client_portal -> 强拦 HTTP 403
            for bad_role, suffix in ((ROLE_ADMIN, "adm"), (ROLE_CLIENT_PORTAL, "prt")):
                r_esc = client.post(
                    "/api/v1/auth/register",
                    json={
                        "company_name": "恶意提权测试公司",
                        "username": f"reg_pwn_{suffix}",
                        "password": "PwnPass@2026",
                        "phone": "13800140003",
                        "sms_code": c3,
                        "account_mode": "single",
                        "account_role": bad_role,
                    },
                )
                self.assertEqual(r_esc.status_code, 403, f"自注册 {bad_role} 必须返回 403，实得 {r_esc.status_code}")

    def test_04_boss_own_ledger_member_management_and_token_version_kick(self):
        """验证多账套老板名下增账套、单账套拦截、成员多账套授权边界及改密/停用/降权即刻踢下线。"""
        multi_boss = AuthService.create(
            "boss_multi", "BossM@2026", role=ROLE_BOSS, account_mode="multi", ledger_ids=[self.lid1, self.lid2]
        )
        single_boss = AuthService.create(
            "boss_single", "BossS@2026", role=ROLE_BOSS, account_mode="single", ledger_ids=[self.lid1]
        )
        other_boss = AuthService.create(
            "boss_other", "BossO@2026", role=ROLE_BOSS, account_mode="single", ledger_ids=[self.lid3]
        )
        mb_dict = AuthService.get_by_id(multi_boss.id)
        sb_dict = AuthService.get_by_id(single_boss.id)
        ob_dict = AuthService.get_by_id(other_boss.id)

        # 多账套老板可名下新建账套并自动绑定至 user_ledgers
        created_lg = AuthService.create_own_ledger(mb_dict, "新设深圳分公司", company="深圳分公司", tax_id="91440300MA5X")
        new_lid = created_lg["id"]
        self.assertTrue(AuthService.can_access_ledger(mb_dict, new_lid))
        self.assertFalse(AuthService.can_access_ledger(ob_dict, new_lid))

        # 单账套老板禁止名下新建账套
        with self.assertRaises(PermissionError):
            AuthService.create_own_ledger(sb_dict, "单账套越权新公司")

        # 老板创建名下多账套会计·出纳成功；禁止提权 admin/boss/tenant_admin 或跨未授权账套 lid3
        ac_u = AuthService.create_for_actor(
            mb_dict, "team_ac1", "TeamAc@2026", role=ROLE_ACCOUNTANT_CASHIER, ledger_ids=[self.lid1, self.lid2]
        )
        self.assertEqual(AuthService.get_authorized_ledger_ids(AuthService.get_by_id(ac_u.id)), [self.lid1, self.lid2])
        for bad_r in (ROLE_ADMIN, ROLE_BOSS, ROLE_TENANT_ADMIN):
            with self.assertRaises(PermissionError):
                AuthService.create_for_actor(mb_dict, f"bad_{bad_r}", "Bad@2026", role=bad_r, ledger_id=self.lid1)
        with self.assertRaises(PermissionError):
            AuthService.create_for_actor(mb_dict, "cross_ac", "Cross@2026", role=ROLE_ACCOUNTANT_CASHIER, ledger_ids=[self.lid1, self.lid3])

        # 跨租户老板禁止修改他人团队成员；同租户老板禁止修改同级老板
        with self.assertRaises(PermissionError):
            AuthService.update_user_member(ob_dict, ac_u.id, is_active=False)
        with self.assertRaises(PermissionError):
            AuthService.update_user_member(mb_dict, single_boss.id, is_active=False)

        # 未绑定任何账套的孤儿低权账号禁止被任意租户老板劫持（Fail-Closed 子集守卫）
        orphan_u = AuthService.create("orphan_viewer", "Orphan@2026", role=ROLE_VIEWER, ledger_id=None)
        with self.assertRaises(PermissionError):
            AuthService.update_user_member(mb_dict, orphan_u.id, reset_password="Hijack@2026", ledger_ids=[self.lid1])
        with self.assertRaises(PermissionError):
            AuthService.set_user_ledgers(mb_dict, orphan_u.id, [self.lid1])

        # 部分账套交集成员（ac_u 归属 [lid1, lid2]，而 single_boss 仅拥有 [lid1]）禁止被 single_boss 停用/改密/剥离跨租户绑定
        with self.assertRaises(PermissionError):
            AuthService.update_user_member(sb_dict, ac_u.id, is_active=False)
        with self.assertRaises(PermissionError):
            AuthService.update_user_member(sb_dict, ac_u.id, reset_password="Steal@2026")
        with self.assertRaises(PermissionError):
            AuthService.set_user_ledgers(sb_dict, ac_u.id, [self.lid1])

        # 非 admin 禁止将成员账套清空为未绑定孤儿账号
        with self.assertRaises(ValueError):
            AuthService.set_user_ledgers(mb_dict, ac_u.id, [])
        with self.assertRaises(ValueError):
            AuthService.update_user_member(mb_dict, ac_u.id, ledger_ids=[])

        # 登录获取旧 JWT -> 老板调整成员角色并重置密码 -> token_version 递增 -> 旧 JWT 立即 401
        fa = FastAPI()
        register_routes(fa)
        with TestClient(fa) as client:
            hdrs = self._login_headers(client, "team_ac1", "TeamAc@2026")
            self.assertEqual(client.get("/api/v1/auth/me", headers=hdrs).status_code, 200)

            old_tv = AuthService.get_by_id(ac_u.id)["token_version"]
            updated = AuthService.update_user_member(
                mb_dict, ac_u.id, role=ROLE_VIEWER, ledger_ids=[self.lid1], reset_password="NewTeam@2026"
            )
            self.assertGreater(updated["token_version"], old_tv)
            self.assertEqual(updated["role"], ROLE_VIEWER)
            self.assertEqual(updated["authorized_ledger_ids"], [self.lid1])
            self.assertEqual(client.get("/api/v1/auth/me", headers=hdrs).status_code, 401)

            # 新密码重新登录后，物理删除账号 -> Access JWT、Refresh Token 与 Session Cookie 全部即刻失效
            r_login2 = client.post("/api/v1/auth/login", json={"username": "team_ac1", "password": "NewTeam@2026"})
            self.assertEqual(r_login2.status_code, 200)
            tok2 = r_login2.json()["access_token"]
            ref2 = r_login2.json()["refresh_token"]
            sess2 = verify_session_cookie(sign_session_cookie(AuthService.get_by_id(ac_u.id)))
            self.assertTrue(verify_live_user(sess2))

            self.assertTrue(AuthService.delete(ac_u.id))
            self.assertEqual(client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tok2}"}).status_code, 401)
            self.assertEqual(client.post("/api/v1/auth/refresh", json={"refresh_token": ref2}).status_code, 401)
            self.assertFalse(verify_live_user(sess2))

            # 跨库残留/不存在账号 ID 或同名异人 Cookie 同样被 Fail-Closed 拦截
            ghost_claims = verify_session_cookie(
                sign_session_cookie({"id": 999999, "username": "hlbtester", "role": ROLE_ADMIN, "ledger_id": None})
            )
            self.assertFalse(verify_live_user(ghost_claims))
            wrong_name_claims = verify_session_cookie(
                sign_session_cookie({"id": multi_boss.id, "username": "hlbtester", "role": ROLE_ADMIN, "ledger_id": None})
            )
            self.assertFalse(verify_live_user(wrong_name_claims))

    def test_05_segregation_of_duties_self_approval_switch_and_own_draft_guard(self):
        """验证制单≠审核内控红线、老板切换小微单人自审模式及会计·出纳本人草稿边界。"""
        admin = AuthService.get_by_id(AuthService.create("sod_admin", "Adm@2026", role=ROLE_ADMIN).id)
        boss = AuthService.get_by_id(AuthService.create("sod_boss", "Boss@2026", role=ROLE_BOSS, ledger_id=self.lid1).id)
        fm = AuthService.get_by_id(AuthService.create("sod_fm", "Fm@2026", role=ROLE_FINANCE_MANAGER, ledger_id=self.lid1).id)
        ac = AuthService.get_by_id(AuthService.create("sod_ac", "Ac@2026", role=ROLE_ACCOUNTANT_CASHIER, ledger_id=self.lid1).id)

        # 老板禁止新建凭证；会计·出纳禁止直接过账
        with self.assertRaises(PermissionError):
            VoucherService.create(self.lid1, "2026-05-01", "老板越权建凭证", _balanced_entries(100.0), status="draft", actor=boss)
        with self.assertRaises(PermissionError):
            VoucherService.create(self.lid1, "2026-05-01", "会计越权直过", _balanced_entries(100.0), status="posted", actor=ac)

        # 财务主管自建草稿 -> 默认关闭自审模式 -> 财务主管自审/自过账被拦截
        v_fm = VoucherService.create(self.lid1, "2026-05-02", "主管自制草稿", _balanced_entries(200.0), status="draft", actor=fm)
        with self.assertRaises(PermissionError):
            VoucherService.approve(self.lid1, v_fm.voucher_no, actor=fm)
        with self.assertRaises(PermissionError):
            VoucherService.approve_and_post(self.lid1, v_fm.voucher_no, actor=fm)

        # 会计·出纳不能改删财务主管的草稿，也不能审核/过账/结账
        with self.assertRaises(PermissionError):
            VoucherService.update(v_fm.voucher_no, description="越权篡改", ledger_id=self.lid1, actor=ac)
        with self.assertRaises(PermissionError):
            VoucherService.delete(v_fm.voucher_no, ledger_id=self.lid1, actor=ac)
        with self.assertRaises(PermissionError):
            VoucherService.approve(self.lid1, v_fm.voucher_no, actor=ac)
        with self.assertRaises(PermissionError):
            LedgerService.close_period(self.lid1, 2026, 5, actor=ac)

        # 会计·出纳建自己草稿 -> 本人可改并提审 -> 财务主管审核并过账成功（制单≠审核）
        v_ac = VoucherService.create(self.lid1, "2026-05-03", "会计制单草稿", _balanced_entries(300.0), status="draft", actor=ac)
        VoucherService.update(v_ac.voucher_no, description="会计修改本人草稿", ledger_id=self.lid1, actor=ac)
        VoucherService.submit_for_review(self.lid1, v_ac.voucher_no, actor=ac)
        VoucherService.approve(self.lid1, v_ac.voucher_no, actor=fm)
        posted = VoucherService.post(self.lid1, v_ac.voucher_no, actor=fm)
        self.assertEqual(posted.status, "posted")

        # 财务主管无权切换自审模式；老板开启小微单人自审模式 -> 财务主管可自审自过账
        with self.assertRaises(PermissionError):
            LedgerService.set_self_approval_mode(fm, self.lid1, True)
        res_on = LedgerService.set_self_approval_mode(boss, self.lid1, True)
        self.assertTrue(res_on["allow_self_approval"])
        self.assertTrue(LedgerService.get_self_approval_mode(self.lid1))
        posted_self = VoucherService.approve_and_post(self.lid1, v_fm.voucher_no, actor=fm)
        self.assertEqual(posted_self.status, "posted")

        # 老板关闭自审模式后，admin 仍可兜底审核过账
        LedgerService.set_self_approval_mode(boss, self.lid1, False)
        v_fm2 = VoucherService.create(self.lid1, "2026-05-04", "关闭自审后草稿", _balanced_entries(400.0), status="draft", actor=fm)
        with self.assertRaises(PermissionError):
            VoucherService.approve(self.lid1, v_fm2.voucher_no, actor=fm)
        self.assertEqual(VoucherService.approve_and_post(self.lid1, v_fm2.voucher_no, actor=admin).status, "posted")

    def test_06_ai_readonly_guard_for_boss_and_viewer(self):
        """验证 AI 经营参谋对老板与只读顾问强制只读（保留风险体检/分析问答、屏蔽写草稿卡与拦截保存）。"""
        boss = AuthService.get_by_id(AuthService.create("ai_boss", "Boss@2026", role=ROLE_BOSS, ledger_id=self.lid1).id)
        viewer = AuthService.get_by_id(AuthService.create("ai_viewer", "View@2026", role=ROLE_VIEWER, ledger_id=self.lid1).id)
        ac = AuthService.get_by_id(AuthService.create("ai_ac", "Ac@2026", role=ROLE_ACCOUNTANT_CASHIER, ledger_id=self.lid1).id)

        # 老板查询风险体检与报表正常，且 read_only=True
        r_risk = copilot_service.chat(self.lid1, 2026, 5, "做一次12项风险体检", actor=boss)
        self.assertTrue(r_risk["read_only"])
        self.assertTrue(r_risk["reply"])

        # 老板发送做账指令 -> 不返回可写 voucher_draft 卡片
        r_draft_try = copilot_service.chat(self.lid1, 2026, 5, "支付云主机托管费 5000 元生成凭证", actor=boss)
        self.assertTrue(r_draft_try["read_only"])
        self.assertFalse(any(c.get("type") == "voucher_draft" for c in r_draft_try["action_cards"]))

        # 老板/只读顾问直接调用保存草稿接口 -> 抛 PermissionError
        card = {"date": "2026-05-10", "description": "AI草稿", "entries": _balanced_entries(500.0)}
        with self.assertRaises(PermissionError):
            copilot_service.save_draft_voucher_from_card(self.lid1, card, actor=boss)
        with self.assertRaises(PermissionError):
            copilot_service.save_draft_voucher_from_card(self.lid1, card, actor=viewer)

        # 老板跨未授权账套对话 -> 抛 PermissionError
        with self.assertRaises(PermissionError):
            copilot_service.chat(self.lid3, 2026, 5, "查看利润表", actor=boss)

        # 会计·出纳保存 AI 草稿成功
        saved = copilot_service.save_draft_voucher_from_card(self.lid1, card, actor=ac)
        self.assertEqual(saved["status"], "draft")
        self.assertTrue(saved["voucher_no"])

    def test_07_rest_api_multiledger_access_and_readonly_403_guards(self):
        """验证 REST API v1 多账套跨套合法访问、未授权账套 403 及老板/只读顾问写接口 403 硬拦截。"""
        AuthService.create("api_fm_multi", "FmMulti@2026", role=ROLE_FINANCE_MANAGER, account_mode="multi", ledger_ids=[self.lid1, self.lid2])
        AuthService.create("api_boss", "BossApi@2026", role=ROLE_BOSS, ledger_id=self.lid1)
        AuthService.create("api_ac", "AcApi@2026", role=ROLE_ACCOUNTANT_CASHIER, ledger_id=self.lid1)

        fa = FastAPI()
        register_routes(fa)
        with TestClient(fa) as client:
            fm_h = self._login_headers(client, "api_fm_multi", "FmMulti@2026")
            boss_h = self._login_headers(client, "api_boss", "BossApi@2026")
            ac_h = self._login_headers(client, "api_ac", "AcApi@2026")

            # 多账套财务主管可在 lid1 与 lid2 合法建往来单位，但在未授权 lid3 被 403 拦截
            r_cp1 = client.post("/api/v1/counterparties", headers=fm_h, json={"ledger_id": self.lid1, "code": "CP_M1", "name": "总公司客户"})
            r_cp2 = client.post("/api/v1/counterparties", headers=fm_h, json={"ledger_id": self.lid2, "code": "CP_M2", "name": "子公司客户"})
            r_cp3 = client.post("/api/v1/counterparties", headers=fm_h, json={"ledger_id": self.lid3, "code": "CP_M3", "name": "越权客户"})
            self.assertEqual(r_cp1.status_code, 200, r_cp1.text)
            self.assertEqual(r_cp2.status_code, 200, r_cp2.text)
            self.assertEqual(r_cp3.status_code, 403)
            cp1_id = r_cp1.json()["data"]["id"]

            # 老板查询往来/账龄 200，但所有写接口（建往来/建应收单/登记发票）严格 403
            self.assertEqual(client.get(f"/api/v1/counterparties?ledger_id={self.lid1}", headers=boss_h).status_code, 200)
            self.assertEqual(client.get(f"/api/v1/arap/aging?ledger_id={self.lid1}", headers=boss_h).status_code, 200)
            self.assertEqual(client.post("/api/v1/counterparties", headers=boss_h, json={"ledger_id": self.lid1, "code": "CP_B", "name": "老板越权"}).status_code, 403)
            self.assertEqual(client.post("/api/v1/arap/bills", headers=boss_h, json={"ledger_id": self.lid1, "bill_type": "receivable", "counterparty_id": cp1_id, "bill_date": "2026-05-05", "total_amount_fen": 10000}).status_code, 403)
            self.assertEqual(client.post("/api/v1/invoices", headers=boss_h, json={"ledger_id": self.lid1, "invoice_type": "output", "invoice_no": "INV_BOSS_403", "invoice_date": "2026-05-05", "total_amount": 100.0}).status_code, 403)

            # 会计·出纳可建应收单、登记发票、草稿确认；但 direct_post=True（需 post_voucher）严格 403
            r_bill = client.post("/api/v1/arap/bills", headers=ac_h, json={"ledger_id": self.lid1, "bill_type": "receivable", "counterparty_id": cp1_id, "bill_date": "2026-05-06", "total_amount_fen": 50000})
            self.assertEqual(r_bill.status_code, 200, r_bill.text)
            bill_id = r_bill.json()["data"]["id"]
            r_conf_post = client.post(f"/api/v1/arap/bills/{bill_id}/confirm", headers=ac_h, json={"ledger_id": self.lid1, "auto_voucher": True, "direct_post": True})
            self.assertEqual(r_conf_post.status_code, 403)
            r_conf_draft = client.post(f"/api/v1/arap/bills/{bill_id}/confirm", headers=ac_h, json={"ledger_id": self.lid1, "auto_voucher": True, "direct_post": False})
            self.assertEqual(r_conf_draft.status_code, 200, r_conf_draft.text)


if __name__ == "__main__":
    unittest.main()
