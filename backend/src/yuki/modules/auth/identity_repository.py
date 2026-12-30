from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from yuki.modules.auth.constants import OAuthProvider
from yuki.modules.auth.models import UserIdentity


async def get_identity_by_id(
    session: AsyncSession,
    identity_id: UUID,
) -> UserIdentity | None:
    """按主键查询第三方身份绑定记录"""
    stmt = select(UserIdentity).where(UserIdentity.id == identity_id)
    result = await session.execute(stmt)
    return result.scalar_one_or_none()


async def get_identity_by_provider_uid(
    session: AsyncSession,
    *,
    provider: OAuthProvider,
    provider_user_id: str,
) -> UserIdentity | None:
    """按 (provider, provider_user_id) 精确查询第三方身份绑定"""
    stmt = select(UserIdentity).where(
        UserIdentity.provider == provider.value,
        UserIdentity.provider_user_id == provider_user_id,
    )
    result = await session.execute(stmt)
    return result.scalar_one_or_none()


async def get_identity_by_user_and_provider(
    session: AsyncSession,
    *,
    user_id: UUID,
    provider: OAuthProvider,
) -> UserIdentity | None:
    """查询指定用户在某 OAuth 平台的绑定记录"""
    stmt = select(UserIdentity).where(
        UserIdentity.user_id == user_id,
        UserIdentity.provider == provider.value,
    )
    result = await session.execute(stmt)
    return result.scalar_one_or_none()


async def list_identities_by_user(
    session: AsyncSession,
    *,
    user_id: UUID,
) -> Sequence[UserIdentity]:
    """查询用户当前全部已绑定的第三方身份"""
    stmt = (
        select(UserIdentity)
        .where(UserIdentity.user_id == user_id)
        .order_by(UserIdentity.created_at.asc())
    )
    result = await session.execute(stmt)
    return result.scalars().all()


async def create_identity(
    session: AsyncSession,
    *,
    user_id: UUID,
    provider: OAuthProvider,
    provider_user_id: str,
    provider_email: str | None = None,
    provider_username: str | None = None,
) -> UserIdentity:
    """新增第三方 OAuth 身份绑定记录并 flush"""
    identity = UserIdentity(
        user_id=user_id,
        provider=provider.value,
        provider_user_id=provider_user_id,
        provider_email=provider_email,
        provider_username=provider_username,
    )
    session.add(identity)
    await session.flush()
    return identity


async def delete_identity(session: AsyncSession, identity: UserIdentity) -> None:
    """删除单条第三方身份绑定记录"""
    await session.delete(identity)
    await session.flush()
