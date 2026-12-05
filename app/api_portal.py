"""二期外部客户自助门户 REST API（/api/v1/portal/*）— 严守 client_portal 行级隔离与会计协同鉴权"""
import asyncio
import json
import logging
import re
import urllib.parse
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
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
    enforce_portal_scope,
    get_client_ip,
    is_secure_request,
    login_rate_limiter,
    require_api_user,
    require_portal_user,
    revoke_request_tokens,
    revoke_token,
    sign_portal_cookie,
)
from app.services.auth_service import AuthService
from app.services.portal_service import PortalService
from app.services.storage_service import MAX_FILE_BYTES, StorageService

portal_router = APIRouter(prefix="/api/v1/portal", tags=["Client Self-Service Portal v1"])
logger = logging.getLogger(__name__)
_UPLOAD_CHUNK_BYTES = 64 * 1024


def _enforce_portal_write_access(user: dict, ledger_id: int) -> None:
    """校验客户门户写操作权限：外部客户放行其行级范围，内部只读角色（老板/只读顾问等）强制拒绝写操作。"""
    if user.get("role") != "client_portal":
        enforce_permission(user, "manage_arap", ledger_id=int(ledger_id))


async def _read_upload_bounded(upload: UploadFile, max_bytes: int = MAX_FILE_BYTES) -> bytes:
    """分块流式读取上传文件，先检已知 size 并在读取中超限即中止抛出 HTTP 413，防止大文件 OOM。"""
    known_size = getattr(upload, "size", None)
    if known_size is not None and int(known_size) > max_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"单个文件大小不能超过 {max_bytes // (1024 * 1024)} MB",
        )
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await upload.read(_UPLOAD_CHUNK_BYTES)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"单个文件大小不能超过 {max_bytes // (1024 * 1024)} MB",
            )
        chunks.append(chunk)
    return b"".join(chunks)


def _content_disposition_attachment(filename: str) -> str:
    """生成符合 RFC 5987 的安全下载响应头，过滤换行与引号防止响应头注入与 Latin-1 编码异常。"""
    clean = re.sub(r"[\r\n\"\\]+", "_", str(filename or "download")).strip() or "download"
    ascii_fallback = re.sub(r"[^\x20-\x7e]+", "_", clean).strip(" .") or "download"
    quoted_utf8 = urllib.parse.quote(clean, safe="")
    return f'attachment; filename="{ascii_fallback}"; filename*=UTF-8\'\'{quoted_utf8}'


# ── Pydantic v2 请求模型 ──

class PortalLoginRequest(BaseModel):
    """外部客户门户登录请求载荷模型。"""
    username: str = Field(..., min_length=1, max_length=120)
    password: str = Field(..., min_length=1, max_length=256)


class PortalAccountCreate(BaseModel):
    """新建外部客户门户账号请求载荷模型。"""
    ledger_id: int = Field(..., gt=0)
    username: str = Field(..., min_length=3, max_length=80)
    password: str = Field(..., min_length=6, max_length=128)
    display_name: str = Field(default="", max_length=100)
    phone: str = Field(default="", max_length=64)
    counterparty_id: Optional[int] = Field(default=None, gt=0)


class PortalAccountToggle(BaseModel):
    """启用或停用外部客户门户账号请求载荷模型。"""
    ledger_id: Optional[int] = Field(default=None, gt=0)
    is_active: bool


class DocumentReviewRequest(BaseModel):
    """会计审核外部客户上传原始票据请求载荷模型。"""
    ledger_id: Optional[int] = Field(default=None, gt=0)
    action: str = Field(..., pattern="^(booked|rejected)$")
    review_note: str = Field(default="", max_length=500)
    linked_voucher_no: Optional[str] = Field(default=None, max_length=64)


class StatementConfirmRequest(BaseModel):
    """外部客户确认或异议对账单请求载荷模型。"""
    ledger_id: Optional[int] = Field(default=None, gt=0)
    counterparty_id: Optional[int] = Field(default=None, gt=0)
    bill_type: str = Field(default="receivable", pattern="^(receivable|payable)$")
    start_date: str = Field(..., min_length=8, max_length=20)
    end_date: str = Field(..., min_length=8, max_length=20)
    status: str = Field(default="confirmed", pattern="^(confirmed|disputed)$")
    client_comment: str = Field(default="", max_length=1000)


class TicketCreateRequest(BaseModel):
    """新建协同工单请求载荷模型。"""
    ledger_id: Optional[int] = Field(default=None, gt=0)
    counterparty_id: Optional[int] = Field(default=None, gt=0)
    title: str = Field(..., min_length=1, max_length=200)
    body: str = Field(..., min_length=1, max_length=3000)
    category: str = Field(default="general", max_length=32)
    priority: str = Field(default="normal", pattern="^(normal|urgent)$")
    related_bill_id: Optional[int] = Field(default=None, gt=0)
    related_document_id: Optional[int] = Field(default=None, gt=0)


class TicketMessageRequest(BaseModel):
    """工单追加回复消息请求载荷模型。"""
    ledger_id: Optional[int] = Field(default=None, gt=0)
    body: str = Field(..., min_length=1, max_length=3000)


class TicketStatusRequest(BaseModel):
    """更新协同工单流转状态请求载荷模型。"""
    ledger_id: Optional[int] = Field(default=None, gt=0)
    status: str = Field(..., pattern="^(open|in_progress|resolved|closed)$")


class PortalPasswordResetRequest(BaseModel):
    """会计或管理员重置外部客户门户密码请求载荷模型。"""
    ledger_id: Optional[int] = Field(default=None, gt=0)
    new_password: str = Field(..., min_length=6, max_length=128)


class PortalChangePasswordRequest(BaseModel):
    """外部客户自助修改登录密码请求载荷模型。"""
    old_password: str = Field(..., min_length=1, max_length=128)
    new_password: str = Field(..., min_length=6, max_length=128)


class DocumentConvertRequest(BaseModel):
    """外部客户票据一键转凭证或转进销项发票请求载荷模型。"""
    ledger_id: Optional[int] = Field(default=None, gt=0)
    mode: str = Field(..., pattern="^(voucher|invoice)$")
    # voucher fields
    voucher_date: Optional[str] = None
    amount_yuan: Optional[float] = None
    debit_code: Optional[str] = None
    credit_code: Optional[str] = None
    summary: str = ""
    direct_post: bool = False
    # invoice fields
    invoice_type: str = "input"
    invoice_no: Optional[str] = None
    invoice_date: Optional[str] = None
    total_amount: Optional[float] = None
    tax_amount: float = 0.0
    auto_voucher: bool = True


class DunningRequest(BaseModel):
    """向外部客户发送逾期账单催款提醒请求载荷模型。"""
    ledger_id: Optional[int] = Field(default=None, gt=0)
    custom_note: str = Field(default="", max_length=500)


def _map_err(exc: Exception) -> HTTPException:
    """将门户业务层异常统一转换为规范的 HTTPException 响应（500 脱敏不泄露内部细节）。"""
    if isinstance(exc, HTTPException):
        return exc
    if isinstance(exc, (FileNotFoundError, LookupError)):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, PermissionError):
        return HTTPException(status_code=403, detail=str(exc))
    if isinstance(exc, ValueError):
        return HTTPException(status_code=400, detail=str(exc))
    return HTTPException(status_code=500, detail=friendly_error(exc, "门户服务", logger_obj=logger))


# ── 1) 门户专用登录 / 退出（独立 nivo_portal_sess Cookie，不覆盖会计端登录态） ──

@portal_router.post("/auth/login")
def portal_login(body: PortalLoginRequest, request: Request):
    """外部客户门户专属登录接口：校验 client_portal 角色、防爆破并签发门户令牌。"""
    uname = body.username.strip()
    ip = get_client_ip(request)
    login_rate_limiter.check_allowed(ip, uname)

    user = AuthService.authenticate(uname, body.password)
    if not user:
        left = login_rate_limiter.record_failure(ip, uname)
        hint = f"（还可重试 {left} 次）" if left > 0 else "（账号已临时锁定）"
        raise HTTPException(status_code=401, detail=f"用户名或密码错误{hint}")
    if user.get("role") not in ("client_portal", "admin"):
        raise HTTPException(status_code=403, detail="该账号非客户门户账号，请使用会计工作台登录")
    if user.get("role") == "client_portal" and not user.get("ledger_id"):
        raise HTTPException(status_code=403, detail="客户门户账号尚未绑定企业账套")

    login_rate_limiter.record_success(ip, uname)
    access = create_access_token(user)
    refresh = create_refresh_token(user)
    cookie_tok = sign_portal_cookie(user)
    resp = JSONResponse({
        "success": True,
        "access_token": access,
        "refresh_token": refresh,
        "token_type": "bearer",
        "expires_in": ACCESS_TOKEN_TTL,
        "user": {
            "id": user["id"],
            "username": user["username"],
            "display_name": user.get("display_name") or user["username"],
            "role": user["role"],
            "ledger_id": user.get("ledger_id"),
            "counterparty_id": user.get("counterparty_id"),
        },
    })
    resp.set_cookie(
        key=PORTAL_COOKIE_NAME,
        value=cookie_tok,
        max_age=86400,
        path="/",
        httponly=True,
        secure=is_secure_request(request),
        samesite="lax",
    )
    return resp


@portal_router.post("/auth/logout")
async def portal_logout(request: Request):
    """外部客户门户退出接口：吊销门户访问/刷新令牌并清理门户 Cookie。"""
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
        """同步吊销当前门户请求携带的令牌以及请求体中的刷新令牌。"""
        cnt = revoke_request_tokens(request, reason="portal_logout")
        if extra_refresh and revoke_token(extra_refresh, reason="portal_logout"):
            cnt += 1
        return cnt

    revoked = await asyncio.to_thread(_revoke_all)
    resp = JSONResponse({"success": True, "message": "已退出客户门户", "revoked_tokens": revoked})
    resp.delete_cookie(key=PORTAL_COOKIE_NAME, path="/")
    resp.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    resp.delete_cookie(key=LEGACY_COOKIE_NAME, path="/")
    return resp


@portal_router.post("/auth/change-password")
def portal_change_own_password(
    body: PortalChangePasswordRequest,
    user: dict = Depends(require_portal_user),
):
    """外部客户自助修改本人登录密码（即时失效其他历史会话）。"""
    uid = user.get("id")
    if not uid:
        raise HTTPException(status_code=401, detail="无效登录态")
    try:
        res = PortalService.change_own_password(int(uid), body.old_password, body.new_password)
        return {"success": True, "data": res}
    except Exception as exc:
        raise _map_err(exc)


# ── 2) 门户首页简报（客户往来视角 / 企业老板月度经营与纳税预估简报） ──

@portal_router.get("/summary")
def portal_summary(
    ledger_id: Optional[int] = Query(default=None, gt=0),
    counterparty_id: Optional[int] = Query(default=None, gt=0),
    year: Optional[int] = Query(default=None, ge=2000, le=2100),
    month: Optional[int] = Query(default=None, ge=1, le=12),
    user: dict = Depends(require_portal_user),
):
    """获取客户自助工作台或企业老板视角的月度经营与往来概览。"""
    lid, cp_id = enforce_portal_scope(user, ledger_id, counterparty_id)
    try:
        data = PortalService.get_summary(lid, counterparty_id=cp_id, year=year, month=month)
        return {"success": True, "data": data}
    except Exception as exc:
        raise _map_err(exc)


# ── 3) 客户传票与进度追踪 + 会计审核 ──

@portal_router.get("/documents")
def portal_list_documents(
    ledger_id: Optional[int] = Query(default=None, gt=0),
    counterparty_id: Optional[int] = Query(default=None, gt=0),
    review_status: Optional[str] = Query(default=None),
    doc_category: Optional[str] = Query(default=None),
    limit: int = Query(default=200, ge=1, le=500),
    user: dict = Depends(require_portal_user),
):
    """在行级隔离范围内查询客户上传票据列表及审核状态。"""
    lid, cp_id = enforce_portal_scope(user, ledger_id, counterparty_id)
    try:
        items = PortalService.list_documents(
            lid, counterparty_id=cp_id, review_status=review_status, doc_category=doc_category, limit=limit
        )
        return {"success": True, "data": items, "count": len(items)}
    except Exception as exc:
        raise _map_err(exc)


@portal_router.post("/documents")
async def portal_upload_document(
    file: UploadFile = File(...),
    doc_category: str = Form(default="invoice"),
    client_note: str = Form(default=""),
    ledger_id: Optional[int] = Form(default=None),
    counterparty_id: Optional[int] = Form(default=None),
    user: dict = Depends(require_portal_user),
):
    """客户上传票据文件接口：流式限流 10MB 与魔数校验后落盘入库。"""
    lid, cp_id = enforce_portal_scope(user, ledger_id, counterparty_id)
    _enforce_portal_write_access(user, lid)
    try:
        raw = await _read_upload_bounded(file, MAX_FILE_BYTES)
        doc = await asyncio.to_thread(
            PortalService.upload_document,
            ledger_id=lid,
            file_name=file.filename or "upload.pdf",
            content=raw,
            doc_category=doc_category,
            client_note=client_note,
            uploaded_by=user.get("id"),
            counterparty_id=cp_id,
        )
        return {"success": True, "data": doc}
    except Exception as exc:
        raise _map_err(exc)


@portal_router.get("/documents/{doc_id}/download")
def portal_download_document(
    doc_id: int,
    ledger_id: Optional[int] = Query(default=None, gt=0),
    user: dict = Depends(require_portal_user),
):
    """安全下载客户上传票据附件，防路径穿越并附加 RFC 5987 下载头。"""
    lid, cp_id = enforce_portal_scope(user, ledger_id, None)
    doc = PortalService.get_document(lid, doc_id, counterparty_id=cp_id)
    if not doc:
        raise HTTPException(status_code=404, detail="文档不存在或无权访问")
    fp = doc.get("file_path") or ""
    if fp.startswith("s3://"):
        raw = StorageService.read_bytes(fp)
        if raw is None:
            raise HTTPException(status_code=404, detail="云端附件文件不存在")
        return Response(
            content=raw,
            media_type="application/octet-stream",
            headers={"Content-Disposition": _content_disposition_attachment(doc["file_name"])},
        )
    abs_path = StorageService.resolve_safe_path(fp)
    if not abs_path:
        raise HTTPException(status_code=404, detail="附件文件不存在")
    return FileResponse(abs_path, filename=doc["file_name"])


@portal_router.post("/documents/{doc_id}/review")
def portal_review_document(
    doc_id: int,
    body: DocumentReviewRequest,
    ledger_id: Optional[int] = Query(default=None, gt=0),
    user: dict = Depends(require_api_user),
):
    """内部会计审核客户票据接口（标记已入账或退回补传）。"""
    lid = ledger_id if ledger_id is not None else (body.ledger_id or user.get("ledger_id"))
    if not lid:
        raise HTTPException(status_code=400, detail="缺少必填参数 ledger_id")
    enforce_ledger_access(user, int(lid), allow_portal=False)
    enforce_permission(user, "manage_arap", ledger_id=int(lid))
    try:
        updated = PortalService.review_document(
            ledger_id=int(lid),
            doc_id=doc_id,
            action=body.action,
            reviewer_id=user.get("id"),
            review_note=body.review_note,
            linked_voucher_no=body.linked_voucher_no,
        )
        return {"success": True, "data": updated}
    except Exception as exc:
        raise _map_err(exc)


@portal_router.post("/documents/{doc_id}/convert")
def portal_convert_document(
    doc_id: int,
    body: DocumentConvertRequest,
    ledger_id: Optional[int] = Query(default=None, gt=0),
    user: dict = Depends(require_api_user),
):
    """内部会计一键将客户票据转换为记账凭证或发票台账记录。"""
    lid = ledger_id if ledger_id is not None else (body.ledger_id or user.get("ledger_id"))
    if not lid:
        raise HTTPException(status_code=400, detail="缺少必填参数 ledger_id")
    enforce_ledger_access(user, int(lid), allow_portal=False)
    enforce_permission(user, "manage_arap", ledger_id=int(lid))
    if body.mode == "voucher" and body.direct_post:
        enforce_permission(user, "post_voucher", ledger_id=int(lid))
    try:
        if body.mode == "voucher":
            res = PortalService.convert_document_to_voucher(
                ledger_id=int(lid),
                doc_id=doc_id,
                voucher_date=body.voucher_date or "",
                amount_yuan=float(body.amount_yuan or 0),
                debit_code=body.debit_code or "",
                credit_code=body.credit_code or "",
                summary=body.summary,
                direct_post=body.direct_post,
                reviewer_id=user.get("id"),
            )
        else:
            res = PortalService.convert_document_to_invoice(
                ledger_id=int(lid),
                doc_id=doc_id,
                invoice_type=body.invoice_type,
                invoice_no=body.invoice_no or "",
                invoice_date=body.invoice_date or "",
                total_amount=float(body.total_amount or 0),
                tax_amount=float(body.tax_amount or 0),
                auto_voucher=body.auto_voucher,
                reviewer_id=user.get("id"),
            )
        return {"success": True, "data": res}
    except Exception as exc:
        raise _map_err(exc)


# ── 4) 客户可见账单、对账单查看与在线签认 ──

@portal_router.get("/bills")
def portal_list_bills(
    ledger_id: Optional[int] = Query(default=None, gt=0),
    counterparty_id: Optional[int] = Query(default=None, gt=0),
    bill_type: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    user: dict = Depends(require_portal_user),
):
    """查询对当前客户门户可见的应收/应付账单列表。"""
    lid, cp_id = enforce_portal_scope(user, ledger_id, counterparty_id)
    try:
        bills = PortalService.list_bills(lid, counterparty_id=cp_id, bill_type=bill_type, status=status)
        return {"success": True, "data": bills, "count": len(bills)}
    except Exception as exc:
        raise _map_err(exc)


@portal_router.post("/bills/{bill_id}/confirm")
def portal_confirm_bill(
    bill_id: int,
    ledger_id: Optional[int] = Query(default=None, gt=0),
    user: dict = Depends(require_portal_user),
):
    """由客户在门户对单笔账单点击在线确认。"""
    lid, cp_id = enforce_portal_scope(user, ledger_id, None)
    _enforce_portal_write_access(user, lid)
    try:
        bill = PortalService.confirm_bill(lid, bill_id, user_id=int(user.get("id") or 0), counterparty_id=cp_id)
        return {"success": True, "data": bill}
    except Exception as exc:
        raise _map_err(exc)


@portal_router.get("/statement")
def portal_get_statement(
    ledger_id: Optional[int] = Query(default=None, gt=0),
    counterparty_id: Optional[int] = Query(default=None, gt=0),
    bill_type: str = Query(default="receivable", pattern="^(receivable|payable)$"),
    start_date: Optional[str] = Query(default=None),
    end_date: Optional[str] = Query(default=None),
    user: dict = Depends(require_portal_user),
):
    """获取当前客户专属往来对账单明细。"""
    lid, cp_id = enforce_portal_scope(user, ledger_id, counterparty_id)
    if cp_id is None:
        raise HTTPException(status_code=400, detail="请指定往来单位 counterparty_id")
    try:
        stmt = PortalService.get_statement(lid, cp_id, bill_type=bill_type, start_date=start_date, end_date=end_date)
        return {"success": True, "data": stmt}
    except Exception as exc:
        raise _map_err(exc)


@portal_router.post("/statements/confirm")
def portal_confirm_statement(
    body: StatementConfirmRequest,
    ledger_id: Optional[int] = Query(default=None, gt=0),
    user: dict = Depends(require_portal_user),
):
    """提交客户对账单在线签认或异议反馈（异议时自动建工单）。"""
    lid, cp_id = enforce_portal_scope(
        user,
        ledger_id if ledger_id is not None else body.ledger_id,
        body.counterparty_id,
    )
    _enforce_portal_write_access(user, lid)
    if cp_id is None:
        raise HTTPException(status_code=400, detail="签认往来对账单必须绑定往来单位")
    try:
        res = PortalService.confirm_statement(
            ledger_id=lid,
            counterparty_id=cp_id,
            bill_type=body.bill_type,
            start_date=body.start_date,
            end_date=body.end_date,
            status=body.status,
            user_id=int(user.get("id") or 0),
            user_name=user.get("username") or "",
            client_comment=body.client_comment,
        )
        return {"success": True, "data": res}
    except Exception as exc:
        raise _map_err(exc)


# ── 5) 在线工单与专属会计沟通 ──

@portal_router.get("/tickets")
def portal_list_tickets(
    ledger_id: Optional[int] = Query(default=None, gt=0),
    counterparty_id: Optional[int] = Query(default=None, gt=0),
    status: Optional[str] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    user: dict = Depends(require_portal_user),
):
    """查询当前客户或账套范围内的在线协同工单列表。"""
    lid, cp_id = enforce_portal_scope(user, ledger_id, counterparty_id)
    try:
        items = PortalService.list_tickets(lid, counterparty_id=cp_id, status=status, limit=limit)
        return {"success": True, "data": items, "count": len(items)}
    except Exception as exc:
        raise _map_err(exc)


@portal_router.post("/tickets")
def portal_create_ticket(
    body: TicketCreateRequest,
    ledger_id: Optional[int] = Query(default=None, gt=0),
    user: dict = Depends(require_portal_user),
):
    """由客户或会计发起新的在线财务协同工单。"""
    lid, cp_id = enforce_portal_scope(
        user,
        ledger_id if ledger_id is not None else body.ledger_id,
        body.counterparty_id,
    )
    _enforce_portal_write_access(user, lid)
    try:
        ticket = PortalService.create_ticket(
            ledger_id=lid,
            title=body.title,
            body=body.body,
            created_by=user.get("id"),
            created_by_name=user.get("username") or "",
            sender_role=user.get("role") or "client_portal",
            counterparty_id=cp_id,
            category=body.category,
            priority=body.priority,
            related_bill_id=body.related_bill_id,
            related_document_id=body.related_document_id,
        )
        return {"success": True, "data": ticket}
    except Exception as exc:
        raise _map_err(exc)


@portal_router.get("/tickets/{ticket_id}")
def portal_get_ticket(
    ticket_id: int,
    ledger_id: Optional[int] = Query(default=None, gt=0),
    user: dict = Depends(require_portal_user),
):
    """获取协同工单详情及全部历史对话消息。"""
    lid, cp_id = enforce_portal_scope(user, ledger_id, None)
    detail = PortalService.get_ticket_detail(lid, ticket_id, counterparty_id=cp_id, viewer_role=user.get("role"))
    if not detail:
        raise HTTPException(status_code=404, detail="工单不存在或无权查看")
    return {"success": True, "data": detail}


@portal_router.post("/tickets/{ticket_id}/messages")
def portal_post_message(
    ticket_id: int,
    body: TicketMessageRequest,
    ledger_id: Optional[int] = Query(default=None, gt=0),
    user: dict = Depends(require_portal_user),
):
    """在指定协同工单下发送纯文本回复消息。"""
    lid, cp_id = enforce_portal_scope(user, ledger_id if ledger_id is not None else body.ledger_id, None)
    _enforce_portal_write_access(user, lid)
    try:
        msg = PortalService.post_message(
            ledger_id=lid,
            ticket_id=ticket_id,
            body=body.body,
            sender_id=user.get("id"),
            sender_name=user.get("username") or "",
            sender_role=user.get("role") or "client_portal",
            counterparty_id=cp_id,
        )
        return {"success": True, "data": msg}
    except Exception as exc:
        raise _map_err(exc)


@portal_router.post("/tickets/{ticket_id}/status")
def portal_update_ticket_status(
    ticket_id: int,
    body: TicketStatusRequest,
    ledger_id: Optional[int] = Query(default=None, gt=0),
    user: dict = Depends(require_portal_user),
):
    """更新协同工单处理状态（待受理/处理中/已解决/已关闭）。"""
    lid, cp_id = enforce_portal_scope(user, ledger_id if ledger_id is not None else body.ledger_id, None)
    _enforce_portal_write_access(user, lid)
    try:
        res = PortalService.update_ticket_status(lid, ticket_id, body.status, counterparty_id=cp_id)
        return {"success": True, "data": res}
    except Exception as exc:
        raise _map_err(exc)


@portal_router.post("/tickets/{ticket_id}/messages/upload")
async def portal_post_message_upload(
    ticket_id: int,
    body: str = Form(default=""),
    file: Optional[UploadFile] = File(default=None),
    ledger_id: Optional[int] = Form(default=None),
    user: dict = Depends(require_portal_user),
):
    """在协同工单中发送附带文件附件的对话消息（含流式体积校验）。"""
    lid, cp_id = enforce_portal_scope(user, ledger_id, None)
    _enforce_portal_write_access(user, lid)
    try:
        raw = await _read_upload_bounded(file, MAX_FILE_BYTES) if file is not None else None
        fname = file.filename if file is not None else None
        msg = await asyncio.to_thread(
            PortalService.post_message_with_attachment,
            ledger_id=lid,
            ticket_id=ticket_id,
            body=body,
            sender_id=user.get("id"),
            sender_name=user.get("username") or "",
            sender_role=user.get("role") or "client_portal",
            counterparty_id=cp_id,
            file_name=fname,
            file_bytes=raw,
        )
        return {"success": True, "data": msg}
    except Exception as exc:
        raise _map_err(exc)


@portal_router.get("/messages/{message_id}/attachment")
def portal_download_message_attachment(
    message_id: int,
    ledger_id: Optional[int] = Query(default=None, gt=0),
    user: dict = Depends(require_portal_user),
):
    """按行级隔离权限安全下载工单对话消息中的附件文件。"""
    lid, cp_id = enforce_portal_scope(user, ledger_id, None)
    meta = PortalService.get_message_attachment(lid, message_id, counterparty_id=cp_id)
    if not meta:
        raise HTTPException(status_code=404, detail="消息附件不存在或无权访问")
    fp = meta.get("attachment_path") or ""
    fname = meta.get("attachment_name") or "attachment"
    if fp.startswith("s3://"):
        raw = StorageService.read_bytes(fp)
        if raw is None:
            raise HTTPException(status_code=404, detail="云端附件文件不存在")
        return Response(
            content=raw,
            media_type="application/octet-stream",
            headers={"Content-Disposition": _content_disposition_attachment(fname)},
        )
    abs_path = StorageService.resolve_safe_path(fp)
    if not abs_path:
        raise HTTPException(status_code=404, detail="附件文件不存在")
    return FileResponse(abs_path, filename=fname)


# ── 6) 管理员 / 会计开通与管理客户门户账号（严格拒收 client_portal 角色） ──

@portal_router.get("/accounts")
def portal_list_accounts(
    ledger_id: Optional[int] = Query(default=None, gt=0),
    user: dict = Depends(require_api_user),
):
    """由内部会计查询当前账套下已开通的全部外部客户门户账号。"""
    lid = ledger_id if ledger_id is not None else user.get("ledger_id")
    if not lid:
        raise HTTPException(status_code=400, detail="缺少必填参数 ledger_id")
    enforce_ledger_access(user, int(lid), allow_portal=False)
    enforce_permission(user, "view_arap", ledger_id=int(lid))
    items = PortalService.list_accounts(int(lid))
    return {"success": True, "data": items, "count": len(items)}


@portal_router.post("/accounts")
def portal_create_account(
    body: PortalAccountCreate,
    user: dict = Depends(require_api_user),
):
    """由内部会计手动创建外部客户门户账号并绑定指定往来单位。"""
    enforce_ledger_access(user, body.ledger_id, allow_portal=False)
    enforce_permission(user, "manage_counterparty", ledger_id=int(body.ledger_id))
    try:
        acc = PortalService.create_account(
            ledger_id=body.ledger_id,
            username=body.username,
            password=body.password,
            display_name=body.display_name,
            phone=body.phone,
            counterparty_id=body.counterparty_id,
        )
        return {"success": True, "data": acc}
    except Exception as exc:
        raise _map_err(exc)


@portal_router.post("/accounts/{user_id}/toggle")
def portal_toggle_account(
    user_id: int,
    body: PortalAccountToggle,
    ledger_id: Optional[int] = Query(default=None, gt=0),
    user: dict = Depends(require_api_user),
):
    """由内部会计启用或停用指定外部客户门户账号。"""
    lid = ledger_id if ledger_id is not None else (body.ledger_id or user.get("ledger_id"))
    if not lid:
        raise HTTPException(status_code=400, detail="缺少必填参数 ledger_id")
    enforce_ledger_access(user, int(lid), allow_portal=False)
    enforce_permission(user, "manage_counterparty", ledger_id=int(lid))
    try:
        res = PortalService.toggle_account(int(lid), user_id, body.is_active)
        return {"success": True, "data": res}
    except Exception as exc:
        raise _map_err(exc)


@portal_router.post("/accounts/{user_id}/reset-password")
def portal_reset_account_password(
    user_id: int,
    body: PortalPasswordResetRequest,
    ledger_id: Optional[int] = Query(default=None, gt=0),
    user: dict = Depends(require_api_user),
):
    """由内部会计强制重置指定客户门户账号登录密码。"""
    lid = ledger_id if ledger_id is not None else (body.ledger_id or user.get("ledger_id"))
    if not lid:
        raise HTTPException(status_code=400, detail="缺少必填参数 ledger_id")
    enforce_ledger_access(user, int(lid), allow_portal=False)
    enforce_permission(user, "manage_counterparty", ledger_id=int(lid))
    try:
        res = PortalService.reset_account_password(int(lid), user_id, body.new_password)
        return {"success": True, "data": res}
    except Exception as exc:
        raise _map_err(exc)


# ── 7) 会计端实时待办通知中心 & 逾期催收提醒 ──

@portal_router.get("/notifications")
def portal_accountant_notifications(
    ledger_id: Optional[int] = Query(default=None, gt=0),
    user: dict = Depends(require_api_user),
):
    """获取会计顶部通知中心的待审票据、工单与逾期催收聚合提醒。"""
    lid = ledger_id if ledger_id is not None else user.get("ledger_id")
    if not lid:
        raise HTTPException(status_code=400, detail="缺少必填参数 ledger_id")
    enforce_ledger_access(user, int(lid), allow_portal=False)
    enforce_permission(user, "view_arap", ledger_id=int(lid))
    try:
        data = PortalService.get_accountant_notifications(int(lid))
        return {"success": True, "data": data}
    except Exception as exc:
        raise _map_err(exc)


@portal_router.post("/dunning/{counterparty_id}")
def portal_send_dunning(
    counterparty_id: int,
    body: Optional[DunningRequest] = None,
    ledger_id: Optional[int] = Query(default=None, gt=0),
    user: dict = Depends(require_api_user),
):
    """由内部会计向存在逾期应收款的客户发送催收提醒工单。"""
    req = body or DunningRequest()
    lid = ledger_id if ledger_id is not None else (req.ledger_id or user.get("ledger_id"))
    if not lid:
        raise HTTPException(status_code=400, detail="缺少必填参数 ledger_id")
    enforce_ledger_access(user, int(lid), allow_portal=False)
    enforce_permission(user, "manage_arap", ledger_id=int(lid))
    try:
        res = PortalService.send_dunning_reminder(
            ledger_id=int(lid),
            counterparty_id=counterparty_id,
            sender_id=user.get("id"),
            sender_name=user.get("username") or "专属会计",
            custom_note=req.custom_note,
        )
        return {"success": True, "data": res}
    except Exception as exc:
        raise _map_err(exc)


def register_api_portal(app) -> None:
    """将 /api/v1/portal/* 路由挂载至 FastAPI / NiceGUI 应用。"""
    app.include_router(portal_router)
