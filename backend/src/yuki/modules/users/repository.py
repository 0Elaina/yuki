from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from yuki.core.security import AccountType, Role
from yuki.modules.users.constants import UserStatus
from yuki.modules.users.models import UserAccount


async def get_user_by_id(session: AsyncSession, user_id: UUID) -> UserAccount | None:
    """按主键查询用户账号"""
    stmt = select(UserAccount).where(UserAccount.id == user_id)
    result = await session.execute(stmt)
    return result.scalar_one_or_none()


async def get_user_by_id_for_update(session: AsyncSession, user_id: UUID) -> UserAccount | None:
    """加行锁并强制回读最新已提交状态(用于登录签发与改密串行化)"""
    stmt = (
        select(UserAccount)
        .where(UserAccount.id == user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    result = await session.execute(stmt)
    return result.scalar_one_or_none()


async def get_user_by_username(session: AsyncSession, username: str) -> UserAccount | None:
    """按大小写不敏感用户名查询用户账号"""
    stmt = select(UserAccount).where(func.lower(UserAccount.username) == username.lower())
    result = await session.execute(stmt)
    return result.scalar_one_or_none()


async def create_user_account(
    session: AsyncSession,
    *,
    username: str,
    display_name: str,
    password_hash: str | None,
    email: str | None = None,
    avatar_url: str | None = None,
    account_type: AccountType = AccountType.USER,
    role: Role = Role.USER,
    status: UserStatus = UserStatus.ACTIVE,
) -> UserAccount:
    """新建用户账号记录并 flush 获取主键与服务端默认时间"""
    account = UserAccount(
        username=username,
        display_name=display_name,
        email=email,
        avatar_url=avatar_url,
        password_hash=password_hash,
        account_type=account_type.value,
        role=role.value,
        status=status.value,
    )
    session.add(account)
    await session.flush()
    return account
