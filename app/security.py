"""统一认证与多租户安全引擎（零额外依赖 RFC 7519 HS256 JWT + HMAC 签名 Cookie + 令牌撤销黑名单 + 登录防爆破限流 + TenantGuard/PortalGuard）"""
import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
import uuid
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


def is_secure_request(request: Optional[Request] = None) -> bool:
    """判断当前环境或请求是否为 HTTPS（支持 NIVO_COOKIE_SECURE=true 及反代 X-Forwarded-Proto）。"""
    if os.getenv("NIVO_COOKIE_SECURE", "false").strip().lower() in ("1", "true", "yes"):
        return True
    if request is None:
        return False
    xfp = (request.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
    if xfp == "https":
        return True
    return str(getattr(request.url, "scheme", "")).lower() == "https"


def get_client_ip(request: Optional[Request] = None) -> str:
    if request is None:
        return "local"
    xff = (request.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
    if xff:
        return xff
    xri = (request.headers.get("X-Real-IP") or "").strip()
    if xri:
        return xri
    client = getattr(request, "client", None)
    return getattr(client, "host", None) or "unknown"


# ── 登录防暴力破解滑动窗口限流器 ──

class LoginRateLimiter:
    """按 (client_ip, username) 维度的滑动窗口登录失败限流与临时锁定。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._failures: dict[str, list[float]] = {}
        self._locked_until: dict[str, float] = {}

    @staticmethod
    def _cfg() -> tuple[int, int, int]:
        max_attempts = max(1, int(os.getenv("NIVO_LOGIN_MAX_ATTEMPTS", "5")))
        window_sec = max(10, int(os.getenv("NIVO_LOGIN_WINDOW_SEC", "300")))
        lockout_sec = max(10, int(os.getenv("NIVO_LOGIN_LOCKOUT_SEC", "900")))
        return max_attempts, window_sec, lockout_sec

    @staticmethod
    def _bucket_key(ip: str, username: str) -> str:
        return f"{(ip or 'unknown').strip()}::{(username or '').strip().lower()}"

    def check_allowed(self, ip: str, username: str) -> None:
        key = self._bucket_key(ip, username)
        now = time.time()
        with self._lock:
            until = self._locked_until.get(key, 0.0)
            if until > now:
                retry_after = max(1, int(until - now))
                mins = max(1, (retry_after + 59) // 60)
                raise HTTPException(
                    status_code=429,
                    detail=f"登录失败次数过多，账号已临时锁定，请约 {mins} 分钟后再试",
                    headers={"Retry-After": str(retry_after)},
                )
            elif until > 0:
                self._locked_until.pop(key, None)

    def record_failure(self, ip: str, username: str) -> int:
        max_attempts, window_sec, lockout_sec = self._cfg()
        key = self._bucket_key(ip, username)
        now = time.time()
        cutoff = now - window_sec
        with self._lock:
            hits = [ts for ts in self._failures.get(key, []) if ts >= cutoff]
            hits.append(now)
            self._failures[key] = hits
            if len(hits) >= max_attempts:
                self._locked_until[key] = now + lockout_sec
                self._failures.pop(key, None)
                return 0
            return max(0, max_attempts - len(hits))

    def record_success(self, ip: str, username: str) -> None:
        key = self._bucket_key(ip, username)
        with self._lock:
            self._failures.pop(key, None)
            self._locked_until.pop(key, None)

    def reset_all(self) -> None:
        with self._lock:
            self._failures.clear()
            self._locked_until.clear()


login_rate_limiter = LoginRateLimiter()


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(segment: str) -> bytes:
    pad = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode((segment + pad).encode("ascii"))


# ── 标准 HS256 JWT（含 jti 与 token_version） ──

def encode_jwt(payload: dict, ttl_seconds: int = ACCESS_TOKEN_TTL, token_type: str = "access") -> str:
    now = int(time.time())
    header = {"alg": "HS256", "typ": "JWT"}
    body = dict(payload)
    body["typ"] = token_type
    body["iat"] = now
    body["exp"] = now + int(ttl_seconds)
    body.setdefault("jti", uuid.uuid4().hex)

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


def _user_claims(user: dict) -> dict:
    uid = user.get("id")
    lid = user.get("ledger_id")
    cp_id = user.get("counterparty_id")
    tv = user.get("token_version")
    return {
        "sub": str(uid) if uid is not None else "",
        "id": int(uid) if uid not in (None, "") else 0,
        "username": str(user.get("username") or ""),
        "role": str(user.get("role") or "viewer"),
        "ledger_id": int(lid) if lid not in (None, "") else None,
        "counterparty_id": int(cp_id) if cp_id not in (None, "") else None,
        "tv": int(tv) if tv not in (None, "") else 1,
    }


def create_access_token(user: dict, ttl_seconds: int = ACCESS_TOKEN_TTL) -> str:
    return encode_jwt(_user_claims(user), ttl_seconds=ttl_seconds, token_type="access")


def create_refresh_token(user: dict, ttl_seconds: int = REFRESH_TOKEN_TTL) -> str:
    return encode_jwt(_user_claims(user), ttl_seconds=ttl_seconds, token_type="refresh")


# ── JWT 撤销黑名单与实时账号/版本校验 ──

async def _revoke_jti_async(jti: str, user_id: Optional[int], expires_at: int, reason: str) -> None:
    from sqlalchemy import delete, select
    from app.models.base import get_db
    from app.models.revoked_token import RevokedToken

    now = int(time.time())
    async with get_db() as session:
        # 顺手清理已过期的黑名单记录，防止表膨胀
        await session.execute(delete(RevokedToken).where(RevokedToken.expires_at < now))
        exists = (await session.execute(select(RevokedToken.id).where(RevokedToken.jti == jti))).scalar_one_or_none()
        if exists is None:
            session.add(
                RevokedToken(
                    jti=jti,
                    user_id=int(user_id) if user_id else None,
                    expires_at=int(expires_at),
                    reason=reason,
                )
            )
            await session.flush()


async def _check_token_live_async(jti: Optional[str], user_id: int, token_version: Optional[int]) -> Optional[str]:
    """返回失效原因字符串；返回 None 表示令牌实时有效。"""
    from sqlalchemy import select
    from app.models.base import get_db
    from app.models.revoked_token import RevokedToken
    from app.models.user import User

    async with get_db() as session:
        if jti:
            rev = (await session.execute(select(RevokedToken.id).where(RevokedToken.jti == jti))).scalar_one_or_none()
            if rev is not None:
                return "该登录令牌已退出或被撤销，请重新登录"
        if user_id and int(user_id) > 0:
            user = (await session.execute(select(User).where(User.id == int(user_id)))).scalar_one_or_none()
            if user is not None:
                if hasattr(user, "is_active") and not user.is_active:
                    return "账号已被停用，当前会话已即时失效"
                cur_tv = int(getattr(user, "token_version", None) or 1)
                if token_version is not None and int(token_version) != cur_tv:
                    return "账号密码或权限已变更，请重新登录"
    return None


def revoke_token(token: str, reason: str = "logout") -> bool:
    """将任意合法 JWT（Access / Refresh / Session Cookie）加入黑名单即时作废。"""
    if not token:
        return False
    try:
        claims = decode_jwt(token, expected_type=None)
    except PermissionError:
        return False
    jti = claims.get("jti")
    if not jti:
        return False
    from app.services._utils import run_async
    try:
        run_async(_revoke_jti_async(str(jti), claims.get("id"), int(claims.get("exp") or time.time()), reason))
        return True
    except Exception:
        return False


def revoke_request_tokens(request: Request, reason: str = "logout") -> int:
    """吊销当前 HTTP 请求携带的 Bearer JWT 及签名会话 Cookie。"""
    count = 0
    auth_header = request.headers.get("Authorization", "")
    if auth_header.lower().startswith("bearer "):
        if revoke_token(auth_header[7:].strip(), reason=reason):
            count += 1
    for cname in (PORTAL_COOKIE_NAME, SESSION_COOKIE_NAME, LEGACY_COOKIE_NAME):
        raw = request.cookies.get(cname)
        if raw and revoke_token(raw, reason=reason):
            count += 1
    return count


def _verify_live_claims(claims: dict) -> None:
    from app.services._utils import run_async
    try:
        err = run_async(
            _check_token_live_async(
                claims.get("jti"),
                int(claims.get("id") or 0),
                claims.get("tv"),
            )
        )
    except Exception:
        # 兼容尚未初始化 revoked_tokens 表的极端启动阶段
        err = None
    if err:
        raise HTTPException(status_code=401, detail=err)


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
            "tv": claims.get("tv", 1),
            "jti": claims.get("jti"),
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
            "tv": claims.get("tv", 1),
            "jti": claims.get("jti"),
        }
    except PermissionError:
        return None


# ── FastAPI 统一鉴权与多租户 TenantGuard / PortalGuard ──

def extract_api_user(request: Request, allow_portal_cookie: bool = False) -> dict:
    """从 Authorization: Bearer <jwt> 或已签名 Session Cookie 提取并实时校验当前用户。"""
    auth_header = request.headers.get("Authorization", "")
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        try:
            claims = decode_jwt(token, expected_type="access")
        except PermissionError as exc:
            raise HTTPException(status_code=401, detail=str(exc))
        _verify_live_claims(claims)
        return {
            "id": claims.get("id", 0),
            "username": claims.get("username", ""),
            "role": claims.get("role", "viewer"),
            "ledger_id": claims.get("ledger_id"),
            "counterparty_id": claims.get("counterparty_id"),
        }

    if allow_portal_cookie:
        raw_portal = request.cookies.get(PORTAL_COOKIE_NAME)
        if raw_portal:
            puser = verify_portal_cookie(raw_portal)
            if puser:
                _verify_live_claims(puser)
                return {k: puser[k] for k in ("id", "username", "role", "ledger_id", "counterparty_id")}

    for cname in (SESSION_COOKIE_NAME, LEGACY_COOKIE_NAME):
        raw_cookie = request.cookies.get(cname)
        if raw_cookie:
            user = verify_session_cookie(raw_cookie)
            if user:
                _verify_live_claims(user)
                return {k: user[k] for k in ("id", "username", "role", "ledger_id", "counterparty_id")}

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
    """PortalGuard：严格约束客户门户的 (ledger_id, counterparty_id) 数据边界。"""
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
