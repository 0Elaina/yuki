from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field, field_validator

from yuki.common.schemas import BaseSchema
from yuki.core.security import AuthTransport
from yuki.modules.auth.constants import (
    EMAIL_CODE_LENGTH,
    EMAIL_CODE_PATTERN,
    PASSWORD_MAX_LENGTH,
    PASSWORD_MIN_LENGTH,
    PASSWORD_PATTERN,
    EmailCodePurpose,
)
from yuki.modules.users.constants import DISPLAY_NAME_MAX_LENGTH, EMAIL_MAX_LENGTH
from yuki.modules.users.schemas import UserProfileResponse


class SendEmailCodeRequest(BaseModel):
    """公开场景发送邮箱验证码请求(仅限注册与找回密码)"""

    email: EmailStr = Field(max_length=EMAIL_MAX_LENGTH, description="目标邮箱地址")
    purpose: Literal[EmailCodePurpose.REGISTER, EmailCodePurpose.RESET_PASSWORD] = Field(
        description="验证码用途(register 或 reset_password)"
    )


class RegisterRequest(BaseModel):
    """邮箱验证码注册请求(用户名由后端自动生成)"""

    email: EmailStr = Field(
        max_length=EMAIL_MAX_LENGTH,
        description="注册邮箱",
    )
    code: str = Field(
        min_length=EMAIL_CODE_LENGTH,
        max_length=EMAIL_CODE_LENGTH,
        pattern=EMAIL_CODE_PATTERN,
        description="6 位数字邮箱验证码",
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
        description="展示名称(省略时默认取邮箱前缀)",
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
    """邮箱或用户名密码登录请求"""

    identifier: str = Field(
        min_length=1,
        max_length=EMAIL_MAX_LENGTH,
        description="登录邮箱或用户名(忽略大小写匹配)",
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

    @field_validator("identifier")
    @classmethod
    def _strip_identifier(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("登录账号不能为空")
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


class ResetPasswordRequest(BaseModel):
    """通过邮箱验证码自助重置密码请求"""

    email: EmailStr = Field(max_length=EMAIL_MAX_LENGTH, description="账号绑定邮箱")
    code: str = Field(
        min_length=EMAIL_CODE_LENGTH,
        max_length=EMAIL_CODE_LENGTH,
        pattern=EMAIL_CODE_PATTERN,
        description="6 位数字邮箱验证码",
    )
    new_password: str = Field(
        min_length=PASSWORD_MIN_LENGTH,
        max_length=PASSWORD_MAX_LENGTH,
        pattern=PASSWORD_PATTERN,
        description="新密码(8-128 位, 仅英文字母、数字与常见半角符号)",
    )


class SendChangeEmailCodeRequest(BaseModel):
    """已登录用户发送绑定/换绑邮箱验证码请求"""

    new_email: EmailStr = Field(max_length=EMAIL_MAX_LENGTH, description="待绑定或更换的新邮箱")


class ChangeEmailRequest(BaseModel):
    """已登录用户确认绑定/换绑邮箱请求"""

    new_email: EmailStr = Field(max_length=EMAIL_MAX_LENGTH, description="待绑定或更换的新邮箱")
    code: str = Field(
        min_length=EMAIL_CODE_LENGTH,
        max_length=EMAIL_CODE_LENGTH,
        pattern=EMAIL_CODE_PATTERN,
        description="6 位数字邮箱验证码",
    )
    current_password: str | None = Field(
        default=None,
        min_length=1,
        max_length=PASSWORD_MAX_LENGTH,
        description="当前密码(已设置密码的账号必填)",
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
