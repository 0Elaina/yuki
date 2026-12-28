from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.security.utils import get_authorization_scheme_param

from yuki.common.codes import CommonApiCode
from yuki.common.exceptions import BusinessException
from yuki.core.config import Settings, get_settings
from yuki.core.security import (
    AccountType,
    AuthPrincipal,
    AuthTransport,
    InvalidTokenError,
    Role,
    decode_access_token,
)

__all__ = [
    "AccountType",
    "AuthPrincipal",
    "AuthTransport",
    "CurrentPrincipal",
    "OptionalPrincipal",
    "Role",
    "get_app_settings",
    "get_current_principal",
    "get_optional_principal",
    "require_account_type",
    "require_roles",
]

# 仅用于在 OpenAPI 文档中声明 Bearer 鉴权方案; 实际头校验由统一解析逻辑执行
_bearer_scheme = HTTPBearer(auto_error=False)


def get_app_settings(request: Request) -> Settings:
    """读取当前 FastAPI 实例绑定的配置(确保应用工厂传入配置与鉴权一致)"""
    settings: Settings | None = getattr(request.app.state, "settings", None)
    return settings if settings is not None else get_settings()


def _parse_bearer_principal(authorization: str | None, settings: Settings) -> AuthPrincipal:
    scheme, token = get_authorization_scheme_param(authorization)
    if scheme.lower() != "bearer" or not token:
        raise BusinessException(CommonApiCode.UNAUTHORIZED)
    try:
        return decode_access_token(token, settings)
    except InvalidTokenError as exc:
        raise BusinessException(CommonApiCode.UNAUTHORIZED, cause=exc) from exc


def get_current_principal(
    request: Request,
    _: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> AuthPrincipal:
    """必登路由鉴权依赖: 严格校验 Bearer Access JWT 并返回认证主体"""
    return _parse_bearer_principal(request.headers.get("authorization"), settings)


def get_optional_principal(
    request: Request,
    _: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> AuthPrincipal | None:
    """可选鉴权依赖: 仅在未提供 Authorization 头时返回游客 None, 格式错误或过期一律抛 401"""
    authorization = request.headers.get("authorization")
    if authorization is None:
        return None
    return _parse_bearer_principal(authorization, settings)


CurrentPrincipal = Annotated[AuthPrincipal, Depends(get_current_principal)]
OptionalPrincipal = Annotated[AuthPrincipal | None, Depends(get_optional_principal)]


def require_account_type(*allowed: AccountType) -> Callable[..., AuthPrincipal]:
    """路由层账号类型守卫(划分 C 端 user 与 B 端 admin)"""
    allowed_set = frozenset(allowed)

    def _dependency(principal: CurrentPrincipal) -> AuthPrincipal:
        if principal.account_type not in allowed_set:
            raise BusinessException(CommonApiCode.FORBIDDEN)
        return principal

    return _dependency


def require_roles(*allowed: Role) -> Callable[..., AuthPrincipal]:
    """路由层互斥单角色守卫"""
    allowed_set = frozenset(allowed)

    def _dependency(principal: CurrentPrincipal) -> AuthPrincipal:
        if principal.role not in allowed_set:
            raise BusinessException(CommonApiCode.FORBIDDEN)
        return principal

    return _dependency
