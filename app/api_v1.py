"""标准 REST API v1 — 认证、往来单位主档与应收应付（AR/AP）业财闭环"""
import asyncio
import json
import logging
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from app.utils.error_messages import friendly_error

from app.security import (
    ACCESS_TOKEN_TTL,
    LEGACY_COOKIE_NAME,
    PORTAL_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    consume_cookie_exchange_token,
    consume_refresh_token,
    create_access_token,
    create_refresh_token,
    enforce_ledger_access,
    enforce_permission,
    get_client_ip,
    is_secure_request,
    login_rate_limiter,
    require_api_user,
    revoke_request_tokens,
    revoke_token,
    sign_portal_cookie,
    sign_session_cookie,
)
from app.services.arap_service import ArApService
from app.services.auth_service import AuthService, ROLE_ADMIN, ROLE_CLIENT_PORTAL
from app.services.backup import create_hot_backup_gz_bytes
from app.services.counterparty_service import CounterpartyService
from app.services.entitlement_service import EntitlementService
from app.services.group_cockpit_service import GroupCockpitService
from app.services.idempotency_service import IdempotencyService
from app.services.invoice_service import InvoiceService


# ── Pydantic v2 请求契约 ──

class LoginRequest(BaseModel):
    """标准密码登录请求载荷模型。"""
    username: str = Field(..., min_length=1, max_length=120)
    password: str = Field(..., min_length=1, max_length=256)


class ChangeOwnPasswordRequest(BaseModel):
    """已登录内部用户自助修改本人密码请求载荷模型。"""
    old_password: str = Field(..., min_length=1, max_length=256)
    new_password: str = Field(..., min_length=8, max_length=128)


class RefreshRequest(BaseModel):
    """刷新令牌轮换请求载荷模型。"""
    refresh_token: str = Field(..., min_length=10)


class CookieExchangeRequest(BaseModel):
    """一次性令牌换取服务端 HttpOnly Cookie 的请求载荷模型。"""
    token: str = Field(..., min_length=10)


class CounterpartyCreate(BaseModel):
    """新建往来单位主档请求载荷模型。"""
    ledger_id: int = Field(..., gt=0)
    code: str = Field(..., min_length=1, max_length=64)
    name: str = Field(..., min_length=1, max_length=200)
    short_name: str = Field(default="", max_length=100)
    role_type: str = Field(default="customer")
    tax_no: str = Field(default="", max_length=64)
    invoice_title: str = Field(default="", max_length=200)
    bank_name: str = Field(default="", max_length=200)
    bank_account: str = Field(default="", max_length=64)
    contact_name: str = Field(default="", max_length=100)
    contact_phone: str = Field(default="", max_length=64)
    contact_email: str = Field(default="", max_length=128)
    address: str = Field(default="", max_length=300)
    credit_limit_fen: int = Field(default=0, ge=0)
    payment_term_days: int = Field(default=30, ge=0, le=3650)
    status: str = Field(default="active")
    remark: str = Field(default="", max_length=1000)


class CounterpartyUpdate(BaseModel):
    """部分更新往来单位主档请求载荷模型。"""
    ledger_id: Optional[int] = Field(default=None, gt=0)
    code: Optional[str] = Field(default=None, min_length=1, max_length=64)
    name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    short_name: Optional[str] = Field(default=None, max_length=100)
    role_type: Optional[str] = None
    tax_no: Optional[str] = Field(default=None, max_length=64)
    invoice_title: Optional[str] = Field(default=None, max_length=200)
    bank_name: Optional[str] = Field(default=None, max_length=200)
    bank_account: Optional[str] = Field(default=None, max_length=64)
    contact_name: Optional[str] = Field(default=None, max_length=100)
    contact_phone: Optional[str] = Field(default=None, max_length=64)
    contact_email: Optional[str] = Field(default=None, max_length=128)
    address: Optional[str] = Field(default=None, max_length=300)
    credit_limit_fen: Optional[int] = Field(default=None, ge=0)
    payment_term_days: Optional[int] = Field(default=None, ge=0, le=3650)
    status: Optional[str] = None
    remark: Optional[str] = Field(default=None, max_length=1000)


class BillCreate(BaseModel):
    """新建应收/应付单据请求载荷模型。"""
    ledger_id: int = Field(..., gt=0)
    bill_type: str = Field(..., pattern="^(receivable|payable)$")
    counterparty_id: int = Field(..., gt=0)
    bill_date: str = Field(..., min_length=8, max_length=20)
    due_date: Optional[str] = Field(default=None, max_length=20)
    total_amount_fen: int = Field(..., gt=0)
    contract_no: str = Field(default="", max_length=120)
    invoice_id: Optional[int] = Field(default=None, gt=0)
    subject_code: str = Field(default="", max_length=32)
    ar_ap_subject_code: str = Field(default="", max_length=32)
    summary: str = Field(default="", max_length=500)
    description: str = Field(default="", max_length=500)
    portal_visible: bool = True


class BillVisibilityRequest(BaseModel):
    """切换单据客户门户可见性请求载荷模型。"""
    ledger_id: Optional[int] = Field(default=None, gt=0)
    portal_visible: bool


class InvoiceCreateV1(BaseModel):
    """标准 v1 接口新增发票请求载荷模型。"""
    ledger_id: int = Field(..., gt=0)
    invoice_type: str = Field(..., pattern="^(input|output)$")
    invoice_no: str = Field(..., min_length=1, max_length=64)
    invoice_code: str = Field(default="", max_length=64)
    invoice_date: str = Field(..., min_length=8, max_length=20)
    seller_name: str = Field(default="", max_length=200)
    seller_tax_no: str = Field(default="", max_length=64)
    buyer_name: str = Field(default="", max_length=200)
    buyer_tax_no: str = Field(default="", max_length=64)
    total_amount: float = Field(..., gt=0)
    tax_amount: float = Field(default=0.0, ge=0)
    total_with_tax: Optional[float] = Field(default=None, gt=0)
    remark: str = Field(default="", max_length=500)
    counterparty_id: Optional[int] = Field(default=None, gt=0)


class BillConfirmRequest(BaseModel):
    """应收/应付单据确认立账请求载荷模型。"""
    ledger_id: Optional[int] = Field(default=None, gt=0)
    auto_voucher: bool = True
    direct_post: bool = False


class BillSettleRequest(BaseModel):
    """应收/应付单据收付款核销请求载荷模型。"""
    ledger_id: Optional[int] = Field(default=None, gt=0)
    amount_fen: int = Field(..., gt=0)
    settlement_date: str = Field(..., min_length=8, max_length=20)
    payment_method: str = Field(default="bank", max_length=32)
    bank_account_id: Optional[int] = Field(default=None, gt=0)
    auto_voucher: bool = True
    direct_post: bool = False
    idempotency_key: Optional[str] = Field(default=None, max_length=128)
    remark: str = Field(default="", max_length=500)


class BillVoidRequest(BaseModel):
    """作废应收/应付单据请求载荷模型。"""
    ledger_id: Optional[int] = Field(default=None, gt=0)


class LicenseRedeemRequest(BaseModel):
    """自助兑换套餐激活卡密请求载荷模型。"""
    code: str = Field(..., min_length=8, max_length=64)


class AdminLicenseGenerateRequest(BaseModel):
    """超级管理员批量生成激活卡密请求载荷模型。"""
    plan_code: str = Field(..., pattern="^(trial|free|pro|business|agency)$")
    duration_days: int = Field(default=365, ge=0, le=3650)
    count: int = Field(default=1, ge=1, le=50)
    max_ledgers: Optional[int] = Field(default=None)
    max_members: Optional[int] = Field(default=None)
    valid_days: Optional[int] = Field(default=None, ge=1, le=3650)
    batch_note: str = Field(default="", max_length=300)


class AdminEntitlementAssignRequest(BaseModel):
    """超级管理员手动调整租户套餐权益请求载荷模型。"""
    owner_user_id: int = Field(..., gt=0)
    plan_code: str = Field(..., pattern="^(trial|free|pro|business|agency)$")
    duration_days: Optional[int] = Field(default=None, ge=-3650, le=3650)
    status: str = Field(default="active", pattern="^(active|expired_readonly|suspended)$")
    max_ledgers: Optional[int] = Field(default=None)
    max_members: Optional[int] = Field(default=None)
    max_ocr_per_month: Optional[int] = Field(default=None)
    note: str = Field(default="", max_length=500)


# ── 工具函数 ──

def _enforce_write_entitlement(user: dict, ledger_id: int, action_label: str = "执行写入操作") -> None:
    """在 REST API 写路由中统一校验企业套餐到期只读保护（到期转只读时返回 HTTP 403）。"""
    try:
        EntitlementService.assert_write_allowed(user, ledger_id=ledger_id, action_label=action_label)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))


def _resolve_ledger_id(user: dict, query_ledger_id: Optional[int], body_ledger_id: Optional[int] = None) -> int:
    """解析并校验当前请求的目标账套 ID，支持多账套 `user_ledgers` 授权并强制执行跨未授权账套守卫。"""
    lid = query_ledger_id if query_ledger_id is not None else body_ledger_id
    if lid is None:
        lid = user.get("ledger_id")
    if lid is None:
        auth_lids = AuthService.get_authorized_ledger_ids(user)
        lid = auth_lids[0] if auth_lids else None
    if lid is None:
        raise HTTPException(status_code=400, detail="缺少必填参数 ledger_id")
    lid = int(lid)
    if lid <= 0:
        raise HTTPException(status_code=400, detail="ledger_id 必须为正整数")
    enforce_ledger_access(user, lid, allow_portal=False)
    return lid


logger = logging.getLogger(__name__)


def _map_domain_error(exc: Exception) -> HTTPException:
    """将业务层领域异常统一映射为标准 FastAPI HTTPException 状态码（500 脱敏不泄露内部细节）。"""
    if isinstance(exc, HTTPException):
        return exc
    if isinstance(exc, LookupError) or isinstance(exc, FileNotFoundError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, PermissionError):
        return HTTPException(status_code=403, detail=str(exc))
    if isinstance(exc, ValueError):
        return HTTPException(status_code=400, detail=str(exc))
    return HTTPException(status_code=500, detail=friendly_error(exc, "财务接口服务", logger_obj=logger))


# ── 路由定义 ──

router = APIRouter(prefix="/api/v1", tags=["Customer & AR/AP Backend v1"])


# 1) 认证接口（sync def 由 FastAPI 派发线程池，使 bcrypt 与同步 DB I/O 绝不阻塞事件循环）
@router.post("/auth/login")
def api_v1_login(body: LoginRequest, request: Request):
    """统一密码登录接口：校验防爆破限流、签发 JWT 令牌对与 HttpOnly 会话 Cookie。"""
    uname = body.username.strip()
    ip = get_client_ip(request)
    login_rate_limiter.check_allowed(ip, uname)

    user = AuthService.authenticate(uname, body.password)
    if not user:
        left = login_rate_limiter.record_failure(ip, uname)
        hint = f"（还可重试 {left} 次）" if left > 0 else "（账号已临时锁定）"
        raise HTTPException(status_code=401, detail=f"用户名或密码错误{hint}")

    login_rate_limiter.record_success(ip, uname)
    access_token = create_access_token(user)
    refresh_token = create_refresh_token(user)
    sess_token = sign_session_cookie(user)

    resp = JSONResponse({
        "success": True,
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": "bearer",
        "expires_in": ACCESS_TOKEN_TTL,
        "user": {
            "id": user["id"],
            "username": user["username"],
            "role": user["role"],
            "role_label": user.get("role_label") or AuthService.get_role_label(user["role"]),
            "ledger_id": user.get("ledger_id"),
            "account_mode": user.get("account_mode", "single"),
            "authorized_ledger_ids": user.get("authorized_ledger_ids") or [],
            "counterparty_id": user.get("counterparty_id"),
            "display_name": user.get("display_name"),
        },
    })
    resp.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=sess_token,
        max_age=86400,
        path="/",
        httponly=True,
        secure=is_secure_request(request),
        samesite="lax",
    )
    if user.get("role") != "client_portal":
        resp.delete_cookie(key=PORTAL_COOKIE_NAME, path="/")
    resp.delete_cookie(key=LEGACY_COOKIE_NAME, path="/")
    return resp


@router.post("/auth/exchange-cookie")
def api_v1_exchange_cookie(body: CookieExchangeRequest, request: Request):
    """用 30 秒一次性 cookie_exchange 令牌换取服务端 HttpOnly 会话 Cookie（消除前端 document.cookie 暴露）。"""
    user = consume_cookie_exchange_token(body.token)
    sess_token = sign_session_cookie(user, ttl_seconds=86400)
    is_sec = is_secure_request(request)
    auth_lids = AuthService.get_authorized_ledger_ids(user)
    resp = JSONResponse({
        "success": True,
        "user": {
            "id": user["id"],
            "username": user["username"],
            "role": user["role"],
            "role_label": AuthService.get_role_label(user["role"]),
            "ledger_id": user.get("ledger_id"),
            "account_mode": user.get("account_mode", "single"),
            "authorized_ledger_ids": auth_lids,
            "counterparty_id": user.get("counterparty_id"),
        },
    })
    resp.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=sess_token,
        max_age=86400,
        path="/",
        httponly=True,
        secure=is_sec,
        samesite="lax",
    )
    if user.get("role") == "client_portal":
        resp.set_cookie(
            key=PORTAL_COOKIE_NAME,
            value=sign_portal_cookie(user, ttl_seconds=86400),
            max_age=86400,
            path="/",
            httponly=True,
            secure=is_sec,
            samesite="lax",
        )
    else:
        resp.delete_cookie(key=PORTAL_COOKIE_NAME, path="/")
    # 顺手清理旧版非 HttpOnly sess Cookie
    resp.delete_cookie(key=LEGACY_COOKIE_NAME, path="/")
    return resp


@router.post("/auth/refresh")
def api_v1_refresh(body: RefreshRequest):
    # 原子校验并一次性吊销旧 refresh_token（防并发重放与吊销失败时静默签发）
    """刷新令牌轮换接口：原子消费旧 refresh_token 并签发全新令牌对。"""
    user_payload = consume_refresh_token(body.refresh_token, reason="refresh_rotate")
    new_access = create_access_token(user_payload)
    new_refresh = create_refresh_token(user_payload)
    return {
        "success": True,
        "access_token": new_access,
        "refresh_token": new_refresh,
        "token_type": "bearer",
        "expires_in": ACCESS_TOKEN_TTL,
    }


@router.post("/auth/logout")
async def api_v1_logout(request: Request):
    """统一退出登录接口：吊销当前访问/刷新令牌并清除浏览器会话 Cookie。"""
    extra_refresh = None
    try:
        raw_body = await request.body()
        if raw_body:
            parsed = json.loads(raw_body.decode("utf-8"))
            if isinstance(parsed, dict) and parsed.get("refresh_token"):
                extra_refresh = str(parsed["refresh_token"])
    except Exception:
        pass

    def _revoke_all() -> int:
        """同步吊销请求携带的所有访问令牌及请求体中附带的刷新令牌。"""
        cnt = revoke_request_tokens(request, reason="logout")
        if extra_refresh and revoke_token(extra_refresh, reason="logout"):
            cnt += 1
        return cnt

    revoked = await asyncio.to_thread(_revoke_all)
    resp = JSONResponse({"success": True, "message": "已退出登录", "revoked_tokens": revoked})
    resp.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    resp.delete_cookie(key=PORTAL_COOKIE_NAME, path="/")
    resp.delete_cookie(key=LEGACY_COOKIE_NAME, path="/")
    return resp


@router.post("/auth/password/change")
def api_v1_change_own_password(
    body: ChangeOwnPasswordRequest,
    request: Request,
    user: dict = Depends(require_api_user),
):
    """任意已登录内部角色自助修改本人密码：原子递增 token_version 作废旧设备并立即刷新本端 Session Cookie。"""
    if str(user.get("role") or "").strip() == ROLE_CLIENT_PORTAL:
        raise HTTPException(status_code=403, detail="客户门户账号暂不支持通过内部接口改密，请联系专属会计重置")
    try:
        res = AuthService.change_own_password(user, body.old_password, body.new_password)
    except Exception as exc:
        raise _map_domain_error(exc)

    new_user = res["user"]
    access_token = create_access_token(new_user)
    refresh_token = create_refresh_token(new_user)
    sess_token = sign_session_cookie(new_user)
    resp = JSONResponse({
        "success": True,
        "message": res["message"],
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": "bearer",
        "expires_in": ACCESS_TOKEN_TTL,
        "token_version": res["token_version"],
        "user": new_user,
    })
    resp.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=sess_token,
        max_age=86400,
        path="/",
        httponly=True,
        secure=is_secure_request(request),
        samesite="lax",
    )
    resp.delete_cookie(key=LEGACY_COOKIE_NAME, path="/")
    return resp


@router.get("/auth/me")
def api_v1_me(user: dict = Depends(require_api_user)):
    """查询当前已登录用户身份声明及其全部有权访问的账套列表（完整支持多账套 `user_ledgers` 隔离）。"""
    ledgers = AuthService.get_authorized_ledgers(user)
    uid = int(user.get("id") or 0)
    db_user = AuthService.get_by_id(uid) if uid > 0 else None
    enriched_user = {
        **user,
        "role_label": AuthService.get_role_label(user.get("role", "viewer")),
        "account_mode": (db_user.get("account_mode") if db_user else user.get("account_mode", "single")),
        "authorized_ledger_ids": [int(l["id"]) for l in ledgers],
    }
    return {
        "success": True,
        "user": enriched_user,
        "ledgers": [
            {
                "id": l["id"],
                "name": l.get("name", ""),
                "company": l.get("company", ""),
                "role_in_ledger": l.get("role_in_ledger", user.get("role")),
                "is_default": bool(l.get("is_default", False)),
            }
            for l in ledgers
        ],
    }


# 2) 往来单位主档 CRUD（自动同步辅助核算）
@router.get("/counterparties")
def api_v1_list_counterparties(
    ledger_id: Optional[int] = Query(default=None, gt=0),
    role_type: Optional[str] = Query(default=None),
    keyword: Optional[str] = Query(default=None),
    active_only: bool = Query(default=True),
    user: dict = Depends(require_api_user),
):
    """分页查询当前账套下的往来单位（客户/供应商）主档列表。"""
    lid = _resolve_ledger_id(user, ledger_id)
    enforce_permission(user, "view_arap", ledger_id=lid)
    try:
        items = CounterpartyService.list(lid, role_type=role_type, keyword=keyword, active_only=active_only)
        return {"success": True, "data": items, "count": len(items)}
    except Exception as exc:
        raise _map_domain_error(exc)


@router.post("/counterparties")
def api_v1_create_counterparty(
    body: CounterpartyCreate,
    user: dict = Depends(require_api_user),
):
    """新建往来单位主档并同步维护对应辅助核算档案。"""
    lid = _resolve_ledger_id(user, None, body.ledger_id)
    enforce_permission(user, "manage_counterparty", ledger_id=lid)
    _enforce_write_entitlement(user, lid, "新建往来单位")
    try:
        payload = body.model_dump(exclude={"ledger_id"})
        created = CounterpartyService.create(lid, **payload)
        return {"success": True, "data": created}
    except Exception as exc:
        raise _map_domain_error(exc)


@router.get("/counterparties/{cp_id}")
def api_v1_get_counterparty(
    cp_id: int,
    ledger_id: Optional[int] = Query(default=None, gt=0),
    user: dict = Depends(require_api_user),
):
    """查询单个往来单位的完整基础信息与信用账期配置。"""
    lid = _resolve_ledger_id(user, ledger_id)
    enforce_permission(user, "view_arap", ledger_id=lid)
    cp = CounterpartyService.get(lid, cp_id)
    if not cp:
        raise HTTPException(status_code=404, detail="往来单位不存在")
    return {"success": True, "data": cp}


@router.put("/counterparties/{cp_id}")
def api_v1_update_counterparty(
    cp_id: int,
    body: CounterpartyUpdate,
    ledger_id: Optional[int] = Query(default=None, gt=0),
    user: dict = Depends(require_api_user),
):
    """更新指定往来单位主档字段并同步刷新辅助核算名称。"""
    lid = _resolve_ledger_id(user, ledger_id, body.ledger_id)
    enforce_permission(user, "manage_counterparty", ledger_id=lid)
    _enforce_write_entitlement(user, lid, "修改往来单位")
    try:
        updates = body.model_dump(exclude_none=True, exclude={"ledger_id"})
        updated = CounterpartyService.update(lid, cp_id, **updates)
        return {"success": True, "data": updated}
    except Exception as exc:
        raise _map_domain_error(exc)


@router.delete("/counterparties/{cp_id}")
def api_v1_delete_counterparty(
    cp_id: int,
    ledger_id: Optional[int] = Query(default=None, gt=0),
    user: dict = Depends(require_api_user),
):
    """软删除无未清账单的往来单位主档记录。"""
    lid = _resolve_ledger_id(user, ledger_id)
    enforce_permission(user, "manage_counterparty", ledger_id=lid)
    _enforce_write_entitlement(user, lid, "删除往来单位")
    try:
        ok = CounterpartyService.delete(lid, cp_id)
        return {"success": True, "deleted": bool(ok)}
    except Exception as exc:
        raise _map_domain_error(exc)


# 3) 应收应付单据、核销生单、账龄与对账单
@router.get("/arap/bills")
def api_v1_list_bills(
    ledger_id: Optional[int] = Query(default=None, gt=0),
    bill_type: Optional[str] = Query(default=None),
    counterparty_id: Optional[int] = Query(default=None, gt=0),
    status: Optional[str] = Query(default=None),
    limit: int = Query(default=200, ge=1, le=1000),
    user: dict = Depends(require_api_user),
):
    """按类型、状态与往来单位筛选查询应收/应付单据列表。"""
    lid = _resolve_ledger_id(user, ledger_id)
    enforce_permission(user, "view_arap", ledger_id=lid)
    try:
        items = ArApService.list_bills(
            lid, bill_type=bill_type, counterparty_id=counterparty_id, status=status, limit=limit,
        )
        return {"success": True, "data": items, "count": len(items)}
    except Exception as exc:
        raise _map_domain_error(exc)


@router.post("/arap/bills")
def api_v1_create_bill(
    body: BillCreate,
    idempotency_key_header: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    user: dict = Depends(require_api_user),
):
    """创建应收/应付单据，支持 Idempotency-Key 幂等防重复提交。"""
    lid = _resolve_ledger_id(user, None, body.ledger_id)
    enforce_permission(user, "manage_arap", ledger_id=lid)
    _enforce_write_entitlement(user, lid, "新建应收应付单据")
    scope = f"POST:/api/v1/arap/bills:L{lid}"
    req_dict = body.model_dump()
    try:
        replay = IdempotencyService.check_replay(scope, idempotency_key_header, req_dict)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    if replay is not None:
        return JSONResponse(replay["body"], status_code=replay["status_code"])
    try:
        payload = body.model_dump(exclude={"ledger_id", "description"})
        if not payload.get("summary") and body.description:
            payload["summary"] = body.description
        payload["created_by"] = user.get("id")
        bill = ArApService.create_bill(lid, **payload)
        resp_body = {"success": True, "data": bill, "idempotent_replay": False}
        IdempotencyService.save_response(lid, scope, idempotency_key_header, req_dict, resp_body, 200)
        return resp_body
    except Exception as exc:
        raise _map_domain_error(exc)


@router.get("/arap/bills/{bill_id}")
def api_v1_get_bill(
    bill_id: int,
    ledger_id: Optional[int] = Query(default=None, gt=0),
    user: dict = Depends(require_api_user),
):
    """查询单笔应收/应付单据详情及其关联核销记录。"""
    lid = _resolve_ledger_id(user, ledger_id)
    enforce_permission(user, "view_arap", ledger_id=lid)
    bill = ArApService.get_bill(lid, bill_id)
    if not bill:
        raise HTTPException(status_code=404, detail="单据不存在")
    return {"success": True, "data": bill}


@router.post("/arap/bills/{bill_id}/confirm")
def api_v1_confirm_bill(
    bill_id: int,
    body: Optional[BillConfirmRequest] = None,
    ledger_id: Optional[int] = Query(default=None, gt=0),
    idempotency_key_header: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    user: dict = Depends(require_api_user),
):
    """确认应收/应付单据并按需自动生成对应记账凭证（支持幂等键）。"""
    req = body or BillConfirmRequest()
    lid = _resolve_ledger_id(user, ledger_id, req.ledger_id)
    enforce_permission(user, "manage_arap", ledger_id=lid)
    _enforce_write_entitlement(user, lid, "确认应收应付单据")
    if req.direct_post:
        enforce_permission(user, "post_voucher", ledger_id=lid)
    scope = f"POST:/api/v1/arap/bills/{bill_id}/confirm:L{lid}"
    req_dict = req.model_dump()
    try:
        replay = IdempotencyService.check_replay(scope, idempotency_key_header, req_dict)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    if replay is not None:
        return JSONResponse(replay["body"], status_code=replay["status_code"])
    try:
        bill = ArApService.confirm_bill(
            lid,
            bill_id,
            auto_voucher=req.auto_voucher,
            direct_post=req.direct_post,
            user_id=user.get("id"),
        )
        resp_body = {"success": True, "data": bill, "idempotent_replay": False}
        IdempotencyService.save_response(lid, scope, idempotency_key_header, req_dict, resp_body, 200)
        return resp_body
    except Exception as exc:
        raise _map_domain_error(exc)


@router.post("/arap/bills/{bill_id}/settle")
def api_v1_settle_bill(
    bill_id: int,
    body: BillSettleRequest,
    ledger_id: Optional[int] = Query(default=None, gt=0),
    idempotency_key_header: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    user: dict = Depends(require_api_user),
):
    """登记应收收款或应付付款核销并自动过账资金凭证（支持幂等键）。"""
    lid = _resolve_ledger_id(user, ledger_id, body.ledger_id)
    enforce_permission(user, "manage_arap", ledger_id=lid)
    _enforce_write_entitlement(user, lid, "登记收付款核销")
    if body.direct_post:
        enforce_permission(user, "post_voucher", ledger_id=lid)
    idem_key = (idempotency_key_header or body.idempotency_key or "").strip() or None
    try:
        result = ArApService.settle_bill(
            lid,
            bill_id,
            amount_fen=body.amount_fen,
            settlement_date=body.settlement_date,
            payment_method=body.payment_method,
            bank_account_id=body.bank_account_id,
            auto_voucher=body.auto_voucher,
            direct_post=body.direct_post,
            idempotency_key=idem_key,
            remark=body.remark,
            user_id=user.get("id"),
        )
        return {"success": True, "data": result}
    except Exception as exc:
        raise _map_domain_error(exc)


@router.post("/arap/bills/{bill_id}/void")
def api_v1_void_bill(
    bill_id: int,
    body: Optional[BillVoidRequest] = None,
    ledger_id: Optional[int] = Query(default=None, gt=0),
    user: dict = Depends(require_api_user),
):
    """作废未核销状态的应收/应付单据。"""
    req = body or BillVoidRequest()
    lid = _resolve_ledger_id(user, ledger_id, req.ledger_id)
    enforce_permission(user, "manage_arap", ledger_id=lid)
    _enforce_write_entitlement(user, lid, "作废应收应付单据")
    try:
        bill = ArApService.void_bill(lid, bill_id)
        return {"success": True, "data": bill}
    except Exception as exc:
        raise _map_domain_error(exc)


@router.post("/arap/bills/{bill_id}/visibility")
def api_v1_bill_visibility(
    bill_id: int,
    body: BillVisibilityRequest,
    ledger_id: Optional[int] = Query(default=None, gt=0),
    user: dict = Depends(require_api_user),
):
    """设置单笔应收/应付单据是否对外部客户自助门户展示。"""
    lid = _resolve_ledger_id(user, ledger_id, body.ledger_id)
    enforce_permission(user, "manage_arap", ledger_id=lid)
    _enforce_write_entitlement(user, lid, "调整单据门户可见性")
    try:
        bill = ArApService.set_portal_visibility(lid, bill_id, body.portal_visible)
        return {"success": True, "data": bill}
    except Exception as exc:
        raise _map_domain_error(exc)


@router.post("/invoices")
def api_v1_create_invoice(
    body: InvoiceCreateV1,
    idempotency_key_header: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    user: dict = Depends(require_api_user),
):
    """通过标准 REST API 登记发票，支持 Idempotency-Key 幂等防重。"""
    lid = _resolve_ledger_id(user, None, body.ledger_id)
    enforce_permission(user, "manage_invoice", ledger_id=lid)
    _enforce_write_entitlement(user, lid, "登记发票台账")
    scope = f"POST:/api/v1/invoices:L{lid}"
    req_dict = body.model_dump()
    try:
        replay = IdempotencyService.check_replay(scope, idempotency_key_header, req_dict)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    if replay is not None:
        return JSONResponse(replay["body"], status_code=replay["status_code"])
    try:
        tot = body.total_with_tax if body.total_with_tax is not None else round(body.total_amount + body.tax_amount, 2)
        inv = InvoiceService.create(
            lid,
            invoice_type=body.invoice_type,
            invoice_no=body.invoice_no.strip(),
            invoice_code=body.invoice_code.strip(),
            invoice_date=body.invoice_date.strip(),
            seller_name=body.seller_name.strip(),
            seller_tax_no=body.seller_tax_no.strip(),
            buyer_name=body.buyer_name.strip(),
            buyer_tax_no=body.buyer_tax_no.strip(),
            total_amount=body.total_amount,
            tax_amount=body.tax_amount,
            total_with_tax=tot,
            remark=body.remark.strip(),
            counterparty_id=body.counterparty_id,
        )
        resp_body = {"success": True, "data": inv, "idempotent_replay": False}
        IdempotencyService.save_response(lid, scope, idempotency_key_header, req_dict, resp_body, 200)
        return resp_body
    except Exception as exc:
        raise _map_domain_error(exc)


@router.get("/arap/aging")
def api_v1_aging_report(
    ledger_id: Optional[int] = Query(default=None, gt=0),
    bill_type: str = Query(default="receivable", pattern="^(receivable|payable)$"),
    as_of_date: Optional[str] = Query(default=None),
    user: dict = Depends(require_api_user),
):
    """获取当前账套应收/应付六档账龄分析与超信用预警报表。"""
    lid = _resolve_ledger_id(user, ledger_id)
    enforce_permission(user, "view_arap", ledger_id=lid)
    try:
        report = ArApService.get_aging_report(lid, bill_type=bill_type, as_of_date=as_of_date)
        return {"success": True, "data": report}
    except Exception as exc:
        raise _map_domain_error(exc)


@router.get("/arap/statement/{cp_id}")
def api_v1_statement(
    cp_id: int,
    ledger_id: Optional[int] = Query(default=None, gt=0),
    bill_type: str = Query(default="receivable", pattern="^(receivable|payable)$"),
    start_date: Optional[str] = Query(default=None),
    end_date: Optional[str] = Query(default=None),
    user: dict = Depends(require_api_user),
):
    """获取指定往来单位在日期区间内的在线对账单汇总与明细。"""
    lid = _resolve_ledger_id(user, ledger_id)
    enforce_permission(user, "view_arap", ledger_id=lid)
    try:
        stmt = ArApService.get_statement(
            lid, cp_id, bill_type=bill_type, start_date=start_date, end_date=end_date,
        )
        return {"success": True, "data": stmt}
    except Exception as exc:
        raise _map_domain_error(exc)


# 4) 商业套餐权益、激活卡密与多公司集团总览接口
@router.get("/entitlement/me")
def api_v1_entitlement_me(
    ledger_id: Optional[int] = Query(default=None, gt=0),
    user: dict = Depends(require_api_user),
):
    """查询当前已登录用户或指定账套的企业套餐权益、三项配额用量与功能开关清单。"""
    if ledger_id is not None:
        enforce_ledger_access(user, int(ledger_id), allow_portal=True)
    try:
        summary = EntitlementService.get_entitlement_summary(user, ledger_id=ledger_id)
        return {
            "success": True,
            "data": summary,
            "plans": EntitlementService.get_plan_catalog(),
        }
    except Exception as exc:
        raise _map_domain_error(exc)


@router.post("/entitlement/redeem")
def api_v1_entitlement_redeem(
    body: LicenseRedeemRequest,
    user: dict = Depends(require_api_user),
):
    """企业老板/企业主/财务主管自助输入激活卡密升级或续费套餐（原子单次核销防并发双兑）。"""
    try:
        result = EntitlementService.redeem_license_key(user, body.code)
        return {"success": True, "data": result}
    except Exception as exc:
        raise _map_domain_error(exc)


@router.get("/admin/entitlements")
def api_v1_admin_list_entitlements(
    limit: int = Query(default=200, ge=1, le=500),
    user: dict = Depends(require_api_user),
):
    """平台超级管理员查询全平台企业租户套餐权益与实时配额总览（非 admin 必返 403）。"""
    try:
        items = EntitlementService.list_tenant_entitlements(user, limit=limit)
        return {"success": True, "data": items, "count": len(items)}
    except Exception as exc:
        raise _map_domain_error(exc)


@router.post("/admin/entitlements")
def api_v1_admin_assign_entitlement(
    body: AdminEntitlementAssignRequest,
    user: dict = Depends(require_api_user),
):
    """平台超级管理员手动调整指定企业主的套餐档位、到期天数或启停状态（非 admin 必返 403）。"""
    try:
        summary = EntitlementService.admin_assign_plan(
            user,
            body.owner_user_id,
            body.plan_code,
            duration_days=body.duration_days,
            status=body.status,
            max_ledgers=body.max_ledgers,
            max_members=body.max_members,
            max_ocr_per_month=body.max_ocr_per_month,
            note=body.note,
        )
        return {"success": True, "data": summary}
    except Exception as exc:
        raise _map_domain_error(exc)


@router.get("/admin/license-keys")
def api_v1_admin_list_license_keys(
    status: Optional[str] = Query(default=None),
    limit: int = Query(default=200, ge=1, le=500),
    user: dict = Depends(require_api_user),
):
    """平台超级管理员查询激活卡密脱敏台账（仅返脱敏前缀与状态，非 admin 必返 403）。"""
    try:
        items = EntitlementService.list_license_keys(user, status=status, limit=limit)
        return {"success": True, "data": items, "count": len(items)}
    except Exception as exc:
        raise _map_domain_error(exc)


@router.post("/admin/license-keys")
def api_v1_admin_generate_license_keys(
    body: AdminLicenseGenerateRequest,
    user: dict = Depends(require_api_user),
):
    """平台超级管理员批量签发 HMAC-SHA256 激活卡密（明文仅生成瞬间返回一次，非 admin 必返 403）。"""
    try:
        keys = EntitlementService.generate_license_keys(
            user,
            body.plan_code,
            duration_days=body.duration_days,
            count=body.count,
            max_ledgers=body.max_ledgers,
            max_members=body.max_members,
            batch_note=body.batch_note,
            valid_days=body.valid_days,
        )
        return {"success": True, "data": keys, "count": len(keys)}
    except Exception as exc:
        raise _map_domain_error(exc)


@router.post("/admin/license-keys/{key_id}/revoke")
def api_v1_admin_revoke_license_key(
    key_id: int,
    user: dict = Depends(require_api_user),
):
    """平台超级管理员作废指定未使用激活卡密（非 admin 必返 403）。"""
    try:
        res = EntitlementService.revoke_license_key(user, key_id)
        return {"success": True, "data": res}
    except Exception as exc:
        raise _map_domain_error(exc)


@router.get("/admin/backup/download")
def api_v1_admin_backup_download(
    user: dict = Depends(require_api_user),
):
    """平台超级管理员一键在线热备并下载 `.db.gz` 压缩快照（仅 ROLE_ADMIN + backup_restore，非 admin 必返 403）。"""
    if str(user.get("role") or "").strip() != ROLE_ADMIN:
        raise HTTPException(status_code=403, detail="仅平台超级管理员可执行全库在线热备下载")
    enforce_permission(user, "backup_restore")
    try:
        filename, gz_bytes = create_hot_backup_gz_bytes(user)
    except Exception as exc:
        raise _map_domain_error(exc)
    return Response(
        content=gz_bytes,
        media_type="application/gzip",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/group/overview")
def api_v1_group_overview(
    year: Optional[int] = Query(default=None, ge=2000, le=2100),
    month: Optional[int] = Query(default=None, ge=1, le=12),
    user: dict = Depends(require_api_user),
):
    """多公司集团总览驾驶舱只读聚合接口（严格隔离仅聚合当前操作者已授权公司，严禁跨租户泄露）。"""
    try:
        overview = GroupCockpitService.get_group_overview(user, year=year, month=month)
        return {"success": True, "data": overview}
    except Exception as exc:
        raise _map_domain_error(exc)


def register_api_v1(app) -> None:
    """将 /api/v1/*、二期 /api/v1/portal/* 及注册/短信 API 挂载至 FastAPI / NiceGUI 应用。"""
    app.include_router(router)
    from app.api_portal import register_api_portal
    register_api_portal(app)
    from app.api_registration import register_api_registration
    register_api_registration(app)
