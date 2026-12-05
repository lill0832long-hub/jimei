"""用户注册、限时邀请码与短信验证码表迁移

Revision ID: 0002_user_registration_and_sms
Revises: 0001_customer_backend_p1_p2
Create Date: 2026-11-30
"""
from sqlalchemy import inspect, text

revision = "0002_user_registration_and_sms"
down_revision = "0001_customer_backend_p1_p2"
branch_labels = None
depends_on = None


def upgrade(bind=None) -> dict:
    """幂等创建用户注册申请、门户邀请码与短信验证码数据表。"""
    import app.models  # noqa: F401
    from app.models.base import Base

    if bind is None:
        from alembic import op
        bind = op.get_bind()

    Base.metadata.create_all(bind=bind, checkfirst=True)
    return {"revision": revision, "added_columns": []}


def downgrade(bind=None) -> dict:
    """回滚并删除本版本新增的注册申请、邀请码与短信验证码数据表。"""
    if bind is None:
        from alembic import op
        bind = op.get_bind()

    insp = inspect(bind)
    existing = set(insp.get_table_names())
    dropped = []
    for tbl in ("portal_registration_requests", "portal_invites", "sms_verification_codes"):
        if tbl in existing:
            bind.execute(text(f"DROP TABLE IF EXISTS {tbl}"))
            dropped.append(tbl)
    return {"revision": revision, "dropped_tables": dropped}
