from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field, field_validator

from yuki.common.schemas import BaseSchema
from yuki.core.security import AuthTransport
from yuki.modules.auth.constants import (
    PASSWORD_MAX_LENGTH,
    PASSWORD_MIN_LENGTH,
    PASSWORD_PATTERN,
)
from yuki.modules.users.constants import (
    DISPLAY_NAME_MAX_LENGTH,
    EMAIL_MAX_LENGTH,
    USERNAME_MAX_LENGTH,
    USERNAME_MIN_LENGTH,
    USERNAME_PATTERN,
)
from yuki.modules.users.schemas import UserProfileResponse


class RegisterRequest(BaseModel):
    """用户名密码注册请求"""

    username: str = Field(
        min_length=USERNAME_MIN_LENGTH,
        max_length=USERNAME_MAX_LENGTH,
        pattern=USERNAME_PATTERN,
        description="登录用户名(3-32 位, 仅英文字母、数字与常见半角符号)",
    )
    password: str = Field(
        min_length=PASSWORD_MIN_LENGTH,
        max_length=PASSWORD_MAX_LENGTH,
        pattern=PASSWORD_PATTERN,
        description="登录密码(8-128 位, 仅英文字母、数字与常见半角符号)",
    )
    display_name: str | None = Field(
        default=None,
        min_length=1,
        max_length=DISPLAY_NAME_MAX_LENGTH,
        description="展示名称(省略时默认与用户名相同)",
    )
    email: EmailStr | None = Field(
        default=None,
        max_length=EMAIL_MAX_LENGTH,
        description="可选联系邮箱",
    )
    token_transport: AuthTransport = Field(
        default=AuthTransport.BODY,
        description="刷新令牌载体(cookie 或 body)",
    )

    @field_validator("display_name")
    @classmethod
    def _clean_display_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("展示名称不能为空白字符")
        return cleaned


class LoginRequest(BaseModel):
    """用户名密码登录请求"""

    username: str = Field(
        min_length=1,
        max_length=64,
        description="登录用户名(忽略大小写匹配)",
    )
    password: str = Field(
        min_length=1,
        max_length=PASSWORD_MAX_LENGTH,
        description="登录密码",
    )
    token_transport: AuthTransport = Field(
        default=AuthTransport.BODY,
        description="刷新令牌载体(cookie 或 body)",
    )

    @field_validator("username")
    @classmethod
    def _strip_username(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("用户名不能为空")
        return cleaned


class RefreshRequest(BaseModel):
    """刷新令牌请求"""

    token_transport: AuthTransport = Field(
        default=AuthTransport.BODY,
        description="刷新令牌载体(cookie 模式读 HttpOnly Cookie, body 模式读 refresh_token 字段)",
    )
    refresh_token: str | None = Field(
        default=None,
        min_length=1,
        description="刷新令牌(仅 body 模式使用)",
    )


class ChangePasswordRequest(BaseModel):
    """修改密码或纯 OAuth 账号首次设置密码请求"""

    current_password: str | None = Field(
        default=None,
        min_length=1,
        max_length=PASSWORD_MAX_LENGTH,
        description="当前密码(已有密码的账号必填)",
    )
    new_password: str = Field(
        min_length=PASSWORD_MIN_LENGTH,
        max_length=PASSWORD_MAX_LENGTH,
        pattern=PASSWORD_PATTERN,
        description="新密码(8-128 位, 仅英文字母、数字与常见半角符号)",
    )


class AuthTokenResponse(BaseModel):
    """登录、注册与刷新统一令牌响应"""

    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    token_transport: AuthTransport
    refresh_token: str | None = None
    user: UserProfileResponse


class SessionItemResponse(BaseSchema):
    """当前用户的活动会话条目"""

    id: UUID
    token_transport: AuthTransport
    ip_address: str | None
    user_agent: str | None
    is_current: bool
    created_at: datetime
    last_refreshed_at: datetime | None
    expires_at: datetime
