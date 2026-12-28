from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, Index, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column
from uuid_utils import uuid7

from yuki.core.database import Base


class UserIdentity(Base):
    """第三方 OAuth 身份绑定表"""

    __tablename__ = "user_identities"
    __table_args__ = (
        UniqueConstraint("provider", "provider_user_id", name="uq_user_identities_provider_uid"),
        UniqueConstraint("user_id", "provider", name="uq_user_identities_user_provider"),
        Index("ix_user_identities_user_id", "user_id"),
        {"comment": "第三方 OAuth 身份绑定表"},
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=lambda: UUID(bytes=uuid7().bytes),
        comment="身份绑定 ID",
    )
    user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("user_accounts.id", ondelete="CASCADE"),
        nullable=False,
        comment="关联主账号 ID",
    )
    provider: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        comment="第三方身份提供方",
    )
    provider_user_id: Mapped[str] = mapped_column(
        String(128),
        nullable=False,
        comment="第三方平台用户唯一标识",
    )
    provider_email: Mapped[str | None] = mapped_column(
        String(320),
        nullable=True,
        comment="第三方平台返回邮箱",
    )
    provider_username: Mapped[str | None] = mapped_column(
        String(128),
        nullable=True,
        comment="第三方平台用户名",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
        comment="创建时间",
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        server_default=func.now(),
        comment="更新时间",
    )


class AuthSession(Base):
    """认证会话表(仅存当前有效刷新令牌 jti, 不存令牌原文)"""

    __tablename__ = "auth_sessions"
    __table_args__ = (
        Index("uq_auth_sessions_refresh_jti", "refresh_jti", unique=True),
        Index("ix_auth_sessions_user_active", "user_id", "revoked_at", "expires_at"),
        Index("ix_auth_sessions_expires_at", "expires_at"),
        {"comment": "认证会话表"},
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=lambda: UUID(bytes=uuid7().bytes),
        comment="会话 ID",
    )
    user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("user_accounts.id", ondelete="CASCADE"),
        nullable=False,
        comment="关联主账号 ID",
    )
    refresh_jti: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        nullable=False,
        comment="当前有效刷新令牌 JTI",
    )
    token_transport: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        comment="刷新令牌传输方式",
    )
    ip_address: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
        comment="登录客户端 IP",
    )
    user_agent: Mapped[str | None] = mapped_column(
        String(512),
        nullable=True,
        comment="登录客户端 User-Agent",
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        comment="会话过期时间",
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment="会话撤销时间",
    )
    last_refreshed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment="最近刷新时间",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
        comment="创建时间",
    )
