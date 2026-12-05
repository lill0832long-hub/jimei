"""用户注册与短信验证码 REST API（SaaS 多租户公开注册 + 客户门户邀请码注册 + 自主申请待审绑定 + 短信找回密码）"""
import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.utils.error_messages import friendly_error

from app.security import (
    ACCESS_TOKEN_TTL,
    LEGACY_COOKIE_NAME,
    PORTAL_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    create_access_token,
    create_refresh_token,
    enforce_ledger_access,
    enforce_permission,
    get_client_ip,
    is_secure_request,
    require_api_user,
    sign_portal_cookie,
    sign_session_cookie,
)
from app.services.registration_service import (
    CLOSED_PUBLIC_REGISTER_MESSAGE,
    RegistrationService,
)
from app.services.sms_service import SmsService

reg_router = APIRouter(prefix="/api/v1", tags=["Registration & SMS v1"])


# ── Pydantic v2 请求契约 ──

class SmsSendRequest(BaseModel):
    """发送手机短信验证码请求载荷模型（支持注册、门户邀请/申请与忘记密码重置场景）。"""
    phone: str = Field(..., min_length=11, max_length=20)
    purpose: str = Field(..., pattern="^(saas_register|register|portal_invite|portal_apply|reset_password)$")


class SmsPasswordResetRequest(BaseModel):
    """凭绑定手机号与短信验证码自助重置登录密码请求载荷模型。"""
    phone: str = Field(..., min_length=11, max_length=20)
    sms_code: str = Field(..., min_length=6, max_length=6)
    new_password: str = Field(..., min_length=8, max_length=128)
    username: str = Field(default="", max_length=40)


class LedgerSpecItem(BaseModel):
    """注册时单套企业账套规格模型（支持单账套与多账套批量建账）。"""
    company_name: str = Field(..., min_length=2, max_length=200)
    ledger_name: str = Field(default="", max_length=200)
    accounting_standard: str = Field(default="small_business", max_length=40)


class SaasRegisterRequest(BaseModel):
    """SaaS 多租户企业公开注册请求载荷模型（支持单一/多账套与白名单身份角色选择）。"""
    company_name: str = Field(default="", max_length=200)
    username: str = Field(..., min_length=3, max_length=40)
    password: str = Field(..., min_length=8, max_length=128)
    phone: str = Field(..., min_length=11, max_length=20)
    sms_code: str = Field(..., min_length=6, max_length=6)
    accounting_standard: str = Field(default="small_business", max_length=40)
    display_name: str = Field(default="", max_length=100)
    account_mode: str = Field(default="single", max_length=20)
    account_role: str = Field(default="tenant_admin", max_length=40)
    ledgers: Optional[list[LedgerSpecItem]] = None


class PortalInviteCreateRequest(BaseModel):
    """生成外部客户门户邀请码请求载荷模型。"""
    ledger_id: Optional[int] = Field(default=None, gt=0)
    counterparty_id: Optional[int] = Field(default=None, gt=0)
    expire_days: int = Field(default=7, ge=1, le=90)
    max_uses: int = Field(default=1, ge=1, le=50)
    note: str = Field(default="", max_length=200)


class PortalInviteRegisterRequest(BaseModel):
    """凭邀请码注册外部客户门户账号请求载荷模型。"""
    invite_code: str = Field(..., min_length=4, max_length=40)
    username: str = Field(..., min_length=3, max_length=40)
    password: str = Field(..., min_length=8, max_length=128)
    phone: str = Field(..., min_length=11, max_length=20)
    sms_code: str = Field(..., min_length=6, max_length=6)
    display_name: str = Field(default="", max_length=100)


class PortalApplyRequest(BaseModel):
    """外部客户自主申请开通门户绑定请求载荷模型。"""
    company_name: str = Field(..., min_length=2, max_length=200)
    tax_no: str = Field(default="", max_length=64)
    contact_name: str = Field(default="", max_length=100)
    phone: str = Field(..., min_length=11, max_length=20)
    sms_code: str = Field(..., min_length=6, max_length=6)
    desired_username: str = Field(..., min_length=3, max_length=40)
    password: str = Field(..., min_length=8, max_length=128)
    ledger_id: Optional[int] = Field(default=None, gt=0)


class PortalApplicationReviewRequest(BaseModel):
    """审核外部客户自主申请开通门户请求载荷模型。"""
    ledger_id: Optional[int] = Field(default=None, gt=0)
    action: str = Field(..., pattern="^(approve|reject)$")
    counterparty_id: Optional[int] = Field(default=None, gt=0)
    auto_create_counterparty: bool = False
    review_note: str = Field(default="", max_length=500)


logger = logging.getLogger(__name__)


def _map_err(exc: Exception) -> HTTPException:
    """将注册与短信服务层异常统一映射为 HTTP 状态码（含 429 频率受限与 500 脱敏）。"""
    if isinstance(exc, HTTPException):
        return exc
    if isinstance(exc, (FileNotFoundError, LookupError)):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, PermissionError):
        return HTTPException(status_code=429 if "频繁" in str(exc) else 403, detail=str(exc))
    if isinstance(exc, ValueError):
        return HTTPException(status_code=400, detail=str(exc))
    return HTTPException(status_code=500, detail=friendly_error(exc, "注册服务", logger_obj=logger))


# ── 1) 短信验证码发送（公开接口，60s 同号冷却防刷 + 找回密码 IP 限流） ──

@reg_router.post("/auth/sms/send")
def api_v1_sms_send(body: SmsSendRequest, request: Request):
    """公开短信验证码发送接口（受公网注册开关保护，含同号 60 秒冷却与找回密码 IP 防刷限制）。"""
    if body.purpose in ("saas_register", "register") and not RegistrationService.is_public_register_enabled():
        raise HTTPException(status_code=403, detail=CLOSED_PUBLIC_REGISTER_MESSAGE)
    try:
        res = SmsService.send_code(body.phone, body.purpose, client_ip=get_client_ip(request))
        return {"success": True, "data": res}
    except Exception as exc:
        raise _map_err(exc)


# ── 1.5) 忘记密码短信验证码自助重置（即使关闭公开注册仍可用） ──

@reg_router.post("/auth/password/reset-sms")
def api_v1_reset_password_sms(body: SmsPasswordResetRequest):
    """通过绑定手机号与短信验证码自助重置密码并原子递增 token_version 作废历史会话（不受关闭公开注册影响）。"""
    try:
        res = RegistrationService.reset_password_by_sms(
            phone=body.phone,
            sms_code=body.sms_code,
            new_password=body.new_password,
            username=body.username,
        )
        resp = JSONResponse({"success": True, "data": res, "message": res["message"]})
        resp.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
        resp.delete_cookie(key=PORTAL_COOKIE_NAME, path="/")
        resp.delete_cookie(key=LEGACY_COOKIE_NAME, path="/")
        return resp
    except Exception as exc:
        raise _map_err(exc)


# ── 2) SaaS 多租户企业公开注册（自动新建隔离账套 + tenant_admin + 直接登录） ──

@reg_router.post("/auth/register")
def api_v1_saas_register(body: SaasRegisterRequest, request: Request):
    """公开 SaaS 企业注册接口：受 `NIVO_PUBLIC_REGISTER_MODE` 开关保护，自动新建隔离账套并登录。"""
    if not RegistrationService.is_public_register_enabled():
        raise HTTPException(status_code=403, detail=CLOSED_PUBLIC_REGISTER_MESSAGE)
    try:
        ledger_items = [item.model_dump() for item in body.ledgers] if body.ledgers else None
        res = RegistrationService.register_saas_enterprise(
            company_name=body.company_name,
            username=body.username,
            password=body.password,
            phone=body.phone,
            sms_code=body.sms_code,
            accounting_standard=body.accounting_standard,
            display_name=body.display_name,
            account_mode=body.account_mode,
            account_role=body.account_role,
            ledgers=ledger_items,
        )
        user = res["user"]
        access = create_access_token(user)
        refresh = create_refresh_token(user)
        sess_tok = sign_session_cookie(user)
        resp = JSONResponse({
            "success": True,
            "access_token": access,
            "refresh_token": refresh,
            "token_type": "bearer",
            "expires_in": ACCESS_TOKEN_TTL,
            "user": user,
            "ledger": res["ledger"],
            "ledgers": res["ledgers"],
            "entitlement": res.get("entitlement"),
        })
        resp.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=sess_tok,
            max_age=86400,
            path="/",
            httponly=True,
            secure=is_secure_request(request),
            samesite="lax",
        )
        resp.delete_cookie(key=PORTAL_COOKIE_NAME, path="/")
        resp.delete_cookie(key=LEGACY_COOKIE_NAME, path="/")
        return resp
    except Exception as exc:
        raise _map_err(exc)


# ── 3) 客户门户邀请码校验 & 凭邀请码自助设密注册 ──

@reg_router.get("/portal/invites/verify/{code}")
def api_v1_verify_invite(code: str):
    """公开核验客户门户邀请码有效性并返回绑定企业与往来客户信息。"""
    try:
        info = RegistrationService.inspect_portal_invite(code)
        return {"success": True, "data": info}
    except Exception as exc:
        raise _map_err(exc)


@reg_router.post("/portal/auth/register-invite")
def api_v1_register_via_invite(body: PortalInviteRegisterRequest, request: Request):
    """客户凭有效邀请码与短信验证码自助设密注册并直接签发登录态。"""
    try:
        user = RegistrationService.register_via_portal_invite(
            invite_code=body.invite_code,
            username=body.username,
            password=body.password,
            phone=body.phone,
            sms_code=body.sms_code,
            display_name=body.display_name,
        )
        access = create_access_token(user)
        refresh = create_refresh_token(user)
        sess_tok = sign_session_cookie(user)
        portal_tok = sign_portal_cookie(user)
        resp = JSONResponse({
            "success": True,
            "access_token": access,
            "refresh_token": refresh,
            "token_type": "bearer",
            "expires_in": ACCESS_TOKEN_TTL,
            "user": user,
        })
        is_sec = is_secure_request(request)
        resp.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=sess_tok,
            max_age=86400,
            path="/",
            httponly=True,
            secure=is_sec,
            samesite="lax",
        )
        resp.set_cookie(
            key=PORTAL_COOKIE_NAME,
            value=portal_tok,
            max_age=86400,
            path="/",
            httponly=True,
            secure=is_sec,
            samesite="lax",
        )
        return resp
    except Exception as exc:
        raise _map_err(exc)


# ── 4) 客户门户自主提交申请（待会计审批） ──

@reg_router.post("/portal/auth/apply")
def api_v1_portal_apply(body: PortalApplyRequest):
    """无邀请码客户提交门户自助开通申请（待对应账套会计审核绑定）。"""
    try:
        req = RegistrationService.submit_portal_application(
            company_name=body.company_name,
            contact_name=body.contact_name,
            phone=body.phone,
            sms_code=body.sms_code,
            desired_username=body.desired_username,
            password=body.password,
            tax_no=body.tax_no,
            ledger_id=body.ledger_id,
        )
        return {"success": True, "data": req}
    except Exception as exc:
        raise _map_err(exc)


# ── 5) 会计端：邀请码生成/列表/撤销 & 外部申请审批 ──

@reg_router.get("/portal/invites")
def api_v1_list_invites(
    ledger_id: Optional[int] = Query(default=None, gt=0),
    user: dict = Depends(require_api_user),
):
    """由内部会计查询本账套已生成的全部客户门户邀请码列表。"""
    lid = ledger_id if ledger_id is not None else user.get("ledger_id")
    if not lid:
        raise HTTPException(status_code=400, detail="缺少必填参数 ledger_id")
    enforce_ledger_access(user, int(lid), allow_portal=False)
    enforce_permission(user, "view_arap", ledger_id=int(lid))
    items = RegistrationService.list_portal_invites(int(lid))
    return {"success": True, "data": items, "count": len(items)}


@reg_router.post("/portal/invites")
def api_v1_create_invite(
    body: PortalInviteCreateRequest,
    ledger_id: Optional[int] = Query(default=None, gt=0),
    user: dict = Depends(require_api_user),
):
    """由内部会计生成带过期天数与次数上限的客户门户邀请码。"""
    lid = ledger_id if ledger_id is not None else (body.ledger_id or user.get("ledger_id"))
    if not lid:
        raise HTTPException(status_code=400, detail="缺少必填参数 ledger_id")
    enforce_ledger_access(user, int(lid), allow_portal=False)
    enforce_permission(user, "manage_counterparty", ledger_id=int(lid))
    try:
        inv = RegistrationService.create_portal_invite(
            ledger_id=int(lid),
            counterparty_id=body.counterparty_id,
            expire_days=body.expire_days,
            max_uses=body.max_uses,
            note=body.note,
            created_by=user.get("id"),
        )
        return {"success": True, "data": inv}
    except Exception as exc:
        raise _map_err(exc)


@reg_router.post("/portal/invites/{invite_id}/revoke")
def api_v1_revoke_invite(
    invite_id: int,
    ledger_id: Optional[int] = Query(default=None, gt=0),
    user: dict = Depends(require_api_user),
):
    """由内部会计吊销未过期的客户门户邀请码。"""
    lid = ledger_id if ledger_id is not None else user.get("ledger_id")
    if not lid:
        raise HTTPException(status_code=400, detail="缺少必填参数 ledger_id")
    enforce_ledger_access(user, int(lid), allow_portal=False)
    enforce_permission(user, "manage_counterparty", ledger_id=int(lid))
    try:
        res = RegistrationService.revoke_portal_invite(int(lid), invite_id)
        return {"success": True, "data": res}
    except Exception as exc:
        raise _map_err(exc)


@reg_router.get("/portal/registrations")
def api_v1_list_registrations(
    ledger_id: Optional[int] = Query(default=None, gt=0),
    status: Optional[str] = Query(default=None),
    user: dict = Depends(require_api_user),
):
    """由内部会计查询本账套收到的客户自主开通申请列表。"""
    lid = ledger_id if ledger_id is not None else user.get("ledger_id")
    if not lid:
        raise HTTPException(status_code=400, detail="缺少必填参数 ledger_id")
    enforce_ledger_access(user, int(lid), allow_portal=False)
    enforce_permission(user, "view_arap", ledger_id=int(lid))
    items = RegistrationService.list_portal_applications(int(lid), status=status)
    return {"success": True, "data": items, "count": len(items)}


@reg_router.post("/portal/registrations/{request_id}/review")
def api_v1_review_registration(
    request_id: int,
    body: PortalApplicationReviewRequest,
    ledger_id: Optional[int] = Query(default=None, gt=0),
    user: dict = Depends(require_api_user),
):
    """由内部会计审核通过或驳回客户自主开通申请。"""
    lid = ledger_id if ledger_id is not None else (body.ledger_id or user.get("ledger_id"))
    if not lid:
        raise HTTPException(status_code=400, detail="缺少必填参数 ledger_id")
    enforce_ledger_access(user, int(lid), allow_portal=False)
    enforce_permission(user, "manage_counterparty", ledger_id=int(lid))
    try:
        res = RegistrationService.review_portal_application(
            ledger_id=int(lid),
            request_id=request_id,
            action=body.action,
            reviewer_id=user.get("id"),
            counterparty_id=body.counterparty_id,
            auto_create_counterparty=body.auto_create_counterparty,
            review_note=body.review_note,
        )
        return {"success": True, "data": res}
    except Exception as exc:
        raise _map_err(exc)


def register_api_registration(app) -> None:
    """向 FastAPI 应用挂载注册与短信验证码路由组（/api/v1）。"""
    app.include_router(reg_router)
