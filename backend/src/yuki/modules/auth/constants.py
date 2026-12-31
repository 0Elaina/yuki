from enum import StrEnum
from http import HTTPStatus

from yuki.common.codes import ApiCode

PASSWORD_MIN_LENGTH = 8
PASSWORD_MAX_LENGTH = 128

# 密码仅允许英文字母、数字与常见半角可见符号(ASCII 0x21-0x7E, 不含空白)
PASSWORD_PATTERN = r"^[\x21-\x7e]+$"

EMAIL_CODE_LENGTH = 6
EMAIL_CODE_PATTERN = r"^\d{6}$"

REFRESH_COOKIE_PATH = "/api/v1/auth"
USER_AGENT_MAX_LENGTH = 512
IP_ADDRESS_MAX_LENGTH = 64


class EmailCodePurpose(StrEnum):
    """邮箱验证码用途"""

    REGISTER = "register"
    RESET_PASSWORD = "reset_password"
    CHANGE_EMAIL = "change_email"


class OAuthProvider(StrEnum):
    """支持的第三方 OAuth 平台"""

    GOOGLE = "google"
    GITHUB = "github"


class OAuthMode(StrEnum):
    """OAuth 流程模式"""

    LOGIN = "login"
    BIND = "bind"


class AuthApiCode:
    """认证模块业务码"""

    AUTH_REGISTRATION_DISABLED = ApiCode(
        HTTPStatus.FORBIDDEN,
        "AUTH_REGISTRATION_DISABLED",
        "当前已关闭新用户注册",
    )
    AUTH_USERNAME_TAKEN = ApiCode(
        HTTPStatus.CONFLICT,
        "AUTH_USERNAME_TAKEN",
        "用户名已被占用",
    )
    AUTH_EMAIL_TAKEN = ApiCode(
        HTTPStatus.CONFLICT,
        "AUTH_EMAIL_TAKEN",
        "该邮箱已被注册",
    )
    AUTH_EMAIL_CODE_COOLDOWN = ApiCode(
        HTTPStatus.TOO_MANY_REQUESTS,
        "AUTH_EMAIL_CODE_COOLDOWN",
        "验证码发送过于频繁, 请稍后再试",
    )
    AUTH_EMAIL_CODE_INVALID = ApiCode(
        HTTPStatus.BAD_REQUEST,
        "AUTH_EMAIL_CODE_INVALID",
        "邮箱验证码无效或已过期",
    )
    AUTH_EMAIL_SEND_FAILED = ApiCode(
        HTTPStatus.SERVICE_UNAVAILABLE,
        "AUTH_EMAIL_SEND_FAILED",
        "邮件发送失败, 请稍后重试",
    )
    AUTH_EMAIL_UNCHANGED = ApiCode(
        HTTPStatus.BAD_REQUEST,
        "AUTH_EMAIL_UNCHANGED",
        "新邮箱不能与当前邮箱相同",
    )
    AUTH_INVALID_CREDENTIALS = ApiCode(
        HTTPStatus.UNAUTHORIZED,
        "AUTH_INVALID_CREDENTIALS",
        "账号或密码错误",
    )
    AUTH_ACCOUNT_DISABLED = ApiCode(
        HTTPStatus.FORBIDDEN,
        "AUTH_ACCOUNT_DISABLED",
        "当前账号已被禁用",
    )
    AUTH_REFRESH_TOKEN_REQUIRED = ApiCode(
        HTTPStatus.UNAUTHORIZED,
        "AUTH_REFRESH_TOKEN_REQUIRED",
        "缺少刷新令牌",
    )
    AUTH_SESSION_INVALID = ApiCode(
        HTTPStatus.UNAUTHORIZED,
        "AUTH_SESSION_INVALID",
        "会话已失效, 请重新登录",
    )
    AUTH_SESSION_NOT_FOUND = ApiCode(
        HTTPStatus.NOT_FOUND,
        "AUTH_SESSION_NOT_FOUND",
        "目标会话不存在",
    )
    AUTH_CURRENT_PASSWORD_INVALID = ApiCode(
        HTTPStatus.BAD_REQUEST,
        "AUTH_CURRENT_PASSWORD_INVALID",
        "当前密码错误",
    )
    AUTH_PASSWORD_UNCHANGED = ApiCode(
        HTTPStatus.BAD_REQUEST,
        "AUTH_PASSWORD_UNCHANGED",
        "新密码不能与当前密码相同",
    )
    AUTH_OAUTH_PROVIDER_NOT_CONFIGURED = ApiCode(
        HTTPStatus.SERVICE_UNAVAILABLE,
        "AUTH_OAUTH_PROVIDER_NOT_CONFIGURED",
        "当前未启用该第三方登录方式",
    )
    AUTH_OAUTH_REDIRECT_URI_INVALID = ApiCode(
        HTTPStatus.BAD_REQUEST,
        "AUTH_OAUTH_REDIRECT_URI_INVALID",
        "回调重定向地址不在允许范围内",
    )
    AUTH_OAUTH_STATE_INVALID = ApiCode(
        HTTPStatus.UNAUTHORIZED,
        "AUTH_OAUTH_STATE_INVALID",
        "OAuth 状态已失效或已使用, 请重新发起授权",
    )
    AUTH_OAUTH_TICKET_INVALID = ApiCode(
        HTTPStatus.UNAUTHORIZED,
        "AUTH_OAUTH_TICKET_INVALID",
        "OAuth 换票凭据无效或已过期",
    )
    AUTH_OAUTH_DENIED = ApiCode(
        HTTPStatus.BAD_REQUEST,
        "AUTH_OAUTH_DENIED",
        "已取消第三方授权",
    )
    AUTH_OAUTH_EXCHANGE_FAILED = ApiCode(
        HTTPStatus.BAD_GATEWAY,
        "AUTH_OAUTH_EXCHANGE_FAILED",
        "第三方身份认证响应异常, 请稍后重试",
    )
    AUTH_OAUTH_PROVIDER_ALREADY_BOUND = ApiCode(
        HTTPStatus.CONFLICT,
        "AUTH_OAUTH_PROVIDER_ALREADY_BOUND",
        "当前账号已绑定该第三方平台",
    )
    AUTH_OAUTH_IDENTITY_CONFLICT = ApiCode(
        HTTPStatus.CONFLICT,
        "AUTH_OAUTH_IDENTITY_CONFLICT",
        "该第三方账号已绑定到其他用户",
    )
    AUTH_OAUTH_EMAIL_CONFLICT = ApiCode(
        HTTPStatus.CONFLICT,
        "AUTH_OAUTH_EMAIL_CONFLICT",
        "该邮箱已存在账号, 请使用原方式登录后在账号设置中绑定",
    )
    AUTH_IDENTITY_NOT_FOUND = ApiCode(
        HTTPStatus.NOT_FOUND,
        "AUTH_IDENTITY_NOT_FOUND",
        "未绑定该第三方身份",
    )
    AUTH_LAST_LOGIN_METHOD = ApiCode(
        HTTPStatus.BAD_REQUEST,
        "AUTH_LAST_LOGIN_METHOD",
        "至少须保留一种可用登录方式, 请先设置密码或绑定其他平台",
    )
