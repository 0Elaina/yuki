import secrets
from datetime import UTC, datetime
from uuid import UUID

from redis.asyncio import Redis
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from yuki.common.exceptions import BusinessException
from yuki.core.config import Settings
from yuki.core.security import AccountType, Role
from yuki.modules.auth.config import AuthSettings, OAuthCredentials
from yuki.modules.auth.constants import AuthApiCode, OAuthMode, OAuthProvider
from yuki.modules.auth.email_code_store import normalize_email
from yuki.modules.auth.identity_repository import (
    create_identity,
    delete_identity,
    get_identity_by_id,
    get_identity_by_provider_uid,
    get_identity_by_user_and_provider,
    list_identities_by_user,
)
from yuki.modules.auth.oauth_client import (
    OAuthUserProfile,
    append_redirect_params,
    build_authorize_url,
    build_callback_url,
    fetch_oauth_profile,
    validate_oauth_redirect_uri,
    verify_pkce_s256,
)
from yuki.modules.auth.oauth_schemas import (
    OAuthAuthorizeRequest,
    OAuthBindConfirmRequest,
    OAuthExchangeRequest,
    UserIdentityItemResponse,
)
from yuki.modules.auth.oauth_store import (
    OAuthBindTicketPayload,
    OAuthStatePayload,
    OAuthTicketPayload,
    consume_oauth_bind_ticket,
    consume_oauth_state,
    consume_oauth_ticket,
    save_oauth_bind_ticket,
    save_oauth_state,
    save_oauth_ticket,
)
from yuki.modules.auth.service import (
    AuthIssueResult,
    issue_new_session,
    require_active_session_for_update,
)
from yuki.modules.auth.username_gen import (
    USERNAME_GENERATION_RETRIES,
    build_base_username,
    with_random_suffix,
)
from yuki.modules.users.constants import (
    DISPLAY_NAME_MAX_LENGTH,
    UserApiCode,
    UserStatus,
)
from yuki.modules.users.repository import (
    create_user_account,
    get_user_by_email,
    get_user_by_id,
    get_user_by_id_for_update,
)

_CONSTRAINT_USER_PROVIDER = "uq_user_identities_user_provider"
_CONSTRAINT_PROVIDER_UID = "uq_user_identities_provider_uid"
_CONSTRAINT_LOWER_EMAIL = "uq_user_accounts_lower_email"
_CONSTRAINT_LOWER_USERNAME = "uq_user_accounts_lower_username"


def _require_credentials(provider: OAuthProvider, auth_settings: AuthSettings) -> OAuthCredentials:
    credentials = auth_settings.get_oauth_credentials(provider)
    if credentials is None:
        raise BusinessException(AuthApiCode.AUTH_OAUTH_PROVIDER_NOT_CONFIGURED)
    return credentials


async def start_oauth_login(
    redis_client: Redis,
    *,
    provider: OAuthProvider,
    payload: OAuthAuthorizeRequest,
    settings: Settings,
    auth_settings: AuthSettings,
) -> str:
    """发起第三方 OAuth 登录授权, 返回带上游 PKCE 的授权链接并记录客户端 PKCE 挑战码"""
    credentials = _require_credentials(provider, auth_settings)
    redirect_uri = validate_oauth_redirect_uri(
        payload.redirect_uri, settings=settings, auth_settings=auth_settings
    )
    code_verifier = secrets.token_urlsafe(64)
    state = await save_oauth_state(
        redis_client,
        settings=settings,
        payload=OAuthStatePayload(
            provider=provider,
            mode=OAuthMode.LOGIN,
            code_verifier=code_verifier,
            client_code_challenge=payload.code_challenge,
            redirect_uri=redirect_uri,
        ),
        ttl_seconds=auth_settings.oauth_state_ttl_seconds,
    )
    return build_authorize_url(
        provider=provider,
        credentials=credentials,
        callback_url=build_callback_url(provider, settings),
        state=state,
        code_verifier=code_verifier,
    )


async def start_oauth_bind(
    session: AsyncSession,
    redis_client: Redis,
    *,
    user_id: UUID,
    session_id: UUID,
    provider: OAuthProvider,
    payload: OAuthAuthorizeRequest,
    settings: Settings,
    auth_settings: AuthSettings,
) -> str:
    """已登录用户发起手动绑定第三方 OAuth 身份(预查后释放只读事务再写 Redis)"""
    credentials = _require_credentials(provider, auth_settings)
    redirect_uri = validate_oauth_redirect_uri(
        payload.redirect_uri, settings=settings, auth_settings=auth_settings
    )

    account = await get_user_by_id(session, user_id)
    if account is None:
        raise BusinessException(UserApiCode.USER_NOT_FOUND)
    if account.status != UserStatus.ACTIVE.value:
        raise BusinessException(AuthApiCode.AUTH_ACCOUNT_DISABLED)

    existing = await get_identity_by_user_and_provider(session, user_id=user_id, provider=provider)
    if existing is not None:
        raise BusinessException(AuthApiCode.AUTH_OAUTH_PROVIDER_ALREADY_BOUND)

    # 写 Redis 前先结束只读事务, 避免外部 I/O 期间占用数据库连接
    await session.rollback()

    code_verifier = secrets.token_urlsafe(64)
    state = await save_oauth_state(
        redis_client,
        settings=settings,
        payload=OAuthStatePayload(
            provider=provider,
            mode=OAuthMode.BIND,
            code_verifier=code_verifier,
            client_code_challenge=payload.code_challenge,
            redirect_uri=redirect_uri,
            user_id=user_id,
            session_id=session_id,
        ),
        ttl_seconds=auth_settings.oauth_state_ttl_seconds,
    )
    return build_authorize_url(
        provider=provider,
        credentials=credentials,
        callback_url=build_callback_url(provider, settings),
        state=state,
        code_verifier=code_verifier,
    )


async def _resolve_or_create_oauth_account(
    session: AsyncSession,
    *,
    profile: OAuthUserProfile,
    auth_settings: AuthSettings,
) -> tuple[UUID, UUID]:
    """按 (provider, provider_user_id) 解析或建号, 返回 (user_id, identity_id) 且事务已结束"""
    identity = await get_identity_by_provider_uid(
        session, provider=profile.provider, provider_user_id=profile.provider_user_id
    )
    if identity is not None:
        account = await get_user_by_id(session, identity.user_id)
        if account is None:
            raise BusinessException(AuthApiCode.AUTH_OAUTH_EXCHANGE_FAILED)
        if account.status != UserStatus.ACTIVE.value:
            raise BusinessException(AuthApiCode.AUTH_ACCOUNT_DISABLED)
        user_id = account.id
        identity_id = identity.id
        identity.provider_email = profile.email
        identity.provider_username = profile.username
        identity.updated_at = datetime.now(UTC)
        await session.commit()
        return user_id, identity_id

    if not auth_settings.auth_registration_enabled:
        await session.rollback()
        raise BusinessException(AuthApiCode.AUTH_REGISTRATION_DISABLED)

    verified_email = (
        normalize_email(profile.email) if profile.email and profile.email_verified else None
    )
    if verified_email is not None:
        email_owner = await get_user_by_email(session, verified_email)
        if email_owner is not None:
            await session.rollback()
            raise BusinessException(AuthApiCode.AUTH_OAUTH_EMAIL_CONFLICT)

    base_username = build_base_username(
        preferred=profile.username,
        email=profile.email,
        fallback_prefix=profile.provider.value,
    )
    for attempt in range(USERNAME_GENERATION_RETRIES):
        candidate_username = (
            base_username if attempt == 0 else with_random_suffix(base_username)
        )
        display_name = (profile.display_name or candidate_username).strip()[
            :DISPLAY_NAME_MAX_LENGTH
        ]
        now = datetime.now(UTC)
        try:
            account = await create_user_account(
                session,
                username=candidate_username,
                display_name=display_name or candidate_username,
                email=verified_email,
                email_verified_at=now if verified_email is not None else None,
                avatar_url=profile.avatar_url,
                password_hash=None,
                account_type=AccountType.USER,
                role=Role.USER,
                status=UserStatus.ACTIVE,
            )
            created_identity = await create_identity(
                session,
                user_id=account.id,
                provider=profile.provider,
                provider_user_id=profile.provider_user_id,
                provider_email=profile.email,
                provider_username=profile.username,
            )
            user_id = account.id
            identity_id = created_identity.id
            await session.commit()
            return user_id, identity_id
        except IntegrityError as exc:
            await session.rollback()
            raced = await get_identity_by_provider_uid(
                session, provider=profile.provider, provider_user_id=profile.provider_user_id
            )
            if raced is not None:
                account = await get_user_by_id(session, raced.user_id)
                user_id = raced.user_id
                identity_id = raced.id
                account_status = account.status if account is not None else None
                await session.rollback()
                if account is None:
                    raise BusinessException(AuthApiCode.AUTH_OAUTH_EXCHANGE_FAILED) from None
                if account_status != UserStatus.ACTIVE.value:
                    raise BusinessException(AuthApiCode.AUTH_ACCOUNT_DISABLED) from None
                return user_id, identity_id
            err_text = str(exc.orig or exc)
            if _CONSTRAINT_LOWER_EMAIL in err_text:
                raise BusinessException(AuthApiCode.AUTH_OAUTH_EMAIL_CONFLICT, cause=exc) from exc
            if _CONSTRAINT_LOWER_USERNAME in err_text:
                continue
            raise

    raise BusinessException(AuthApiCode.AUTH_OAUTH_EXCHANGE_FAILED)


async def handle_oauth_callback(
    session: AsyncSession,
    redis_client: Redis,
    *,
    provider: OAuthProvider,
    code: str | None,
    state: str | None,
    error: str | None,
    settings: Settings,
    auth_settings: AuthSettings,
) -> str:
    """处理第三方 OAuth 回调: 外部 HTTP 在事务外执行, 登录与绑定均仅签发 60 秒一次性 ticket"""
    if not state:
        raise BusinessException(AuthApiCode.AUTH_OAUTH_STATE_INVALID)

    state_payload = await consume_oauth_state(redis_client, settings=settings, state=state)
    if state_payload is None or state_payload.provider is not provider:
        raise BusinessException(AuthApiCode.AUTH_OAUTH_STATE_INVALID)

    redirect_uri = state_payload.redirect_uri
    if error or not code:
        return append_redirect_params(redirect_uri, {"error": AuthApiCode.AUTH_OAUTH_DENIED.code})

    try:
        credentials = _require_credentials(provider, auth_settings)
        profile = await fetch_oauth_profile(
            provider=provider,
            credentials=credentials,
            callback_url=build_callback_url(provider, settings),
            code=code,
            code_verifier=state_payload.code_verifier,
        )

        if state_payload.mode is OAuthMode.LOGIN:
            user_id, identity_id = await _resolve_or_create_oauth_account(
                session, profile=profile, auth_settings=auth_settings
            )
            ticket = await save_oauth_ticket(
                redis_client,
                settings=settings,
                payload=OAuthTicketPayload(
                    user_id=user_id,
                    identity_id=identity_id,
                    provider=provider,
                    client_code_challenge=state_payload.client_code_challenge,
                ),
                ttl_seconds=auth_settings.oauth_ticket_ttl_seconds,
            )
            return append_redirect_params(redirect_uri, {"ticket": ticket})

        if state_payload.user_id is None or state_payload.session_id is None:
            raise BusinessException(AuthApiCode.AUTH_OAUTH_STATE_INVALID)

        # 绑定模式不在无鉴权回调里直接写库, 仅签发一次性 bind_ticket 由发起端带 Bearer 确认落库
        bind_ticket = await save_oauth_bind_ticket(
            redis_client,
            settings=settings,
            payload=OAuthBindTicketPayload(
                user_id=state_payload.user_id,
                session_id=state_payload.session_id,
                provider=provider,
                provider_user_id=profile.provider_user_id,
                provider_email=profile.email,
                provider_username=profile.username,
                client_code_challenge=state_payload.client_code_challenge,
            ),
            ttl_seconds=auth_settings.oauth_ticket_ttl_seconds,
        )
        return append_redirect_params(redirect_uri, {"ticket": bind_ticket})
    except BusinessException as exc:
        return append_redirect_params(redirect_uri, {"error": exc.api_code.code})


async def exchange_oauth_ticket(
    session: AsyncSession,
    redis_client: Redis,
    *,
    payload: OAuthExchangeRequest,
    settings: Settings,
    ip_address: str | None,
    user_agent: str | None,
) -> AuthIssueResult:
    """原子消费登录 ticket, 校验客户端 PKCE 与身份绑定仍有效后签发会话"""
    ticket_payload = await consume_oauth_ticket(
        redis_client, settings=settings, ticket=payload.ticket
    )
    if ticket_payload is None or not verify_pkce_s256(
        payload.code_verifier, ticket_payload.client_code_challenge
    ):
        raise BusinessException(AuthApiCode.AUTH_OAUTH_TICKET_INVALID)

    locked = await get_user_by_id_for_update(session, ticket_payload.user_id)
    if locked is None:
        raise BusinessException(AuthApiCode.AUTH_OAUTH_TICKET_INVALID)
    if locked.status != UserStatus.ACTIVE.value:
        raise BusinessException(AuthApiCode.AUTH_ACCOUNT_DISABLED)

    # 行锁内复查本次回调命中的身份记录仍归属当前账号, 防止解绑或换绑后旧票生效
    identity = await get_identity_by_id(session, ticket_payload.identity_id)
    if (
        identity is None
        or identity.user_id != locked.id
        or identity.provider != ticket_payload.provider.value
    ):
        raise BusinessException(AuthApiCode.AUTH_OAUTH_TICKET_INVALID)

    result = await issue_new_session(
        session,
        account=locked,
        transport=payload.token_transport,
        settings=settings,
        ip_address=ip_address,
        user_agent=user_agent,
    )
    await session.commit()
    return result


async def confirm_oauth_bind(
    session: AsyncSession,
    redis_client: Redis,
    *,
    user_id: UUID,
    session_id: UUID,
    payload: OAuthBindConfirmRequest,
    settings: Settings,
) -> UserIdentityItemResponse:
    """由已登录发起端携带 Bearer、bind_ticket 与 PKCE verifier 确认写入 OAuth 身份绑定"""
    ticket_payload = await consume_oauth_bind_ticket(
        redis_client, settings=settings, ticket=payload.ticket
    )
    if (
        ticket_payload is None
        or ticket_payload.user_id != user_id
        or ticket_payload.session_id != session_id
        or not verify_pkce_s256(payload.code_verifier, ticket_payload.client_code_challenge)
    ):
        raise BusinessException(AuthApiCode.AUTH_OAUTH_TICKET_INVALID)

    locked = await get_user_by_id_for_update(session, user_id)
    if locked is None:
        raise BusinessException(UserApiCode.USER_NOT_FOUND)
    if locked.status != UserStatus.ACTIVE.value:
        raise BusinessException(AuthApiCode.AUTH_ACCOUNT_DISABLED)

    # 在账号行锁内锁定并复检原会话仍有效, 与登出/踢除设备严格串行化
    await require_active_session_for_update(
        session,
        user_id=user_id,
        session_id=session_id,
        now=datetime.now(UTC),
    )

    existing_provider = await get_identity_by_user_and_provider(
        session, user_id=user_id, provider=ticket_payload.provider
    )
    if existing_provider is not None:
        raise BusinessException(AuthApiCode.AUTH_OAUTH_PROVIDER_ALREADY_BOUND)

    existing_uid = await get_identity_by_provider_uid(
        session,
        provider=ticket_payload.provider,
        provider_user_id=ticket_payload.provider_user_id,
    )
    if existing_uid is not None:
        raise BusinessException(AuthApiCode.AUTH_OAUTH_IDENTITY_CONFLICT)

    try:
        identity = await create_identity(
            session,
            user_id=user_id,
            provider=ticket_payload.provider,
            provider_user_id=ticket_payload.provider_user_id,
            provider_email=ticket_payload.provider_email,
            provider_username=ticket_payload.provider_username,
        )
        result = UserIdentityItemResponse(
            provider=ticket_payload.provider,
            provider_username=identity.provider_username,
            provider_email=identity.provider_email,
            created_at=identity.created_at,
        )
        await session.commit()
        return result
    except IntegrityError as exc:
        await session.rollback()
        err_text = str(exc.orig or exc)
        if _CONSTRAINT_USER_PROVIDER in err_text:
            raise BusinessException(
                AuthApiCode.AUTH_OAUTH_PROVIDER_ALREADY_BOUND, cause=exc
            ) from exc
        if _CONSTRAINT_PROVIDER_UID in err_text:
            raise BusinessException(AuthApiCode.AUTH_OAUTH_IDENTITY_CONFLICT, cause=exc) from exc
        raise


async def list_user_identities(
    session: AsyncSession,
    *,
    user_id: UUID,
) -> list[UserIdentityItemResponse]:
    """查询当前账号已绑定的 OAuth 身份列表"""
    rows = await list_identities_by_user(session, user_id=user_id)
    return [
        UserIdentityItemResponse(
            provider=OAuthProvider(row.provider),
            provider_username=row.provider_username,
            provider_email=row.provider_email,
            created_at=row.created_at,
        )
        for row in rows
    ]


async def unbind_oauth_identity(
    session: AsyncSession,
    *,
    user_id: UUID,
    session_id: UUID,
    provider: OAuthProvider,
    auth_settings: AuthSettings,
) -> None:
    """解绑指定第三方身份(行锁账号与当前会话, 仅将当前启用平台计入剩余可用登录方式)"""
    locked = await get_user_by_id_for_update(session, user_id)
    if locked is None:
        raise BusinessException(UserApiCode.USER_NOT_FOUND)
    if locked.status != UserStatus.ACTIVE.value:
        raise BusinessException(AuthApiCode.AUTH_ACCOUNT_DISABLED)

    await require_active_session_for_update(
        session,
        user_id=locked.id,
        session_id=session_id,
        now=datetime.now(UTC),
    )

    identities = await list_identities_by_user(session, user_id=locked.id)
    target = next((item for item in identities if item.provider == provider.value), None)
    if target is None:
        raise BusinessException(AuthApiCode.AUTH_IDENTITY_NOT_FOUND)

    enabled_providers = {item.value for item in auth_settings.enabled_oauth_providers()}
    remaining_usable_oauth = sum(
        1
        for item in identities
        if item.provider != provider.value and item.provider in enabled_providers
    )
    remaining_methods = (1 if locked.password_hash is not None else 0) + remaining_usable_oauth
    if remaining_methods < 1:
        raise BusinessException(AuthApiCode.AUTH_LAST_LOGIN_METHOD)

    await delete_identity(session, target)
    await session.commit()
