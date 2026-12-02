"""API 路由注册 — 安全加固版"""
import inspect
import math
import os
import time
import logging
import functools
import json

from fastapi import Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from app.security import (
    enforce_ledger_access,
    enforce_permission,
    extract_api_user_async,
    is_secure_request,
    require_api_user,
)
from app.services.fixed_asset_service import FixedAssetService
from app.services.account_service import AccountService
from app.services.ledger_service import LedgerService
from app.services.storage_service import MAX_FILE_BYTES
from app.services.voucher_service import VoucherService

logger = logging.getLogger(__name__)
DEBUG = os.getenv("DEBUG", "false").lower() == "true"
_MAX_ANNOTATION_BYTES = 256 * 1024  # 256 KB 标注 JSON 上限
_MAX_UPLOAD_HTTP_BYTES = MAX_FILE_BYTES + 256 * 1024  # 10MB 附件上限 + 256KB multipart 表单余量
_MAX_MONETARY_YUAN = 1e12  # 金额上限 1 万亿元（对应 10^14 分，远低于 SQLite 64 位整数上限）
_MAX_POSITIVE_INT = 2_147_483_647


class _PayloadTooLargeError(HTTPException, OSError):
    """流式请求体超限时在解析阶段立即中止读取：
    - 继承 OSError：触发 Starlette MultiPartParser.parse() 及时关闭全部 SpooledTemporaryFile（0 ResourceWarning）；
    - 继承 HTTPException：穿透 FastAPI get_request_handler 的 except HTTPException 而不被改写成 400。
    """

    def __init__(self, message: str):
        HTTPException.__init__(self, status_code=413, detail=message)
        self.message = message


def _apply_security_headers(request: Request, response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    if is_secure_request(request):
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response


def _match_body_size_limit(method: str, path: str):
    """返回需要早期/流式体积限定的路由上限 (max_bytes, error_message)，不匹配则返回 None。"""
    if (method or "").upper() != "POST":
        return None
    if path.startswith("/api/v1/annotations/"):
        return _MAX_ANNOTATION_BYTES, "标注内容超出 256KB 大小上限"
    if (
        path == "/api/v1/portal/documents"
        or (
            path.startswith("/api/v1/portal/tickets/")
            and (path.endswith("/messages/upload") or path.endswith("/messages"))
        )
    ):
        return _MAX_UPLOAD_HTTP_BYTES, f"上传请求体超出 {MAX_FILE_BYTES // (1024 * 1024)}MB 上限"
    return None


def _extract_payload_too_large(exc: BaseException):
    if isinstance(exc, _PayloadTooLargeError):
        return exc
    if isinstance(exc, BaseExceptionGroup):
        for sub in exc.exceptions:
            found = _extract_payload_too_large(sub)
            if found is not None:
                return found
    return None


class _BodySizeLimitMiddleware:
    """纯 ASGI 请求体体积上限中间件：
    1) 有 Content-Length 且超限时，不读取任何请求体字节（0 字节）直接返回 HTTP 413；
    2) 无 Content-Length（chunked/streaming）或声明失真时，在进入 multipart/JSON 解析前对 receive() 逐块计数，
       一旦超限立即抛出 _PayloadTooLargeError(OSError) 中止读取并返回 HTTP 413。
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        rule = _match_body_size_limit(scope.get("method", ""), scope.get("path", ""))
        if rule is None:
            await self.app(scope, receive, send)
            return

        max_bytes, err_msg = rule
        # 1) 检查 Content-Length 头（0 字节读取拦截）
        cl_val = None
        for k, v in scope.get("headers") or ():
            if k.lower() == b"content-length":
                try:
                    cl_val = int(v.decode("latin-1").strip())
                except (TypeError, ValueError):
                    cl_val = None
                break
        if cl_val is not None and cl_val > max_bytes:
            req = Request(scope)
            resp = _apply_security_headers(
                req,
                JSONResponse({"success": False, "error": err_msg}, status_code=413),
            )
            await resp(scope, receive, send)
            return

        # 2) 无 Content-Length 或声称未超限时，流式计数并在超限首块立即中止
        bytes_seen = 0
        response_started = False

        async def _bounded_receive():
            nonlocal bytes_seen
            message = await receive()
            if message.get("type") == "http.request":
                body = message.get("body") or b""
                bytes_seen += len(body)
                if bytes_seen > max_bytes:
                    raise _PayloadTooLargeError(err_msg)
            return message

        async def _tracked_send(message):
            nonlocal response_started
            if message.get("type") == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, _bounded_receive, _tracked_send)
        except BaseException as exc:
            too_large = _extract_payload_too_large(exc)
            if too_large is None:
                raise
            if not response_started:
                req = Request(scope)
                resp = _apply_security_headers(
                    req,
                    JSONResponse({"success": False, "error": too_large.message}, status_code=413),
                )
                await resp(scope, receive, send)


# ── 统一错误处理装饰器 ──

def _handle_api_exception(func_name: str, exc: Exception) -> JSONResponse:
    if isinstance(exc, HTTPException):
        return JSONResponse({"success": False, "error": exc.detail}, status_code=exc.status_code)
    if isinstance(exc, ValueError):
        logger.warning(f"Validation error in {func_name}: {exc}")
        msg = str(exc) if DEBUG else "输入数据无效"
        return JSONResponse({"success": False, "error": msg}, status_code=400)
    if isinstance(exc, KeyError):
        logger.warning(f"Missing field in {func_name}: {exc}")
        msg = f"缺少必填字段: {exc}" if DEBUG else "缺少必填字段"
        return JSONResponse({"success": False, "error": msg}, status_code=400)
    if isinstance(exc, PermissionError):
        logger.warning(f"Permission denied in {func_name}: {exc}")
        msg = str(exc) if DEBUG else "权限不足"
        return JSONResponse({"success": False, "error": msg}, status_code=403)
    if isinstance(exc, FileNotFoundError):
        logger.warning(f"Not found in {func_name}: {exc}")
        msg = str(exc) if DEBUG else "请求的资源不存在"
        return JSONResponse({"success": False, "error": msg}, status_code=404)
    logger.error(f"Unexpected error in {func_name}: {exc}", exc_info=True)
    msg = str(exc) if DEBUG else "服务器内部错误，请稍后重试"
    return JSONResponse({"success": False, "error": msg}, status_code=500)


def api_error_handler(func):
    """API 错误处理装饰器（同时兼容 sync def 与 async def，避免阻塞事件循环）"""
    if inspect.iscoroutinefunction(func):
        @functools.wraps(func)
        async def async_wrapper(*args, **kwargs):
            try:
                return await func(*args, **kwargs)
            except Exception as e:
                return _handle_api_exception(func.__name__, e)
        return async_wrapper

    @functools.wraps(func)
    def sync_wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except Exception as e:
            return _handle_api_exception(func.__name__, e)
    return sync_wrapper


# ── 输入验证辅助函数 ──

def _validate_positive_number(value, field_name, allow_zero=False, max_val=_MAX_MONETARY_YUAN):
    """验证数值为有限正数且不超过安全上限"""
    if isinstance(value, bool):
        raise ValueError(f"{field_name} 必须是有效数字")
    try:
        num = float(value)
    except OverflowError:
        raise ValueError(f"{field_name} 超出允许范围")
    except (TypeError, ValueError):
        raise ValueError(f"{field_name} 必须是有效数字")
    if not math.isfinite(num):
        raise ValueError(f"{field_name} 不能为 NaN 或无穷大")
    if not allow_zero and num <= 0:
        raise ValueError(f"{field_name} 必须为正数")
    if allow_zero and num < 0:
        raise ValueError(f"{field_name} 不能为负数")
    if max_val is not None and num > max_val:
        raise ValueError(f"{field_name} 超出允许范围")
    return num


def _validate_positive_integer(value, field_name, max_val=_MAX_POSITIVE_INT):
    """验证正整数"""
    if isinstance(value, bool):
        raise ValueError(f"{field_name} 必须是整数")
    try:
        num = int(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{field_name} 必须是整数")
    if num <= 0:
        raise ValueError(f"{field_name} 必须为正整数")
    if max_val is not None and num > max_val:
        raise ValueError(f"{field_name} 超出允许范围")
    return num


def _validate_range(value, min_val, max_val, field_name):
    """验证数值在指定范围内"""
    num = _validate_positive_number(value, field_name, allow_zero=True, max_val=max_val)
    if num < min_val or num > max_val:
        raise ValueError(f"{field_name} 必须在 {min_val} 到 {max_val} 之间")
    return num


def _validate_not_empty(value, field_name):
    """验证非空字符串"""
    if not value or not str(value).strip():
        raise ValueError(f"{field_name} 不能为空")
    return str(value).strip()


def _validate_account_no(account_no):
    """验证银行账号格式"""
    _validate_not_empty(account_no, "account_no")
    cleaned = str(account_no).replace(" ", "").replace("-", "")
    if not cleaned.isdigit():
        raise ValueError("账号只能包含数字、空格和连字符")
    if len(cleaned) < 8:
        raise ValueError("账号长度不能少于 8 位")
    return cleaned


VALID_AUX_TYPES = {"customer", "supplier", "department", "employee", "project", "other"}


def _validate_aux_type(aux_type):
    """验证辅助核算类型"""
    _validate_not_empty(aux_type, "aux_type")
    if aux_type not in VALID_AUX_TYPES:
        raise ValueError(f"aux_type 无效，必须为以下之一: {', '.join(sorted(VALID_AUX_TYPES))}")
    return aux_type


def register_routes(app):
    """注册所有 GET + POST API 路由"""
    import sys
    # Debug: routes registered

    def _parse_content_length(request: Request):
        raw = request.headers.get("content-length")
        if not raw:
            return None
        try:
            return int(raw)
        except (TypeError, ValueError):
            return None

    async def _handle_payload_too_large(request: Request, exc: _PayloadTooLargeError):
        return _apply_security_headers(
            request,
            JSONResponse({"success": False, "error": exc.message}, status_code=413),
        )

    app.add_exception_handler(_PayloadTooLargeError, _handle_payload_too_large)

    # 先注册纯 ASGI 请求体体积限制中间件（位于 BaseHTTPMiddleware 内侧、直接紧贴 ExceptionMiddleware/Router，
    # 避免 BaseHTTPMiddleware 的 anyio task group 将 _PayloadTooLargeError 包装成 ExceptionGroup，
    # 确保 MultiPartParser 捕获 OSError 释放全部临时文件且 FastAPI 放行 413 HTTPException！）
    app.add_middleware(_BodySizeLimitMiddleware)

    # ── 请求日志与 /api/v3/* 统一认证租户守卫 ──
    @app.middleware("http")
    async def log_requests(request: Request, call_next):
        """记录 API 请求日志并对 /api/v3/* 强制鉴权与租户守卫"""
        start = time.time()
        path = request.url.path

        if path.startswith("/api/v3/"):
            try:
                user = await extract_api_user_async(request)
                raw_lid = request.query_params.get("ledger_id")
                q_ledger_id = None
                if raw_lid not in (None, ""):
                    try:
                        q_ledger_id = int(raw_lid)
                    except (TypeError, ValueError):
                        return _apply_security_headers(
                            request,
                            JSONResponse({"success": False, "error": "ledger_id 必须是整数"}, status_code=400),
                        )
                enforce_ledger_access(user, q_ledger_id, allow_portal=False)
                request.state.user = user
            except HTTPException as exc:
                return _apply_security_headers(
                    request,
                    JSONResponse({"success": False, "error": exc.detail}, status_code=exc.status_code),
                )

        try:
            response = await call_next(request)
        except BaseException as exc:
            too_large = _extract_payload_too_large(exc)
            if too_large is not None:
                response = JSONResponse({"success": False, "error": too_large.message}, status_code=413)
            else:
                raise
        duration = time.time() - start

        # 统一注入生产级 HTTP 安全响应头
        _apply_security_headers(request, response)

        if path.startswith("/api/"):
            logger.info(
                f"{request.method} {path} "
                f"status={response.status_code} "
                f"duration={duration:.3f}s"
            )

        return response

    # ═══════════════════════════
    #  GET 路由（sync def 自动派发线程池，不阻塞 Uvicorn 事件循环）
    # ═══════════════════════════

    def _enforce_obj_ledger(request: Request, obj_ledger_id) -> None:
        user = getattr(request.state, "user", None)
        if user and obj_ledger_id is not None:
            enforce_ledger_access(user, int(obj_ledger_id), allow_portal=False)

    def _enforce_v3_permission(request: Request, permission: str) -> None:
        user = getattr(request.state, "user", None)
        if not user:
            raise HTTPException(status_code=401, detail="未登录")
        enforce_permission(user, permission)

    @app.get("/api/v3/fa/list")
    @api_error_handler
    def api_v3_fa_list(ledger_id: int, status: str = None):
        assets = FixedAssetService.get_all_dicts(ledger_id, status=status)
        return {"success": True, "data": assets, "count": len(assets)}

    @app.get("/api/v3/fa/{asset_id}")
    @api_error_handler
    def api_v3_fa_detail(asset_id: int, request: Request):
        a = FixedAssetService.get_by_id(asset_id)
        if not a:
            raise FileNotFoundError("固定资产不存在")
        if isinstance(a, dict):
            _enforce_obj_ledger(request, a.get("ledger_id"))
        return {"success": True, "data": a}

    @app.get("/api/v3/bank/list")
    @api_error_handler
    def api_v3_bank_list(ledger_id: int):
        return {"success": True, "data": AccountService.get_bank_accounts(ledger_id)}

    @app.get("/api/v3/bank/{bank_id}/reconciliation")
    @api_error_handler
    def api_v3_bank_reconciliation(bank_id: int, request: Request, period: str = None):
        bank = AccountService.get_bank_account(bank_id)
        if not bank:
            raise FileNotFoundError("银行账户不存在")
        _enforce_obj_ledger(request, bank.get("ledger_id"))
        yr, mn = None, None
        if period and "-" in period:
            parts = period.split("-", 1)
            yr, mn = int(parts[0]), int(parts[1])
        return {"success": True, "data": AccountService.get_bank_reconciliation(bank.get("ledger_id"), bank_id, yr, mn)}

    @app.get("/api/v3/aux/list")
    @api_error_handler
    def api_v3_aux_list(ledger_id: int, aux_type: str = None):
        return {"success": True, "data": AccountService.get_auxiliaries(ledger_id, category=aux_type)}

    @app.get("/api/v3/period/status")
    @api_error_handler
    def api_v3_period_status(ledger_id: int, year: int, month: int):
        period = LedgerService.get_period_status(ledger_id, year, month)
        return {"success": True, "data": {"status": period, "period": f"{year}-{month:02d}"}}

    # ═══════════════════════════
    #  POST 路由
    # ═══════════════════════════

    @app.post("/api/v3/fa/create")
    @api_error_handler
    def _fa_create(request: Request):
        _enforce_v3_permission(request, "manage_fixed_asset")
        p = request.query_params
        # 输入验证
        ledger_id = _validate_positive_integer(p.get("ledger_id"), "ledger_id")
        asset_code = _validate_not_empty(p.get("asset_code"), "asset_code")
        asset_name = _validate_not_empty(p.get("asset_name"), "asset_name")
        original_value = _validate_positive_number(p.get("original_value", 0), "original_value")
        useful_life_months = _validate_positive_integer(p.get("useful_life_months"), "useful_life_months")
        residual_rate = _validate_range(p.get("residual_rate", 0.05), 0, 1, "residual_rate")

        ov = int(round(original_value * 100))
        asset = FixedAssetService.create(
            ledger_id, asset_code, asset_name, ov,
            useful_life_months,
            category_id=int(p["category_id"]) if "category_id" in p else None,
            purchase_date=p.get("purchase_date"),
            residual_rate=residual_rate,
            department=p.get("department"), employee=p.get("employee"),
            location=p.get("location"),
            depreciation_method=p.get("depreciation_method", "straight_line"),
        )
        return JSONResponse({"success": True, "id": asset.id})

    @app.post("/api/v3/fa/{asset_id}/depreciate")
    @api_error_handler
    def _fa_depreciate(request: Request):
        _enforce_v3_permission(request, "manage_fixed_asset")
        p = request.path_params
        q = request.query_params
        asset_id = _validate_positive_integer(p.get("asset_id"), "asset_id")
        asset = FixedAssetService.get_by_id(asset_id)
        if not asset:
            raise FileNotFoundError("固定资产不存在")
        _enforce_obj_ledger(request, asset.get("ledger_id") if isinstance(asset, dict) else getattr(asset, "ledger_id", None))
        year = _validate_positive_integer(q.get("year"), "year")
        month = _validate_positive_integer(q.get("month"), "month")
        if month < 1 or month > 12:
            raise ValueError("month 必须在 1 到 12 之间")
        amt = FixedAssetService.calculate_depreciation(asset_id, year, month)
        return JSONResponse({"success": True, "amount": amt, "amount_yuan": round(amt / 100, 2)})

    @app.post("/api/v3/fa/batch-depreciate")
    @api_error_handler
    def _fa_batch_dep(request: Request):
        _enforce_v3_permission(request, "manage_fixed_asset")
        q = request.query_params
        ledger_id = _validate_positive_integer(q.get("ledger_id"), "ledger_id")
        year = _validate_positive_integer(q.get("year"), "year")
        month = _validate_positive_integer(q.get("month"), "month")
        if month < 1 or month > 12:
            raise ValueError("month 必须在 1 到 12 之间")
        results = FixedAssetService.batch_calculate_depreciation(ledger_id, year, month)
        total = sum(r[1] for r in results)
        return JSONResponse({
            "success": True,
            "results": [{"asset_id": r[0], "amount": r[1]} for r in results],
            "total": total, "total_yuan": round(total / 100, 2),
        })

    @app.post("/api/v3/fa/{asset_id}/dispose")
    @api_error_handler
    def _fa_dispose(request: Request):
        _enforce_v3_permission(request, "manage_fixed_asset")
        p = request.path_params
        q = request.query_params
        asset_id = _validate_positive_integer(p.get("asset_id"), "asset_id")
        asset = FixedAssetService.get_by_id(asset_id)
        if not asset:
            raise FileNotFoundError("资产不存在")
        _enforce_obj_ledger(request, asset.get("ledger_id") if isinstance(asset, dict) else getattr(asset, "ledger_id", None))
        dispose_type = _validate_not_empty(q.get("dispose_type"), "dispose_type")
        if dispose_type not in ("sale", "scrap", "donation", "other"):
            raise ValueError("dispose_type 无效，必须为 sale/scrap/donation/other")
        proceeds = _validate_positive_number(q.get("proceeds", 0), "proceeds", allow_zero=True)
        result = FixedAssetService.dispose(asset_id, dispose_type, int(round(proceeds * 100)))
        if not result:
            raise FileNotFoundError("资产不存在")
        return JSONResponse({"success": True, "data": result})

    @app.post("/api/v3/bank/create")
    @api_error_handler
    def _bank_create(request: Request):
        _enforce_v3_permission(request, "manage_bank_account")
        q = request.query_params
        ledger_id = _validate_positive_integer(q.get("ledger_id"), "ledger_id")
        account_no = _validate_account_no(q.get("account_no"))
        bank_name = _validate_not_empty(q.get("bank_name"), "bank_name")
        opening_balance = _validate_positive_number(
            q.get("opening_balance", 0), "opening_balance", allow_zero=True
        )
        ob = int(round(opening_balance * 100))
        result = AccountService.create_bank_account(
            ledger_id,
            account_no=account_no,
            bank_name=bank_name,
            account_name=q.get("account_name"),
            currency_code=q.get("currency_code", "CNY"),
            opening_balance=ob,
            subject_code=q.get("subject_code"),
        )
        rid = result.get("id") if isinstance(result, dict) else getattr(result, "id", result)
        return JSONResponse({"success": True, "id": rid})

    @app.post("/api/v3/bank/{bank_id}/reconcile")
    @api_error_handler
    def _bank_reconcile(request: Request):
        _enforce_v3_permission(request, "manage_bank_account")
        p = request.path_params
        bank_id = _validate_positive_integer(p.get("bank_id"), "bank_id")
        bank = AccountService.get_bank_account(bank_id)
        if not bank:
            raise FileNotFoundError("银行账户不存在")
        _enforce_obj_ledger(request, bank.get("ledger_id"))
        matched = AccountService.auto_match(bank.get("ledger_id"), bank_id)
        return JSONResponse({"success": True, "matched": matched})

    @app.post("/api/v3/aux/create")
    @api_error_handler
    def _aux_create(request: Request):
        _enforce_v3_permission(request, "manage_auxiliary")
        q = request.query_params
        ledger_id = _validate_positive_integer(q.get("ledger_id"), "ledger_id")
        name = _validate_not_empty(q.get("name"), "name")
        aux_type = _validate_aux_type(q.get("aux_type"))
        result = AccountService.create_auxiliary(ledger_id, name, aux_type)
        rid = result.get("id") if isinstance(result, dict) else getattr(result, "id", result)
        return JSONResponse({"success": True, "id": rid})

    @app.post("/api/v3/period/close")
    @api_error_handler
    def _period_close(request: Request):
        _enforce_v3_permission(request, "manage_period")
        q = request.query_params
        ledger_id = _validate_positive_integer(q.get("ledger_id"), "ledger_id")
        year = _validate_positive_integer(q.get("year"), "year")
        month = _validate_positive_integer(q.get("month"), "month")
        vn = LedgerService.close_period(ledger_id, year, month)
        if vn:
            return JSONResponse({"success": True, "voucher_no": vn, "message": f"结转成功，凭证号：{vn}"})
        return JSONResponse({"success": True, "message": "无需结转"})

    @app.post("/api/v3/period/reverse")
    @api_error_handler
    def _period_reverse(request: Request):
        _enforce_v3_permission(request, "manage_period")
        q = request.query_params
        ledger_id = _validate_positive_integer(q.get("ledger_id"), "ledger_id")
        year = _validate_positive_integer(q.get("year"), "year")
        month = _validate_positive_integer(q.get("month"), "month")
        result = LedgerService.reverse_close_period(ledger_id, year, month)
        return JSONResponse({"success": True, "data": result})

    # ═══════════════════════════
    #  标注 API（设计协作 — 仅限已认证管理员读写）
    # ═══════════════════════════

    # 标注文件保存路径：优先用环境变量，否则用项目根目录下的 .claude/annotations/
    # 在 WSL 环境中运行时，通过 /mnt/e/... 映射到 Windows 工作区，确保 Claude Code 可直接读取
    _ANNOTATIONS_DIR = os.environ.get(
        "ANNOTATIONS_DIR",
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".claude", "annotations")
    )
    # 如果 WSL 映射存在，优先使用 Windows 侧路径（方便 Claude Code 读取）
    _wsl_alt = "/mnt/e/ClaudeCode/my-project/.claude/annotations"
    if os.path.isdir("/mnt/e/ClaudeCode/my-project/.claude"):
        _ANNOTATIONS_DIR = _wsl_alt
    os.makedirs(_ANNOTATIONS_DIR, exist_ok=True)

    def _annotation_file(page: str) -> str:
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in (page or ""))[:80] or "default"
        return os.path.join(_ANNOTATIONS_DIR, f"{safe}.json")

    @app.get("/api/v1/annotations/{page}")
    def api_get_annotations(page: str, user: dict = Depends(require_api_user)):
        """读取页面标注（仅管理员可访问）"""
        if user.get("role") != "admin":
            raise HTTPException(status_code=403, detail="仅管理员可访问设计标注")
        f = _annotation_file(page)
        if os.path.exists(f):
            with open(f, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        else:
            data = {"page": page, "annotations": []}
        return JSONResponse({"success": True, "data": data})

    @app.post("/api/v1/annotations/{page}")
    async def api_save_annotations(page: str, request: Request, user: dict = Depends(require_api_user)):
        """保存页面标注（仅管理员可写入，流式限量 <= 256KB，避免大包完整落入内存）"""
        if user.get("role") != "admin":
            raise HTTPException(status_code=403, detail="仅管理员可保存设计标注")
        cl = _parse_content_length(request)
        if cl is not None and cl > _MAX_ANNOTATION_BYTES:
            raise HTTPException(status_code=413, detail="标注内容超出 256KB 大小上限")
        chunks = bytearray()
        async for chunk in request.stream():
            if not chunk:
                continue
            chunks.extend(chunk)
            if len(chunks) > _MAX_ANNOTATION_BYTES:
                raise HTTPException(status_code=413, detail="标注内容超出 256KB 大小上限")
        raw = bytes(chunks)
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception:
            raise HTTPException(status_code=400, detail="标注请求体须为合法 JSON")
        f = _annotation_file(page)
        with open(f, "w", encoding="utf-8") as fh:
            json.dump(body, fh, ensure_ascii=False, indent=2)
        return JSONResponse({"success": True, "message": "标注已保存"})

    # ── 注册标准 REST API v1（认证 / 往来主档 / 应收应付） ──
    from app.api_v1 import register_api_v1
    register_api_v1(app)