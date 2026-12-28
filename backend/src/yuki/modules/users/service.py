from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from yuki.common.exceptions import BusinessException
from yuki.modules.users.constants import UserApiCode
from yuki.modules.users.repository import get_user_by_id
from yuki.modules.users.schemas import UpdateProfileRequest, UserProfileResponse


async def get_profile(session: AsyncSession, user_id: UUID) -> UserProfileResponse:
    """查询指定用户的个人基础资料"""
    account = await get_user_by_id(session, user_id)
    if account is None:
        raise BusinessException(UserApiCode.USER_NOT_FOUND)
    return UserProfileResponse.from_account(account)


async def update_profile(
    session: AsyncSession,
    user_id: UUID,
    payload: UpdateProfileRequest,
) -> UserProfileResponse:
    """按 PATCH 语义更新当前用户资料"""
    account = await get_user_by_id(session, user_id)
    if account is None:
        raise BusinessException(UserApiCode.USER_NOT_FOUND)

    updates = payload.model_dump(exclude_unset=True)
    if updates:
        for field_name, value in updates.items():
            if field_name == "email" and value is not None:
                value = str(value)
            setattr(account, field_name, value)
        await session.commit()

    return UserProfileResponse.from_account(account)
