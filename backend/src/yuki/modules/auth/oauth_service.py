import re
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
from yuki.modules.auth.identity_repository import (
    create_identity,
    delete_identity,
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
)
from yuki.modules.auth.oauth_schemas import (
    OAuthAuthorizeRequest,
    OAuthExchangeRequest,
    UserIdentityItemResponse,
)
from yuki.modules.auth.oauth_store import (
    OAuthStatePayload,
    OAuthTicketPayload,
    consume_oauth_state,
    consume_oauth_ticket,
    save_oauth_state,
    save_oauth_ticket,
)
from yuki.modules.auth.service import AuthIssueResult, issue_new_session
from yuki.modules.users.constants import (
    DISPLAY_NAME_MAX_LENGTH,
    USERNAME_MAX_LENGTH,
    USERNAME_MIN_LENGTH,
    UserApiCode,
    UserStatus,
)
from yuki.modules.users.models import UserAccount
from yuki.modules.users.repository import (
    create_user_account,
    get_user_by_id,
    get_user_by_id_for_update,
)

_NON_USERNAME_CHARS = re.compile(r"[^A-Za-z0-9_.-]")
_USERNAME_RETRY_LIMIT = 5


def _require_credentials(provider: OAuthProvider, auth_settings: AuthSettings) -> OAuthCredentials:
    credentials = auth_settings.get_oauth_credentials(provider)
    if credentials is None:
        raise BusinessException(AuthApiCode.AUTH_OAUTH_PROVIDER_NOT_CONFIGURED)
    return credentials


def _build_base_username(profile: OAuthUserProfile) -> str:
    raw_seed = profile.username
    if not raw_seed and profile.email and "@" in profile.email:
        raw_seed = profile.email.split("@", 1)[0]
    cleaned = _NON_USERNAME_CHARS.sub("", raw_seed or "").strip("._-")
    if len(cleaned) < USERNAME_MIN_LENGTH:
        cleaned = f"{profile.provider.value}_user"
    return cleaned[:USERNAME_MAX_LENGTH]


def _with_random_suffix(base: str) -> str:
    suffix = f"_{secrets.token_hex(3)}"
    max_prefix = USERNAME_MAX_LENGTH - len(suffix)
    return f"{base[:max_prefix]}{suffix}"


async def start_oauth_login(
    redis_client: Redis,
    *,
    provider: OAuthProvider,
    payload: OAuthAuthorizeRequest,
    settings: Settings,
    auth_settings: AuthSettings,
) -> str:
    """发起第三方 OAuth 登录授权, 返回带 PKCE 的授权链接"""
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
    provider: OAuthProvider,
    payload: OAuthAuthorizeRequest,
    settings: Settings,
    auth_settings: AuthSettings,
) -> str:
    """已登录用户发起手动绑定第三方 OAuth 身份(前置校验账号活跃态与未重复绑定)"""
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

    code_verifier = secrets.token_urlsafe(64)
    state = await save_oauth_state(
        redis_client,
        settings=settings,
        payload=OAuthStatePayload(
            provider=provider,
            mode=OAuthMode.BIND,
            code_verifier=code_verifier,
            redirect_uri=redirect_uri,
            user_id=user_id,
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
) -> UserAccount:
    identity = await get_identity_by_provider_uid(
        session, provider=profile.provider, provider_user_id=profile.provider_user_id
    )
    if identity is not None:
        account = await get_user_by_id(session, identity.user_id)
        if account is None:
            raise BusinessException(AuthApiCode.AUTH_OAUTH_EXCHANGE_FAILED)
        if account.status != UserStatus.ACTIVE.value:
            raise BusinessException(AuthApiCode.AUTH_ACCOUNT_DISABLED)
        identity.provider_email = profile.email
        identity.provider_username = profile.username
        identity.updated_at = datetime.now(UTC)
        await session.commit()
        return account

    if not auth_settings.auth_registration_enabled:
        raise BusinessException(AuthApiCode.AUTH_REGISTRATION_DISABLED)

    base_username = _build_base_username(profile)
    for attempt in range(_USERNAME_RETRY_LIMIT):
        candidate_username = base_username if attempt == 0 else _with_random_suffix(base_username)
        display_name = (profile.display_name or candidate_username).strip()[
            :DISPLAY_NAME_MAX_LENGTH
        ]
        try:
            account = await create_user_account(
                session,
                username=candidate_username,
                display_name=display_name or candidate_username,
                email=profile.email,
                avatar_url=profile.avatar_url,
                password_hash=None,
                account_type=AccountType.USER,
                role=Role.USER,
                status=UserStatus.ACTIVE,
            )
            await create_identity(
                session,
                user_id=account.id,
                provider=profile.provider,
                provider_user_id=profile.provider_user_id,
                provider_email=profile.email,
                provider_username=profile.username,
            )
            await session.commit()
            return account
        except IntegrityError:
            await session.rollback()
            # 若并发重复回调已成功创建同一身份, 直接复查返回
            raced = await get_identity_by_provider_uid(
                session, provider=profile.provider, provider_user_id=profile.provider_user_id
            )
            if raced is not None:
                account = await get_user_by_id(session, raced.user_id)
                if account is None:
                    raise BusinessException(AuthApiCode.AUTH_OAUTH_EXCHANGE_FAILED) from None
                if account.status != UserStatus.ACTIVE.value:
                    raise BusinessException(AuthApiCode.AUTH_ACCOUNT_DISABLED) from None
                return account

    raise BusinessException(AuthApiCode.AUTH_OAUTH_EXCHANGE_FAILED)


async def _bind_oauth_identity(
    session: AsyncSession,
    *,
    user_id: UUID,
    profile: OAuthUserProfile,
) -> None:
    locked = await get_user_by_id_for_update(session, user_id)
    if locked is None:
        raise BusinessException(UserApiCode.USER_NOT_FOUND)
    if locked.status != UserStatus.ACTIVE.value:
        raise BusinessException(AuthApiCode.AUTH_ACCOUNT_DISABLED)

    existing_provider = await get_identity_by_user_and_provider(
        session, user_id=locked.id, provider=profile.provider
    )
    if existing_provider is not None:
        raise BusinessException(AuthApiCode.AUTH_OAUTH_PROVIDER_ALREADY_BOUND)

    existing_uid = await get_identity_by_provider_uid(
        session, provider=profile.provider, provider_user_id=profile.provider_user_id
    )
    if existing_uid is not None:
        raise BusinessException(AuthApiCode.AUTH_OAUTH_IDENTITY_CONFLICT)

    try:
        await create_identity(
            session,
            user_id=locked.id,
            provider=profile.provider,
            provider_user_id=profile.provider_user_id,
            provider_email=profile.email,
            provider_username=profile.username,
        )
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        existing_self = await get_identity_by_user_and_provider(
            session, user_id=locked.id, provider=profile.provider
        )
        if existing_self is not None:
            raise BusinessException(
                AuthApiCode.AUTH_OAUTH_PROVIDER_ALREADY_BOUND, cause=exc
            ) from exc
        raise BusinessException(AuthApiCode.AUTH_OAUTH_IDENTITY_CONFLICT, cause=exc) from exc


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
    """处理第三方 OAuth 回调并返回最终重定向地址(外部 HTTP 请求全程在数据库事务外执行)"""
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
            account = await _resolve_or_create_oauth_account(
                session, profile=profile, auth_settings=auth_settings
            )
            ticket = await save_oauth_ticket(
                redis_client,
                settings=settings,
                payload=OAuthTicketPayload(user_id=account.id, provider=provider),
                ttl_seconds=auth_settings.oauth_ticket_ttl_seconds,
            )
            return append_redirect_params(redirect_uri, {"ticket": ticket})

        if state_payload.user_id is None:
            raise BusinessException(AuthApiCode.AUTH_OAUTH_STATE_INVALID)
        await _bind_oauth_identity(session, user_id=state_payload.user_id, profile=profile)
        return append_redirect_params(redirect_uri, {"bound": provider.value})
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
    """原子消费 60 秒一次性 ticket 并按 token_transport 签发登录会话"""
    ticket_payload = await consume_oauth_ticket(
        redis_client, settings=settings, ticket=payload.ticket
    )
    if ticket_payload is None:
        raise BusinessException(AuthApiCode.AUTH_OAUTH_TICKET_INVALID)

    locked = await get_user_by_id_for_update(session, ticket_payload.user_id)
    if locked is None:
        raise BusinessException(AuthApiCode.AUTH_OAUTH_TICKET_INVALID)
    if locked.status != UserStatus.ACTIVE.value:
        raise BusinessException(AuthApiCode.AUTH_ACCOUNT_DISABLED)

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
    provider: OAuthProvider,
) -> None:
    """解绑指定第三方身份(行锁账号防止并发解绑导致丢失全部登录方式)"""
    locked = await get_user_by_id_for_update(session, user_id)
    if locked is None:
        raise BusinessException(UserApiCode.USER_NOT_FOUND)
    if locked.status != UserStatus.ACTIVE.value:
        raise BusinessException(AuthApiCode.AUTH_ACCOUNT_DISABLED)

    identities = await list_identities_by_user(session, user_id=locked.id)
    target = next((item for item in identities if item.provider == provider.value), None)
    if target is None:
        raise BusinessException(AuthApiCode.AUTH_IDENTITY_NOT_FOUND)

    remaining_methods = (1 if locked.password_hash is not None else 0) + (len(identities) - 1)
    if remaining_methods < 1:
        raise BusinessException(AuthApiCode.AUTH_LAST_LOGIN_METHOD)

    await delete_identity(session, target)
    await session.commit()
