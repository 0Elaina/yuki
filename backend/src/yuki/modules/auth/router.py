from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response

from yuki.common.auth import CurrentPrincipal, get_app_settings
from yuki.common.response import ApiResponse
from yuki.core.config import Settings
from yuki.core.database import DbSession
from yuki.core.rate_limit import default_client_ip, enforce_rate_limit, rate_limit
from yuki.core.redis import RedisClient
from yuki.core.security import AuthTransport
from yuki.modules.auth import service
from yuki.modules.auth.config import AuthSettings, get_auth_settings
from yuki.modules.auth.cookies import clear_refresh_cookie, set_refresh_cookie
from yuki.modules.auth.email_router import router as email_router
from yuki.modules.auth.oauth_router import router as oauth_router
from yuki.modules.auth.schemas import (
    AuthTokenResponse,
    ChangePasswordRequest,
    LoginRequest,
    RefreshRequest,
    RegisterRequest,
    SessionItemResponse,
)

_default_auth_settings = get_auth_settings()

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post(
    "/register",
    summary="邮箱验证码注册并登录",
    dependencies=[
        Depends(
            rate_limit(
                _default_auth_settings.auth_register_rate_limit,
                scope="auth.register",
                fail_open=False,
            )
        )
    ],
)
async def register(
    payload: RegisterRequest,
    request: Request,
    response: Response,
    session: DbSession,
    redis_client: RedisClient,
    settings: Annotated[Settings, Depends(get_app_settings)],
    auth_settings: Annotated[AuthSettings, Depends(get_auth_settings)],
) -> ApiResponse[AuthTokenResponse]:
    result = await service.register_account(
        session,
        redis_client,
        payload=payload,
        settings=settings,
        auth_settings=auth_settings,
        ip_address=default_client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )
    if result.response.token_transport is AuthTransport.COOKIE:
        set_refresh_cookie(response, result.raw_refresh_token, settings)
    return ApiResponse.success(result.response)


@router.post(
    "/login",
    summary="邮箱或用户名密码登录",
    dependencies=[
        Depends(
            rate_limit(
                _default_auth_settings.auth_login_rate_limit,
                scope="auth.login",
                fail_open=False,
            )
        )
    ],
)
async def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    session: DbSession,
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> ApiResponse[AuthTokenResponse]:
    result = await service.login_with_password(
        session,
        payload=payload,
        settings=settings,
        ip_address=default_client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )
    if result.response.token_transport is AuthTransport.COOKIE:
        set_refresh_cookie(response, result.raw_refresh_token, settings)
    return ApiResponse.success(result.response)


@router.post(
    "/refresh",
    summary="刷新访问令牌并轮换刷新令牌",
    dependencies=[
        Depends(
            rate_limit(
                _default_auth_settings.auth_refresh_rate_limit,
                scope="auth.refresh",
                fail_open=True,
            )
        )
    ],
)
async def refresh(
    payload: RefreshRequest,
    request: Request,
    response: Response,
    session: DbSession,
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> ApiResponse[AuthTokenResponse]:
    cookie_token = request.cookies.get(settings.jwt_refresh_cookie_name)
    result = await service.refresh_session(
        session,
        payload=payload,
        cookie_refresh_token=cookie_token,
        settings=settings,
    )
    if result.response.token_transport is AuthTransport.COOKIE:
        set_refresh_cookie(response, result.raw_refresh_token, settings)
    return ApiResponse.success(result.response)


@router.post("/logout", summary="退出当前会话")
async def logout(
    response: Response,
    principal: CurrentPrincipal,
    session: DbSession,
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> ApiResponse[None]:
    await service.logout_current_session(
        session,
        user_id=principal.user_id,
        session_id=principal.session_id,
    )
    clear_refresh_cookie(response, settings)
    return ApiResponse.success()


@router.get("/sessions", summary="查看当前用户活动会话列表")
async def get_sessions(
    principal: CurrentPrincipal,
    session: DbSession,
) -> ApiResponse[list[SessionItemResponse]]:
    items = await service.list_user_sessions(
        session,
        user_id=principal.user_id,
        current_session_id=principal.session_id,
    )
    return ApiResponse.success(items)


@router.delete("/sessions/{session_id}", summary="踢除指定活动会话")
async def delete_session(
    session_id: UUID,
    response: Response,
    principal: CurrentPrincipal,
    session: DbSession,
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> ApiResponse[None]:
    await service.revoke_target_session(
        session,
        user_id=principal.user_id,
        target_session_id=session_id,
    )
    if session_id == principal.session_id:
        clear_refresh_cookie(response, settings)
    return ApiResponse.success()


async def _password_change_rate_limit(
    request: Request,
    principal: CurrentPrincipal,
    auth_settings: Annotated[AuthSettings, Depends(get_auth_settings)],
) -> None:
    """按认证主体 user_id 限制改密尝试频率(防暴力尝试当前密码)"""
    await enforce_rate_limit(
        request,
        rule=auth_settings.auth_password_rate_limit,
        scope="auth.password",
        identifier=str(principal.user_id),
        fail_open=False,
    )


@router.post(
    "/password",
    summary="修改当前账号密码",
    dependencies=[Depends(_password_change_rate_limit)],
)
async def update_password(
    payload: ChangePasswordRequest,
    principal: CurrentPrincipal,
    session: DbSession,
) -> ApiResponse[None]:
    await service.change_password(
        session,
        user_id=principal.user_id,
        current_session_id=principal.session_id,
        payload=payload,
    )
    return ApiResponse.success()


router.include_router(email_router)
router.include_router(oauth_router)
