from fastapi import APIRouter

from yuki.common.auth import CurrentPrincipal
from yuki.common.response import ApiResponse
from yuki.core.database import DbSession
from yuki.modules.users import service
from yuki.modules.users.schemas import UpdateProfileRequest, UserProfileResponse

router = APIRouter(prefix="/users", tags=["users"])


@router.get("/me", summary="获取当前用户资料")
async def get_me(
    principal: CurrentPrincipal,
    session: DbSession,
) -> ApiResponse[UserProfileResponse]:
    profile = await service.get_profile(session, principal.user_id)
    return ApiResponse.success(profile)


@router.patch("/me", summary="更新当前用户资料")
async def update_me(
    payload: UpdateProfileRequest,
    principal: CurrentPrincipal,
    session: DbSession,
) -> ApiResponse[UserProfileResponse]:
    profile = await service.update_profile(session, principal.user_id, payload)
    return ApiResponse.success(profile)
