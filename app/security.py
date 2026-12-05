"""统一认证与多租户安全引擎（零额外依赖 RFC 7519 HS256 JWT + HMAC 签名 Cookie + 令牌撤销黑名单 + 登录防爆破限流 + TenantGuard/PortalGuard）"""
import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import time
import uuid
from typing import Optional

from fastapi import HTTPException, Request

logger = logging.getLogger(__name__)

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

# ── 实时鉴权微缓存（短 TTL + 吊销/改密/停用瞬时主动失效，按当前 DB engine 实例隔离） ──
_AUTH_CACHE_LOCK = threading.Lock()
# key = (engine_id, jti, user_id, token_version) -> monotonic_expires_at
_AUTH_LIVE_CACHE: dict[tuple[int, str, int, int], float] = {}
_AUTH_CACHE_MAX_SIZE = 4096

# ── 一次性 Cookie 交换令牌防重放表（jti -> exp_ts） ──
_EXCHANGE_JTI_LOCK = threading.Lock()
_CONSUMED_EXCHANGE_JTIS: dict[str, int] = {}


def _auth_cache_ttl() -> float:
    """读取认证实时校验微缓存的 TTL 秒数（默认 5 秒，0 表示关闭缓存）。"""
    try:
        return max(0.0, float(os.getenv("NIVO_AUTH_CACHE_TTL", "5.0")))
    except (TypeError, ValueError):
        return 5.0


def _current_engine_id() -> int:
    """获取当前 SQLAlchemy 异步引擎对象 ID，用于测试切换数据库时隔离缓存。"""
    try:
        import app.models.base as models_base
        return id(models_base.engine)
    except Exception:
        return 0


def _auth_cache_key(claims: dict) -> tuple[int, str, int, int]:
    """根据引擎 ID、令牌 jti、用户 ID 与 token_version 生成认证微缓存键。"""
    jti = str(claims.get("jti") or "")
    uid = int(claims.get("id") or 0)
    tv_raw = claims.get("tv")
    tv = int(tv_raw) if tv_raw not in (None, "") else 1
    return (_current_engine_id(), jti, uid, tv)


def _is_live_cached(claims: dict) -> bool:
    """检查给定令牌声明是否在认证实时校验微缓存有效期内。"""
    ttl = _auth_cache_ttl()
    if ttl <= 0:
        return False
    key = _auth_cache_key(claims)
    now = time.monotonic()
    with _AUTH_CACHE_LOCK:
        exp = _AUTH_LIVE_CACHE.get(key)
        if exp is not None:
            if exp > now:
                return True
            _AUTH_LIVE_CACHE.pop(key, None)
    return False


def _put_live_cache(claims: dict) -> None:
    """将已通过数据库实时校验的令牌声明写入进程内微缓存。"""
    ttl = _auth_cache_ttl()
    if ttl <= 0:
        return
    key = _auth_cache_key(claims)
    now = time.monotonic()
    with _AUTH_CACHE_LOCK:
        if len(_AUTH_LIVE_CACHE) >= _AUTH_CACHE_MAX_SIZE:
            expired = [k for k, v in _AUTH_LIVE_CACHE.items() if v <= now]
            for k in expired:
                _AUTH_LIVE_CACHE.pop(k, None)
            if len(_AUTH_LIVE_CACHE) >= _AUTH_CACHE_MAX_SIZE:
                _AUTH_LIVE_CACHE.clear()
        _AUTH_LIVE_CACHE[key] = now + ttl


def invalidate_jti_cache(jti: Optional[str]) -> None:
    """吊销令牌时立即清除该 jti 的实时校验缓存。"""
    if not jti:
        return
    target = str(jti)
    with _AUTH_CACHE_LOCK:
        for k in [k for k in _AUTH_LIVE_CACHE if k[1] == target]:
            _AUTH_LIVE_CACHE.pop(k, None)


def invalidate_user_auth_cache(user_id: Optional[int]) -> None:
    """用户改密/停用/改角色/删除时立即清除该用户全部实时校验缓存。"""
    if not user_id:
        return
    uid = int(user_id)
    with _AUTH_CACHE_LOCK:
        for k in [k for k in _AUTH_LIVE_CACHE if k[2] == uid]:
            _AUTH_LIVE_CACHE.pop(k, None)


def clear_auth_live_cache() -> None:
    """清空全部进程内认证实时校验微缓存（常用于测试或紧急全局失效）。"""
    with _AUTH_CACHE_LOCK:
        _AUTH_LIVE_CACHE.clear()


def is_production_env() -> bool:
    """判断当前是否运行在生产模式（NIVO_ENV=production / prod）。"""
    return (os.getenv("NIVO_ENV") or "").strip().lower() in ("prod", "production")


def _trusted_proxies() -> set[str]:
    """解析可信反向代理 IP 白名单集合（控制是否采信 X-Forwarded-For）。"""
    default_proxies = "127.0.0.1,::1" if is_production_env() else "127.0.0.1,::1,localhost,testclient"
    raw = os.getenv("NIVO_TRUSTED_PROXIES", default_proxies)
    return {item.strip() for item in raw.split(",") if item.strip()}


def _is_from_trusted_proxy(request: Optional[Request]) -> bool:
    """判断当前 HTTP 请求的直连来源是否位于可信代理白名单内。"""
    if request is None:
        return False
    client = getattr(request, "client", None)
    remote_host = (getattr(client, "host", None) or "").strip()
    trusted = _trusted_proxies()
    return "*" in trusted or remote_host in trusted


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
    """判断当前环境或请求是否为 HTTPS（仅在可信反代来源时采信最右侧 X-Forwarded-Proto）。"""
    if os.getenv("NIVO_COOKIE_SECURE", "false").strip().lower() in ("1", "true", "yes"):
        return True
    if request is None:
        return False
    if _is_from_trusted_proxy(request):
        hops = [h.strip().lower() for h in (request.headers.get("X-Forwarded-Proto") or "").split(",") if h.strip()]
        if hops and hops[-1] == "https":
            return True
    return str(getattr(request.url, "scheme", "")).lower() == "https"


def get_client_ip(request: Optional[Request] = None) -> str:
    """提取客户端真实 IP：仅当直连来源位于 NIVO_TRUSTED_PROXIES 白名单时采信代理转发头，
    并从右向左剔除可信代理后取最右侧不可信跳，彻底防止客户端伪造前置 X-Forwarded-For 绕过限流。
    """
    if request is None:
        return "local"
    client = getattr(request, "client", None)
    remote_host = (getattr(client, "host", None) or "").strip() or "unknown"
    if _is_from_trusted_proxy(request):
        trusted = _trusted_proxies()
        raw_xff = request.headers.get("X-Forwarded-For") or ""
        hops = [h.strip() for h in raw_xff.split(",") if h.strip()]
        if hops:
            for hop in reversed(hops):
                if hop not in trusted:
                    return hop
            return hops[-1]
        xri = (request.headers.get("X-Real-IP") or "").strip()
        if xri:
            return xri
    return remote_host


# ── 登录防暴力破解滑动窗口限流器 ──

class LoginRateLimiter:
    """双维度滑动窗口登录失败限流：(client_ip, username) 精准防爆破 + 纯 username 维度防分布式换 IP 撞库。"""

    def __init__(self):
        """初始化内存级防爆破登录限流器的失败计数表、锁定表与线程锁。"""
        self._lock = threading.Lock()
        self._failures: dict[str, list[float]] = {}
        self._locked_until: dict[str, float] = {}

    @staticmethod
    def _cfg() -> tuple[int, int, int]:
        """读取登录限流配置（最大失败次数、统计窗口秒数、锁定时长秒数）。"""
        max_attempts = max(1, int(os.getenv("NIVO_LOGIN_MAX_ATTEMPTS", "5")))
        window_sec = max(10, int(os.getenv("NIVO_LOGIN_WINDOW_SEC", "300")))
        lockout_sec = max(10, int(os.getenv("NIVO_LOGIN_LOCKOUT_SEC", "900")))
        return max_attempts, window_sec, lockout_sec

    @staticmethod
    def _bucket_key(ip: str, username: str) -> str:
        """组合客户端 IP 与用户名生成主防爆破限流桶键。"""
        return f"{(ip or 'unknown').strip()}::{(username or '').strip().lower()}"

    @staticmethod
    def _user_bucket_key(username: str) -> str:
        """按纯用户名生成跨 IP 二级防撞库限流桶键。"""
        return f"__user__::{(username or '').strip().lower()}"

    def _check_key_locked(self, key: str, now: float) -> None:
        """检查指定限流桶是否处于锁定期，若锁定则抛出 HTTP 429 异常。"""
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

    def check_allowed(self, ip: str, username: str) -> None:
        """登录前校验 IP+账号与纯账号双级限流桶是否允许尝试。"""
        ip_key = self._bucket_key(ip, username)
        user_key = self._user_bucket_key(username)
        now = time.time()
        with self._lock:
            self._check_key_locked(ip_key, now)
            if (username or "").strip():
                self._check_key_locked(user_key, now)

    def record_failure(self, ip: str, username: str) -> int:
        """记录一次登录失败并在超限时触发锁定，返回剩余可尝试次数。"""
        max_attempts, window_sec, lockout_sec = self._cfg()
        user_max_attempts = max_attempts * 3
        ip_key = self._bucket_key(ip, username)
        user_key = self._user_bucket_key(username)
        now = time.time()
        cutoff = now - window_sec
        with self._lock:
            # 1) (ip, username) 桶
            hits = [ts for ts in self._failures.get(ip_key, []) if ts >= cutoff]
            hits.append(now)
            self._failures[ip_key] = hits
            if len(hits) >= max_attempts:
                self._locked_until[ip_key] = now + lockout_sec
                self._failures.pop(ip_key, None)
                ip_left = 0
            else:
                ip_left = max(0, max_attempts - len(hits))

            # 2) 纯 username 桶（防止跨 IP 轮换绕过账号爆破保护）
            user_left = ip_left
            if (username or "").strip():
                u_hits = [ts for ts in self._failures.get(user_key, []) if ts >= cutoff]
                u_hits.append(now)
                self._failures[user_key] = u_hits
                if len(u_hits) >= user_max_attempts:
                    self._locked_until[user_key] = now + lockout_sec
                    self._failures.pop(user_key, None)
                    user_left = 0
                else:
                    user_left = max(0, user_max_attempts - len(u_hits))

            return min(ip_left, user_left)

    def record_success(self, ip: str, username: str) -> None:
        """登录成功后清除当前 IP 与账号对应的失败计数和锁定状态。"""
        ip_key = self._bucket_key(ip, username)
        user_key = self._user_bucket_key(username)
        with self._lock:
            self._failures.pop(ip_key, None)
            self._locked_until.pop(ip_key, None)
            self._failures.pop(user_key, None)
            self._locked_until.pop(user_key, None)

    def reset_all(self) -> None:
        """清空内存中的全部登录失败记录与锁定状态。"""
        with self._lock:
            self._failures.clear()
            self._locked_until.clear()


login_rate_limiter = LoginRateLimiter()


def _b64url_encode(data: bytes) -> str:
    """将字节串编码为不带尾部等号填充的 Base64URL 字符串。"""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(segment: str) -> bytes:
    """将 Base64URL 字符串自动补齐填充并解码为原始字节串。"""
    pad = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode((segment + pad).encode("ascii"))


# ── 标准 HS256 JWT（含 jti 与 token_version） ──

def encode_jwt(payload: dict, ttl_seconds: int = ACCESS_TOKEN_TTL, token_type: str = "access") -> str:
    """使用 HMAC-SHA256 签发带 jti 与过期时间的标准 JWT 令牌。"""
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
    """验签并解析 JWT 令牌，严格强制 HS256 算法白名单（阻断 alg:none）、ASCII 编码安全、有效期与令牌类型校验。"""
    if not token or not isinstance(token, str):
        raise PermissionError("缺少身份令牌")
    parts = token.strip().split(".")
    if len(parts) != 3:
        raise PermissionError("无效的令牌格式")
    h_seg, p_seg, s_seg = parts
    try:
        signing_input = f"{h_seg}.{p_seg}".encode("ascii")
        header = json.loads(_b64url_decode(h_seg).decode("utf-8"))
        actual_sig = _b64url_decode(s_seg)
    except Exception as exc:
        raise PermissionError("令牌编码或头部格式无效") from exc
    if not isinstance(header, dict) or str(header.get("alg") or "").upper() != "HS256":
        raise PermissionError("不支持的令牌签名算法")
    expected_sig = hmac.new(_get_secret(), signing_input, hashlib.sha256).digest()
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
    """将用户字典裁剪并标准化为 JWT / 会话 Cookie 负载字段。"""
    uid = user.get("id")
    lid = user.get("ledger_id")
    cp_id = user.get("counterparty_id")
    tv = user.get("token_version")
    am = str(user.get("account_mode") or "single").strip().lower()
    return {
        "sub": str(uid) if uid is not None else "",
        "id": int(uid) if uid not in (None, "") else 0,
        "username": str(user.get("username") or ""),
        "role": str(user.get("role") or "viewer"),
        "ledger_id": int(lid) if lid not in (None, "") else None,
        "counterparty_id": int(cp_id) if cp_id not in (None, "") else None,
        "am": "multi" if am == "multi" else "single",
        "tv": int(tv) if tv not in (None, "") else 1,
    }


def create_access_token(user: dict, ttl_seconds: int = ACCESS_TOKEN_TTL) -> str:
    """为指定用户签发短期访问令牌（Access Token）。"""
    return encode_jwt(_user_claims(user), ttl_seconds=ttl_seconds, token_type="access")


def create_refresh_token(user: dict, ttl_seconds: int = REFRESH_TOKEN_TTL) -> str:
    """为指定用户签发用于令牌轮换的刷新令牌（Refresh Token）。"""
    return encode_jwt(_user_claims(user), ttl_seconds=ttl_seconds, token_type="refresh")


def create_cookie_exchange_token(user: dict, ttl_seconds: int = 30) -> str:
    """签发 30 秒一次性令牌，专用于 NiceGUI 登录后通过服务端接口换取 HttpOnly 会话 Cookie。"""
    return encode_jwt(_user_claims(user), ttl_seconds=ttl_seconds, token_type="cookie_exchange")


def consume_cookie_exchange_token(token: str) -> dict:
    """消费一次性 cookie_exchange 令牌（防重放 + 实时校验账号有效状态）。"""
    try:
        claims = decode_jwt(token, expected_type="cookie_exchange")
    except PermissionError as exc:
        raise HTTPException(status_code=401, detail=str(exc))

    jti = str(claims.get("jti") or "")
    exp = int(claims.get("exp") or (int(time.time()) + 30))
    now = int(time.time())
    with _EXCHANGE_JTI_LOCK:
        # 顺手清理过期记录
        expired = [k for k, v in _CONSUMED_EXCHANGE_JTIS.items() if v < now]
        for k in expired:
            _CONSUMED_EXCHANGE_JTIS.pop(k, None)
        if not jti or jti in _CONSUMED_EXCHANGE_JTIS:
            raise HTTPException(status_code=401, detail="一次性登录交换令牌已使用或无效")
        _CONSUMED_EXCHANGE_JTIS[jti] = exp

    _verify_live_claims(claims)
    return {
        "id": claims.get("id", 0),
        "username": claims.get("username", ""),
        "role": claims.get("role", "viewer"),
        "ledger_id": claims.get("ledger_id"),
        "account_mode": claims.get("am", "single"),
        "counterparty_id": claims.get("counterparty_id"),
        "token_version": claims.get("tv", 1),
    }


# ── JWT 撤销黑名单与实时账号/版本校验 ──

async def _atomic_insert_revoked_jti(session, jti: str, user_id: Optional[int], expires_at: int, reason: str) -> bool:
    """跨方言原子抢占写入 revoked_tokens（SQLite/PG 原生 ON CONFLICT DO NOTHING，零 IntegrityError 连接滞留）。"""
    from app.models.revoked_token import RevokedToken

    values = {
        "jti": jti,
        "user_id": int(user_id) if user_id else None,
        "expires_at": int(expires_at),
        "reason": reason,
    }
    dialect_name = getattr(getattr(session.get_bind(), "dialect", None), "name", "sqlite")
    if dialect_name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as pg_insert
        stmt = pg_insert(RevokedToken).values(**values).on_conflict_do_nothing(index_elements=["jti"])
    else:
        from sqlalchemy.dialects.sqlite import insert as sqlite_insert
        stmt = sqlite_insert(RevokedToken).values(**values).on_conflict_do_nothing(index_elements=["jti"])
    res = await session.execute(stmt)
    return int(getattr(res, "rowcount", 0) or 0) == 1


async def _revoke_jti_async(jti: str, user_id: Optional[int], expires_at: int, reason: str) -> bool:
    """原子将 jti 写入撤销黑名单；返回 True 表示本次新写入，False 表示该 jti 已被撤销。"""
    from sqlalchemy import delete
    from app.models.base import get_write_db
    from app.models.revoked_token import RevokedToken

    now = int(time.time())
    async with get_write_db() as session:
        await session.execute(delete(RevokedToken).where(RevokedToken.expires_at < now))
        return await _atomic_insert_revoked_jti(session, jti, user_id, expires_at, reason)


async def _consume_refresh_token_async(claims: dict, reason: str) -> dict:
    """单事务原子消费刷新令牌：同事务校验账号状态与 token_version 并通过唯一索引抢占写入 revoked_tokens。"""
    from sqlalchemy import delete, select
    from app.models.base import get_write_db
    from app.models.revoked_token import RevokedToken
    from app.models.user import User

    jti = str(claims.get("jti") or "").strip()
    if not jti:
        raise PermissionError("刷新令牌缺少唯一标识 jti")
    uid = int(claims.get("id") or 0)
    tv = claims.get("tv")
    exp = int(claims.get("exp") or int(time.time()))
    now = int(time.time())

    async with get_write_db() as session:
        await session.execute(delete(RevokedToken).where(RevokedToken.expires_at < now))

        if uid <= 0:
            raise PermissionError("令牌缺少有效用户标识，请重新登录")
        user = (await session.execute(select(User).where(User.id == uid))).scalar_one_or_none()
        if user is None:
            raise PermissionError("账号不存在或已被删除，请重新登录")
        claim_uname = str(claims.get("username") or "").strip()
        if claim_uname and str(user.username) != claim_uname:
            raise PermissionError("账号身份已变更，请重新登录")
        if hasattr(user, "is_active") and not user.is_active:
            raise PermissionError("账号已停用")
        cur_tv = int(getattr(user, "token_version", None) or 1)
        if tv is not None and int(tv) != cur_tv:
            raise PermissionError("账号密码或权限已变更，请重新登录")
        user_payload = {
            "id": user.id,
            "username": user.username,
            "role": user.role,
            "ledger_id": user.ledger_id,
            "account_mode": getattr(user, "account_mode", "single") or "single",
            "counterparty_id": getattr(user, "counterparty_id", None),
            "display_name": getattr(user, "display_name", None),
            "phone": getattr(user, "phone", None),
            "token_version": cur_tv,
            "is_active": user.is_active if hasattr(user, "is_active") else 1,
        }

        inserted = await _atomic_insert_revoked_jti(session, jti, uid, exp, reason)
        if not inserted:
            raise PermissionError("该刷新令牌已被使用或撤销，请重新登录")

        return user_payload


def consume_refresh_token(token: str, reason: str = "refresh_rotate") -> dict:
    """原子消费并轮换 Refresh Token：吊销失败或并发重放一律拒绝签发新令牌（Fail-Closed）。"""
    try:
        claims = decode_jwt(token, expected_type="refresh")
    except PermissionError as exc:
        raise HTTPException(status_code=401, detail=str(exc))

    jti = str(claims.get("jti") or "").strip()
    if not jti:
        raise HTTPException(status_code=401, detail="刷新令牌缺少唯一标识")

    invalidate_jti_cache(jti)
    from app.services._utils import run_async
    try:
        user_payload = run_async(_consume_refresh_token_async(claims, reason))
    except PermissionError as exc:
        raise HTTPException(status_code=401, detail=str(exc))
    except Exception as exc:
        logger.error("Atomic refresh token rotation DB failure (fail-closed): %s", exc)
        raise HTTPException(status_code=503, detail="刷新令牌校验服务暂时不可用，请稍后重试")

    invalidate_jti_cache(jti)
    return user_payload


async def _check_token_live_async(
    jti: Optional[str],
    user_id: int,
    token_version: Optional[int],
    username: Optional[str] = None,
) -> Optional[str]:
    """实时核验令牌黑名单、账号存在性、用户名一致性、启停状态与 token_version；返回 None 表示有效。"""
    from sqlalchemy import select
    from app.models.base import get_read_db
    from app.models.revoked_token import RevokedToken
    from app.models.user import User

    async with get_read_db() as session:
        if jti:
            rev = (await session.execute(select(RevokedToken.id).where(RevokedToken.jti == jti))).scalar_one_or_none()
            if rev is not None:
                return "该登录令牌已退出或被撤销，请重新登录"
        if not user_id or int(user_id) <= 0:
            return "令牌缺少有效用户标识，请重新登录"
        user = (await session.execute(select(User).where(User.id == int(user_id)))).scalar_one_or_none()
        if user is None:
            return "账号不存在或已被删除，请重新登录"
        claim_uname = str(username or "").strip()
        if claim_uname and str(user.username) != claim_uname:
            return "账号身份已变更，请重新登录"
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
    # 先行失效内存微缓存，保证高并发下零延迟生效
    invalidate_jti_cache(str(jti))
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
    """实时校验令牌是否被吊销、账号是否被停用或改密（含短 TTL 微缓存 + Fail-Closed 保护）。"""
    if _is_live_cached(claims):
        return
    from app.services._utils import run_async
    try:
        err = run_async(
            _check_token_live_async(
                claims.get("jti"),
                int(claims.get("id") or 0),
                claims.get("tv"),
                claims.get("username"),
            )
        )
    except Exception as exc:
        # 仅非生产环境的旧版极简测试库缺表时允许兼容跳过；生产环境及一般 DB 故障一律 Fail-Closed 拒绝
        err_msg = str(exc).lower()
        if (not is_production_env()) and ("no such table" in err_msg):
            err = None
        else:
            logger.error("Live token verification DB failure (fail-closed): %s", exc)
            raise HTTPException(status_code=503, detail="认证服务暂时不可用，请稍后重试")
    if err:
        raise HTTPException(status_code=401, detail=err)
    _put_live_cache(claims)


def verify_live_user(claims: Optional[dict]) -> bool:
    """供 NiceGUI 页面入口安全校验已签名 Cookie 的实时有效性（返回 bool，不抛 HTTPException）。"""
    if not claims:
        return False
    try:
        _verify_live_claims(claims)
        return True
    except HTTPException:
        return False


# ── HMAC 签名浏览器 Session Cookie（NiceGUI 端与 API 共享） ──

def sign_session_cookie(user: dict, ttl_seconds: int = 86400) -> str:
    """为内部工作台用户签发 HMAC 签名会话 Cookie 值。"""
    return encode_jwt(_user_claims(user), ttl_seconds=ttl_seconds, token_type="session")


def verify_session_cookie(cookie_value: str) -> Optional[dict]:
    """验证并解析内部工作台会话 Cookie，失败或类型不符返回 None。"""
    if not cookie_value:
        return None
    try:
        claims = decode_jwt(cookie_value, expected_type="session")
        return {
            "id": claims.get("id", 0),
            "username": claims.get("username", ""),
            "role": claims.get("role", "viewer"),
            "ledger_id": claims.get("ledger_id"),
            "account_mode": claims.get("am", "single"),
            "counterparty_id": claims.get("counterparty_id"),
            "tv": claims.get("tv", 1),
            "jti": claims.get("jti"),
        }
    except PermissionError:
        return None


def sign_portal_cookie(user: dict, ttl_seconds: int = 86400) -> str:
    """为外部客户门户用户签发专用签名会话 Cookie 值。"""
    return encode_jwt(_user_claims(user), ttl_seconds=ttl_seconds, token_type="portal_session")


def verify_portal_cookie(cookie_value: str) -> Optional[dict]:
    """验证并解析外部客户门户会话 Cookie，失败或类型不符返回 None。"""
    if not cookie_value:
        return None
    try:
        claims = decode_jwt(cookie_value, expected_type="portal_session")
        return {
            "id": claims.get("id", 0),
            "username": claims.get("username", ""),
            "role": claims.get("role", "client_portal"),
            "ledger_id": claims.get("ledger_id"),
            "account_mode": claims.get("am", "single"),
            "counterparty_id": claims.get("counterparty_id"),
            "tv": claims.get("tv", 1),
            "jti": claims.get("jti"),
        }
    except PermissionError:
        return None


# ── FastAPI 统一鉴权与多租户 TenantGuard / PortalGuard ──

def _extract_raw_claims(request: Request, allow_portal_cookie: bool = False) -> dict:
    """纯内存解析 Bearer JWT 或已签名 Session Cookie（零 DB I/O）。"""
    auth_header = request.headers.get("Authorization", "")
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        try:
            return decode_jwt(token, expected_type="access")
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


def _claims_to_user_dict(claims: dict) -> dict:
    """将解析后的令牌声明标准化为统一的接口鉴权用户字典。"""
    return {
        "id": claims.get("id", 0),
        "username": claims.get("username", ""),
        "role": claims.get("role", "viewer"),
        "ledger_id": claims.get("ledger_id"),
        "account_mode": claims.get("am", "single"),
        "counterparty_id": claims.get("counterparty_id"),
    }


def extract_api_user(request: Request, allow_portal_cookie: bool = False) -> dict:
    """从 Authorization: Bearer <jwt> 或已签名 Session Cookie 提取并实时校验当前用户（同步版）。"""
    claims = _extract_raw_claims(request, allow_portal_cookie=allow_portal_cookie)
    _verify_live_claims(claims)
    return _claims_to_user_dict(claims)


async def extract_api_user_async(request: Request, allow_portal_cookie: bool = False) -> dict:
    """非阻塞异步鉴权：微缓存命中零阻塞直接返回，未命中时 offload 到线程池，绝不阻塞 Uvicorn 事件循环。"""
    claims = _extract_raw_claims(request, allow_portal_cookie=allow_portal_cookie)
    if not _is_live_cached(claims):
        await asyncio.to_thread(_verify_live_claims, claims)
    return _claims_to_user_dict(claims)


async def require_api_user(request: Request) -> dict:
    """FastAPI Depends 依赖：强制要求合法登录态（非阻塞）。"""
    return await extract_api_user_async(request, allow_portal_cookie=False)


async def require_portal_user(request: Request) -> dict:
    """FastAPI Depends 依赖：门户路由鉴权（接受 Bearer JWT、nivo_portal_sess 或内部会话 Cookie，非阻塞）。"""
    return await extract_api_user_async(request, allow_portal_cookie=True)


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
        from app.services.auth_service import AuthService
        auth_lids = AuthService.get_authorized_ledger_ids(user)
        lid = auth_lids[0] if auth_lids else None
    if lid is None:
        raise HTTPException(status_code=400, detail="缺少必填参数 ledger_id")
    enforce_ledger_access(user, int(lid), allow_portal=False)
    return int(lid), (int(requested_counterparty_id) if requested_counterparty_id is not None else None)


def enforce_ledger_access(user: dict, ledger_id: Optional[int], allow_portal: bool = False) -> None:
    """TenantGuard：强校验多账套 `user_ledgers` 归属与内外角色边界，杜绝 IDOR 跨未授权账套越权。"""
    if not user:
        raise HTTPException(status_code=401, detail="未登录")
    role = user.get("role", "viewer")
    if role == "client_portal" and not allow_portal:
        raise HTTPException(status_code=403, detail="外部客户账号无权访问内部财务接口")
    if role == "admin":
        return

    from app.services.auth_service import AuthService

    auth_lids = AuthService.get_authorized_ledger_ids(user)
    if not auth_lids:
        raise HTTPException(status_code=403, detail="当前账号未绑定账套，无权访问账套数据")
    if ledger_id is not None and not AuthService.can_access_ledger(user, int(ledger_id)):
        raise HTTPException(status_code=403, detail="无权访问未授权的其他企业账套数据")


def enforce_permission(user: dict, permission: str, ledger_id: Optional[int] = None) -> None:
    """依据多层 RBAC 权限矩阵与目标账套生效角色强校验细粒度业务权限。"""
    from app.services.auth_service import AuthService
    if not AuthService.check_permission(user, permission, ledger_id=ledger_id):
        raise HTTPException(status_code=403, detail=f"当前角色缺少权限：{permission}")
