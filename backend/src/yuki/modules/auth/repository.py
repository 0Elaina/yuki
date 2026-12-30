from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from yuki.core.security import AuthTransport
from yuki.modules.auth.constants import IP_ADDRESS_MAX_LENGTH, USER_AGENT_MAX_LENGTH
from yuki.modules.auth.models import AuthSession


async def create_auth_session(
    session: AsyncSession,
    *,
    session_id: UUID,
    user_id: UUID,
    refresh_jti: UUID,
    token_transport: AuthTransport,
    expires_at: datetime,
    ip_address: str | None = None,
    user_agent: str | None = None,
) -> AuthSession:
    """创建新认证会话记录(仅保存刷新令牌 jti)"""
    record = AuthSession(
        id=session_id,
        user_id=user_id,
        refresh_jti=refresh_jti,
        token_transport=token_transport.value,
        ip_address=ip_address[:IP_ADDRESS_MAX_LENGTH] if ip_address else None,
        user_agent=user_agent[:USER_AGENT_MAX_LENGTH] if user_agent else None,
        expires_at=expires_at,
    )
    session.add(record)
    await session.flush()
    return record


async def get_session_by_id_for_update(
    session: AsyncSession,
    session_id: UUID,
) -> AuthSession | None:
    """加行锁并强制回读最新已提交会话记录(用于刷新轮换、绑定确认与改密串行化)"""
    stmt = (
        select(AuthSession)
        .where(AuthSession.id == session_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    result = await session.execute(stmt)
    return result.scalar_one_or_none()


async def get_user_session_by_id(
    session: AsyncSession,
    *,
    user_id: UUID,
    session_id: UUID,
) -> AuthSession | None:
    """按用户归属查询单条会话记录"""
    stmt = select(AuthSession).where(
        AuthSession.id == session_id,
        AuthSession.user_id == user_id,
    )
    result = await session.execute(stmt)
    return result.scalar_one_or_none()


async def list_active_sessions(
    session: AsyncSession,
    *,
    user_id: UUID,
    now: datetime,
) -> Sequence[AuthSession]:
    """查询用户当前全部未撤销且未过期的活动会话"""
    stmt = (
        select(AuthSession)
        .where(
            AuthSession.user_id == user_id,
            AuthSession.revoked_at.is_(None),
            AuthSession.expires_at > now,
        )
        .order_by(AuthSession.created_at.desc())
    )
    result = await session.execute(stmt)
    return result.scalars().all()


async def revoke_other_sessions(
    session: AsyncSession,
    *,
    user_id: UUID,
    keep_session_id: UUID,
    now: datetime,
) -> None:
    """批量撤销用户除当前会话外的全部活动会话"""
    stmt = (
        update(AuthSession)
        .where(
            AuthSession.user_id == user_id,
            AuthSession.id != keep_session_id,
            AuthSession.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )
    await session.execute(stmt)


async def revoke_all_user_sessions(
    session: AsyncSession,
    *,
    user_id: UUID,
    now: datetime,
) -> None:
    """批量撤销用户全部活动会话"""
    stmt = (
        update(AuthSession)
        .where(
            AuthSession.user_id == user_id,
            AuthSession.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )
    await session.execute(stmt)
