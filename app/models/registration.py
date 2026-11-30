"""用户注册、邀请码与短信验证码数据模型（支持 SaaS 企业公开注册 + 客户门户邀请码/审批注册）"""
from sqlalchemy import Column, ForeignKey, Index, Integer, Text

from .base import Base
from .mixins import CreatedAtMixin


class SmsVerificationCode(Base, CreatedAtMixin):
    """短信验证码留痕表（仅存 SHA-256 哈希，支持 60s 冷却与最多 5 次试错保护）"""
    __tablename__ = "sms_verification_codes"

    id = Column(Integer, primary_key=True, autoincrement=True)
    phone = Column(Text, nullable=False)
    purpose = Column(Text, nullable=False)        # saas_register / portal_invite / portal_apply
    code_hash = Column(Text, nullable=False)
    expires_at = Column(Integer, nullable=False)  # Unix timestamp
    used_at = Column(Text, nullable=True)
    attempts = Column(Integer, default=0)
    client_ip = Column(Text, default="")

    __table_args__ = (
        Index("idx_sms_phone_purpose", "phone", "purpose"),
        Index("idx_sms_exp", "expires_at"),
    )


class PortalInvite(Base, CreatedAtMixin):
    """客户门户限时邀请码（预绑定 ledger_id + counterparty_id，客户自助设密激活）"""
    __tablename__ = "portal_invites"

    id = Column(Integer, primary_key=True, autoincrement=True)
    ledger_id = Column(Integer, ForeignKey("ledgers.id", ondelete="CASCADE"), nullable=False)
    counterparty_id = Column(Integer, ForeignKey("counterparties.id", ondelete="SET NULL"), nullable=True)
    invite_code = Column(Text, nullable=False)
    max_uses = Column(Integer, default=1)
    used_count = Column(Integer, default=0)
    expires_at = Column(Text, nullable=False)     # YYYY-MM-DD HH:MM:SS
    status = Column(Text, default="active")       # active / used / revoked
    note = Column(Text, default="")
    created_by = Column(Integer, nullable=True)

    __table_args__ = (
        Index("idx_portal_invite_code", "invite_code", unique=True),
        Index("idx_portal_invite_ledger", "ledger_id"),
    )


class PortalRegistrationRequest(Base, CreatedAtMixin):
    """外部客户自主提交的门户开通申请（待专属会计审核并绑定往来后才激活登录）"""
    __tablename__ = "portal_registration_requests"

    id = Column(Integer, primary_key=True, autoincrement=True)
    ledger_id = Column(Integer, ForeignKey("ledgers.id", ondelete="CASCADE"), nullable=True)
    company_name = Column(Text, nullable=False)
    tax_no = Column(Text, default="")
    contact_name = Column(Text, default="")
    phone = Column(Text, nullable=False)
    desired_username = Column(Text, nullable=False)
    password_hash = Column(Text, nullable=False)  # bcrypt 密文，绝不存明文
    status = Column(Text, default="pending")      # pending / approved / rejected
    bound_counterparty_id = Column(Integer, nullable=True)
    created_user_id = Column(Integer, nullable=True)
    review_note = Column(Text, default="")
    reviewed_by = Column(Integer, nullable=True)
    reviewed_at = Column(Text, nullable=True)

    __table_args__ = (
        Index("idx_portal_reg_ledger_status", "ledger_id", "status"),
        Index("idx_portal_reg_username", "desired_username"),
    )
