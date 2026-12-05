"""HTTP 安全中间件与请求体流式限流注册模块。

职责：
1. 注册纯 ASGI 流式请求体体积上限中间件 `_BodySizeLimitMiddleware`，在进入 multipart/JSON
   解析之前阻断超限上传（返回 HTTP 413），防止大文件内存溢出（OOM）。
2. 为全部 HTTP 响应注入统一生产安全响应头（X-Content-Type-Options / X-Frame-Options /
   Referrer-Policy / HSTS）。
3. 统一记录 `/api/*` 请求的方法、路径、状态码与耗时日志。

说明：历史开发调试用的 `/api/v1/annotations/*` 与早期废弃的 `/api/v3/*` 路由已在 V2.1 上线前清理，
对外标准接口统一收敛于 `app/api_v1.py`、`app/api_portal.py`、`app/api_registration.py`。
"""
import logging
import os
import time

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.security import is_production_env, is_secure_request
from app.services.storage_service import MAX_FILE_BYTES
from app.version import VERSION

logger = logging.getLogger(__name__)
_APP_START_MONOTONIC = time.monotonic()


def get_vault_display_tag() -> str:
    """根据当前数据库后端与运行环境返回登录页安全徽标展示标签（绝不暴露路径或连接串）。"""
    env_url = (os.getenv("DATABASE_URL") or "").strip().lower()
    if env_url.startswith("postgres"):
        return "CLOUD VAULT · POSTGRESQL"
    try:
        from app.models import base as _models_base
        driver = str(getattr(getattr(_models_base.engine, "url", None), "drivername", "") or "").lower()
        if driver.startswith("postgres"):
            return "CLOUD VAULT · POSTGRESQL"
    except Exception:
        pass
    if is_production_env():
        return "CLOUD VAULT · ENCRYPTED"
    return "LOCAL VAULT · ENCRYPTED"

# 上传请求体上限：单个附件最大 10MB + 256KB multipart 表单边界余量
_MAX_UPLOAD_HTTP_BYTES = MAX_FILE_BYTES + 256 * 1024
# 全局非上传 HTTP 写请求体上限：20MB（防大包 JSON/表单流式打爆低内存云服务器 OOM）
_MAX_GLOBAL_HTTP_BYTES = 20 * 1024 * 1024


class _PayloadTooLargeError(HTTPException, OSError):
    """流式请求体超限异常（HTTP 413）。

    同时继承 `OSError` 与 `HTTPException`：
    - 继承 `OSError`：促使 Starlette `MultiPartParser.parse()` 立即关闭所有临时文件，避免资源泄漏；
    - 继承 `HTTPException`：穿透 FastAPI 请求处理器，直接返回 413 而非被改写为 400。
    """

    def __init__(self, message: str):
        """构造带 413 状态码与提示文案的流式超限异常实例。"""
        HTTPException.__init__(self, status_code=413, detail=message)
        self.message = message


def _apply_security_headers(request: Request, response):
    """为 HTTP 响应统一注入防嗅探、防点击劫持、Referrer 策略、HTTPS HSTS 及非静态资源的防后退缓存头。"""
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    path = str(getattr(getattr(request, "url", None), "path", "") or "")
    if not path.startswith("/static/"):
        response.headers.setdefault("Cache-Control", "no-store, no-cache, must-revalidate")
        response.headers.setdefault("Pragma", "no-cache")
    if is_secure_request(request):
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response


def _match_body_size_limit(method: str, path: str):
    """匹配需要早期/流式体积拦截的 HTTP 写路由，返回 `(上限字节数, 错误文案)` 或 `None`。"""
    upper_method = (method or "").upper()
    if upper_method not in ("POST", "PUT", "PATCH"):
        return None
    if upper_method == "POST" and (
        path == "/api/v1/portal/documents"
        or (
            path.startswith("/api/v1/portal/tickets/")
            and (path.endswith("/messages/upload") or path.endswith("/messages"))
        )
    ):
        return _MAX_UPLOAD_HTTP_BYTES, f"上传请求体超出 {MAX_FILE_BYTES // (1024 * 1024)}MB 上限"
    return _MAX_GLOBAL_HTTP_BYTES, f"请求体超出 {_MAX_GLOBAL_HTTP_BYTES // (1024 * 1024)}MB 全局上限"


def _extract_payload_too_large(exc: BaseException):
    """递归解包异常或 ExceptionGroup，提取其中的 `_PayloadTooLargeError` 实例。"""
    if isinstance(exc, _PayloadTooLargeError):
        return exc
    if isinstance(exc, BaseExceptionGroup):
        for sub in exc.exceptions:
            found = _extract_payload_too_large(sub)
            if found is not None:
                return found
    return None


class _BodySizeLimitMiddleware:
    """纯 ASGI 请求体体积上限中间件。

    防护机制：
    1. 请求携带 `Content-Length` 且超限时，零字节读取直接返回 HTTP 413；
    2. 无 `Content-Length`（chunked 流式传输）或声明失真时，在 `receive()` 阶段逐块累计字节数，
       一旦超限立即抛出 `_PayloadTooLargeError` 中止读取并返回 HTTP 413。
    """

    def __init__(self, app):
        """保存下游 ASGI 应用实例以供请求体体积拦截中间件包装调用。"""
        self.app = app

    async def __call__(self, scope, receive, send):
        """拦截 HTTP 上传请求并执行流式字节计数与 413 熔断。"""
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        rule = _match_body_size_limit(scope.get("method", ""), scope.get("path", ""))
        if rule is None:
            await self.app(scope, receive, send)
            return

        max_bytes, err_msg = rule
        # 1) 检查 Content-Length 请求头（0 字节读取拦截）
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
            """流式统计已接收的请求体字节数，一旦超出上限立即抛出载荷过大异常。"""
            nonlocal bytes_seen
            message = await receive()
            if message.get("type") == "http.request":
                body = message.get("body") or b""
                bytes_seen += len(body)
                if bytes_seen > max_bytes:
                    raise _PayloadTooLargeError(err_msg)
            return message

        async def _tracked_send(message):
            """跟踪 ASGI 响应起始事件，标记响应头是否已向下游发送。"""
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


def register_routes(app):
    """向 FastAPI / NiceGUI 应用注册全局请求体限流、安全响应头与 API 审计日志中间件。"""

    async def _handle_payload_too_large(request: Request, exc: _PayloadTooLargeError):
        """统一捕获 `_PayloadTooLargeError` 并附带安全响应头返回 HTTP 413。"""
        return _apply_security_headers(
            request,
            JSONResponse({"success": False, "error": exc.message}, status_code=413),
        )

    app.add_exception_handler(_PayloadTooLargeError, _handle_payload_too_large)

    # 先注册纯 ASGI 请求体体积限制中间件（位于 BaseHTTPMiddleware 内侧、紧贴路由层，
    # 避免 anyio task group 包装异常，确保 MultiPartParser 立即释放临时文件并返回 413）
    app.add_middleware(_BodySizeLimitMiddleware)

    @app.middleware("http")
    async def log_requests(request: Request, call_next):
        """统一注入 HTTP 安全响应头并记录 `/api/*` 接口访问耗时日志。"""
        start = time.time()
        path = request.url.path

        try:
            response = await call_next(request)
        except BaseException as exc:
            too_large = _extract_payload_too_large(exc)
            if too_large is not None:
                response = JSONResponse({"success": False, "error": too_large.message}, status_code=413)
            else:
                raise
        duration = time.time() - start

        _apply_security_headers(request, response)

        if path.startswith("/api/"):
            logger.info(
                f"{request.method} {path} "
                f"status={response.status_code} "
                f"duration={duration:.3f}s"
            )

        return response

    @app.get("/healthz")
    async def healthz():
        """轻量零会话健康探针：异步执行 `SELECT 1` 探库，健康返回 200、异常返回 503，绝不泄露路径或密钥。"""
        from app.models.base import get_read_db

        uptime = round(max(0.0, time.monotonic() - _APP_START_MONOTONIC), 1)
        try:
            async with get_read_db() as session:
                await session.execute(text("SELECT 1"))
            return JSONResponse(
                {
                    "status": "ok",
                    "db": "ok",
                    "version": VERSION,
                    "uptime_seconds": uptime,
                },
                status_code=200,
                headers={"Cache-Control": "no-store"},
            )
        except Exception as exc:
            logger.warning("Healthz database probe failed: %s", exc)
            return JSONResponse(
                {
                    "status": "error",
                    "db": "unavailable",
                    "version": VERSION,
                    "uptime_seconds": uptime,
                },
                status_code=503,
                headers={"Cache-Control": "no-store"},
            )

    # ── 注册标准 REST API v1（认证 / 往来主档 / 应收应付 / 客户门户 / 注册短信） ──
    from app.api_v1 import register_api_v1
    register_api_v1(app)
