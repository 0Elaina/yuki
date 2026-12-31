from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import DateTime, Index, String, func, text
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column
from uuid_utils import uuid7

from yuki.core.database import Base
from yuki.core.security import AccountType, Role
from yuki.modules.users.constants import (
    UQ_USER_ACCOUNTS_LOWER_EMAIL,
    UQ_USER_ACCOUNTS_LOWER_USERNAME,
    UserStatus,
)


class UserAccount(Base):
    """用户主账号表"""

    __tablename__ = "user_accounts"
    __table_args__ = (
        Index(UQ_USER_ACCOUNTS_LOWER_USERNAME, text("lower(username)"), unique=True),
        Index(
            UQ_USER_ACCOUNTS_LOWER_EMAIL,
            text("lower(email)"),
            unique=True,
            postgresql_where=text("email IS NOT NULL"),
        ),
        Index("ix_user_accounts_status", "status"),
        {"comment": "用户主账号表"},
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=lambda: UUID(bytes=uuid7().bytes),
        comment="主账号 ID",
    )
    username: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        comment="登录用户名",
    )
    display_name: Mapped[str] = mapped_column(
        String(128),
        nullable=False,
        comment="展示名称",
    )
    email: Mapped[str | None] = mapped_column(
        String(320),
        nullable=True,
        comment="登录邮箱",
    )
    email_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment="邮箱验证时间",
    )
    avatar_url: Mapped[str | None] = mapped_column(
        String(512),
        nullable=True,
        comment="头像地址",
    )
    password_hash: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
        comment="密码哈希",
    )
    account_type: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=AccountType.USER.value,
        comment="账号类型",
    )
    role: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=Role.USER.value,
        comment="互斥单角色",
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=UserStatus.ACTIVE.value,
        comment="账号状态",
    )
    last_login_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment="最近登录时间",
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
