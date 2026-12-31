from datetime import UTC, datetime
from uuid import UUID

from loguru import logger
from redis.asyncio import Redis
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from yuki.common.exceptions import BusinessException
from yuki.core.config import Settings
from yuki.core.mail import EmailSender, MailDeliveryError
from yuki.core.security import hash_password_async, verify_password_async
from yuki.modules.auth.config import AuthSettings
from yuki.modules.auth.constants import AuthApiCode, EmailCodePurpose
from yuki.modules.auth.email_code_store import (
    acquire_email_code_cooldown,
    build_verification_email,
    clear_email_code,
    generate_numeric_code,
    save_email_code,
    verify_and_consume_email_code,
)
from yuki.modules.auth.repository import (
    get_user_session_by_id,
    revoke_all_user_sessions,
    revoke_other_sessions,
)
from yuki.modules.auth.schemas import (
    ChangeEmailRequest,
    ResetPasswordRequest,
    SendChangeEmailCodeRequest,
    SendEmailCodeRequest,
)
from yuki.modules.auth.service import require_active_session_for_update
from yuki.modules.users.constants import (
    UQ_USER_ACCOUNTS_LOWER_EMAIL,
    UserApiCode,
    UserStatus,
    normalize_email,
)
from yuki.modules.users.repository import (
    get_user_by_email,
    get_user_by_id,
    get_user_by_id_for_update,
    get_user_by_verified_email,
)


async def _deliver_email_code(
    redis_client: Redis,
    mail_sender: EmailSender,
    *,
    settings: Settings,
    auth_settings: AuthSettings,
    purpose: EmailCodePurpose,
    email: str,
    user_id: UUID | None = None,
    suppress_failure: bool = False,
) -> None:
    code = generate_numeric_code()
    try:
        await save_email_code(
            redis_client,
            settings=settings,
            purpose=purpose,
            email=email,
            code=code,
            ttl_seconds=auth_settings.auth_email_code_ttl_seconds,
            user_id=user_id,
        )
    except BusinessException:
        if suppress_failure:
            logger.warning("找回密码写入验证码失败, 已静默抑制以防止邮箱枚举")
            return
        raise

    message = build_verification_email(
        app_name=settings.app_name,
        to_email=email,
        purpose=purpose,
        code=code,
        ttl_seconds=auth_settings.auth_email_code_ttl_seconds,
    )
    try:
        await mail_sender.send(message)
    except MailDeliveryError as exc:
        await clear_email_code(
            redis_client,
            settings=settings,
            purpose=purpose,
            email=email,
            clear_cooldown=not suppress_failure,
        )
        if suppress_failure:
            logger.warning("找回密码邮件投递失败, 已保留冷却并统一响应防枚举")
            return
        raise BusinessException(AuthApiCode.AUTH_EMAIL_SEND_FAILED, cause=exc) from exc


async def send_public_email_code(
    session: AsyncSession,
    redis_client: Redis,
    mail_sender: EmailSender,
    *,
    payload: SendEmailCodeRequest,
    settings: Settings,
    auth_settings: AuthSettings,
) -> None:
    """发送注册或找回密码验证码(发信在 DB 事务外执行, 找回密码统一响应防枚举)"""
    normalized = normalize_email(str(payload.email))
    purpose = payload.purpose

    if purpose is EmailCodePurpose.REGISTER:
        if not auth_settings.auth_registration_enabled:
            raise BusinessException(AuthApiCode.AUTH_REGISTRATION_DISABLED)
        existing = await get_user_by_email(session, normalized)
        await session.rollback()
        if existing is not None:
            raise BusinessException(AuthApiCode.AUTH_EMAIL_TAKEN)
        await acquire_email_code_cooldown(
            redis_client,
            settings=settings,
            purpose=purpose,
            email=normalized,
            cooldown_seconds=auth_settings.auth_email_code_cooldown_seconds,
        )
        await _deliver_email_code(
            redis_client,
            mail_sender,
            settings=settings,
            auth_settings=auth_settings,
            purpose=purpose,
            email=normalized,
        )
        return

    # 找回密码先统一执行冷却限制, 仅对活跃且已验证邮箱真实发信, 且发信故障不暴露 503 也不清冷却
    await acquire_email_code_cooldown(
        redis_client,
        settings=settings,
        purpose=purpose,
        email=normalized,
        cooldown_seconds=auth_settings.auth_email_code_cooldown_seconds,
    )
    account = await get_user_by_verified_email(session, normalized)
    should_send = account is not None and account.status == UserStatus.ACTIVE.value
    await session.rollback()
    if not should_send:
        return

    await _deliver_email_code(
        redis_client,
        mail_sender,
        settings=settings,
        auth_settings=auth_settings,
        purpose=purpose,
        email=normalized,
        suppress_failure=True,
    )


async def reset_password_by_email(
    session: AsyncSession,
    redis_client: Redis,
    *,
    payload: ResetPasswordRequest,
    settings: Settings,
    auth_settings: AuthSettings,
) -> None:
    """通过已验证邮箱验证码重置密码并撤销该账号全部活动会话"""
    normalized = normalize_email(str(payload.email))
    verified = await verify_and_consume_email_code(
        redis_client,
        settings=settings,
        purpose=EmailCodePurpose.RESET_PASSWORD,
        email=normalized,
        code=payload.code,
        max_attempts=auth_settings.auth_email_code_max_attempts,
    )
    if not verified:
        raise BusinessException(AuthApiCode.AUTH_EMAIL_CODE_INVALID)

    new_hash = await hash_password_async(payload.new_password)

    account = await get_user_by_verified_email(session, normalized)
    if account is None:
        await session.rollback()
        raise BusinessException(AuthApiCode.AUTH_EMAIL_CODE_INVALID)

    locked = await get_user_by_id_for_update(session, account.id)
    if (
        locked is None
        or locked.email is None
        or locked.email_verified_at is None
        or normalize_email(locked.email) != normalized
    ):
        raise BusinessException(AuthApiCode.AUTH_EMAIL_CODE_INVALID)
    if locked.status != UserStatus.ACTIVE.value:
        raise BusinessException(AuthApiCode.AUTH_ACCOUNT_DISABLED)

    now = datetime.now(UTC)
    locked.password_hash = new_hash
    locked.updated_at = now
    await revoke_all_user_sessions(session, user_id=locked.id, now=now)
    await session.commit()


async def send_change_email_code(
    session: AsyncSession,
    redis_client: Redis,
    mail_sender: EmailSender,
    *,
    user_id: UUID,
    session_id: UUID,
    payload: SendChangeEmailCodeRequest,
    settings: Settings,
    auth_settings: AuthSettings,
) -> None:
    """已登录用户向新邮箱发送绑定/换绑验证码(核验当前会话有效且邮箱可用后发信)"""
    normalized = normalize_email(str(payload.new_email))
    account = await get_user_by_id(session, user_id)
    if account is None:
        raise BusinessException(UserApiCode.USER_NOT_FOUND)
    if account.status != UserStatus.ACTIVE.value:
        raise BusinessException(AuthApiCode.AUTH_ACCOUNT_DISABLED)

    now = datetime.now(UTC)
    auth_session = await get_user_session_by_id(session, user_id=user_id, session_id=session_id)
    if (
        auth_session is None
        or auth_session.revoked_at is not None
        or auth_session.expires_at <= now
    ):
        raise BusinessException(AuthApiCode.AUTH_SESSION_INVALID)

    if account.email is not None and normalize_email(account.email) == normalized:
        raise BusinessException(AuthApiCode.AUTH_EMAIL_UNCHANGED)

    existing = await get_user_by_email(session, normalized)
    await session.rollback()
    if existing is not None:
        raise BusinessException(AuthApiCode.AUTH_EMAIL_TAKEN)

    await acquire_email_code_cooldown(
        redis_client,
        settings=settings,
        purpose=EmailCodePurpose.CHANGE_EMAIL,
        email=normalized,
        cooldown_seconds=auth_settings.auth_email_code_cooldown_seconds,
    )
    await _deliver_email_code(
        redis_client,
        mail_sender,
        settings=settings,
        auth_settings=auth_settings,
        purpose=EmailCodePurpose.CHANGE_EMAIL,
        email=normalized,
        user_id=user_id,
    )


async def change_email(
    session: AsyncSession,
    redis_client: Redis,
    *,
    user_id: UUID,
    current_session_id: UUID,
    payload: ChangeEmailRequest,
    settings: Settings,
    auth_settings: AuthSettings,
) -> None:
    """已登录用户确认绑定/换绑邮箱(已设密账号须验当前密码, 成功后撤销其他设备会话)"""
    normalized = normalize_email(str(payload.new_email))
    account = await get_user_by_id(session, user_id)
    if account is None:
        raise BusinessException(UserApiCode.USER_NOT_FOUND)
    if account.status != UserStatus.ACTIVE.value:
        raise BusinessException(AuthApiCode.AUTH_ACCOUNT_DISABLED)
    if account.email is not None and normalize_email(account.email) == normalized:
        raise BusinessException(AuthApiCode.AUTH_EMAIL_UNCHANGED)

    snapshot_hash = account.password_hash
    conflict = await get_user_by_email(session, normalized)
    await session.rollback()
    if conflict is not None:
        raise BusinessException(AuthApiCode.AUTH_EMAIL_TAKEN)

    if snapshot_hash is not None and (
        payload.current_password is None
        or not await verify_password_async(payload.current_password, snapshot_hash)
    ):
        raise BusinessException(AuthApiCode.AUTH_CURRENT_PASSWORD_INVALID)

    verified = await verify_and_consume_email_code(
        redis_client,
        settings=settings,
        purpose=EmailCodePurpose.CHANGE_EMAIL,
        email=normalized,
        code=payload.code,
        max_attempts=auth_settings.auth_email_code_max_attempts,
        user_id=user_id,
    )
    if not verified:
        raise BusinessException(AuthApiCode.AUTH_EMAIL_CODE_INVALID)

    locked = await get_user_by_id_for_update(session, user_id)
    if locked is None:
        raise BusinessException(UserApiCode.USER_NOT_FOUND)
    if locked.status != UserStatus.ACTIVE.value:
        raise BusinessException(AuthApiCode.AUTH_ACCOUNT_DISABLED)
    if locked.password_hash != snapshot_hash:
        raise BusinessException(AuthApiCode.AUTH_CURRENT_PASSWORD_INVALID)
    if locked.email is not None and normalize_email(locked.email) == normalized:
        raise BusinessException(AuthApiCode.AUTH_EMAIL_UNCHANGED)

    now = datetime.now(UTC)
    await require_active_session_for_update(
        session,
        user_id=locked.id,
        session_id=current_session_id,
        now=now,
    )

    try:
        locked.email = normalized
        locked.email_verified_at = now
        locked.updated_at = now
        await revoke_other_sessions(
            session,
            user_id=locked.id,
            keep_session_id=current_session_id,
            now=now,
        )
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        if UQ_USER_ACCOUNTS_LOWER_EMAIL in str(exc.orig or exc):
            raise BusinessException(AuthApiCode.AUTH_EMAIL_TAKEN, cause=exc) from exc
        raise
