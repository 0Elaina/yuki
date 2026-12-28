from datetime import UTC, datetime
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

    fields = payload.model_fields_set
    if "display_name" in fields and payload.display_name is not None:
        account.display_name = payload.display_name
    if "email" in fields:
        account.email = str(payload.email) if payload.email is not None else None
    if "avatar_url" in fields:
        account.avatar_url = payload.avatar_url

    if fields:
        account.updated_at = datetime.now(UTC)
        await session.commit()
        await session.refresh(account)

    return UserProfileResponse.from_account(account)
