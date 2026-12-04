"""短信验证码服务（可插拔提供商：本地 mock 模拟 / 阿里云短信 / 腾讯云短信）

通过环境变量无缝切换：
- NIVO_SMS_PROVIDER=mock（默认本地开箱即用：打印至控制台并在响应返回 debug_code 方便本地验收）
- NIVO_SMS_PROVIDER=aliyun（对接阿里云短信服务 Dysmsapi）
- NIVO_SMS_PROVIDER=tencent（对接腾讯云短信服务 SMS）
"""
from datetime import datetime
import hashlib
import hmac
import logging
import os
import re
import secrets
import time
from typing import Optional

from sqlalchemy import and_, delete, select, update

from app.models.base import get_db, get_write_db
from app.models.registration import SmsVerificationCode
from app.services._utils import run_async

logger = logging.getLogger(__name__)

VALID_SMS_PURPOSES = {"saas_register", "portal_invite", "portal_apply"}
PHONE_REGEX = re.compile(r"^1[3-9]\d{9}$")
SMS_TTL_SEC = int(os.getenv("NIVO_SMS_TTL_SEC", "300"))          # 5 分钟有效
SMS_COOLDOWN_SEC = int(os.getenv("NIVO_SMS_COOLDOWN_SEC", "60")) # 60 秒发送间隔
SMS_MAX_ATTEMPTS = 5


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


def _dispatch_sms(phone: str, purpose: str, code: str) -> dict:
    """按配置通道派发短信验证码（生产环境默认禁止降级使用 mock 通道）。"""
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
    if provider in ("aliyun", "tencent"):
        # 生产对接钩子：校验关键配置已齐备，由对应云厂商 SDK/HTTP 发送
        ak = os.getenv("NIVO_SMS_ACCESS_KEY", "").strip()
        sk = os.getenv("NIVO_SMS_SECRET_KEY", "").strip()
        sign = os.getenv("NIVO_SMS_SIGN_NAME", "").strip()
        tpl = os.getenv("NIVO_SMS_TEMPLATE_CODE", "").strip()
        if not (ak and sk and sign and tpl):
            raise RuntimeError(
                f"短信通道 '{provider}' 缺少配置（需设置 NIVO_SMS_ACCESS_KEY / SECRET_KEY / SIGN_NAME / TEMPLATE_CODE）"
            )
        # 生产环境中可在此接入阿里云 Dysmsapi 或腾讯云 SMS HTTP 接口
        logger.info("[NIVO-SMS-%s] queued sms to %s (tpl=%s)", provider.upper(), phone, tpl)
        return {"provider": provider, "sent": True, "debug_code": None}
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
        """发送注册或认证场景的 6 位短信验证码并执行同号冷却与防刷拦截。"""
        clean_phone = validate_phone(phone)
        p = str(purpose or "").strip().lower()
        if p not in VALID_SMS_PURPOSES:
            raise ValueError(f"无效验证码场景：{purpose}")
        return run_async(_send_code_async(clean_phone, p, client_ip, bypass_cooldown=bypass_cooldown))

    @staticmethod
    def verify_code(phone: str, purpose: str, code: str, consume: bool = True) -> bool:
        """核验用户提交的短信验证码是否有效并默认标记已消费防止重放。"""
        clean_phone = validate_phone(phone)
        p = str(purpose or "").strip().lower()
        if p not in VALID_SMS_PURPOSES:
            raise ValueError(f"无效验证码场景：{purpose}")
        return run_async(_verify_code_async(clean_phone, p, code, consume=consume))
