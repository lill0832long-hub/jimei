"""商业化套餐权益、配额门禁与 HMAC 激活卡密服务层（4 档正式套餐 + 14 天多公司体验版 + 到期只读保护）。

核心原则：
1. 新企业自助注册自动赠送 14 天多公司体验版（`trial`：5 套账套 / 10 成员 / 200 次月 OCR / 全功能开放）；
2. 到期自动平滑转为「只读可导出保护模式」（`expired_readonly`）：拒绝写账/新建/OCR 扣减并引导前往
   「系统设置 → 套餐与卡密」激活续费，绝不锁死历史账簿、报表查询、审计日志与 PDF/Excel 导出；
3. 激活卡密采用 CSPRNG 随机码 + HMAC-SHA256 校验段（如 `NIVO-PRO-XXXX-XXXX-XXXX`），数据库仅持久化规范化后的
   SHA-256 哈希与脱敏前缀，永不存明文；兑换在 `get_write_db()` 单事务内 CAS 原子核销，彻底杜绝并发双兑重放；
4. 平台 `admin` 恒享全功能免限；存量无权益记录的老账号（兼容既有自动化单测）平滑兜底不阻断既有测试。
"""
from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import hmac
import logging
import math
import re
import secrets
from typing import Optional

from sqlalchemy import select, update

from app.models.base import get_read_db, get_write_db
from app.models.entitlement import LicenseKey, TenantEntitlement
from app.models.user import User
from app.models.user_ledger import UserLedger
from app.security import _get_secret
from app.services._cache import invalidate_all_cache
from app.services._utils import run_async
from app.services.auth_service import (
    AuthService,
    ROLE_ADMIN,
    ROLE_BOSS,
    ROLE_CLIENT_PORTAL,
    ROLE_FINANCE_MANAGER,
    ROLE_TENANT_ADMIN,
)

logger = logging.getLogger(__name__)

# ── 套餐目录（4 档正式套餐 + 14 天多公司体验版） ──
PLAN_CATALOG: dict[str, dict] = {
    "trial": {
        "plan_code": "trial",
        "name": "多公司体验版",
        "badge_label": "体验版",
        "default_days": 14,
        "key_tag": "TRIAL",
        "max_ledgers": 5,
        "max_members": 10,
        "max_ocr_per_month": 200,
        "allow_portal": True,
        "allow_ai_write": True,
        "allow_mcp": True,
        "allow_group_cockpit": True,
        "summary": "14 天免费体验：5 套账套 / 10 成员 / 200 次月 OCR / 全开客户门户、AI 写凭证、MCP 与集团驾驶舱",
    },
    "free": {
        "plan_code": "free",
        "name": "免费基础版",
        "badge_label": "免费版",
        "default_days": 0,  # 0 表示永久有效
        "key_tag": "FREE",
        "max_ledgers": 1,
        "max_members": 1,
        "max_ocr_per_month": 20,
        "allow_portal": False,
        "allow_ai_write": True,
        "allow_mcp": False,
        "allow_group_cockpit": False,
        "summary": "永久免费：1 套账套 / 1 名成员 / 20 次月 OCR（不含客户门户、MCP 与集团驾驶舱）",
    },
    "pro": {
        "plan_code": "pro",
        "name": "专业单公司版",
        "badge_label": "专业版",
        "default_days": 365,
        "key_tag": "PRO",
        "max_ledgers": 1,
        "max_members": 3,
        "max_ocr_per_month": 300,
        "allow_portal": True,
        "allow_ai_write": True,
        "allow_mcp": True,
        "allow_group_cockpit": False,
        "summary": "单企业日常做账：1 套账套 / 3 名成员 / 300 次月 OCR / 开放客户门户与 MCP",
    },
    "business": {
        "plan_code": "business",
        "name": "多公司集团版",
        "badge_label": "多公司版",
        "default_days": 365,
        "key_tag": "BIZ",
        "max_ledgers": 5,
        "max_members": 10,
        "max_ocr_per_month": -1,
        "allow_portal": True,
        "allow_ai_write": True,
        "allow_mcp": True,
        "allow_group_cockpit": True,
        "summary": "多公司老板首选：5 套账套 / 10 名成员 / 不限 OCR / 全开客户门户、MCP 与多公司集团总览驾驶舱",
    },
    "agency": {
        "plan_code": "agency",
        "name": "财税代账机构版",
        "badge_label": "代账机构版",
        "default_days": 365,
        "key_tag": "AGCY",
        "max_ledgers": 50,
        "max_members": -1,
        "max_ocr_per_month": -1,
        "allow_portal": True,
        "allow_ai_write": True,
        "allow_mcp": True,
        "allow_group_cockpit": True,
        "summary": "代理记账批量管账：50 套账套 / 不限成员 / 不限 OCR / 全功能开放",
    },
}

_KEY_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
_KEY_PATTERN = re.compile(r"^NIVO-([A-Z0-9]{2,8})-([A-Z0-9]{4})-([A-Z0-9]{4})-([0-9A-F]{4})$")
_REDEEM_ALLOWED_ROLES = {ROLE_ADMIN, ROLE_BOSS, ROLE_TENANT_ADMIN, ROLE_FINANCE_MANAGER}
_OWNER_ROLE_PRIORITY = {
    ROLE_BOSS: 0,
    ROLE_TENANT_ADMIN: 1,
    ROLE_FINANCE_MANAGER: 2,
    ROLE_ADMIN: 3,
}


def _now_dt() -> datetime:
    """返回当前本地时间对象（用于到期剩余天数与月度配额计算）。"""
    return datetime.now()


def _fmt_dt(dt: Optional[datetime]) -> Optional[str]:
    """将日期时间对象格式化为标准 YYYY-MM-DD HH:MM:SS 字符串。"""
    if dt is None:
        return None
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _parse_dt(raw: Optional[str]) -> Optional[datetime]:
    """安全解析标准日期时间字符串，解析失败或空值返回 None。"""
    s = str(raw or "").strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(s[:19], fmt)
        except ValueError:
            continue
    return None


def _current_ym() -> str:
    """返回当前本地自然月字符串 YYYY-MM，用于月度 OCR 额度自然月自动重置。"""
    return _now_dt().strftime("%Y-%m")


def _compute_key_mac(body: str) -> str:
    """使用服务端签名密钥为卡密主体段生成 4 位大写 HMAC-SHA256 校验段。"""
    digest = hmac.new(_get_secret(), f"nivo-license::{body}".encode("utf-8"), hashlib.sha256).hexdigest()
    return digest[:4].upper()


def _normalize_license_key(raw_key: str) -> str:
    """清洗并规范化用户输入卡密（去首尾空白、全角连字符转半角、转大写）。"""
    s = str(raw_key or "").strip().upper()
    s = s.replace("—", "-").replace("–", "-").replace("_", "-").replace(" ", "")
    return s


def _hash_license_key(normalized_key: str) -> str:
    """对规范化后的卡密计算 SHA-256 十六进制哈希（数据库唯一索引字段）。"""
    return hashlib.sha256(normalized_key.encode("utf-8")).hexdigest()


def _make_license_code(plan_code: str) -> tuple[str, str, str]:
    """使用 CSPRNG + HMAC-SHA256 生成易抄写卡密，返回 `(plaintext_code, code_hash, code_prefix)`。"""
    spec = PLAN_CATALOG.get(plan_code)
    if not spec:
        raise ValueError(f"不支持的套餐编码: {plan_code}")
    tag = spec["key_tag"]
    seg1 = "".join(secrets.choice(_KEY_ALPHABET) for _ in range(4))
    seg2 = "".join(secrets.choice(_KEY_ALPHABET) for _ in range(4))
    body = f"NIVO-{tag}-{seg1}-{seg2}"
    mac = _compute_key_mac(body)
    plain = f"{body}-{mac}"
    prefix = f"NIVO-{tag}-{seg1}-****-{mac}"
    return plain, _hash_license_key(plain), prefix


def _verify_license_format_and_mac(raw_key: str) -> str:
    """校验卡密格式与 HMAC-SHA256 校验段，通过返回规范化卡密字符串，否则抛 ValueError。"""
    norm = _normalize_license_key(raw_key)
    m = _KEY_PATTERN.match(norm)
    if not m:
        raise ValueError("激活卡密格式无效，请核对后重新输入（如 NIVO-PRO-XXXX-XXXX-XXXX）")
    body = norm.rsplit("-", 1)[0]
    actual_mac = m.group(4)
    expected_mac = _compute_key_mac(body)
    if not hmac.compare_digest(actual_mac, expected_mac):
        raise ValueError("激活卡密校验失败，请确认卡密拼写正确且来自官方管理员签发")
    return norm


def _assert_admin(actor: Optional[dict]) -> dict:
    """强校验调用者为平台超级管理员（admin），否则抛出 PermissionError。"""
    if not actor or not isinstance(actor, dict) or str(actor.get("role") or "").strip() != ROLE_ADMIN:
        raise PermissionError("仅平台超级管理员可执行套餐发卡与租户权益管理操作")
    return actor


def _is_missing_table_error(exc: Exception) -> bool:
    """判断异常是否为极简旧版测试库尚未建表的 SQLite/SQL 错误。"""
    msg = str(exc).lower()
    return "no such table" in msg or "does not exist" in msg


def _build_exempt_summary(
    *,
    owner_user_id: Optional[int],
    is_admin_exempt: bool,
    is_legacy_fallback: bool,
    used_ledgers: int = 0,
    used_members: int = 0,
) -> dict:
    """构造平台管理员免限或存量老账号平滑兜底的统一权益摘要字典。"""
    return {
        "owner_user_id": owner_user_id,
        "plan_code": "platform_admin" if is_admin_exempt else "legacy_unlimited",
        "plan_name": "平台超级管理员" if is_admin_exempt else "存量标准版",
        "badge_label": "平台管理" if is_admin_exempt else "标准版",
        "badge_tone": "info" if is_admin_exempt else "success",
        "status": "active",
        "is_readonly": False,
        "is_trial": False,
        "is_admin_exempt": is_admin_exempt,
        "is_legacy_fallback": is_legacy_fallback,
        "expires_at": None,
        "days_remaining": None,
        "used_ledgers": int(used_ledgers),
        "max_ledgers": -1,
        "used_members": int(used_members),
        "max_members": -1,
        "ocr_used_month": _current_ym(),
        "ocr_used_count": 0,
        "max_ocr_per_month": -1,
        "allow_portal": True,
        "allow_ai_write": True,
        "allow_mcp": True,
        "allow_group_cockpit": True,
        "features": {
            "portal": True,
            "ai_write": True,
            "mcp": True,
            "group_cockpit": True,
        },
        "banner_message": "",
        "note": "",
    }


def _row_to_summary(row: TenantEntitlement, used_ledgers: int, used_members: int) -> dict:
    """将 `TenantEntitlement` ORM 行与实时用量组装为前端与门禁统一使用的权益摘要字典。"""
    now = _now_dt()
    plan_code = str(row.plan_code or "trial").strip().lower()
    spec = PLAN_CATALOG.get(plan_code, PLAN_CATALOG["trial"])
    exp_dt = _parse_dt(row.expires_at)

    eff_status = str(row.status or "active").strip().lower()
    days_remaining: Optional[int] = None
    if exp_dt is not None:
        delta_sec = (exp_dt - now).total_seconds()
        if delta_sec <= 0:
            if eff_status != "suspended":
                eff_status = "expired_readonly"
            days_remaining = 0
        else:
            days_remaining = max(1, int(math.ceil(delta_sec / 86400.0)))

    is_readonly = eff_status in ("expired_readonly", "suspended")
    is_trial = plan_code == "trial"
    cur_ym = _current_ym()
    ocr_used = int(row.ocr_used_count or 0) if str(row.ocr_used_month or "") == cur_ym else 0

    allow_portal = bool(row.allow_portal)
    allow_ai_write = bool(row.allow_ai_write) and (not is_readonly)
    allow_mcp = bool(row.allow_mcp)
    allow_group_cockpit = bool(row.allow_group_cockpit)

    if eff_status == "suspended":
        badge_label = "已停用 · 只读"
        badge_tone = "danger"
        banner_message = "当前企业账号权益已暂停（只读可导出模式，历史账簿不受影响），请联系管理员或前往「系统设置 → 套餐与卡密」激活恢复。"
    elif eff_status == "expired_readonly":
        badge_label = "已到期 · 只读模式"
        badge_tone = "danger"
        banner_message = "套餐已到期，当前自动转为只读可导出保护模式（可随时查阅与导出历史账表），请前往「系统设置 → 套餐与卡密」输入激活卡密恢复记账。"
    elif is_trial and days_remaining is not None:
        badge_label = f"体验版 剩{days_remaining}天"
        badge_tone = "warning" if days_remaining <= 3 else "info"
        banner_message = (
            f"当前为 14 天多公司体验版，剩余 {days_remaining} 天；到期后将自动转为只读可导出保护模式，绝不锁死历史账目。"
            if days_remaining <= 5
            else ""
        )
    else:
        badge_label = spec["badge_label"]
        badge_tone = "success" if plan_code in ("business", "agency") else "info"
        banner_message = (
            f"{spec['name']}剩余 {days_remaining} 天，建议提前前往「系统设置 → 套餐与卡密」续费。"
            if (days_remaining is not None and days_remaining <= 7)
            else ""
        )

    return {
        "owner_user_id": int(row.owner_user_id),
        "plan_code": plan_code,
        "plan_name": spec["name"],
        "badge_label": badge_label,
        "badge_tone": badge_tone,
        "status": eff_status,
        "is_readonly": is_readonly,
        "is_trial": is_trial,
        "is_admin_exempt": False,
        "is_legacy_fallback": False,
        "expires_at": row.expires_at,
        "days_remaining": days_remaining,
        "used_ledgers": int(used_ledgers),
        "max_ledgers": int(row.max_ledgers),
        "used_members": int(used_members),
        "max_members": int(row.max_members),
        "ocr_used_month": cur_ym,
        "ocr_used_count": ocr_used,
        "max_ocr_per_month": int(row.max_ocr_per_month),
        "allow_portal": allow_portal,
        "allow_ai_write": allow_ai_write,
        "allow_mcp": allow_mcp,
        "allow_group_cockpit": allow_group_cockpit,
        "features": {
            "portal": allow_portal,
            "ai_write": allow_ai_write,
            "mcp": allow_mcp,
            "group_cockpit": allow_group_cockpit,
        },
        "banner_message": banner_message,
        "note": str(row.note or ""),
    }


async def _find_entitlement_row_for_user(
    session,
    user: dict,
    ledger_id: Optional[int] = None,
) -> Optional[TenantEntitlement]:
    """在指定数据库会话中定位当前用户或目标账套所属租户主人的 `TenantEntitlement` 记录。"""
    uid = int(user.get("id") or 0)
    if uid > 0:
        direct = (
            await session.execute(select(TenantEntitlement).where(TenantEntitlement.owner_user_id == uid))
        ).scalar_one_or_none()
        if direct is not None:
            return direct

    # 若当前用户为企业团队成员或客户门户，按目标账套（或名下账套）回溯账套所属企业主的权益记录
    candidate_lids: list[int] = []
    if ledger_id not in (None, ""):
        candidate_lids = [int(ledger_id)]
    else:
        if uid > 0:
            ul_rows = (
                await session.execute(select(UserLedger.ledger_id).where(UserLedger.user_id == uid))
            ).scalars().all()
            candidate_lids = [int(x) for x in ul_rows if x is not None]
        if not candidate_lids and user.get("ledger_id") not in (None, ""):
            candidate_lids = [int(user["ledger_id"])]

    if not candidate_lids:
        return None

    # 查询共享这些账套的全部用户及其权益行，优先取 boss / tenant_admin / finance_manager 的权益记录
    owner_ids_from_ul = (
        await session.execute(
            select(UserLedger.user_id).where(UserLedger.ledger_id.in_(candidate_lids))
        )
    ).scalars().all()
    owner_ids_from_u = (
        await session.execute(
            select(User.id).where(User.ledger_id.in_(candidate_lids))
        )
    ).scalars().all()
    all_uids = {int(x) for x in list(owner_ids_from_ul) + list(owner_ids_from_u) if x is not None}
    if not all_uids:
        return None

    ent_rows = (
        await session.execute(
            select(TenantEntitlement, User.role)
            .join(User, User.id == TenantEntitlement.owner_user_id)
            .where(TenantEntitlement.owner_user_id.in_(all_uids))
        )
    ).all()
    if not ent_rows:
        return None

    ent_rows.sort(key=lambda pair: (_OWNER_ROLE_PRIORITY.get(str(pair[1] or ""), 99), int(pair[0].id)))
    return ent_rows[0][0]


async def _count_owner_usage_in_session(session, owner_user_id: int) -> tuple[int, int]:
    """在当前会话内精准统计指定租户主人已占用的授权账套数与非客户门户活跃成员数。"""
    ul_lids = (
        await session.execute(
            select(UserLedger.ledger_id).where(UserLedger.user_id == int(owner_user_id))
        )
    ).scalars().all()
    lid_set = {int(x) for x in ul_lids if x is not None}
    owner_row = await session.get(User, int(owner_user_id))
    if owner_row is not None and owner_row.ledger_id is not None:
        lid_set.add(int(owner_row.ledger_id))
    used_ledgers = len(lid_set)

    if not lid_set:
        return 0, 1 if (owner_row and owner_row.is_active) else 0

    mem_ul_uids = (
        await session.execute(
            select(UserLedger.user_id).where(UserLedger.ledger_id.in_(lid_set))
        )
    ).scalars().all()
    mem_u_uids = (
        await session.execute(
            select(User.id).where(User.ledger_id.in_(lid_set))
        )
    ).scalars().all()
    cand_uids = {int(x) for x in list(mem_ul_uids) + list(mem_u_uids) if x is not None}
    cand_uids.add(int(owner_user_id))

    active_internal = (
        await session.execute(
            select(User.id, User.role, User.is_active).where(User.id.in_(cand_uids))
        )
    ).all()
    used_members = sum(
        1
        for _, r, act in active_internal
        if int(act or 0) == 1 and str(r or "") not in (ROLE_ADMIN, ROLE_CLIENT_PORTAL)
    )
    return used_ledgers, max(used_members, 1 if (owner_row and owner_row.is_active) else 0)


async def grant_trial_in_session(
    session,
    owner_user_id: int,
    days: int = 14,
    *,
    min_ledgers: Optional[int] = None,
    note: str = "新企业注册自动赠送 14 天多公司体验版",
) -> TenantEntitlement:
    """在既有写事务内幂等为新注册主账号发放 14 天多公司体验版权益（与注册建账原子同事务）。"""
    uid = int(owner_user_id)
    existing = (
        await session.execute(select(TenantEntitlement).where(TenantEntitlement.owner_user_id == uid))
    ).scalar_one_or_none()
    if existing is not None:
        return existing

    spec = PLAN_CATALOG["trial"]
    eff_days = max(1, int(days or spec["default_days"]))
    eff_max_ledgers = max(int(spec["max_ledgers"]), int(min_ledgers or 0))
    now = _now_dt()
    ent = TenantEntitlement(
        owner_user_id=uid,
        plan_code="trial",
        status="active",
        expires_at=_fmt_dt(now + timedelta(days=eff_days)),
        max_ledgers=eff_max_ledgers,
        max_members=int(spec["max_members"]),
        max_ocr_per_month=int(spec["max_ocr_per_month"]),
        allow_portal=1 if spec["allow_portal"] else 0,
        allow_ai_write=1 if spec["allow_ai_write"] else 0,
        allow_mcp=1 if spec["allow_mcp"] else 0,
        allow_group_cockpit=1 if spec["allow_group_cockpit"] else 0,
        ocr_used_month=_current_ym(),
        ocr_used_count=0,
        note=note,
        updated_at=_fmt_dt(now),
        created_at=_fmt_dt(now),
    )
    session.add(ent)
    await session.flush()
    return ent


class EntitlementService:
    """商业化套餐权益、到期只读保护、月度配额与 HMAC 卡密管理服务。"""

    PLAN_CATALOG = PLAN_CATALOG

    @staticmethod
    def get_plan_catalog() -> list[dict]:
        """返回按展示顺序排列的全部 5 档套餐目录（体验版 + 4 档正式套餐）供设置页与管理后台渲染。"""
        order = ("trial", "free", "pro", "business", "agency")
        return [dict(PLAN_CATALOG[k]) for k in order]

    @staticmethod
    def grant_trial_for_owner(
        owner_user_id: int,
        days: int = 14,
        *,
        min_ledgers: Optional[int] = None,
        note: str = "新企业注册自动赠送 14 天多公司体验版",
    ) -> dict:
        """独立事务为指定主账号发放 14 天多公司体验版并返回标准化权益摘要。"""
        async def _op():
            """在写事务内写入体验版权益记录并计算当前用量。"""
            async with get_write_db() as session:
                ent = await grant_trial_in_session(
                    session, int(owner_user_id), days=days, min_ledgers=min_ledgers, note=note,
                )
                used_l, used_m = await _count_owner_usage_in_session(session, int(owner_user_id))
                return _row_to_summary(ent, used_l, used_m)

        res = run_async(_op())
        invalidate_all_cache()
        return res

    @staticmethod
    def get_entitlement_summary(user: Optional[dict], ledger_id: Optional[int] = None) -> dict:
        """按用户或其所在账套归属企业主实时计算套餐状态、剩余天数、三项配额用量与功能开关。"""
        if not user or not isinstance(user, dict):
            return _build_exempt_summary(owner_user_id=None, is_admin_exempt=False, is_legacy_fallback=True)
        role = str(user.get("role") or "").strip()
        if role == ROLE_ADMIN:
            lids = AuthService.get_authorized_ledger_ids(user)
            return _build_exempt_summary(
                owner_user_id=int(user.get("id") or 0) or None,
                is_admin_exempt=True,
                is_legacy_fallback=False,
                used_ledgers=len(lids),
            )

        async def _query():
            """只读查询目标用户或账套所属租户主人的权益记录与实时账套/成员用量。"""
            async with get_read_db() as session:
                row = await _find_entitlement_row_for_user(session, user, ledger_id=ledger_id)
                if row is None:
                    uid = int(user.get("id") or 0)
                    used_l = len(AuthService.get_authorized_ledger_ids(user)) if uid > 0 else 0
                    return _build_exempt_summary(
                        owner_user_id=uid or None,
                        is_admin_exempt=False,
                        is_legacy_fallback=True,
                        used_ledgers=used_l,
                    )
                used_l, used_m = await _count_owner_usage_in_session(session, int(row.owner_user_id))
                return _row_to_summary(row, used_l, used_m)

        try:
            return run_async(_query())
        except Exception as exc:
            if _is_missing_table_error(exc):
                return _build_exempt_summary(
                    owner_user_id=int(user.get("id") or 0) or None,
                    is_admin_exempt=False,
                    is_legacy_fallback=True,
                )
            raise

    @staticmethod
    def assert_write_allowed(
        actor: Optional[dict],
        ledger_id: Optional[int] = None,
        action_label: str = "执行写入操作",
    ) -> None:
        """强校验当前企业处于可写状态；到期只读或已停用时立即拒绝写库并引导输入卡密续费（绝不拦读与导出）。"""
        if actor is None or not isinstance(actor, dict):
            return
        if str(actor.get("role") or "").strip() == ROLE_ADMIN:
            return
        summary = EntitlementService.get_entitlement_summary(actor, ledger_id=ledger_id)
        if summary.get("is_readonly"):
            if summary.get("status") == "suspended":
                raise PermissionError(
                    f"当前企业套餐权益已暂停（只读可导出模式），暂不支持{action_label}；历史账簿与导出不受影响，请联系管理员恢复。"
                )
            raise PermissionError(
                f"当前企业套餐已到期，已自动转为只读可导出保护模式，暂不支持{action_label}；历史账表仍可随时查阅与导出，请前往「系统设置 → 套餐与卡密」输入激活卡密续费恢复。"
            )

    @staticmethod
    def assert_feature_allowed(
        actor: Optional[dict],
        feature: str,
        ledger_id: Optional[int] = None,
    ) -> None:
        """按套餐功能开关校验指定高级功能权限（portal / ai_write / mcp / group_cockpit）。"""
        if actor is None or not isinstance(actor, dict):
            return
        if str(actor.get("role") or "").strip() == ROLE_ADMIN:
            return
        summary = EntitlementService.get_entitlement_summary(actor, ledger_id=ledger_id)
        if summary.get("is_legacy_fallback"):
            return
        if feature == "ai_write":
            EntitlementService.assert_write_allowed(actor, ledger_id=ledger_id, action_label="AI 保存草稿凭证")
        allowed = bool((summary.get("features") or {}).get(feature, True))
        if not allowed:
            labels = {
                "portal": "外部客户自助门户",
                "ai_write": "AI 自动生成凭证草稿",
                "mcp": "MCP 外部 AI 工具接入",
                "group_cockpit": "多公司集团总览驾驶舱",
            }
            fname = labels.get(feature, feature)
            raise PermissionError(
                f"当前「{summary.get('plan_name', '当前套餐')}」暂未包含{fname}功能，请前往「系统设置 → 套餐与卡密」升级套餐后使用。"
            )

    @staticmethod
    def assert_can_create_ledger(actor: Optional[dict]) -> None:
        """校验租户未到期且当前授权账套数未达套餐上限（-1 表示不限）。"""
        if actor is None or not isinstance(actor, dict):
            return
        if str(actor.get("role") or "").strip() == ROLE_ADMIN:
            return
        EntitlementService.assert_write_allowed(actor, action_label="新增企业账套")
        summary = EntitlementService.get_entitlement_summary(actor)
        if summary.get("is_legacy_fallback"):
            return
        max_l = int(summary.get("max_ledgers", -1))
        used_l = int(summary.get("used_ledgers", 0))
        if max_l >= 0 and used_l >= max_l:
            raise PermissionError(
                f"当前「{summary.get('plan_name')}」最多支持 {max_l} 套账套（已使用 {used_l}/{max_l}），请前往「系统设置 → 套餐与卡密」输入升级卡密扩容。"
            )

    @staticmethod
    def assert_can_create_member(actor: Optional[dict], ledger_id: Optional[int] = None) -> None:
        """校验租户未到期且企业活跃团队成员数未达套餐上限（-1 表示不限）。"""
        if actor is None or not isinstance(actor, dict):
            return
        if str(actor.get("role") or "").strip() == ROLE_ADMIN:
            return
        EntitlementService.assert_write_allowed(actor, ledger_id=ledger_id, action_label="新增团队成员")
        summary = EntitlementService.get_entitlement_summary(actor, ledger_id=ledger_id)
        if summary.get("is_legacy_fallback"):
            return
        max_m = int(summary.get("max_members", -1))
        used_m = int(summary.get("used_members", 0))
        if max_m >= 0 and used_m >= max_m:
            raise PermissionError(
                f"当前「{summary.get('plan_name')}」最多支持 {max_m} 名企业成员（已使用 {used_m}/{max_m}），请前往「系统设置 → 套餐与卡密」升级套餐扩容。"
            )

    @staticmethod
    def consume_ocr_quota(
        actor: Optional[dict],
        ledger_id: Optional[int] = None,
        count: int = 1,
    ) -> dict:
        """原子扣减本月 OCR 识别额度（跨自然月自动清零；到期只读或月度额度耗尽时抛出友好 PermissionError）。"""
        step = max(1, int(count))
        if actor is None or not isinstance(actor, dict):
            return {"charged": False, "remaining": -1}
        if str(actor.get("role") or "").strip() == ROLE_ADMIN:
            return {"charged": False, "remaining": -1, "plan_code": "platform_admin"}

        async def _consume():
            """在串行写事务中核验有效期与月度 OCR 上限并原子递增已用次数。"""
            async with get_write_db() as session:
                row = await _find_entitlement_row_for_user(session, actor, ledger_id=ledger_id)
                if row is None:
                    return {"charged": False, "remaining": -1, "is_legacy_fallback": True}

                now = _now_dt()
                exp_dt = _parse_dt(row.expires_at)
                eff_status = str(row.status or "active").strip().lower()
                if exp_dt is not None and exp_dt <= now and eff_status != "suspended":
                    eff_status = "expired_readonly"
                if eff_status in ("expired_readonly", "suspended"):
                    raise PermissionError(
                        "当前企业套餐已到期（只读可导出模式），暂不支持继续消耗 OCR 识别次数，请前往「系统设置 → 套餐与卡密」激活续费。"
                    )

                cur_ym = _current_ym()
                used = int(row.ocr_used_count or 0) if str(row.ocr_used_month or "") == cur_ym else 0
                limit = int(row.max_ocr_per_month)
                if limit >= 0 and (used + step) > limit:
                    spec = PLAN_CATALOG.get(str(row.plan_code or "trial"), PLAN_CATALOG["trial"])
                    raise PermissionError(
                        f"本月 OCR 识别额度已用完（当前「{spec['name']}」已用 {used}/{limit} 次），请前往「系统设置 → 套餐与卡密」升级更高套餐获取更多或无限次 OCR 额度。"
                    )

                row.ocr_used_month = cur_ym
                row.ocr_used_count = used + step
                row.updated_at = _fmt_dt(now)
                await session.flush()
                rem = -1 if limit < 0 else max(0, limit - row.ocr_used_count)
                return {
                    "charged": True,
                    "ocr_used_month": cur_ym,
                    "ocr_used_count": int(row.ocr_used_count),
                    "max_ocr_per_month": limit,
                    "remaining": rem,
                }

        try:
            return run_async(_consume())
        except Exception as exc:
            if _is_missing_table_error(exc):
                return {"charged": False, "remaining": -1}
            raise

    # ── 管理员发卡密、作废、手动改套餐与台账查询（仅 admin） ──

    @staticmethod
    def generate_license_keys(
        actor: dict,
        plan_code: str,
        duration_days: int = 365,
        count: int = 1,
        max_ledgers: Optional[int] = None,
        max_members: Optional[int] = None,
        batch_note: str = "",
        valid_days: Optional[int] = None,
    ) -> list[dict]:
        """由超级管理员批量生成 HMAC-SHA256 激活卡密；库内仅存哈希，明文卡密仅在生成瞬间返回一次。"""
        _assert_admin(actor)
        clean_plan = str(plan_code or "").strip().lower()
        if clean_plan not in PLAN_CATALOG:
            raise ValueError(f"不支持的套餐类型: {plan_code}")
        cnt = int(count)
        if not (1 <= cnt <= 50):
            raise ValueError("单批生成卡密张数须介于 1 至 50 张之间")
        dur = int(duration_days)
        if clean_plan != "free" and not (1 <= dur <= 3650):
            raise ValueError("套餐有效期天数须介于 1 至 3650 天之间")
        if clean_plan == "free":
            dur = 0

        c_max_l = int(max_ledgers) if max_ledgers not in (None, "") else None
        c_max_m = int(max_members) if max_members not in (None, "") else None
        if c_max_l is not None and (c_max_l == 0 or c_max_l < -1 or c_max_l > 500):
            raise ValueError("自定义账套上限须为 -1（不限）或 1~500 之间的整数")
        if c_max_m is not None and (c_max_m == 0 or c_max_m < -1 or c_max_m > 5000):
            raise ValueError("自定义成员上限须为 -1（不限）或 1~5000 之间的整数")

        now = _now_dt()
        key_exp = _fmt_dt(now + timedelta(days=int(valid_days))) if valid_days not in (None, "", 0) else None
        note_clean = str(batch_note or "").strip()[:300]
        creator_id = int(actor.get("id") or 0) or None

        async def _create_batch():
            """在单写事务内原子生成并持久化整批哈希卡密记录。"""
            results: list[dict] = []
            async with get_write_db() as session:
                for _ in range(cnt):
                    plain, code_hash, prefix = _make_license_code(clean_plan)
                    row = LicenseKey(
                        code_hash=code_hash,
                        code_prefix=prefix,
                        plan_code=clean_plan,
                        duration_days=dur,
                        custom_max_ledgers=c_max_l,
                        custom_max_members=c_max_m,
                        status="unused",
                        created_by=creator_id,
                        expires_at=key_exp,
                        batch_note=note_clean,
                        created_at=_fmt_dt(now),
                    )
                    session.add(row)
                    await session.flush()
                    results.append({
                        "id": int(row.id),
                        "code": plain,  # 明文卡密仅此次生成接口返回，数据库永不存明文
                        "code_prefix": prefix,
                        "plan_code": clean_plan,
                        "plan_name": PLAN_CATALOG[clean_plan]["name"],
                        "duration_days": dur,
                        "custom_max_ledgers": c_max_l,
                        "custom_max_members": c_max_m,
                        "status": "unused",
                        "expires_at": key_exp,
                        "batch_note": note_clean,
                        "created_at": row.created_at,
                    })
            return results

        created = run_async(_create_batch())
        EntitlementService._safe_audit(
            actor,
            action="generate_license_keys",
            detail=f"批量生成 {cnt} 张「{PLAN_CATALOG[clean_plan]['name']}」卡密（{dur} 天，备注：{note_clean or '无'}）",
        )
        return created

    @staticmethod
    def list_license_keys(actor: dict, status: Optional[str] = None, limit: int = 200) -> list[dict]:
        """由超级管理员查询激活卡密台账（严格仅返回脱敏前缀与兑换状态，绝不回传哈希或明文）。"""
        _assert_admin(actor)
        lim = max(1, min(500, int(limit or 200)))
        st_filter = str(status or "").strip().lower() or None

        async def _list():
            """只读联表查询卡密台账及创建人/兑换人用户名。"""
            async with get_read_db() as session:
                stmt = select(LicenseKey).order_by(LicenseKey.id.desc()).limit(lim)
                if st_filter:
                    stmt = stmt.where(LicenseKey.status == st_filter)
                rows = (await session.execute(stmt)).scalars().all()
                uids = {
                    int(x)
                    for r in rows
                    for x in (r.created_by, r.redeemed_by)
                    if x is not None
                }
                uname_map: dict[int, str] = {}
                if uids:
                    u_rows = (
                        await session.execute(select(User.id, User.username).where(User.id.in_(uids)))
                    ).all()
                    uname_map = {int(u_id): str(uname) for u_id, uname in u_rows}
                out = []
                for r in rows:
                    p_spec = PLAN_CATALOG.get(str(r.plan_code or ""), {})
                    out.append({
                        "id": int(r.id),
                        "code_prefix": r.code_prefix,
                        "plan_code": r.plan_code,
                        "plan_name": p_spec.get("name", r.plan_code),
                        "duration_days": int(r.duration_days or 0),
                        "custom_max_ledgers": r.custom_max_ledgers,
                        "custom_max_members": r.custom_max_members,
                        "status": r.status,
                        "created_by": r.created_by,
                        "created_by_name": uname_map.get(int(r.created_by), "") if r.created_by else "",
                        "redeemed_by": r.redeemed_by,
                        "redeemed_by_name": uname_map.get(int(r.redeemed_by), "") if r.redeemed_by else "",
                        "redeemed_at": r.redeemed_at,
                        "expires_at": r.expires_at,
                        "batch_note": r.batch_note or "",
                        "created_at": r.created_at,
                    })
                return out

        return run_async(_list())

    @staticmethod
    def revoke_license_key(actor: dict, key_id: int) -> dict:
        """由超级管理员作废一张尚未兑换的激活卡密。"""
        _assert_admin(actor)
        kid = int(key_id)

        async def _revoke():
            """在写事务内以条件 CAS 将 unused 卡密标记为 revoked。"""
            async with get_write_db() as session:
                row = await session.get(LicenseKey, kid)
                if row is None:
                    raise FileNotFoundError(f"激活卡密 #{kid} 不存在")
                if row.status == "redeemed":
                    raise ValueError("该卡密已被兑换使用，无法作废")
                if row.status == "revoked":
                    return {"id": kid, "code_prefix": row.code_prefix, "status": "revoked"}
                res = await session.execute(
                    update(LicenseKey)
                    .where(LicenseKey.id == kid, LicenseKey.status == "unused")
                    .values(status="revoked")
                )
                if int(getattr(res, "rowcount", 0) or 0) != 1:
                    raise ValueError("该卡密状态已变更，无法作废")
                return {"id": kid, "code_prefix": row.code_prefix, "status": "revoked"}

        out = run_async(_revoke())
        EntitlementService._safe_audit(
            actor,
            action="revoke_license_key",
            detail=f"作废激活卡密 #{kid}（{out['code_prefix']}）",
        )
        return out

    @staticmethod
    def admin_assign_plan(
        actor: dict,
        owner_user_id: int,
        plan_code: str,
        duration_days: Optional[int] = None,
        *,
        status: str = "active",
        max_ledgers: Optional[int] = None,
        max_members: Optional[int] = None,
        max_ocr_per_month: Optional[int] = None,
        note: str = "",
    ) -> dict:
        """由超级管理员手动为指定企业主账号分配/升级/延期/停用套餐权益并记录审计日志。"""
        _assert_admin(actor)
        uid = int(owner_user_id)
        clean_plan = str(plan_code or "").strip().lower()
        if clean_plan not in PLAN_CATALOG:
            raise ValueError(f"不支持的套餐编码: {plan_code}")
        clean_status = str(status or "active").strip().lower()
        if clean_status not in ("active", "expired_readonly", "suspended"):
            raise ValueError(f"不支持的权益状态: {status}")

        spec = PLAN_CATALOG[clean_plan]
        eff_max_l = int(max_ledgers) if max_ledgers not in (None, "") else int(spec["max_ledgers"])
        eff_max_m = int(max_members) if max_members not in (None, "") else int(spec["max_members"])
        eff_max_ocr = int(max_ocr_per_month) if max_ocr_per_month not in (None, "") else int(spec["max_ocr_per_month"])

        async def _assign():
            """在写事务内幂等创建或更新指定用户的套餐权益记录。"""
            async with get_write_db() as session:
                target_u = await session.get(User, uid)
                if target_u is None:
                    raise FileNotFoundError(f"目标用户 #{uid} 不存在")

                now = _now_dt()
                if duration_days is not None:
                    dur = int(duration_days)
                    if dur == 0:
                        exp_str = None
                    elif dur < 0:
                        exp_str = _fmt_dt(now + timedelta(days=dur))
                    else:
                        exp_str = _fmt_dt(now + timedelta(days=dur))
                else:
                    def_days = int(spec["default_days"])
                    exp_str = _fmt_dt(now + timedelta(days=def_days)) if def_days > 0 else None

                row = (
                    await session.execute(
                        select(TenantEntitlement).where(TenantEntitlement.owner_user_id == uid)
                    )
                ).scalar_one_or_none()
                if row is None:
                    row = TenantEntitlement(
                        owner_user_id=uid,
                        ocr_used_month=_current_ym(),
                        ocr_used_count=0,
                        created_at=_fmt_dt(now),
                    )
                    session.add(row)

                row.plan_code = clean_plan
                row.status = clean_status
                row.expires_at = exp_str
                row.max_ledgers = eff_max_l
                row.max_members = eff_max_m
                row.max_ocr_per_month = eff_max_ocr
                row.allow_portal = 1 if spec["allow_portal"] else 0
                row.allow_ai_write = 1 if spec["allow_ai_write"] else 0
                row.allow_mcp = 1 if spec["allow_mcp"] else 0
                row.allow_group_cockpit = 1 if spec["allow_group_cockpit"] else 0
                row.note = str(note or f"管理员调整为 {spec['name']}").strip()[:500]
                row.updated_at = _fmt_dt(now)
                await session.flush()

                used_l, used_m = await _count_owner_usage_in_session(session, uid)
                return _row_to_summary(row, used_l, used_m), str(target_u.username)

        summary, target_uname = run_async(_assign())
        invalidate_all_cache()
        EntitlementService._safe_audit(
            actor,
            action="admin_assign_plan",
            detail=f"调整租户 {target_uname}(#{uid}) 套餐为 {spec['name']}（状态={clean_status}，到期={summary.get('expires_at') or '永久'}）",
        )
        return summary

    @staticmethod
    def list_tenant_entitlements(actor: dict, limit: int = 200) -> list[dict]:
        """由超级管理员查询全平台企业租户套餐权益总览表（包含尚未建权益行的企业主账号）。"""
        _assert_admin(actor)
        lim = max(1, min(500, int(limit or 200)))

        async def _list():
            """只读聚合所有内部企业主账号及其套餐权益与实时用量。"""
            async with get_read_db() as session:
                ents = (
                    await session.execute(select(TenantEntitlement).order_by(TenantEntitlement.id.desc()).limit(lim))
                ).scalars().all()
                ent_map = {int(e.owner_user_id): e for e in ents}

                users = (
                    await session.execute(
                        select(User)
                        .where(User.role.notin_([ROLE_ADMIN, ROLE_CLIENT_PORTAL]))
                        .order_by(User.id.desc())
                        .limit(lim)
                    )
                ).scalars().all()

                out = []
                for u in users:
                    uid = int(u.id)
                    ent = ent_map.get(uid)
                    used_l, used_m = await _count_owner_usage_in_session(session, uid)
                    if ent is not None:
                        s = _row_to_summary(ent, used_l, used_m)
                    else:
                        if str(u.role or "") not in (ROLE_BOSS, ROLE_TENANT_ADMIN, ROLE_FINANCE_MANAGER):
                            continue
                        s = _build_exempt_summary(
                            owner_user_id=uid,
                            is_admin_exempt=False,
                            is_legacy_fallback=True,
                            used_ledgers=used_l,
                            used_members=used_m,
                        )
                    out.append({
                        **s,
                        "username": u.username,
                        "display_name": u.display_name or u.username,
                        "role": u.role,
                        "role_label": AuthService.get_role_label(u.role),
                        "is_active": int(u.is_active or 0),
                    })
                return out

        return run_async(_list())

    # ── 老板/企业主自助兑换激活卡密（原子防并发双兑重放） ──

    @staticmethod
    def redeem_license_key(actor: dict, raw_key: str) -> dict:
        """自助输入卡密激活或续费升级套餐（仅老板/全能企业主/财务主管/管理员，原子单次核销防并发重放）。"""
        if not actor or not isinstance(actor, dict):
            raise PermissionError("请先登录系统后再激活卡密")
        actor_role = str(actor.get("role") or "").strip()
        if actor_role not in _REDEEM_ALLOWED_ROLES:
            raise PermissionError("仅企业老板、全能企业主或财务主管可激活套餐卡密")

        normalized = _verify_license_format_and_mac(raw_key)
        code_hash = _hash_license_key(normalized)
        actor_uid = int(actor.get("id") or 0)
        if actor_uid <= 0:
            raise PermissionError("当前登录身份无效，请重新登录")

        async def _redeem():
            """在串行写事务内以 CAS 原子核销未使用卡密并叠加/升级租户权益。"""
            async with get_write_db() as session:
                key_row = (
                    await session.execute(select(LicenseKey).where(LicenseKey.code_hash == code_hash))
                ).scalar_one_or_none()
                if key_row is None:
                    raise ValueError("激活卡密不存在，请检查是否输入有误")
                if key_row.status == "revoked":
                    raise ValueError("该激活卡密已被管理员作废，请联系客服更换")
                if key_row.status != "unused":
                    raise ValueError("该激活卡密已被兑换使用，不可重复激活")

                now = _now_dt()
                key_exp = _parse_dt(key_row.expires_at)
                if key_exp is not None and key_exp <= now:
                    raise ValueError("该激活卡密已超过最晚可兑换期限")

                # 条件 CAS 原子抢占核销，彻底防止多线程并发双兑重放
                upd_res = await session.execute(
                    update(LicenseKey)
                    .where(LicenseKey.id == key_row.id, LicenseKey.status == "unused")
                    .values(
                        status="redeemed",
                        redeemed_by=actor_uid,
                        redeemed_at=_fmt_dt(now),
                    )
                )
                if int(getattr(upd_res, "rowcount", 0) or 0) != 1:
                    raise ValueError("该激活卡密已被兑换使用，不可重复激活")

                # 定位归属企业主权益行（团队财务主管代老板激活时优先续费所属企业主）
                ent = await _find_entitlement_row_for_user(session, actor)
                if ent is None:
                    owner_uid = actor_uid
                    ent = TenantEntitlement(
                        owner_user_id=owner_uid,
                        ocr_used_month=_current_ym(),
                        ocr_used_count=0,
                        created_at=_fmt_dt(now),
                    )
                    session.add(ent)
                else:
                    owner_uid = int(ent.owner_user_id)

                target_plan = str(key_row.plan_code or "pro").strip().lower()
                spec = PLAN_CATALOG.get(target_plan, PLAN_CATALOG["pro"])
                dur_days = int(key_row.duration_days or 0)

                # 同档未过期续费自动叠加剩余天数；从体验/免费/已到期升级则从当前起算新周期
                prev_exp = _parse_dt(ent.expires_at)
                prev_plan = str(ent.plan_code or "").strip().lower()
                if target_plan == "free" or dur_days <= 0:
                    new_exp = None
                elif prev_exp is not None and prev_exp > now and prev_plan == target_plan:
                    new_exp = prev_exp + timedelta(days=dur_days)
                else:
                    new_exp = now + timedelta(days=dur_days)

                eff_max_l = (
                    int(key_row.custom_max_ledgers)
                    if key_row.custom_max_ledgers is not None
                    else int(spec["max_ledgers"])
                )
                eff_max_m = (
                    int(key_row.custom_max_members)
                    if key_row.custom_max_members is not None
                    else int(spec["max_members"])
                )

                ent.plan_code = target_plan
                ent.status = "active"
                ent.expires_at = _fmt_dt(new_exp)
                ent.max_ledgers = eff_max_l
                ent.max_members = eff_max_m
                ent.max_ocr_per_month = int(spec["max_ocr_per_month"])
                ent.allow_portal = 1 if spec["allow_portal"] else 0
                ent.allow_ai_write = 1 if spec["allow_ai_write"] else 0
                ent.allow_mcp = 1 if spec["allow_mcp"] else 0
                ent.allow_group_cockpit = 1 if spec["allow_group_cockpit"] else 0
                ent.note = f"卡密 {key_row.code_prefix} 激活 {spec['name']}（{dur_days}天）"
                ent.updated_at = _fmt_dt(now)
                await session.flush()

                used_l, used_m = await _count_owner_usage_in_session(session, owner_uid)
                summary = _row_to_summary(ent, used_l, used_m)
                return {
                    "entitlement": summary,
                    "redeemed_plan_code": target_plan,
                    "redeemed_plan_name": spec["name"],
                    "redeemed_duration_days": dur_days,
                    "code_prefix": key_row.code_prefix,
                    "message": f"激活成功！已开通「{spec['name']}」（有效期至 {summary.get('expires_at') or '永久'}）",
                }

        res = run_async(_redeem())
        invalidate_all_cache()
        EntitlementService._safe_audit(
            actor,
            action="redeem_license_key",
            detail=f"兑换卡密 {res['code_prefix']}，升级/续费为 {res['redeemed_plan_name']}（{res['redeemed_duration_days']}天）",
        )
        return res

    @staticmethod
    def _safe_audit(actor: dict, *, action: str, detail: str) -> None:
        """安全写入套餐发卡/兑换/改配审计日志，记录失败不影响主流程。"""
        try:
            lids = AuthService.get_authorized_ledger_ids(actor)
            audit_lid = lids[0] if lids else actor.get("ledger_id")
            if not audit_lid:
                from app.services.ledger_service import LedgerService
                all_l = LedgerService.get_all() or []
                if all_l:
                    audit_lid = all_l[0].get("id")
            if audit_lid:
                AuthService.log_audit(
                    int(audit_lid),
                    action=action,
                    module="billing",
                    detail=detail,
                    user_id=actor.get("id"),
                    operator_name=actor.get("username"),
                    target_table="tenant_entitlements",
                )
        except Exception:
            pass
