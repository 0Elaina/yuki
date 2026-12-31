from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from redis.asyncio import Redis
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from uuid_utils import uuid7

from yuki.common.exceptions import BusinessException
from yuki.core.config import Settings
from yuki.core.security import (
    AccountType,
    AuthTransport,
    InvalidTokenError,
    Role,
    create_access_token,
    create_refresh_token,
    decode_refresh_token,
    hash_password_async,
    verify_password_async,
)
from yuki.modules.auth.config import AuthSettings
from yuki.modules.auth.constants import AuthApiCode, EmailCodePurpose
from yuki.modules.auth.email_code_store import verify_and_consume_email_code
from yuki.modules.auth.repository import (
    create_auth_session,
    get_session_by_id_for_update,
    get_user_session_by_id,
    list_active_sessions,
    revoke_other_sessions,
)
from yuki.modules.auth.schemas import (
    AuthTokenResponse,
    ChangePasswordRequest,
    LoginRequest,
    RefreshRequest,
    RegisterRequest,
    SessionItemResponse,
)
from yuki.modules.auth.username_gen import (
    USERNAME_GENERATION_RETRIES,
    build_base_username,
    with_random_suffix,
)
from yuki.modules.users.constants import (
    UQ_USER_ACCOUNTS_LOWER_EMAIL,
    UQ_USER_ACCOUNTS_LOWER_USERNAME,
    UserApiCode,
    UserStatus,
    normalize_email,
)
from yuki.modules.users.models import UserAccount
from yuki.modules.users.repository import (
    create_user_account,
    get_user_by_email,
    get_user_by_id,
    get_user_by_id_for_update,
    get_user_by_identifier,
)
from yuki.modules.users.schemas import UserProfileResponse


@dataclass(frozen=True, slots=True)
class AuthIssueResult:
    """签发结果(携带供 Cookie 写入的原始刷新令牌与标准响应体)"""

    response: AuthTokenResponse
    raw_refresh_token: str


def _build_token_response(
    *,
    account: UserAccount,
    access_token: str,
    refresh_token: str,
    transport: AuthTransport,
    settings: Settings,
) -> AuthIssueResult:
    response = AuthTokenResponse(
        access_token=access_token,
        expires_in=settings.jwt_access_ttl_minutes * 60,
        token_transport=transport,
        refresh_token=refresh_token if transport is AuthTransport.BODY else None,
        user=UserProfileResponse.from_account(account),
    )
    return AuthIssueResult(response=response, raw_refresh_token=refresh_token)


async def issue_new_session(
    session: AsyncSession,
    *,
    account: UserAccount,
    transport: AuthTransport,
    settings: Settings,
    ip_address: str | None,
    user_agent: str | None,
) -> AuthIssueResult:
    session_id = UUID(bytes=uuid7().bytes)
    access = create_access_token(
        user_id=account.id,
        account_type=AccountType(account.account_type),
        role=Role(account.role),
        session_id=session_id,
        settings=settings,
    )
    refresh = create_refresh_token(
        user_id=account.id,
        session_id=session_id,
        settings=settings,
    )
    await create_auth_session(
        session,
        session_id=session_id,
        user_id=account.id,
        refresh_jti=refresh.jti,
        token_transport=transport,
        expires_at=refresh.expires_at,
        ip_address=ip_address,
        user_agent=user_agent,
    )
    account.last_login_at = datetime.now(UTC)
    return _build_token_response(
        account=account,
        access_token=access.token,
        refresh_token=refresh.token,
        transport=transport,
        settings=settings,
    )


async def register_account(
    session: AsyncSession,
    redis_client: Redis,
    *,
    payload: RegisterRequest,
    settings: Settings,
    auth_settings: AuthSettings,
    ip_address: str | None,
    user_agent: str | None,
) -> AuthIssueResult:
    """校验邮箱验证码后注册普通用户账号(自动生成唯一用户名)并直接签发登录会话"""
    if not auth_settings.auth_registration_enabled:
        raise BusinessException(AuthApiCode.AUTH_REGISTRATION_DISABLED)

    normalized_email = normalize_email(str(payload.email))
    existing = await get_user_by_email(session, normalized_email)
    await session.rollback()
    if existing is not None:
        raise BusinessException(AuthApiCode.AUTH_EMAIL_TAKEN)

    verify_result = await verify_and_consume_email_code(
        redis_client,
        settings=settings,
        purpose=EmailCodePurpose.REGISTER,
        email=normalized_email,
        code=payload.code,
        max_attempts=auth_settings.auth_email_code_max_attempts,
    )
    if not verify_result.verified:
        raise BusinessException(AuthApiCode.AUTH_EMAIL_CODE_INVALID)

    password_hash = await hash_password_async(payload.password)
    base_username = build_base_username(email=normalized_email)
    display_name = payload.display_name or base_username

    for attempt in range(USERNAME_GENERATION_RETRIES):
        candidate = base_username if attempt == 0 else with_random_suffix(base_username)
        now = datetime.now(UTC)
        try:
            account = await create_user_account(
                session,
                username=candidate,
                display_name=display_name,
                email=normalized_email,
                email_verified_at=now,
                password_hash=password_hash,
                account_type=AccountType.USER,
                role=Role.USER,
                status=UserStatus.ACTIVE,
            )
            result = await issue_new_session(
                session,
                account=account,
                transport=payload.token_transport,
                settings=settings,
                ip_address=ip_address,
                user_agent=user_agent,
            )
            await session.commit()
            return result
        except IntegrityError as exc:
            await session.rollback()
            err_text = str(exc.orig or exc)
            if UQ_USER_ACCOUNTS_LOWER_EMAIL in err_text:
                raise BusinessException(AuthApiCode.AUTH_EMAIL_TAKEN, cause=exc) from exc
            if UQ_USER_ACCOUNTS_LOWER_USERNAME in err_text:
                continue
            raise

    raise BusinessException(AuthApiCode.AUTH_USERNAME_TAKEN)


async def login_with_password(
    session: AsyncSession,
    *,
    payload: LoginRequest,
    settings: Settings,
    ip_address: str | None,
    user_agent: str | None,
) -> AuthIssueResult:
    """校验邮箱或用户名与密码并创建新会话(锁外验密, 短事务行锁复检凭据、邮箱与状态防并发竞争)"""
    cleaned_identifier = payload.identifier.strip()
    login_email = normalize_email(cleaned_identifier) if "@" in cleaned_identifier else None

    account = await get_user_by_identifier(session, cleaned_identifier)
    if account is None or account.password_hash is None:
        raise BusinessException(AuthApiCode.AUTH_INVALID_CREDENTIALS)

    account_id = account.id
    snapshot_hash = account.password_hash
    await session.rollback()

    if not await verify_password_async(payload.password, snapshot_hash):
        raise BusinessException(AuthApiCode.AUTH_INVALID_CREDENTIALS)

    locked = await get_user_by_id_for_update(session, account_id)
    if locked is None or locked.password_hash != snapshot_hash:
        raise BusinessException(AuthApiCode.AUTH_INVALID_CREDENTIALS)
    if login_email is not None and (
        locked.email is None
        or locked.email_verified_at is None
        or normalize_email(locked.email) != login_email
    ):
        raise BusinessException(AuthApiCode.AUTH_INVALID_CREDENTIALS)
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


async def refresh_session(
    session: AsyncSession,
    *,
    payload: RefreshRequest,
    cookie_refresh_token: str | None,
    settings: Settings,
) -> AuthIssueResult:
    """校验并原子轮换 Refresh Token jti(检测旧 jti 重放时撤销当前会话)"""
    raw_token = (
        cookie_refresh_token
        if payload.token_transport is AuthTransport.COOKIE
        else payload.refresh_token
    )
    if not raw_token:
        raise BusinessException(AuthApiCode.AUTH_REFRESH_TOKEN_REQUIRED)

    try:
        claims = decode_refresh_token(raw_token, settings)
    except InvalidTokenError as exc:
        raise BusinessException(AuthApiCode.AUTH_SESSION_INVALID, cause=exc) from exc

    now = datetime.now(UTC)
    auth_session = await get_session_by_id_for_update(session, claims.session_id)
    if (
        auth_session is None
        or auth_session.user_id != claims.user_id
        or auth_session.revoked_at is not None
        or auth_session.expires_at <= now
    ):
        raise BusinessException(AuthApiCode.AUTH_SESSION_INVALID)

    # 重放检测: 签名合法但 jti 已被轮换淘汰, 立即撤销当前会话并提交
    if auth_session.refresh_jti != claims.jti:
        auth_session.revoked_at = now
        await session.commit()
        raise BusinessException(AuthApiCode.AUTH_SESSION_INVALID)

    account = await get_user_by_id(session, claims.user_id)
    if account is None:
        auth_session.revoked_at = now
        await session.commit()
        raise BusinessException(AuthApiCode.AUTH_SESSION_INVALID)

    if account.status != UserStatus.ACTIVE.value:
        auth_session.revoked_at = now
        await session.commit()
        raise BusinessException(AuthApiCode.AUTH_ACCOUNT_DISABLED)

    new_access = create_access_token(
        user_id=account.id,
        account_type=AccountType(account.account_type),
        role=Role(account.role),
        session_id=auth_session.id,
        settings=settings,
    )
    new_refresh = create_refresh_token(
        user_id=account.id,
        session_id=auth_session.id,
        settings=settings,
    )
    auth_session.refresh_jti = new_refresh.jti
    auth_session.token_transport = payload.token_transport.value
    auth_session.last_refreshed_at = now
    auth_session.expires_at = new_refresh.expires_at
    await session.commit()

    return _build_token_response(
        account=account,
        access_token=new_access.token,
        refresh_token=new_refresh.token,
        transport=payload.token_transport,
        settings=settings,
    )


async def logout_current_session(
    session: AsyncSession,
    *,
    user_id: UUID,
    session_id: UUID,
) -> None:
    """撤销当前活动会话"""
    auth_session = await get_user_session_by_id(session, user_id=user_id, session_id=session_id)
    if auth_session is not None and auth_session.revoked_at is None:
        auth_session.revoked_at = datetime.now(UTC)
        await session.commit()


async def list_user_sessions(
    session: AsyncSession,
    *,
    user_id: UUID,
    current_session_id: UUID,
) -> list[SessionItemResponse]:
    """列出用户当前全部活动会话并标注当前设备"""
    rows = await list_active_sessions(session, user_id=user_id, now=datetime.now(UTC))
    return [
        SessionItemResponse(
            id=row.id,
            token_transport=AuthTransport(row.token_transport),
            ip_address=row.ip_address,
            user_agent=row.user_agent,
            is_current=row.id == current_session_id,
            created_at=row.created_at,
            last_refreshed_at=row.last_refreshed_at,
            expires_at=row.expires_at,
        )
        for row in rows
    ]


async def revoke_target_session(
    session: AsyncSession,
    *,
    user_id: UUID,
    target_session_id: UUID,
) -> None:
    """撤销指定归属会话"""
    auth_session = await get_user_session_by_id(
        session, user_id=user_id, session_id=target_session_id
    )
    if auth_session is None or auth_session.revoked_at is not None:
        raise BusinessException(AuthApiCode.AUTH_SESSION_NOT_FOUND)

    auth_session.revoked_at = datetime.now(UTC)
    await session.commit()


async def require_active_session_for_update(
    session: AsyncSession,
    *,
    user_id: UUID,
    session_id: UUID,
    now: datetime,
) -> None:
    """在账号行锁内锁定并核验当前会话仍有效(与登出/踢除设备严格串行化)"""
    auth_session = await get_session_by_id_for_update(session, session_id)
    if (
        auth_session is None
        or auth_session.user_id != user_id
        or auth_session.revoked_at is not None
        or auth_session.expires_at <= now
    ):
        raise BusinessException(AuthApiCode.AUTH_SESSION_INVALID)


async def change_password(
    session: AsyncSession,
    *,
    user_id: UUID,
    current_session_id: UUID,
    payload: ChangePasswordRequest,
) -> None:
    """修改密码或首次设密(锁外计算 Argon2, 短事务行锁核对原哈希后更新并撤其他会话)"""
    account = await get_user_by_id(session, user_id)
    if account is None:
        raise BusinessException(UserApiCode.USER_NOT_FOUND)

    snapshot_hash = account.password_hash
    await session.rollback()

    if snapshot_hash is not None:
        if payload.current_password is None or not await verify_password_async(
            payload.current_password, snapshot_hash
        ):
            raise BusinessException(AuthApiCode.AUTH_CURRENT_PASSWORD_INVALID)
        if payload.new_password == payload.current_password:
            raise BusinessException(AuthApiCode.AUTH_PASSWORD_UNCHANGED)

    new_hash = await hash_password_async(payload.new_password)

    locked = await get_user_by_id_for_update(session, user_id)
    if locked is None:
        raise BusinessException(UserApiCode.USER_NOT_FOUND)
    if locked.status != UserStatus.ACTIVE.value:
        raise BusinessException(AuthApiCode.AUTH_ACCOUNT_DISABLED)
    if locked.password_hash != snapshot_hash:
        raise BusinessException(AuthApiCode.AUTH_CURRENT_PASSWORD_INVALID)

    now = datetime.now(UTC)
    await require_active_session_for_update(
        session,
        user_id=locked.id,
        session_id=current_session_id,
        now=now,
    )
    locked.password_hash = new_hash
    locked.updated_at = now
    await revoke_other_sessions(
        session,
        user_id=locked.id,
        keep_session_id=current_session_id,
        now=now,
    )
    await session.commit()
