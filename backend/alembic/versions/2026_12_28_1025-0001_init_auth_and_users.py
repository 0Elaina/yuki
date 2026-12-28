"""初始化用户账号、第三方身份与认证会话表

Revision ID: 0001_init_auth_and_users
Revises:
Create Date: 2026-12-28 10:25:00.000000+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001_init_auth_and_users"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "user_accounts",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False, comment="主账号 ID"),
        sa.Column("username", sa.String(length=64), nullable=False, comment="登录用户名"),
        sa.Column("display_name", sa.String(length=128), nullable=False, comment="展示名称"),
        sa.Column("email", sa.String(length=320), nullable=True, comment="联系邮箱"),
        sa.Column("avatar_url", sa.String(length=512), nullable=True, comment="头像地址"),
        sa.Column("password_hash", sa.String(length=255), nullable=True, comment="密码哈希"),
        sa.Column("account_type", sa.String(length=32), nullable=False, comment="账号类型"),
        sa.Column("role", sa.String(length=32), nullable=False, comment="互斥单角色"),
        sa.Column("status", sa.String(length=32), nullable=False, comment="账号状态"),
        sa.Column(
            "last_login_at",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="最近登录时间",
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="更新时间",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_accounts")),
        comment="用户主账号表",
    )
    op.create_index(
        "uq_user_accounts_lower_username",
        "user_accounts",
        [sa.text("lower(username)")],
        unique=True,
    )
    op.create_index("ix_user_accounts_status", "user_accounts", ["status"], unique=False)

    op.create_table(
        "user_identities",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False, comment="身份绑定 ID"),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            nullable=False,
            comment="关联主账号 ID",
        ),
        sa.Column("provider", sa.String(length=32), nullable=False, comment="第三方身份提供方"),
        sa.Column(
            "provider_user_id",
            sa.String(length=128),
            nullable=False,
            comment="第三方平台用户唯一标识",
        ),
        sa.Column(
            "provider_email",
            sa.String(length=320),
            nullable=True,
            comment="第三方平台返回邮箱",
        ),
        sa.Column(
            "provider_username",
            sa.String(length=128),
            nullable=True,
            comment="第三方平台用户名",
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="更新时间",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["user_accounts.id"],
            name=op.f("fk_user_identities_user_id_user_accounts"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_identities")),
        sa.UniqueConstraint("provider", "provider_user_id", name="uq_user_identities_provider_uid"),
        sa.UniqueConstraint("user_id", "provider", name="uq_user_identities_user_provider"),
        comment="第三方 OAuth 身份绑定表",
    )
    op.create_index("ix_user_identities_user_id", "user_identities", ["user_id"], unique=False)

    op.create_table(
        "auth_sessions",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False, comment="会话 ID"),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            nullable=False,
            comment="关联主账号 ID",
        ),
        sa.Column(
            "refresh_jti",
            postgresql.UUID(as_uuid=True),
            nullable=False,
            comment="当前有效刷新令牌 JTI",
        ),
        sa.Column(
            "token_transport",
            sa.String(length=16),
            nullable=False,
            comment="刷新令牌传输方式",
        ),
        sa.Column("ip_address", sa.String(length=64), nullable=True, comment="登录客户端 IP"),
        sa.Column(
            "user_agent",
            sa.String(length=512),
            nullable=True,
            comment="登录客户端 User-Agent",
        ),
        sa.Column(
            "expires_at",
            sa.DateTime(timezone=True),
            nullable=False,
            comment="会话过期时间",
        ),
        sa.Column(
            "revoked_at",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="会话撤销时间",
        ),
        sa.Column(
            "last_refreshed_at",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="最近刷新时间",
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
            comment="创建时间",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["user_accounts.id"],
            name=op.f("fk_auth_sessions_user_id_user_accounts"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_auth_sessions")),
        comment="认证会话表",
    )
    op.create_index("uq_auth_sessions_refresh_jti", "auth_sessions", ["refresh_jti"], unique=True)
    op.create_index(
        "ix_auth_sessions_user_active",
        "auth_sessions",
        ["user_id", "revoked_at", "expires_at"],
        unique=False,
    )
    op.create_index("ix_auth_sessions_expires_at", "auth_sessions", ["expires_at"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_auth_sessions_expires_at", table_name="auth_sessions")
    op.drop_index("ix_auth_sessions_user_active", table_name="auth_sessions")
    op.drop_index("uq_auth_sessions_refresh_jti", table_name="auth_sessions")
    op.drop_table("auth_sessions")

    op.drop_index("ix_user_identities_user_id", table_name="user_identities")
    op.drop_table("user_identities")

    op.drop_index("ix_user_accounts_status", table_name="user_accounts")
    op.drop_index("uq_user_accounts_lower_username", table_name="user_accounts")
    op.drop_table("user_accounts")
