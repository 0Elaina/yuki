"""新增用户邮箱验证时间字段与部分唯一索引

Revision ID: 0002_add_email_verification
Revises: 0001_init_auth_and_users
Create Date: 2026-12-30 16:45:00.000000+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_add_email_verification"
down_revision: str | Sequence[str] | None = "0001_init_auth_and_users"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "user_accounts",
        sa.Column(
            "email_verified_at",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="邮箱验证时间",
        ),
    )
    op.alter_column("user_accounts", "email", comment="登录邮箱")
    op.create_index(
        "uq_user_accounts_lower_email",
        "user_accounts",
        [sa.text("lower(email)")],
        unique=True,
        postgresql_where=sa.text("email IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_user_accounts_lower_email", table_name="user_accounts")
    op.alter_column("user_accounts", "email", comment="联系邮箱")
    op.drop_column("user_accounts", "email_verified_at")
