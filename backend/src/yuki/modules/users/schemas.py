from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Self
from urllib.parse import urlparse
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field, field_validator, model_validator

from yuki.common.schemas import BaseSchema
from yuki.core.security import AccountType, Role
from yuki.modules.users.constants import (
    AVATAR_URL_MAX_LENGTH,
    DISPLAY_NAME_MAX_LENGTH,
    EMAIL_MAX_LENGTH,
    UserStatus,
)

if TYPE_CHECKING:
    from yuki.modules.users.models import UserAccount


class UserProfileResponse(BaseSchema):
    """当前用户基础资料响应"""

    id: UUID
    username: str
    display_name: str
    email: str | None
    avatar_url: str | None
    account_type: AccountType
    role: Role
    status: UserStatus
    has_password: bool
    last_login_at: datetime | None
    created_at: datetime

    @classmethod
    def from_account(cls, account: UserAccount) -> Self:
        return cls(
            id=account.id,
            username=account.username,
            display_name=account.display_name,
            email=account.email,
            avatar_url=account.avatar_url,
            account_type=AccountType(account.account_type),
            role=Role(account.role),
            status=UserStatus(account.status),
            has_password=account.password_hash is not None,
            last_login_at=account.last_login_at,
            created_at=account.created_at,
        )


class UpdateProfileRequest(BaseModel):
    """更新当前用户资料请求(PATCH 语义, 仅更新显式传入的字段)"""

    display_name: str | None = Field(
        default=None,
        min_length=1,
        max_length=DISPLAY_NAME_MAX_LENGTH,
        description="展示名称",
    )
    email: EmailStr | None = Field(
        default=None,
        max_length=EMAIL_MAX_LENGTH,
        description="联系邮箱(传 null 可清空)",
    )
    avatar_url: str | None = Field(
        default=None,
        max_length=AVATAR_URL_MAX_LENGTH,
        description="头像链接(仅允许 http/https, 传 null 可清空)",
    )

    @field_validator("display_name")
    @classmethod
    def _validate_display_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("展示名称不能为空白字符")
        return cleaned

    @field_validator("avatar_url")
    @classmethod
    def _validate_avatar_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        parsed = urlparse(cleaned)
        if not cleaned or parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
            raise ValueError("头像地址必须为合法的 http 或 https URL")
        return cleaned

    @model_validator(mode="after")
    def _reject_null_display_name(self) -> Self:
        if "display_name" in self.model_fields_set and self.display_name is None:
            raise ValueError("展示名称不能为空")
        return self
