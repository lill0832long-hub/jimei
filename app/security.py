"""统一认证与多租户安全引擎（零额外依赖 RFC 7519 HS256 JWT + HMAC 签名 Cookie + TenantGuard）"""
import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from typing import Optional

from fastapi import HTTPException, Request

_SECRET_FILE = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    ".nivo_secret",
)
_CACHED_SECRET: Optional[bytes] = None

ACCESS_TOKEN_TTL = int(os.getenv("NIVO_ACCESS_TTL", "7200"))          # 2 小时
REFRESH_TOKEN_TTL = int(os.getenv("NIVO_REFRESH_TTL", str(86400 * 7)))  # 7 天
SESSION_COOKIE_NAME = "nivo_sess"
PORTAL_COOKIE_NAME = "nivo_portal_sess"
LEGACY_COOKIE_NAME = "sess"


def _get_secret() -> bytes:
    """获取签名密钥：优先环境变量 NIVO_JWT_SECRET，其次本地持久化 .nivo_secret。"""
    global _CACHED_SECRET
    env_secret = os.getenv("NIVO_JWT_SECRET")
    if env_secret:
        return env_secret.encode("utf-8")
    if _CACHED_SECRET is not None:
        return _CACHED_SECRET
    try:
        if os.path.exists(_SECRET_FILE):
            with open(_SECRET_FILE, "r", encoding="utf-8") as f:
                raw = f.read().strip()
                if len(raw) >= 32:
                    _CACHED_SECRET = raw.encode("utf-8")
                    return _CACHED_SECRET
        generated = secrets.token_hex(32)
        with open(_SECRET_FILE, "w", encoding="utf-8") as f:
            f.write(generated)
        _CACHED_SECRET = generated.encode("utf-8")
        return _CACHED_SECRET
    except OSError:
        _CACHED_SECRET = secrets.token_hex(32).encode("utf-8")
        return _CACHED_SECRET


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(segment: str) -> bytes:
    pad = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode((segment + pad).encode("ascii"))


# ── 标准 HS256 JWT ──

def encode_jwt(payload: dict, ttl_seconds: int = ACCESS_TOKEN_TTL, token_type: str = "access") -> str:
    now = int(time.time())
    header = {"alg": "HS256", "typ": "JWT"}
    body = dict(payload)
    body["typ"] = token_type
    body["iat"] = now
    body["exp"] = now + int(ttl_seconds)

    h_seg = _b64url_encode(json.dumps(header, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    p_seg = _b64url_encode(json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    signing_input = f"{h_seg}.{p_seg}".encode("ascii")
    sig = hmac.new(_get_secret(), signing_input, hashlib.sha256).digest()
    return f"{h_seg}.{p_seg}.{_b64url_encode(sig)}"


def decode_jwt(token: str, expected_type: Optional[str] = "access") -> dict:
    if not token or not isinstance(token, str):
        raise PermissionError("缺少身份令牌")
    parts = token.strip().split(".")
    if len(parts) != 3:
        raise PermissionError("无效的令牌格式")
    h_seg, p_seg, s_seg = parts
    signing_input = f"{h_seg}.{p_seg}".encode("ascii")
    expected_sig = hmac.new(_get_secret(), signing_input, hashlib.sha256).digest()
    try:
        actual_sig = _b64url_decode(s_seg)
    except Exception as exc:
        raise PermissionError("令牌签名编码无效") from exc
    if not hmac.compare_digest(expected_sig, actual_sig):
        raise PermissionError("令牌签名校验失败")
    try:
        payload = json.loads(_b64url_decode(p_seg).decode("utf-8"))
    except Exception as exc:
        raise PermissionError("令牌载荷解析失败") from exc
    if not isinstance(payload, dict):
        raise PermissionError("令牌载荷格式无效")
    exp = payload.get("exp")
    if exp is None or int(time.time()) > int(exp):
        raise PermissionError("登录令牌已过期，请重新登录")
    if expected_type and payload.get("typ") != expected_type:
        raise PermissionError("令牌类型不匹配")
    return payload


def create_access_token(user: dict, ttl_seconds: int = ACCESS_TOKEN_TTL) -> str:
    return encode_jwt(_user_claims(user), ttl_seconds=ttl_seconds, token_type="access")


def create_refresh_token(user: dict, ttl_seconds: int = REFRESH_TOKEN_TTL) -> str:
    return encode_jwt(_user_claims(user), ttl_seconds=ttl_seconds, token_type="refresh")


def _user_claims(user: dict) -> dict:
    uid = user.get("id")
    lid = user.get("ledger_id")
    cp_id = user.get("counterparty_id")
    return {
        "sub": str(uid) if uid is not None else "",
        "id": int(uid) if uid not in (None, "") else 0,
        "username": str(user.get("username") or ""),
        "role": str(user.get("role") or "viewer"),
        "ledger_id": int(lid) if lid not in (None, "") else None,
        "counterparty_id": int(cp_id) if cp_id not in (None, "") else None,
    }


# ── HMAC 签名浏览器 Session Cookie（NiceGUI 端与 API 共享） ──

def sign_session_cookie(user: dict, ttl_seconds: int = 86400) -> str:
    return encode_jwt(_user_claims(user), ttl_seconds=ttl_seconds, token_type="session")


def verify_session_cookie(cookie_value: str) -> Optional[dict]:
    if not cookie_value:
        return None
    try:
        claims = decode_jwt(cookie_value, expected_type="session")
        return {
            "id": claims.get("id", 0),
            "username": claims.get("username", ""),
            "role": claims.get("role", "viewer"),
            "ledger_id": claims.get("ledger_id"),
            "counterparty_id": claims.get("counterparty_id"),
        }
    except PermissionError:
        return None


def sign_portal_cookie(user: dict, ttl_seconds: int = 86400) -> str:
    return encode_jwt(_user_claims(user), ttl_seconds=ttl_seconds, token_type="portal_session")


def verify_portal_cookie(cookie_value: str) -> Optional[dict]:
    if not cookie_value:
        return None
    try:
        claims = decode_jwt(cookie_value, expected_type="portal_session")
        return {
            "id": claims.get("id", 0),
            "username": claims.get("username", ""),
            "role": claims.get("role", "client_portal"),
            "ledger_id": claims.get("ledger_id"),
            "counterparty_id": claims.get("counterparty_id"),
        }
    except PermissionError:
        return None


# ── FastAPI 统一鉴权与多租户 TenantGuard ──

def extract_api_user(request: Request, allow_portal_cookie: bool = False) -> dict:
    """从 Authorization: Bearer <jwt> 或已签名 Session Cookie 提取并校验当前用户。"""
    auth_header = request.headers.get("Authorization", "")
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        try:
            claims = decode_jwt(token, expected_type="access")
            return {
                "id": claims.get("id", 0),
                "username": claims.get("username", ""),
                "role": claims.get("role", "viewer"),
                "ledger_id": claims.get("ledger_id"),
                "counterparty_id": claims.get("counterparty_id"),
            }
        except PermissionError as exc:
            raise HTTPException(status_code=401, detail=str(exc))

    if allow_portal_cookie:
        raw_portal = request.cookies.get(PORTAL_COOKIE_NAME)
        if raw_portal:
            puser = verify_portal_cookie(raw_portal)
            if puser:
                return puser

    for cname in (SESSION_COOKIE_NAME, LEGACY_COOKIE_NAME):
        raw_cookie = request.cookies.get(cname)
        if raw_cookie:
            user = verify_session_cookie(raw_cookie)
            if user:
                return user

    raise HTTPException(status_code=401, detail="未登录或身份令牌已失效")


async def require_api_user(request: Request) -> dict:
    """FastAPI Depends 依赖：强制要求合法登录态。"""
    return extract_api_user(request, allow_portal_cookie=False)


async def require_portal_user(request: Request) -> dict:
    """FastAPI Depends 依赖：门户路由鉴权（接受 Bearer JWT、nivo_portal_sess 或内部会话 Cookie）。"""
    return extract_api_user(request, allow_portal_cookie=True)


def enforce_portal_scope(
    user: dict,
    requested_ledger_id: Optional[int] = None,
    requested_counterparty_id: Optional[int] = None,
) -> tuple[int, Optional[int]]:
    """PortalGuard：严格约束客户门户的 (ledger_id, counterparty_id) 数据边界。

    - client_portal 角色：强制锁定至其绑定的 ledger_id 与 counterparty_id，严禁跨账套或越权窥探他人往来。
    - 内部角色（admin / accountant 等）：允许按账套访问（非 admin 仍受所属 ledger_id 限制）。
    """
    if not user:
        raise HTTPException(status_code=401, detail="未登录")
    role = user.get("role", "viewer")

    if role == "client_portal":
        u_lid = user.get("ledger_id")
        u_cp = user.get("counterparty_id")
        if not u_lid:
            raise HTTPException(status_code=403, detail="客户门户账号未绑定账套，请联系专属会计")
        if requested_ledger_id is not None and int(requested_ledger_id) != int(u_lid):
            raise HTTPException(status_code=403, detail="无权访问其他企业账套")
        if u_cp is not None and requested_counterparty_id is not None and int(requested_counterparty_id) != int(u_cp):
            raise HTTPException(status_code=403, detail="无权访问其他往来单位的数据")
        return int(u_lid), (int(u_cp) if u_cp is not None else None)

    # 内部财务角色访问门户协同接口
    lid = requested_ledger_id if requested_ledger_id is not None else user.get("ledger_id")
    if lid is None:
        raise HTTPException(status_code=400, detail="缺少必填参数 ledger_id")
    enforce_ledger_access(user, int(lid), allow_portal=False)
    return int(lid), (int(requested_counterparty_id) if requested_counterparty_id is not None else None)


def enforce_ledger_access(user: dict, ledger_id: Optional[int], allow_portal: bool = False) -> None:
    """TenantGuard：强校验账套行级归属与内外角色边界，杜绝 IDOR 跨账套越权。"""
    if not user:
        raise HTTPException(status_code=401, detail="未登录")
    role = user.get("role", "viewer")
    if role == "client_portal" and not allow_portal:
        raise HTTPException(status_code=403, detail="外部客户账号无权访问内部财务接口")
    if role == "admin":
        return
    user_ledger_id = user.get("ledger_id")
    if ledger_id is not None and user_ledger_id is not None and int(user_ledger_id) != int(ledger_id):
        raise HTTPException(status_code=403, detail="无权访问其他账套的数据")


def enforce_permission(user: dict, permission: str) -> None:
    """校验 RBAC 细粒度权限。"""
    from app.services.auth_service import AuthService
    if not AuthService.check_permission(user, permission):
        raise HTTPException(status_code=403, detail=f"当前角色缺少权限：{permission}")
