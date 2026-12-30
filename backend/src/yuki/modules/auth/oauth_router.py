from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import RedirectResponse

from yuki.common.auth import CurrentPrincipal, get_app_settings
from yuki.common.response import ApiResponse
from yuki.core.config import Settings
from yuki.core.database import DbSession
from yuki.core.rate_limit import default_client_ip, enforce_rate_limit, rate_limit
from yuki.core.redis import RedisClient
from yuki.core.security import AuthTransport
from yuki.modules.auth import oauth_service
from yuki.modules.auth.config import AuthSettings, get_auth_settings
from yuki.modules.auth.constants import OAuthProvider
from yuki.modules.auth.cookies import set_refresh_cookie
from yuki.modules.auth.oauth_schemas import (
    OAuthAuthorizeRequest,
    OAuthAuthorizeResponse,
    OAuthBindConfirmRequest,
    OAuthExchangeRequest,
    OAuthProvidersResponse,
    UserIdentityItemResponse,
)
from yuki.modules.auth.schemas import AuthTokenResponse

_default_auth_settings = get_auth_settings()

router = APIRouter()


@router.get("/oauth/providers", summary="查询已启用的第三方 OAuth 平台列表")
async def list_oauth_providers(
    auth_settings: Annotated[AuthSettings, Depends(get_auth_settings)],
) -> ApiResponse[OAuthProvidersResponse]:
    return ApiResponse.success(
        OAuthProvidersResponse(providers=auth_settings.enabled_oauth_providers())
    )


@router.post(
    "/oauth/{provider}/authorize",
    summary="发起第三方 OAuth 登录授权",
    dependencies=[
        Depends(
            rate_limit(
                _default_auth_settings.auth_oauth_authorize_rate_limit,
                scope="auth.oauth.authorize",
                fail_open=True,
            )
        )
    ],
)
async def authorize_oauth(
    provider: OAuthProvider,
    payload: OAuthAuthorizeRequest,
    redis_client: RedisClient,
    settings: Annotated[Settings, Depends(get_app_settings)],
    auth_settings: Annotated[AuthSettings, Depends(get_auth_settings)],
) -> ApiResponse[OAuthAuthorizeResponse]:
    authorize_url = await oauth_service.start_oauth_login(
        redis_client,
        provider=provider,
        payload=payload,
        settings=settings,
        auth_settings=auth_settings,
    )
    return ApiResponse.success(OAuthAuthorizeResponse(authorize_url=authorize_url))


@router.get("/oauth/{provider}/callback", summary="第三方 OAuth 统一回调入口")
async def oauth_callback(
    provider: OAuthProvider,
    session: DbSession,
    redis_client: RedisClient,
    settings: Annotated[Settings, Depends(get_app_settings)],
    auth_settings: Annotated[AuthSettings, Depends(get_auth_settings)],
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
) -> RedirectResponse:
    target_url = await oauth_service.handle_oauth_callback(
        session,
        redis_client,
        provider=provider,
        code=code,
        state=state,
        error=error,
        settings=settings,
        auth_settings=auth_settings,
    )
    return RedirectResponse(url=target_url, status_code=302)


@router.post(
    "/oauth/exchange",
    summary="使用一次性 OAuth ticket 与 PKCE verifier 换取登录令牌",
    dependencies=[
        Depends(
            rate_limit(
                _default_auth_settings.auth_oauth_exchange_rate_limit,
                scope="auth.oauth.exchange",
                fail_open=False,
            )
        )
    ],
)
async def exchange_oauth(
    payload: OAuthExchangeRequest,
    request: Request,
    response: Response,
    session: DbSession,
    redis_client: RedisClient,
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> ApiResponse[AuthTokenResponse]:
    result = await oauth_service.exchange_oauth_ticket(
        session,
        redis_client,
        payload=payload,
        settings=settings,
        ip_address=default_client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )
    if result.response.token_transport is AuthTransport.COOKIE:
        set_refresh_cookie(response, result.raw_refresh_token, settings)
    return ApiResponse.success(result.response)


@router.get("/identities", summary="查看当前账号已绑定的第三方身份")
async def get_identities(
    principal: CurrentPrincipal,
    session: DbSession,
) -> ApiResponse[list[UserIdentityItemResponse]]:
    items = await oauth_service.list_user_identities(session, user_id=principal.user_id)
    return ApiResponse.success(items)


async def _oauth_bind_rate_limit(
    request: Request,
    principal: CurrentPrincipal,
    auth_settings: Annotated[AuthSettings, Depends(get_auth_settings)],
) -> None:
    await enforce_rate_limit(
        request,
        rule=auth_settings.auth_oauth_authorize_rate_limit,
        scope="auth.oauth.bind",
        identifier=str(principal.user_id),
        fail_open=True,
    )


async def _oauth_bind_confirm_rate_limit(
    request: Request,
    principal: CurrentPrincipal,
    auth_settings: Annotated[AuthSettings, Depends(get_auth_settings)],
) -> None:
    await enforce_rate_limit(
        request,
        rule=auth_settings.auth_oauth_exchange_rate_limit,
        scope="auth.oauth.bind_confirm",
        identifier=str(principal.user_id),
        fail_open=False,
    )


@router.post(
    "/identities/{provider}/bind",
    summary="发起手动绑定第三方 OAuth 身份",
    dependencies=[Depends(_oauth_bind_rate_limit)],
)
async def bind_identity(
    provider: OAuthProvider,
    payload: OAuthAuthorizeRequest,
    principal: CurrentPrincipal,
    session: DbSession,
    redis_client: RedisClient,
    settings: Annotated[Settings, Depends(get_app_settings)],
    auth_settings: Annotated[AuthSettings, Depends(get_auth_settings)],
) -> ApiResponse[OAuthAuthorizeResponse]:
    authorize_url = await oauth_service.start_oauth_bind(
        session,
        redis_client,
        user_id=principal.user_id,
        session_id=principal.session_id,
        provider=provider,
        payload=payload,
        settings=settings,
        auth_settings=auth_settings,
    )
    return ApiResponse.success(OAuthAuthorizeResponse(authorize_url=authorize_url))


@router.post(
    "/identities/bind/confirm",
    summary="携带发起端凭据与 PKCE verifier 确认完成 OAuth 身份绑定",
    dependencies=[Depends(_oauth_bind_confirm_rate_limit)],
)
async def confirm_bind_identity(
    payload: OAuthBindConfirmRequest,
    principal: CurrentPrincipal,
    session: DbSession,
    redis_client: RedisClient,
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> ApiResponse[UserIdentityItemResponse]:
    item = await oauth_service.confirm_oauth_bind(
        session,
        redis_client,
        user_id=principal.user_id,
        session_id=principal.session_id,
        payload=payload,
        settings=settings,
    )
    return ApiResponse.success(item)


@router.delete("/identities/{provider}", summary="解绑指定第三方 OAuth 身份")
async def unbind_identity(
    provider: OAuthProvider,
    principal: CurrentPrincipal,
    session: DbSession,
    auth_settings: Annotated[AuthSettings, Depends(get_auth_settings)],
) -> ApiResponse[None]:
    await oauth_service.unbind_oauth_identity(
        session,
        user_id=principal.user_id,
        session_id=principal.session_id,
        provider=provider,
        auth_settings=auth_settings,
    )
    return ApiResponse.success()
