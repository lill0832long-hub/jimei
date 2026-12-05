"""短信验证码服务（可插拔提供商：本地 mock 模拟 / 阿里云短信 / 腾讯云短信）

通过环境变量无缝切换：
- NIVO_SMS_PROVIDER=mock（默认本地开箱即用：打印至控制台并在响应返回 debug_code 方便本地验收）
- NIVO_SMS_PROVIDER=aliyun（对接阿里云短信服务 Dysmsapi）
- NIVO_SMS_PROVIDER=tencent（对接腾讯云短信服务 SMS）
"""
from datetime import datetime, timezone
import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Optional

from sqlalchemy import and_, delete, func, select, update

from app.models.base import get_write_db
from app.models.registration import SmsVerificationCode
from app.services._utils import run_async

logger = logging.getLogger(__name__)

VALID_SMS_PURPOSES = {"saas_register", "register", "portal_invite", "portal_apply", "reset_password"}
PHONE_REGEX = re.compile(r"^1[3-9]\d{9}$")
SMS_TTL_SEC = int(os.getenv("NIVO_SMS_TTL_SEC", "300"))          # 5 分钟有效
SMS_COOLDOWN_SEC = int(os.getenv("NIVO_SMS_COOLDOWN_SEC", "60")) # 60 秒发送间隔
SMS_MAX_ATTEMPTS = 5


def _normalize_sms_purpose(purpose: str) -> str:
    """规范化短信验证码业务场景编码（将 `register` 别名统一映射为 `saas_register`）。"""
    p = str(purpose or "").strip().lower()
    if p not in VALID_SMS_PURPOSES:
        raise ValueError(f"无效验证码场景：{purpose}")
    return "saas_register" if p == "register" else p


def validate_phone(phone: str) -> str:
    """清洗并校验中国大陆 11 位手机号格式，非法则抛出 ValueError。"""
    cleaned = re.sub(r"[\s\-]+", "", str(phone or "").strip())
    if not PHONE_REGEX.match(cleaned):
        raise ValueError("请输入有效的 11 位中国大陆手机号")
    return cleaned


def validate_password_strength(password: str) -> str:
    """校验注册/重置密码满足最低长度与复杂度安全要求。"""
    pwd = str(password or "")
    if len(pwd) < 8:
        raise ValueError("密码长度不能少于 8 位")
    if len(pwd) > 128:
        raise ValueError("密码长度不能超过 128 位")
    has_alpha = any(c.isalpha() for c in pwd)
    has_digit = any(c.isdigit() for c in pwd)
    if not (has_alpha and has_digit):
        raise ValueError("密码必须同时包含字母和数字")
    return pwd


def _hash_code(phone: str, purpose: str, code: str) -> str:
    """对手机号、业务场景与短信验证码执行加盐 SHA-256 哈希防明文落库。"""
    raw = f"{phone}:{purpose}:{code.strip()}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _sms_provider() -> str:
    """读取当前配置的短信通道提供方（mock / aliyun / tencent 等）。"""
    return (os.getenv("NIVO_SMS_PROVIDER") or "mock").strip().lower()


def _aliyun_percent_encode(val: str) -> str:
    """按阿里云 RPC POP v1 签名规范执行 RFC 3986 百分号编码。"""
    return urllib.parse.quote(str(val), safe="~").replace("+", "%20").replace("*", "%2A").replace("%7E", "~")


def sign_aliyun_dysmsapi_request(
    params: dict,
    access_key_secret: str,
    *,
    method: str = "POST",
) -> tuple[str, str]:
    """使用纯标准库计算阿里云短信服务（Dysmsapi）HMAC-SHA1 签名及规范查询串。

    Returns:
        `(signature_b64, signed_form_body)` 元组，可直接作为 POST 表单体提交。
    """
    sorted_items = sorted((str(k), str(v)) for k, v in params.items() if k != "Signature" and v is not None)
    canonical_qs = "&".join(f"{_aliyun_percent_encode(k)}={_aliyun_percent_encode(v)}" for k, v in sorted_items)
    string_to_sign = f"{method.upper()}&%2F&{_aliyun_percent_encode(canonical_qs)}"
    digest = hmac.new(
        f"{access_key_secret}&".encode("utf-8"),
        string_to_sign.encode("utf-8"),
        hashlib.sha1,
    ).digest()
    signature = base64.b64encode(digest).decode("ascii")
    signed_body = f"Signature={_aliyun_percent_encode(signature)}&{canonical_qs}"
    return signature, signed_body


def sign_tencent_tc3_request(
    payload: dict,
    secret_id: str,
    secret_key: str,
    *,
    host: str = "sms.tencentcloudapi.com",
    region: str = "ap-guangzhou",
    timestamp: Optional[int] = None,
    action: str = "SendSms",
    version: str = "2021-01-11",
    service: str = "sms",
) -> tuple[dict[str, str], bytes]:
    """使用纯标准库计算腾讯云短信 API v3（TC3-HMAC-SHA256）完整鉴权请求头与 JSON 报文体。"""
    ts = int(timestamp if timestamp is not None else time.time())
    date_utc = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
    body_bytes = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    hashed_payload = hashlib.sha256(body_bytes).hexdigest()

    content_type = "application/json; charset=utf-8"
    canonical_headers = (
        f"content-type:{content_type}\n"
        f"host:{host.lower()}\n"
        f"x-tc-action:{action.lower()}\n"
    )
    signed_headers = "content-type;host;x-tc-action"
    canonical_request = f"POST\n/\n\n{canonical_headers}\n{signed_headers}\n{hashed_payload}"
    credential_scope = f"{date_utc}/{service}/tc3_request"
    string_to_sign = (
        f"TC3-HMAC-SHA256\n{ts}\n{credential_scope}\n"
        f"{hashlib.sha256(canonical_request.encode('utf-8')).hexdigest()}"
    )

    secret_date = hmac.new(f"TC3{secret_key}".encode("utf-8"), date_utc.encode("utf-8"), hashlib.sha256).digest()
    secret_service = hmac.new(secret_date, service.encode("utf-8"), hashlib.sha256).digest()
    secret_signing = hmac.new(secret_service, b"tc3_request", hashlib.sha256).digest()
    signature = hmac.new(secret_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    auth_header = (
        f"TC3-HMAC-SHA256 Credential={secret_id}/{credential_scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    headers = {
        "Authorization": auth_header,
        "Content-Type": content_type,
        "Host": host,
        "X-TC-Action": action,
        "X-TC-Timestamp": str(ts),
        "X-TC-Version": version,
        "X-TC-Region": region,
    }
    return headers, body_bytes


def _send_aliyun_sms(
    phone: str,
    code: str,
    *,
    access_key: str,
    secret_key: str,
    sign_name: str,
    template_code: str,
    endpoint: Optional[str] = None,
    region: str = "cn-hangzhou",
    timeout: float = 10.0,
) -> dict:
    """向阿里云 Dysmsapi（或自定义测试端点）发送 HMAC-SHA1 签名短信请求并核验回执。"""
    target_url = (endpoint or os.getenv("NIVO_SMS_ENDPOINT") or "https://dysmsapi.aliyuncs.com/").strip()
    params = {
        "AccessKeyId": access_key,
        "Action": "SendSms",
        "Format": "JSON",
        "PhoneNumbers": phone,
        "RegionId": region,
        "SignName": sign_name,
        "SignatureMethod": "HMAC-SHA1",
        "SignatureNonce": secrets.token_hex(12),
        "SignatureVersion": "1.0",
        "TemplateCode": template_code,
        "TemplateParam": json.dumps({"code": code}, ensure_ascii=False),
        "Timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "Version": "2017-05-25",
    }
    signature, form_body = sign_aliyun_dysmsapi_request(params, secret_key, method="POST")
    req = urllib.request.Request(
        target_url,
        data=form_body.encode("utf-8"),
        headers={"Content-Type": "application/x-www-form-urlencoded; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp_json = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body_txt = exc.read().decode("utf-8", errors="ignore") if exc.fp else str(exc)
        raise RuntimeError(f"阿里云短信网关返回 HTTP {exc.code}: {body_txt[:200]}") from exc
    except urllib.error.URLError as exc:
        raise ConnectionError(f"阿里云短信网关连接失败: {exc.reason}") from exc

    if str(resp_json.get("Code") or "").upper() != "OK":
        raise RuntimeError(f"阿里云短信发送失败: {resp_json.get('Code')} - {resp_json.get('Message')}")
    return {
        "provider": "aliyun",
        "sent": True,
        "debug_code": None,
        "request_id": resp_json.get("RequestId", ""),
        "biz_id": resp_json.get("BizId", ""),
        "signature": signature,
    }


def _send_tencent_sms(
    phone: str,
    code: str,
    *,
    secret_id: str,
    secret_key: str,
    sign_name: str,
    template_id: str,
    sdk_app_id: str,
    endpoint: Optional[str] = None,
    region: str = "ap-guangzhou",
    timeout: float = 10.0,
) -> dict:
    """向腾讯云 SMS v3（或自定义测试端点）发送 TC3-HMAC-SHA256 签名短信请求并核验回执。"""
    target_url = (endpoint or os.getenv("NIVO_SMS_ENDPOINT") or "https://sms.tencentcloudapi.com/").strip()
    parsed = urllib.parse.urlparse(target_url)
    host = parsed.netloc or "sms.tencentcloudapi.com"
    e164_phone = phone if phone.startswith("+") else f"+86{phone}"
    payload = {
        "PhoneNumberSet": [e164_phone],
        "SmsSdkAppId": sdk_app_id,
        "SignName": sign_name,
        "TemplateId": template_id,
        "TemplateParamSet": [code],
    }
    headers, body_bytes = sign_tencent_tc3_request(
        payload,
        secret_id=secret_id,
        secret_key=secret_key,
        host=host,
        region=region,
    )
    req = urllib.request.Request(target_url, data=body_bytes, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp_json = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body_txt = exc.read().decode("utf-8", errors="ignore") if exc.fp else str(exc)
        raise RuntimeError(f"腾讯云短信网关返回 HTTP {exc.code}: {body_txt[:200]}") from exc
    except urllib.error.URLError as exc:
        raise ConnectionError(f"腾讯云短信网关连接失败: {exc.reason}") from exc

    body_resp = resp_json.get("Response") if isinstance(resp_json, dict) else None
    if not isinstance(body_resp, dict):
        raise RuntimeError("腾讯云短信网关返回格式无效")
    if body_resp.get("Error"):
        err = body_resp["Error"]
        raise RuntimeError(f"腾讯云短信发送失败: {err.get('Code')} - {err.get('Message')}")
    status_set = body_resp.get("SendStatusSet") or []
    if status_set and str(status_set[0].get("Code") or "").lower() != "ok":
        raise RuntimeError(f"腾讯云短信下发被拒: {status_set[0].get('Code')} - {status_set[0].get('Message')}")
    return {
        "provider": "tencent",
        "sent": True,
        "debug_code": None,
        "request_id": body_resp.get("RequestId", ""),
        "serial_no": status_set[0].get("SerialNo", "") if status_set else "",
    }


def _dispatch_sms(phone: str, purpose: str, code: str) -> dict:
    """按配置通道派发短信验证码（生产环境默认禁止降级使用 mock 通道，支持阿里云/腾讯云真实 HTTP 签名发送）。"""
    from app.security import is_production_env
    provider = _sms_provider()
    is_prod = is_production_env()
    if provider == "mock":
        allow_mock_prod = os.getenv("NIVO_ALLOW_MOCK_SMS_IN_PROD", "false").strip().lower() in ("1", "true", "yes")
        if is_prod and not allow_mock_prod:
            raise RuntimeError("生产环境禁止使用 mock 短信通道，请配置 NIVO_SMS_PROVIDER=aliyun 或 tencent")
        hide_dbg = is_prod or (os.getenv("NIVO_HIDE_MOCK_SMS_CODE", "false").strip().lower() in ("1", "true", "yes"))
        masked_code = "******" if hide_dbg else code
        logger.info("[NIVO-SMS-MOCK] phone=%s purpose=%s code=%s (valid %ds)", phone, purpose, masked_code, SMS_TTL_SEC)
        if not hide_dbg:
            print(f"[NIVO-SMS-MOCK] 手机号={phone} 场景={purpose} 验证码={code}（{SMS_TTL_SEC}秒有效）")
        return {"provider": "mock", "sent": True, "debug_code": None if hide_dbg else code}
    if provider == "aliyun":
        ak = os.getenv("NIVO_SMS_ACCESS_KEY", "").strip()
        sk = os.getenv("NIVO_SMS_SECRET_KEY", "").strip()
        sign = os.getenv("NIVO_SMS_SIGN_NAME", "").strip()
        tpl = os.getenv("NIVO_SMS_TEMPLATE_CODE", "").strip()
        if not (ak and sk and sign and tpl):
            raise RuntimeError(
                "短信通道 'aliyun' 缺少配置（需设置 NIVO_SMS_ACCESS_KEY / SECRET_KEY / SIGN_NAME / TEMPLATE_CODE）"
            )
        region = os.getenv("NIVO_SMS_REGION", "cn-hangzhou").strip() or "cn-hangzhou"
        res = _send_aliyun_sms(
            phone,
            code,
            access_key=ak,
            secret_key=sk,
            sign_name=sign,
            template_code=tpl,
            region=region,
        )
        logger.info("[NIVO-SMS-ALIYUN] sent sms to %s (tpl=%s req=%s)", phone, tpl, res.get("request_id"))
        return res
    if provider == "tencent":
        ak = os.getenv("NIVO_SMS_ACCESS_KEY", "").strip()
        sk = os.getenv("NIVO_SMS_SECRET_KEY", "").strip()
        sign = os.getenv("NIVO_SMS_SIGN_NAME", "").strip()
        tpl = os.getenv("NIVO_SMS_TEMPLATE_CODE", "").strip()
        app_id = os.getenv("NIVO_SMS_APP_ID", "").strip()
        if not (ak and sk and sign and tpl and app_id):
            raise RuntimeError(
                "短信通道 'tencent' 缺少配置（需设置 NIVO_SMS_ACCESS_KEY / SECRET_KEY / SIGN_NAME / TEMPLATE_CODE / APP_ID）"
            )
        region = os.getenv("NIVO_SMS_REGION", "ap-guangzhou").strip() or "ap-guangzhou"
        res = _send_tencent_sms(
            phone,
            code,
            secret_id=ak,
            secret_key=sk,
            sign_name=sign,
            template_id=tpl,
            sdk_app_id=app_id,
            region=region,
        )
        logger.info("[NIVO-SMS-TENCENT] sent sms to %s (tpl=%s req=%s)", phone, tpl, res.get("request_id"))
        return res
    raise ValueError(f"不支持的短信通道: {provider}")


async def _send_code_async(phone: str, purpose: str, client_ip: str, bypass_cooldown: bool = False) -> dict:
    # 先校验通道可用性（例如生产禁用 mock 时不落盘无效记录）
    """异步校验冷却期、频率限制后生成、落库并发送 6 位短信验证码。"""
    from app.security import is_production_env
    if _sms_provider() == "mock" and is_production_env() and os.getenv("NIVO_ALLOW_MOCK_SMS_IN_PROD", "false").strip().lower() not in ("1", "true", "yes"):
        raise RuntimeError("生产环境禁止使用 mock 短信通道，请配置 NIVO_SMS_PROVIDER=aliyun 或 tencent")

    now = int(time.time())
    async with get_write_db() as session:
        # 清理历史过期验证码
        await session.execute(delete(SmsVerificationCode).where(SmsVerificationCode.expires_at < now - 3600))

        if not bypass_cooldown:
            if purpose == "reset_password" and client_ip and client_ip != "local":
                ip_window = max(60, int(os.getenv("NIVO_SMS_RESET_IP_WINDOW_SEC", "600")))
                ip_limit = max(1, int(os.getenv("NIVO_SMS_RESET_IP_LIMIT", "15")))
                min_exp = now - ip_window + SMS_TTL_SEC
                recent_ip_cnt = int(
                    (
                        await session.execute(
                            select(func.count(SmsVerificationCode.id)).where(
                                and_(
                                    SmsVerificationCode.purpose == "reset_password",
                                    SmsVerificationCode.client_ip == client_ip,
                                    SmsVerificationCode.expires_at >= min_exp,
                                )
                            )
                        )
                    ).scalar()
                    or 0
                )
                if recent_ip_cnt >= ip_limit:
                    raise PermissionError("当前网络请求找回密码验证码过于频繁，请稍后再试")

            latest = (
                await session.execute(
                    select(SmsVerificationCode)
                    .where(and_(SmsVerificationCode.phone == phone, SmsVerificationCode.purpose == purpose))
                    .order_by(SmsVerificationCode.id.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if latest is not None and latest.used_at is None:
                issued_at = int(latest.expires_at) - SMS_TTL_SEC
                elapsed = now - issued_at
                if elapsed < SMS_COOLDOWN_SEC:
                    wait = max(1, SMS_COOLDOWN_SEC - elapsed)
                    raise PermissionError(f"发送过于频繁，请 {wait} 秒后再重新获取验证码")

        code = f"{secrets.randbelow(900000) + 100000}"
        rec = SmsVerificationCode(
            phone=phone,
            purpose=purpose,
            code_hash=_hash_code(phone, purpose, code),
            expires_at=now + SMS_TTL_SEC,
            attempts=0,
            client_ip=client_ip or "",
        )
        session.add(rec)
        await session.flush()

    dispatched = _dispatch_sms(phone, purpose, code)
    return {
        "phone": phone,
        "purpose": purpose,
        "expires_in": SMS_TTL_SEC,
        "cooldown": SMS_COOLDOWN_SEC,
        "provider": dispatched["provider"],
        "debug_code": dispatched["debug_code"],
    }


async def consume_sms_code_in_session(session, phone: str, purpose: str, code: str) -> None:
    """在调用方已持有的写事务内原子核验并一次性消费短信验证码（条件 UPDATE rowcount==1）。"""
    now = int(time.time())
    clean_code = str(code or "").strip()
    if len(clean_code) != 6 or not clean_code.isdigit():
        raise ValueError("请输入 6 位数字短信验证码")

    rec = (
        await session.execute(
            select(SmsVerificationCode)
            .where(
                and_(
                    SmsVerificationCode.phone == phone,
                    SmsVerificationCode.purpose == purpose,
                    SmsVerificationCode.used_at.is_(None),
                )
            )
            .order_by(SmsVerificationCode.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if rec is None:
        raise ValueError("请先获取短信验证码或验证码已失效")
    if now > int(rec.expires_at):
        raise ValueError("短信验证码已过期，请重新获取")
    if int(rec.attempts or 0) >= SMS_MAX_ATTEMPTS:
        raise PermissionError("验证码错误次数过多，请重新获取新验证码")

    expected = _hash_code(phone, purpose, clean_code)
    if not hmac.compare_digest(rec.code_hash, expected):
        raise ValueError("短信验证码错误")

    now_iso = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    upd_res = await session.execute(
        update(SmsVerificationCode)
        .where(
            and_(
                SmsVerificationCode.id == rec.id,
                SmsVerificationCode.used_at.is_(None),
                SmsVerificationCode.expires_at >= now,
            )
        )
        .values(used_at=now_iso)
    )
    if int(getattr(upd_res, "rowcount", 0) or 0) != 1:
        raise ValueError("短信验证码已被使用或已失效，请重新获取")


async def _verify_code_async(phone: str, purpose: str, code: str, consume: bool = True) -> bool:
    """异步核验短信验证码哈希、有效期与最大试错次数并支持原子消费。"""
    now = int(time.time())
    clean_code = str(code or "").strip()
    if len(clean_code) != 6 or not clean_code.isdigit():
        raise ValueError("请输入 6 位数字短信验证码")

    err_to_raise = None
    async with get_write_db() as session:
        rec = (
            await session.execute(
                select(SmsVerificationCode)
                .where(
                    and_(
                        SmsVerificationCode.phone == phone,
                        SmsVerificationCode.purpose == purpose,
                        SmsVerificationCode.used_at.is_(None),
                    )
                )
                .order_by(SmsVerificationCode.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if rec is None:
            raise ValueError("请先获取短信验证码或验证码已失效")
        if now > int(rec.expires_at):
            raise ValueError("短信验证码已过期，请重新获取")
        if int(rec.attempts or 0) >= SMS_MAX_ATTEMPTS:
            raise PermissionError("验证码错误次数过多，请重新获取新验证码")

        expected = _hash_code(phone, purpose, clean_code)
        if not hmac.compare_digest(rec.code_hash, expected):
            await session.execute(
                update(SmsVerificationCode)
                .where(SmsVerificationCode.id == rec.id)
                .values(attempts=SmsVerificationCode.attempts + 1)
            )
            new_attempts = int(rec.attempts or 0) + 1
            left = max(0, SMS_MAX_ATTEMPTS - new_attempts)
            # 在事务提交后再抛错，确保失败计数持久化不回滚
            err_to_raise = ValueError(f"短信验证码错误（剩余可试 {left} 次）")
        elif consume:
            now_iso = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            upd_res = await session.execute(
                update(SmsVerificationCode)
                .where(
                    and_(
                        SmsVerificationCode.id == rec.id,
                        SmsVerificationCode.used_at.is_(None),
                        SmsVerificationCode.expires_at >= now,
                    )
                )
                .values(used_at=now_iso)
            )
            if int(getattr(upd_res, "rowcount", 0) or 0) != 1:
                raise ValueError("短信验证码已被使用或已失效，请重新获取")

    if err_to_raise is not None:
        raise err_to_raise
    return True


class SmsService:
    """统一短信验证码发送与核验服务"""

    @staticmethod
    def send_code(phone: str, purpose: str, client_ip: str = "local", bypass_cooldown: bool = False) -> dict:
        """发送注册、门户或找回密码场景的 6 位短信验证码并执行同号冷却与 IP 防刷拦截。"""
        clean_phone = validate_phone(phone)
        p = _normalize_sms_purpose(purpose)
        return run_async(_send_code_async(clean_phone, p, client_ip, bypass_cooldown=bypass_cooldown))

    @staticmethod
    def verify_code(phone: str, purpose: str, code: str, consume: bool = True) -> bool:
        """核验用户提交的短信验证码是否有效并默认标记已消费防止重放。"""
        clean_phone = validate_phone(phone)
        p = _normalize_sms_purpose(purpose)
        return run_async(_verify_code_async(clean_phone, p, code, consume=consume))
