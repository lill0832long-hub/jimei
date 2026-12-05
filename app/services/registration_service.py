"""用户注册编排服务 — SaaS 企业多租户注册 + 客户门户限时邀请码注册 + 自主申请待审绑定 + 短信找回密码"""
from datetime import date, datetime, timedelta
import os
import re
import secrets
from typing import Optional

from sqlalchemy import and_, case, select, update

from app.models.base import get_db, get_read_db, get_write_db
from app.models.counterparty import Counterparty
from app.models.ledger import Ledger
from app.models.registration import PortalInvite, PortalRegistrationRequest
from app.models.user import User
from app.models.user_ledger import UserLedger
from app.services._cache import invalidate_all_cache, invalidate_ledger_cache
from app.services._utils import run_async
from app.services.account_service import AccountService
from app.services.auth_service import (
    AuthService,
    ROLE_ADMIN,
    ROLE_CLIENT_PORTAL,
    ROLE_TENANT_ADMIN,
    SELF_REGISTER_ROLES,
)
from app.services.counterparty_service import CounterpartyService
from app.services.entitlement_service import EntitlementService, grant_trial_in_session
from app.services.ledger_service import LedgerService
from app.services.sms_service import (
    SmsService,
    consume_sms_code_in_session,
    validate_password_strength,
    validate_phone,
)

USERNAME_REGEX = re.compile(r"^[A-Za-z0-9_.\-]{3,40}$")
CLOSED_PUBLIC_REGISTER_MESSAGE = "当前处于定向内测阶段，暂未开放公开自助注册，请联系管理员开通账号"


def _now_str() -> str:
    """返回当前本地时间的 YYYY-MM-DD HH:MM:SS 格式化字符串。"""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _validate_username(username: str) -> str:
    """校验注册用户名格式（字母数字下划线及长度限制）。"""
    uname = str(username or "").strip()
    if not USERNAME_REGEX.match(uname):
        raise ValueError("登录账号须为 3-40 位字母、数字、下划线或连字符")
    return uname


async def _ensure_username_available_in_session(session, username: str) -> None:
    """在当前数据库事务内校验用户名未被现有用户或待审申请占用。"""
    exists_u = (await session.execute(select(User.id).where(User.username == username))).scalar_one_or_none()
    if exists_u is not None:
        raise ValueError(f"登录账号 '{username}' 已被注册，请更换")
    exists_p = (
        await session.execute(
            select(PortalRegistrationRequest.id).where(
                and_(
                    PortalRegistrationRequest.desired_username == username,
                    PortalRegistrationRequest.status == "pending",
                )
            )
        )
    ).scalar_one_or_none()
    if exists_p is not None:
        raise ValueError(f"登录账号 '{username}' 正在审核中，请更换")


async def _ensure_username_available(username: str) -> None:
    """独立只读会话校验目标用户名是否可用于新注册。"""
    async with get_read_db() as session:
        await _ensure_username_available_in_session(session, username)


# ── 1. SaaS 企业多租户公开注册 ──

class RegistrationService:
    """统一用户注册、公网注册开关、ICP 备案与短信找回密码服务（覆盖 SaaS 企业开账套 + 门户邀请码 + 门户待审申请）"""

    @staticmethod
    def get_public_register_mode() -> str:
        """读取当前公网企业自助注册模式（返回 `'open'` 或 `'closed'`）。

        优先级：
        1. 显式配置 `NIVO_PUBLIC_REGISTER_MODE`（`closed`/`false`/`0`/`off` 返回 `closed`，其余 `open`）；
        2. 兼容既有 `NIVO_ALLOW_PUBLIC_SAAS_REGISTER`；
        3. 均未配置时，生产环境默认 `closed` 最小暴露，非生产默认 `open` 100% 兼容历史测试。
        """
        raw_mode = (os.getenv("NIVO_PUBLIC_REGISTER_MODE") or "").strip().lower()
        if raw_mode:
            return "closed" if raw_mode in ("closed", "close", "off", "false", "0", "disabled", "no") else "open"
        raw_legacy = (os.getenv("NIVO_ALLOW_PUBLIC_SAAS_REGISTER") or "").strip().lower()
        if raw_legacy:
            return "open" if raw_legacy in ("1", "true", "yes", "open", "on") else "closed"
        from app.security import is_production_env
        return "closed" if is_production_env() else "open"

    @staticmethod
    def is_public_register_enabled() -> bool:
        """判断当前实例是否开放公网企业自助注册。"""
        return RegistrationService.get_public_register_mode() == "open"

    @staticmethod
    def get_icp_footer_info() -> dict:
        """读取公网合规页脚 ICP 备案号与公安联网备案号配置（未配置时自动留空零占位）。"""
        icp = (os.getenv("NIVO_ICP_RECORD") or "").strip()
        psb = (os.getenv("NIVO_PSB_RECORD") or "").strip()
        return {
            "icp_record": icp,
            "psb_record": psb,
            "icp_url": "https://beian.miit.gov.cn/" if icp else "",
            "has_record": bool(icp or psb),
        }

    @staticmethod
    def reset_password_by_sms(
        phone: str,
        sms_code: str,
        new_password: str,
        username: str = "",
    ) -> dict:
        """通过绑定手机号的短信验证码自助重置密码（即使关闭公开注册仍可用，重置后原子递增 `token_version` 作废旧设备）。"""
        clean_phone = validate_phone(phone)
        clean_pwd = validate_password_strength(new_password)
        clean_uname = str(username or "").strip()

        # 非消费预检：密码校验与错误验证码计数先持久化，若多账号未消歧不提前耗尽验证码
        SmsService.verify_code(clean_phone, "reset_password", sms_code, consume=False)
        pwd_hash = AuthService.hash_password(clean_pwd)

        async def _commit_reset():
            """单写事务原子定位活跃内部账号、消费短信验证码、写入 bcrypt 哈希并递增 `token_version`。"""
            async with get_write_db() as session:
                stmt = select(User).where(
                    and_(
                        User.phone == clean_phone,
                        User.is_active == 1,
                        User.role != ROLE_CLIENT_PORTAL,
                    )
                )
                if clean_uname:
                    stmt = stmt.where(User.username == clean_uname)
                matched = list((await session.execute(stmt.order_by(User.id.asc()))).scalars().all())
                if not matched:
                    if clean_uname:
                        raise FileNotFoundError("未找到与该手机号及登录账号匹配的活跃内部账号")
                    raise FileNotFoundError("该手机号未绑定任何活跃内部账号")
                if len(matched) > 1:
                    raise ValueError("该手机号绑定了多个账号，请同时输入登录账号以确认需要重置的账号")

                target = matched[0]
                await consume_sms_code_in_session(session, clean_phone, "reset_password", sms_code)
                target.password_hash = pwd_hash
                new_tv = int(getattr(target, "token_version", None) or 1) + 1
                target.token_version = new_tv
                await session.flush()
                return {
                    "user_id": int(target.id),
                    "username": str(target.username),
                    "ledger_id": target.ledger_id,
                    "token_version": new_tv,
                }

        updated = run_async(_commit_reset())
        invalidate_all_cache()
        from app.security import invalidate_user_auth_cache
        invalidate_user_auth_cache(updated["user_id"])

        audit_lid = updated.get("ledger_id")
        if not audit_lid:
            auth_lids = AuthService.get_authorized_ledger_ids({"id": updated["user_id"], "role": "viewer"})
            audit_lid = auth_lids[0] if auth_lids else None
        if audit_lid:
            try:
                AuthService.log_audit(
                    int(audit_lid),
                    action="reset_password_by_sms",
                    module="auth",
                    detail=f"用户 {updated['username']} 通过绑定手机号短信验证码自助重置密码并作废历史令牌",
                    user_id=updated["user_id"],
                    operator_name=updated["username"],
                    target_table="users",
                    target_id=updated["user_id"],
                )
            except Exception:
                pass

        return {
            "user_id": updated["user_id"],
            "username": updated["username"],
            "token_version": updated["token_version"],
            "message": "密码已重置成功，旧设备登录态已即时失效，请使用新密码登录",
        }

    @staticmethod
    def register_saas_enterprise(
        company_name: str = "",
        username: str = "",
        password: str = "",
        phone: str = "",
        sms_code: str = "",
        accounting_standard: str = "small_business",
        display_name: str = "",
        account_mode: str = "single",
        account_role: str = ROLE_TENANT_ADMIN,
        ledgers: Optional[list[dict]] = None,
    ) -> dict:
        """核验短信验证码后完成 SaaS 企业自助注册（支持单一/多账套原子建账与白名单角色选择，严禁自注册提权 admin）。"""
        if not RegistrationService.is_public_register_enabled():
            raise PermissionError(CLOSED_PUBLIC_REGISTER_MESSAGE)

        mode = str(account_mode or "single").strip().lower()
        if mode not in ("single", "multi"):
            raise ValueError("账套模式仅支持 single（单一账套）或 multi（多账套）")

        clean_role = str(account_role or ROLE_TENANT_ADMIN).strip().lower()
        if clean_role in (ROLE_ADMIN, ROLE_CLIENT_PORTAL):
            raise PermissionError(f"安全拦截：企业公开注册禁止选择 '{clean_role}' 身份")
        if clean_role not in SELF_REGISTER_ROLES:
            raise ValueError("注册身份仅支持老板（boss）、全能企业主（tenant_admin）、财务主管（finance_manager）或会计·出纳一体（accountant_cashier）")

        def _norm_std(raw_std: str) -> str:
            """将前端与接口传入的会计准则名称规范化为模板标准编码。"""
            s = str(raw_std or accounting_standard or "small_business").strip().lower()
            if s == "enterprise":
                return "enterprise"
            return "small_business"

        # 组装待创建的账套规格列表（100% 兼容旧版仅传 company_name 的单账套调用）
        ledger_specs: list[dict] = []
        if ledgers:
            if not isinstance(ledgers, list):
                raise ValueError("账套列表格式无效")
            if mode == "single" and len(ledgers) > 1:
                raise ValueError("单一账套模式仅支持创建 1 套账套，如需创建多套请切换为「多账套」模式")
            if len(ledgers) > 10:
                raise ValueError("单次注册最多支持同时创建 10 套企业账套")
            for idx, item in enumerate(ledgers, 1):
                if not isinstance(item, dict):
                    raise ValueError(f"第 {idx} 套账套配置格式无效")
                c_name = str(item.get("company_name") or item.get("ledger_name") or "").strip()
                l_name = str(item.get("ledger_name") or c_name).strip()
                if len(c_name) < 2 or len(l_name) < 2:
                    raise ValueError(f"第 {idx} 套账套的企业名称与账套名称至少需 2 个字符")
                ledger_specs.append({
                    "company_name": c_name,
                    "ledger_name": l_name,
                    "standard": _norm_std(item.get("accounting_standard")),
                })
        else:
            comp = str(company_name or "").strip()
            if len(comp) < 2:
                raise ValueError("请填写完整的企业名称（至少 2 个字符）")
            ledger_specs.append({
                "company_name": comp,
                "ledger_name": comp,
                "standard": _norm_std(accounting_standard),
            })

        uname = _validate_username(username)
        validate_password_strength(password)
        clean_phone = validate_phone(phone)
        primary_comp = ledger_specs[0]["company_name"]

        # 1) 预检账号可用性与短信验证码（非消费校验，避免校验失败或并发冲突提前耗尽验证码；错误仍持久化尝试次数）
        run_async(_ensure_username_available(uname))
        SmsService.verify_code(clean_phone, "saas_register", sms_code, consume=False)
        pwd_hash = AuthService.hash_password(password)
        today = date.today()

        # 2) 单写事务原子完成：消费短信验证码 + 校验账号唯一 + 原子创建 1-10 套账套 + 创建用户 + 绑定全部 user_ledgers
        async def _commit_saas():
            """在单一写事务内原子完成短信核销、单/多账套创建、开户及多账套授权绑定。"""
            async with get_write_db() as session:
                await _ensure_username_available_in_session(session, uname)
                await consume_sms_code_in_session(session, clean_phone, "saas_register", sms_code)

                created_ledgers = []
                for spec in ledger_specs:
                    ledger = Ledger(
                        name=spec["ledger_name"],
                        company=spec["company_name"],
                        currency="CNY",
                        fiscal_year_start=f"{today.year}-01-01",
                        fiscal_year_end=f"{today.year}-12-31",
                    )
                    session.add(ledger)
                    await session.flush()
                    created_ledgers.append({
                        "id": int(ledger.id),
                        "name": ledger.name,
                        "company": ledger.company,
                        "standard": spec["standard"],
                    })

                primary_lid = created_ledgers[0]["id"]
                user = User(
                    username=uname,
                    password_hash=pwd_hash,
                    role=clean_role,
                    ledger_id=primary_lid,
                    account_mode=mode,
                    display_name=(display_name or primary_comp).strip(),
                    phone=clean_phone,
                    is_active=1,
                    token_version=1,
                )
                session.add(user)
                await session.flush()

                for idx, lg in enumerate(created_ledgers):
                    session.add(
                        UserLedger(
                            user_id=user.id,
                            ledger_id=lg["id"],
                            role_in_ledger=clean_role,
                            is_default=1 if idx == 0 else 0,
                        )
                    )
                await grant_trial_in_session(
                    session,
                    int(user.id),
                    days=14,
                    min_ledgers=len(created_ledgers),
                )
                await session.flush()
                await session.refresh(user)
                auth_lids = [lg["id"] for lg in created_ledgers]
                return created_ledgers, {
                    "id": user.id,
                    "username": user.username,
                    "role": user.role,
                    "role_label": AuthService.get_role_label(user.role),
                    "ledger_id": user.ledger_id,
                    "account_mode": mode,
                    "authorized_ledger_ids": auth_lids,
                    "counterparty_id": None,
                    "display_name": user.display_name or user.username,
                    "phone": user.phone or clean_phone,
                    "token_version": int(getattr(user, "token_version", None) or 1),
                }

        created_ledgers, user_dict = run_async(_commit_saas())
        invalidate_all_cache()

        # 3) 为全部新账套初始化标准科目与凭证模板（幂等，不影响已提交事务）
        for lg in created_ledgers:
            lid = lg["id"]
            try:
                existing_accs = AccountService.get_all(lid) or []
                if len(existing_accs) < 10:
                    AccountService.import_from_template(lid, lg["standard"])
            except Exception:
                pass
            try:
                from database.connection import init_system_templates
                init_system_templates(lid)
            except Exception:
                pass

        try:
            AuthService.log_audit(
                created_ledgers[0]["id"],
                action="saas_register",
                module="auth",
                detail=f"企业自助注册 {uname}（模式：{mode}，身份：{AuthService.get_role_label(clean_role)}，账套数：{len(created_ledgers)}）",
                user_id=user_dict["id"],
                operator_name=uname,
                target_table="users",
                target_id=user_dict["id"],
            )
        except Exception:
            pass

        return {
            "user": user_dict,
            "ledger": created_ledgers[0],
            "ledgers": created_ledgers,
            "entitlement": EntitlementService.get_entitlement_summary(user_dict, ledger_id=created_ledgers[0]["id"]),
        }

    # ── 2. 客户门户限时邀请码管理与注册 ──

    @staticmethod
    def create_portal_invite(
        ledger_id: int,
        counterparty_id: Optional[int] = None,
        expire_days: int = 7,
        max_uses: int = 1,
        note: str = "",
        created_by: Optional[int] = None,
    ) -> dict:
        """由会计生成带有效期与使用次数上限的客户门户邀请码。"""
        days = max(1, min(90, int(expire_days or 7)))
        uses = max(1, min(50, int(max_uses or 1)))
        exp_str = (datetime.now() + timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
        code = f"INV-{secrets.token_hex(2).upper()}-{secrets.token_hex(2).upper()}"

        async def _create():
            """校验往来单位归属并在数据库写入新建的客户门户邀请码记录。"""
            async with get_db() as session:
                cp = None
                if counterparty_id is not None:
                    cp = (
                        await session.execute(
                            select(Counterparty).where(
                                and_(Counterparty.ledger_id == ledger_id, Counterparty.id == int(counterparty_id))
                            )
                        )
                    ).scalar_one_or_none()
                    if cp is None:
                        raise FileNotFoundError("绑定的往来单位不存在于当前账套")
                inv = PortalInvite(
                    ledger_id=ledger_id,
                    counterparty_id=cp.id if cp else None,
                    invite_code=code,
                    max_uses=uses,
                    used_count=0,
                    expires_at=exp_str,
                    status="active",
                    note=(note or "").strip(),
                    created_by=int(created_by) if created_by else None,
                )
                session.add(inv)
                await session.flush()
                await session.refresh(inv)
                return {
                    "id": inv.id,
                    "ledger_id": inv.ledger_id,
                    "counterparty_id": inv.counterparty_id,
                    "counterparty_name": cp.name if cp else "企业老板（全账套简报视角）",
                    "invite_code": inv.invite_code,
                    "invite_url": f"/?invite={inv.invite_code}",
                    "max_uses": inv.max_uses,
                    "used_count": inv.used_count,
                    "expires_at": inv.expires_at,
                    "status": inv.status,
                    "note": inv.note or "",
                    "created_at": inv.created_at,
                }

        res = run_async(_create())
        invalidate_ledger_cache(ledger_id)
        return res

    @staticmethod
    def list_portal_invites(ledger_id: int) -> list[dict]:
        """查询指定账套下已签发的全部客户门户邀请码及使用状态。"""
        async def _list():
            """异步查询账套下邀请码列表并批量关联往来单位名称及有效状态。"""
            now_s = _now_str()
            async with get_db() as session:
                rows = list(
                    (
                        await session.execute(
                            select(PortalInvite)
                            .where(PortalInvite.ledger_id == ledger_id)
                            .order_by(PortalInvite.id.desc())
                        )
                    ).scalars().all()
                )
                cp_ids = {r.counterparty_id for r in rows if r.counterparty_id}
                cps = (
                    (await session.execute(select(Counterparty).where(Counterparty.id.in_(cp_ids)))).scalars().all()
                    if cp_ids else []
                )
                cp_map = {c.id: c for c in cps}
                out = []
                for r in rows:
                    eff_status = r.status
                    if eff_status == "active" and r.expires_at < now_s:
                        eff_status = "expired"
                    cp = cp_map.get(r.counterparty_id)
                    out.append({
                        "id": r.id,
                        "ledger_id": r.ledger_id,
                        "counterparty_id": r.counterparty_id,
                        "counterparty_name": cp.name if cp else "企业老板（全账套简报视角）",
                        "invite_code": r.invite_code,
                        "invite_url": f"/?invite={r.invite_code}",
                        "max_uses": r.max_uses,
                        "used_count": r.used_count,
                        "expires_at": r.expires_at,
                        "status": eff_status,
                        "note": r.note or "",
                        "created_at": r.created_at,
                    })
                return out

        return run_async(_list())

    @staticmethod
    def revoke_portal_invite(ledger_id: int, invite_id: int) -> dict:
        """主动吊销指定客户门户邀请码，阻止后续继续注册使用。"""
        async def _revoke():
            """异步将目标邀请码状态更新为 revoked 以即时作废。"""
            async with get_db() as session:
                inv = (
                    await session.execute(
                        select(PortalInvite).where(
                            and_(PortalInvite.ledger_id == ledger_id, PortalInvite.id == int(invite_id))
                        )
                    )
                ).scalar_one_or_none()
                if inv is None:
                    raise FileNotFoundError("邀请码不存在")
                inv.status = "revoked"
                await session.flush()
                return {"id": inv.id, "invite_code": inv.invite_code, "status": inv.status}

        res = run_async(_revoke())
        invalidate_ledger_cache(ledger_id)
        return res

    @staticmethod
    def inspect_portal_invite(invite_code: str) -> dict:
        """公开核验邀请码是否有效并返回对应企业与客户名称摘要。"""
        code = str(invite_code or "").strip().upper()
        if not code:
            raise ValueError("请输入邀请码")

        async def _inspect():
            """异步核验邀请码存在性、吊销状态、使用上限与有效期并组装展示摘要。"""
            now_s = _now_str()
            async with get_db() as session:
                inv = (
                    await session.execute(select(PortalInvite).where(PortalInvite.invite_code == code))
                ).scalar_one_or_none()
                if inv is None:
                    raise FileNotFoundError("邀请码不存在或已失效")
                if inv.status == "revoked":
                    raise PermissionError("该邀请码已被会计撤销")
                if inv.status == "used" or int(inv.used_count or 0) >= int(inv.max_uses or 1):
                    raise PermissionError("该邀请码已达使用上限")
                if inv.expires_at < now_s:
                    raise PermissionError("该邀请码已过期，请联系专属会计重新生成")

                ledger = (await session.execute(select(Ledger).where(Ledger.id == inv.ledger_id))).scalar_one_or_none()
                cp = (
                    (await session.execute(select(Counterparty).where(Counterparty.id == inv.counterparty_id))).scalar_one_or_none()
                    if inv.counterparty_id else None
                )
                return {
                    "invite_code": inv.invite_code,
                    "ledger_name": ledger.name if ledger else "",
                    "counterparty_name": cp.name if cp else "企业老板（全账套简报视角）",
                    "expires_at": inv.expires_at,
                    "remaining_uses": max(0, int(inv.max_uses or 1) - int(inv.used_count or 0)),
                }

        return run_async(_inspect())

    @staticmethod
    def register_via_portal_invite(
        invite_code: str,
        username: str,
        password: str,
        phone: str,
        sms_code: str,
        display_name: str = "",
    ) -> dict:
        """核验邀请码与短信码后原子扣减配额并创建绑定客户的门户账号。"""
        code = str(invite_code or "").strip().upper()
        uname = _validate_username(username)
        validate_password_strength(password)
        clean_phone = validate_phone(phone)

        # 预检邀请码、账号可用性与短信验证码（非消费校验，不在额度事务外提前消费验证码）
        RegistrationService.inspect_portal_invite(code)
        run_async(_ensure_username_available(uname))
        SmsService.verify_code(clean_phone, "portal_invite", sms_code, consume=False)

        pwd_hash = AuthService.hash_password(password)

        async def _commit():
            """在写事务内原子扣减邀请码额度、消费短信验证码并创建外部客户门户账号。"""
            now_s = _now_str()
            async with get_write_db() as session:
                await _ensure_username_available_in_session(session, uname)

                # 原子条件扣减邀请码额度（防并发超发：WHERE status='active' AND used_count < max_uses）
                upd_res = await session.execute(
                    update(PortalInvite)
                    .where(
                        and_(
                            PortalInvite.invite_code == code,
                            PortalInvite.status == "active",
                            PortalInvite.expires_at >= now_s,
                            PortalInvite.used_count < PortalInvite.max_uses,
                        )
                    )
                    .values(
                        used_count=PortalInvite.used_count + 1,
                        status=case(
                            (PortalInvite.used_count + 1 >= PortalInvite.max_uses, "used"),
                            else_="active",
                        ),
                    )
                )
                if int(getattr(upd_res, "rowcount", 0) or 0) != 1:
                    raise PermissionError("邀请码已失效或已达使用上限")

                # 同一写事务内原子消费短信验证码（邀请码不足时绝不消耗验证码，验证码重放时回滚邀请码额度）
                await consume_sms_code_in_session(session, clean_phone, "portal_invite", sms_code)

                inv = (
                    await session.execute(select(PortalInvite).where(PortalInvite.invite_code == code))
                ).scalar_one()
                cp = (
                    (await session.execute(select(Counterparty).where(Counterparty.id == inv.counterparty_id))).scalar_one_or_none()
                    if inv.counterparty_id else None
                )
                user = User(
                    username=uname,
                    password_hash=pwd_hash,
                    role=ROLE_CLIENT_PORTAL,
                    ledger_id=inv.ledger_id,
                    counterparty_id=inv.counterparty_id,
                    display_name=(display_name or (cp.name if cp else uname)).strip(),
                    phone=clean_phone,
                    is_active=1,
                    token_version=1,
                )
                session.add(user)
                await session.flush()
                await session.refresh(user)
                return {
                    "id": user.id,
                    "username": user.username,
                    "display_name": user.display_name or user.username,
                    "phone": user.phone or clean_phone,
                    "role": user.role,
                    "ledger_id": user.ledger_id,
                    "counterparty_id": user.counterparty_id,
                    "token_version": int(getattr(user, "token_version", None) or 1),
                }

        res = run_async(_commit())
        invalidate_ledger_cache(res.get("ledger_id"), include_global=True)
        return res

    # ── 3. 客户自主提交门户申请 + 会计审批绑定 ──

    @staticmethod
    def submit_portal_application(
        company_name: str,
        contact_name: str,
        phone: str,
        sms_code: str,
        desired_username: str,
        password: str,
        tax_no: str = "",
        ledger_id: Optional[int] = None,
    ) -> dict:
        """核验短信码后提交外部客户门户自助开通申请（待会计审核绑定）。"""
        comp = str(company_name or "").strip()
        if len(comp) < 2:
            raise ValueError("请填写企业名称")
        uname = _validate_username(desired_username)
        validate_password_strength(password)
        clean_phone = validate_phone(phone)

        target_lid = ledger_id
        if target_lid is None:
            ledgers = LedgerService.get_all() or []
            if not ledgers:
                raise ValueError("系统尚未配置服务账套，请联系专属会计")
            target_lid = int(ledgers[0]["id"])

        run_async(_ensure_username_available(uname))
        SmsService.verify_code(clean_phone, "portal_apply", sms_code, consume=False)
        pwd_hash = AuthService.hash_password(password)

        async def _save():
            """在写事务内校验用户名唯一、核销短信验证码并落库待审客户门户申请单。"""
            async with get_write_db() as session:
                await _ensure_username_available_in_session(session, uname)
                await consume_sms_code_in_session(session, clean_phone, "portal_apply", sms_code)
                req = PortalRegistrationRequest(
                    ledger_id=int(target_lid),
                    company_name=comp,
                    tax_no=str(tax_no or "").strip(),
                    contact_name=str(contact_name or "").strip(),
                    phone=clean_phone,
                    desired_username=uname,
                    password_hash=pwd_hash,
                    status="pending",
                )
                session.add(req)
                await session.flush()
                await session.refresh(req)
                return {
                    "id": req.id,
                    "ledger_id": req.ledger_id,
                    "company_name": req.company_name,
                    "tax_no": req.tax_no or "",
                    "contact_name": req.contact_name or "",
                    "phone": req.phone,
                    "desired_username": req.desired_username,
                    "status": req.status,
                    "created_at": req.created_at,
                }

        res = run_async(_save())
        invalidate_ledger_cache(target_lid)
        return res

    @staticmethod
    def list_portal_applications(ledger_id: int, status: Optional[str] = None) -> list[dict]:
        """查询指定账套下待审或已审的客户门户自主开通申请列表。"""
        async def _list():
            """异步按账套与状态筛选并倒序返回客户门户自主开通申请单列表。"""
            async with get_read_db() as session:
                cond = [PortalRegistrationRequest.ledger_id == ledger_id]
                if status and status != "all":
                    cond.append(PortalRegistrationRequest.status == status)
                rows = list(
                    (
                        await session.execute(
                            select(PortalRegistrationRequest)
                            .where(and_(*cond))
                            .order_by(PortalRegistrationRequest.id.desc())
                        )
                    ).scalars().all()
                )
                return [
                    {
                        "id": r.id,
                        "ledger_id": r.ledger_id,
                        "company_name": r.company_name,
                        "tax_no": r.tax_no or "",
                        "contact_name": r.contact_name or "",
                        "phone": r.phone,
                        "desired_username": r.desired_username,
                        "status": r.status,
                        "bound_counterparty_id": r.bound_counterparty_id,
                        "created_user_id": r.created_user_id,
                        "review_note": r.review_note or "",
                        "reviewed_at": r.reviewed_at or "",
                        "created_at": r.created_at,
                    }
                    for r in rows
                ]

        return run_async(_list())

    @staticmethod
    def review_portal_application(
        ledger_id: int,
        request_id: int,
        action: str,
        reviewer_id: Optional[int] = None,
        counterparty_id: Optional[int] = None,
        auto_create_counterparty: bool = False,
        review_note: str = "",
    ) -> dict:
        """由会计审批客户自主注册申请（通过时绑定/新建往来单位并激活账号）。"""
        act = str(action or "").strip().lower()
        if act not in ("approve", "reject"):
            raise ValueError("审批动作须为 approve（通过）或 reject（拒绝）")
        note = str(review_note or "").strip()
        if act == "reject" and not note:
            raise ValueError("拒绝申请时请填写拒绝原因")

        # 读取申请单
        async def _load_req():
            """异步加载指定账套下的客户门户自助申请单记录。"""
            async with get_db() as session:
                return (
                    await session.execute(
                        select(PortalRegistrationRequest).where(
                            and_(
                                PortalRegistrationRequest.ledger_id == ledger_id,
                                PortalRegistrationRequest.id == int(request_id),
                            )
                        )
                    )
                ).scalar_one_or_none()

        req_obj = run_async(_load_req())
        if req_obj is None:
            raise FileNotFoundError("注册申请不存在")
        if req_obj.status != "pending":
            raise PermissionError(f"该申请当前状态为 '{req_obj.status}'，不可重复审批")

        bound_cp_id = int(counterparty_id) if counterparty_id else None
        if act == "approve" and auto_create_counterparty and bound_cp_id is None:
            cp_code = f"C{datetime.now().strftime('%m%d')}{secrets.token_hex(2).upper()}"
            created_cp = CounterpartyService.create(
                ledger_id,
                code=cp_code,
                name=req_obj.company_name,
                role_type="customer",
                tax_no=req_obj.tax_no or "",
                contact_name=req_obj.contact_name or "",
                contact_phone=req_obj.phone or "",
            )
            bound_cp_id = int(created_cp["id"])

        async def _finalize():
            """在数据库事务内完成申请单驳回或通过审批并激活客户门户账号。"""
            async with get_db() as session:
                req = (
                    await session.execute(
                        select(PortalRegistrationRequest).where(
                            and_(
                                PortalRegistrationRequest.ledger_id == ledger_id,
                                PortalRegistrationRequest.id == int(request_id),
                            )
                        )
                    )
                ).scalar_one()
                if req.status != "pending":
                    raise PermissionError("该申请已被处理")

                now_s = _now_str()
                if act == "reject":
                    req.status = "rejected"
                    req.review_note = note
                    req.reviewed_by = int(reviewer_id) if reviewer_id else None
                    req.reviewed_at = now_s
                    await session.flush()
                    return {"id": req.id, "status": "rejected", "review_note": note}

                # 通过审批 -> 激活账号
                dup = (await session.execute(select(User.id).where(User.username == req.desired_username))).scalar_one_or_none()
                if dup is not None:
                    raise ValueError(f"用户名 '{req.desired_username}' 已被占用，无法激活")

                user = User(
                    username=req.desired_username,
                    password_hash=req.password_hash,
                    role=ROLE_CLIENT_PORTAL,
                    ledger_id=ledger_id,
                    counterparty_id=bound_cp_id,
                    display_name=(req.contact_name or req.company_name).strip(),
                    phone=req.phone,
                    is_active=1,
                    token_version=1,
                )
                session.add(user)
                await session.flush()
                await session.refresh(user)

                req.status = "approved"
                req.bound_counterparty_id = bound_cp_id
                req.created_user_id = user.id
                req.review_note = note or "审核通过，已开通门户权限"
                req.reviewed_by = int(reviewer_id) if reviewer_id else None
                req.reviewed_at = now_s
                await session.flush()
                return {
                    "id": req.id,
                    "status": "approved",
                    "user_id": user.id,
                    "username": user.username,
                    "bound_counterparty_id": bound_cp_id,
                }

        res = run_async(_finalize())
        invalidate_ledger_cache(ledger_id, include_global=True)
        return res
