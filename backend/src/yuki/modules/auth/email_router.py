from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Request

from yuki.common.auth import CurrentPrincipal, get_app_settings
from yuki.common.response import ApiResponse
from yuki.core.config import Settings
from yuki.core.database import DbSession
from yuki.core.mail import MailSender
from yuki.core.rate_limit import enforce_rate_limit, rate_limit
from yuki.core.redis import RedisClient
from yuki.modules.auth import email_service
from yuki.modules.auth.config import AuthSettings, get_auth_settings
from yuki.modules.auth.schemas import (
    ChangeEmailRequest,
    ResetPasswordRequest,
    SendChangeEmailCodeRequest,
    SendEmailCodeRequest,
)

_default_auth_settings = get_auth_settings()

router = APIRouter()


@router.post(
    "/email-codes",
    summary="发送注册或找回密码邮箱验证码",
    dependencies=[
        Depends(
            rate_limit(
                _default_auth_settings.auth_email_code_rate_limit,
                scope="auth.email_code",
                fail_open=False,
            )
        )
    ],
)
async def send_email_code(
    payload: SendEmailCodeRequest,
    background_tasks: BackgroundTasks,
    session: DbSession,
    redis_client: RedisClient,
    mail_sender: MailSender,
    settings: Annotated[Settings, Depends(get_app_settings)],
    auth_settings: Annotated[AuthSettings, Depends(get_auth_settings)],
) -> ApiResponse[None]:
    await email_service.send_public_email_code(
        session,
        redis_client,
        mail_sender,
        payload=payload,
        background_tasks=background_tasks,
        settings=settings,
        auth_settings=auth_settings,
    )
    return ApiResponse.success()


@router.post(
    "/password/reset",
    summary="通过邮箱验证码重置密码",
    dependencies=[
        Depends(
            rate_limit(
                _default_auth_settings.auth_password_reset_rate_limit,
                scope="auth.password_reset",
                fail_open=False,
            )
        )
    ],
)
async def reset_password(
    payload: ResetPasswordRequest,
    session: DbSession,
    redis_client: RedisClient,
    settings: Annotated[Settings, Depends(get_app_settings)],
    auth_settings: Annotated[AuthSettings, Depends(get_auth_settings)],
) -> ApiResponse[None]:
    await email_service.reset_password_by_email(
        session,
        redis_client,
        payload=payload,
        settings=settings,
        auth_settings=auth_settings,
    )
    return ApiResponse.success()


async def _email_change_code_rate_limit(
    request: Request,
    principal: CurrentPrincipal,
    auth_settings: Annotated[AuthSettings, Depends(get_auth_settings)],
) -> None:
    """按认证主体 user_id 限制换绑邮箱发码频率"""
    await enforce_rate_limit(
        request,
        rule=auth_settings.auth_email_change_rate_limit,
        scope="auth.email_change_code",
        identifier=str(principal.user_id),
        fail_open=False,
    )


async def _email_change_submit_rate_limit(
    request: Request,
    principal: CurrentPrincipal,
    auth_settings: Annotated[AuthSettings, Depends(get_auth_settings)],
) -> None:
    """按认证主体 user_id 限制换绑邮箱确认尝试频率"""
    await enforce_rate_limit(
        request,
        rule=auth_settings.auth_email_change_rate_limit,
        scope="auth.email_change",
        identifier=str(principal.user_id),
        fail_open=False,
    )


@router.post(
    "/email/change-code",
    summary="发送绑定或换绑邮箱验证码",
    dependencies=[Depends(_email_change_code_rate_limit)],
)
async def send_change_email_code(
    payload: SendChangeEmailCodeRequest,
    principal: CurrentPrincipal,
    session: DbSession,
    redis_client: RedisClient,
    mail_sender: MailSender,
    settings: Annotated[Settings, Depends(get_app_settings)],
    auth_settings: Annotated[AuthSettings, Depends(get_auth_settings)],
) -> ApiResponse[None]:
    await email_service.send_change_email_code(
        session,
        redis_client,
        mail_sender,
        user_id=principal.user_id,
        session_id=principal.session_id,
        payload=payload,
        settings=settings,
        auth_settings=auth_settings,
    )
    return ApiResponse.success()


@router.post(
    "/email/change",
    summary="确认绑定或换绑账号邮箱",
    dependencies=[Depends(_email_change_submit_rate_limit)],
)
async def change_email(
    payload: ChangeEmailRequest,
    principal: CurrentPrincipal,
    session: DbSession,
    redis_client: RedisClient,
    settings: Annotated[Settings, Depends(get_app_settings)],
    auth_settings: Annotated[AuthSettings, Depends(get_auth_settings)],
) -> ApiResponse[None]:
    await email_service.change_email(
        session,
        redis_client,
        user_id=principal.user_id,
        current_session_id=principal.session_id,
        payload=payload,
        settings=settings,
        auth_settings=auth_settings,
    )
    return ApiResponse.success()
