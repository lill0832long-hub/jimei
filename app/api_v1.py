"""标准 REST API v1 — 认证、往来单位主档与应收应付（AR/AP）业财闭环"""
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.security import (
    ACCESS_TOKEN_TTL,
    LEGACY_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    create_access_token,
    create_refresh_token,
    decode_jwt,
    enforce_ledger_access,
    enforce_permission,
    require_api_user,
    sign_session_cookie,
)
from app.services.arap_service import ArApService
from app.services.auth_service import AuthService
from app.services.counterparty_service import CounterpartyService
from app.services.ledger_service import LedgerService


# ── Pydantic v2 请求契约 ──

class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=120)
    password: str = Field(..., min_length=1, max_length=256)


class RefreshRequest(BaseModel):
    refresh_token: str = Field(..., min_length=10)


class CounterpartyCreate(BaseModel):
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


class BillConfirmRequest(BaseModel):
    ledger_id: Optional[int] = Field(default=None, gt=0)
    auto_voucher: bool = True
    direct_post: bool = False


class BillSettleRequest(BaseModel):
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
    ledger_id: Optional[int] = Field(default=None, gt=0)


# ── 工具函数 ──

def _resolve_ledger_id(user: dict, query_ledger_id: Optional[int], body_ledger_id: Optional[int] = None) -> int:
    lid = query_ledger_id if query_ledger_id is not None else body_ledger_id
    if lid is None:
        lid = user.get("ledger_id")
    if lid is None:
        raise HTTPException(status_code=400, detail="缺少必填参数 ledger_id")
    lid = int(lid)
    if lid <= 0:
        raise HTTPException(status_code=400, detail="ledger_id 必须为正整数")
    enforce_ledger_access(user, lid, allow_portal=False)
    return lid


def _map_domain_error(exc: Exception) -> HTTPException:
    if isinstance(exc, HTTPException):
        return exc
    if isinstance(exc, LookupError) or isinstance(exc, FileNotFoundError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, PermissionError):
        return HTTPException(status_code=403, detail=str(exc))
    if isinstance(exc, ValueError):
        return HTTPException(status_code=400, detail=str(exc))
    return HTTPException(status_code=500, detail=f"服务内部异常: {exc}")


# ── 路由定义 ──

router = APIRouter(prefix="/api/v1", tags=["Customer & AR/AP Backend v1"])


# 1) 认证接口
@router.post("/auth/login")
async def api_v1_login(body: LoginRequest):
    user = AuthService.authenticate(body.username.strip(), body.password)
    if not user:
        raise HTTPException(status_code=401, detail="用户名或密码错误")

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
            "ledger_id": user.get("ledger_id"),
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
        samesite="lax",
    )
    return resp


@router.post("/auth/refresh")
async def api_v1_refresh(body: RefreshRequest):
    try:
        claims = decode_jwt(body.refresh_token, expected_type="refresh")
    except PermissionError as exc:
        raise HTTPException(status_code=401, detail=str(exc))

    uid = claims.get("id")
    fresh_user = AuthService.get_by_id(uid) if uid else None
    if fresh_user is not None:
        if not fresh_user.get("is_active", 1):
            raise HTTPException(status_code=401, detail="账号已停用")
        user_payload = fresh_user
    else:
        user_payload = {
            "id": claims.get("id", 0),
            "username": claims.get("username", ""),
            "role": claims.get("role", "viewer"),
            "ledger_id": claims.get("ledger_id"),
            "counterparty_id": claims.get("counterparty_id"),
        }

    new_access = create_access_token(user_payload)
    return {
        "success": True,
        "access_token": new_access,
        "token_type": "bearer",
        "expires_in": ACCESS_TOKEN_TTL,
    }


@router.post("/auth/logout")
async def api_v1_logout():
    resp = JSONResponse({"success": True, "message": "已退出登录"})
    resp.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    resp.delete_cookie(key=LEGACY_COOKIE_NAME, path="/")
    return resp


@router.get("/auth/me")
async def api_v1_me(user: dict = Depends(require_api_user)):
    ledgers = LedgerService.get_all() or []
    if user.get("role") != "admin" and user.get("ledger_id") is not None:
        ledgers = [l for l in ledgers if int(l["id"]) == int(user["ledger_id"])]
    return {
        "success": True,
        "user": user,
        "ledgers": [{"id": l["id"], "name": l.get("name", "")} for l in ledgers],
    }


# 2) 往来单位主档 CRUD（自动同步辅助核算）
@router.get("/counterparties")
async def api_v1_list_counterparties(
    ledger_id: Optional[int] = Query(default=None, gt=0),
    role_type: Optional[str] = Query(default=None),
    keyword: Optional[str] = Query(default=None),
    active_only: bool = Query(default=True),
    user: dict = Depends(require_api_user),
):
    lid = _resolve_ledger_id(user, ledger_id)
    enforce_permission(user, "view_arap")
    try:
        items = CounterpartyService.list(lid, role_type=role_type, keyword=keyword, active_only=active_only)
        return {"success": True, "data": items, "count": len(items)}
    except Exception as exc:
        raise _map_domain_error(exc)


@router.post("/counterparties")
async def api_v1_create_counterparty(
    body: CounterpartyCreate,
    user: dict = Depends(require_api_user),
):
    lid = _resolve_ledger_id(user, None, body.ledger_id)
    enforce_permission(user, "manage_counterparty")
    try:
        payload = body.model_dump(exclude={"ledger_id"})
        created = CounterpartyService.create(lid, **payload)
        return {"success": True, "data": created}
    except Exception as exc:
        raise _map_domain_error(exc)


@router.get("/counterparties/{cp_id}")
async def api_v1_get_counterparty(
    cp_id: int,
    ledger_id: Optional[int] = Query(default=None, gt=0),
    user: dict = Depends(require_api_user),
):
    lid = _resolve_ledger_id(user, ledger_id)
    enforce_permission(user, "view_arap")
    cp = CounterpartyService.get(lid, cp_id)
    if not cp:
        raise HTTPException(status_code=404, detail="往来单位不存在")
    return {"success": True, "data": cp}


@router.put("/counterparties/{cp_id}")
async def api_v1_update_counterparty(
    cp_id: int,
    body: CounterpartyUpdate,
    ledger_id: Optional[int] = Query(default=None, gt=0),
    user: dict = Depends(require_api_user),
):
    lid = _resolve_ledger_id(user, ledger_id, body.ledger_id)
    enforce_permission(user, "manage_counterparty")
    try:
        updates = body.model_dump(exclude_none=True, exclude={"ledger_id"})
        updated = CounterpartyService.update(lid, cp_id, **updates)
        return {"success": True, "data": updated}
    except Exception as exc:
        raise _map_domain_error(exc)


@router.delete("/counterparties/{cp_id}")
async def api_v1_delete_counterparty(
    cp_id: int,
    ledger_id: Optional[int] = Query(default=None, gt=0),
    user: dict = Depends(require_api_user),
):
    lid = _resolve_ledger_id(user, ledger_id)
    enforce_permission(user, "manage_counterparty")
    try:
        ok = CounterpartyService.delete(lid, cp_id)
        return {"success": True, "deleted": bool(ok)}
    except Exception as exc:
        raise _map_domain_error(exc)


# 3) 应收应付单据、核销生单、账龄与对账单
@router.get("/arap/bills")
async def api_v1_list_bills(
    ledger_id: Optional[int] = Query(default=None, gt=0),
    bill_type: Optional[str] = Query(default=None),
    counterparty_id: Optional[int] = Query(default=None, gt=0),
    status: Optional[str] = Query(default=None),
    limit: int = Query(default=200, ge=1, le=1000),
    user: dict = Depends(require_api_user),
):
    lid = _resolve_ledger_id(user, ledger_id)
    enforce_permission(user, "view_arap")
    try:
        items = ArApService.list_bills(
            lid, bill_type=bill_type, counterparty_id=counterparty_id, status=status, limit=limit,
        )
        return {"success": True, "data": items, "count": len(items)}
    except Exception as exc:
        raise _map_domain_error(exc)


@router.post("/arap/bills")
async def api_v1_create_bill(
    body: BillCreate,
    user: dict = Depends(require_api_user),
):
    lid = _resolve_ledger_id(user, None, body.ledger_id)
    enforce_permission(user, "manage_arap")
    try:
        payload = body.model_dump(exclude={"ledger_id", "description"})
        if not payload.get("summary") and body.description:
            payload["summary"] = body.description
        payload["created_by"] = user.get("id")
        bill = ArApService.create_bill(lid, **payload)
        return {"success": True, "data": bill}
    except Exception as exc:
        raise _map_domain_error(exc)


@router.get("/arap/bills/{bill_id}")
async def api_v1_get_bill(
    bill_id: int,
    ledger_id: Optional[int] = Query(default=None, gt=0),
    user: dict = Depends(require_api_user),
):
    lid = _resolve_ledger_id(user, ledger_id)
    enforce_permission(user, "view_arap")
    bill = ArApService.get_bill(lid, bill_id)
    if not bill:
        raise HTTPException(status_code=404, detail="单据不存在")
    return {"success": True, "data": bill}


@router.post("/arap/bills/{bill_id}/confirm")
async def api_v1_confirm_bill(
    bill_id: int,
    body: Optional[BillConfirmRequest] = None,
    ledger_id: Optional[int] = Query(default=None, gt=0),
    user: dict = Depends(require_api_user),
):
    req = body or BillConfirmRequest()
    lid = _resolve_ledger_id(user, ledger_id, req.ledger_id)
    enforce_permission(user, "manage_arap")
    if req.direct_post:
        enforce_permission(user, "post_voucher")
    try:
        bill = ArApService.confirm_bill(
            lid,
            bill_id,
            auto_voucher=req.auto_voucher,
            direct_post=req.direct_post,
            user_id=user.get("id"),
        )
        return {"success": True, "data": bill}
    except Exception as exc:
        raise _map_domain_error(exc)


@router.post("/arap/bills/{bill_id}/settle")
async def api_v1_settle_bill(
    bill_id: int,
    body: BillSettleRequest,
    ledger_id: Optional[int] = Query(default=None, gt=0),
    idempotency_key_header: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    user: dict = Depends(require_api_user),
):
    lid = _resolve_ledger_id(user, ledger_id, body.ledger_id)
    enforce_permission(user, "manage_arap")
    if body.direct_post:
        enforce_permission(user, "post_voucher")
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
async def api_v1_void_bill(
    bill_id: int,
    body: Optional[BillVoidRequest] = None,
    ledger_id: Optional[int] = Query(default=None, gt=0),
    user: dict = Depends(require_api_user),
):
    req = body or BillVoidRequest()
    lid = _resolve_ledger_id(user, ledger_id, req.ledger_id)
    enforce_permission(user, "manage_arap")
    try:
        bill = ArApService.void_bill(lid, bill_id)
        return {"success": True, "data": bill}
    except Exception as exc:
        raise _map_domain_error(exc)


@router.get("/arap/aging")
async def api_v1_aging_report(
    ledger_id: Optional[int] = Query(default=None, gt=0),
    bill_type: str = Query(default="receivable", pattern="^(receivable|payable)$"),
    as_of_date: Optional[str] = Query(default=None),
    user: dict = Depends(require_api_user),
):
    lid = _resolve_ledger_id(user, ledger_id)
    enforce_permission(user, "view_arap")
    try:
        report = ArApService.get_aging_report(lid, bill_type=bill_type, as_of_date=as_of_date)
        return {"success": True, "data": report}
    except Exception as exc:
        raise _map_domain_error(exc)


@router.get("/arap/statement/{cp_id}")
async def api_v1_statement(
    cp_id: int,
    ledger_id: Optional[int] = Query(default=None, gt=0),
    bill_type: str = Query(default="receivable", pattern="^(receivable|payable)$"),
    start_date: Optional[str] = Query(default=None),
    end_date: Optional[str] = Query(default=None),
    user: dict = Depends(require_api_user),
):
    lid = _resolve_ledger_id(user, ledger_id)
    enforce_permission(user, "view_arap")
    try:
        stmt = ArApService.get_statement(
            lid, cp_id, bill_type=bill_type, start_date=start_date, end_date=end_date,
        )
        return {"success": True, "data": stmt}
    except Exception as exc:
        raise _map_domain_error(exc)


def register_api_v1(app) -> None:
    """将 /api/v1/* 及二期 /api/v1/portal/* 路由挂载至 FastAPI / NiceGUI 应用。"""
    app.include_router(router)
    from app.api_portal import register_api_portal
    register_api_portal(app)
