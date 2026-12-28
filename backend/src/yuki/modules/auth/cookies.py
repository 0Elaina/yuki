from fastapi import Response

from yuki.core.config import Settings
from yuki.modules.auth.constants import REFRESH_COOKIE_PATH


def set_refresh_cookie(response: Response, refresh_token: str, settings: Settings) -> None:
    """下发限定在认证路径下的 HttpOnly Refresh Cookie"""
    response.set_cookie(
        key=settings.jwt_refresh_cookie_name,
        value=refresh_token,
        max_age=settings.jwt_refresh_ttl_days * 86400,
        path=REFRESH_COOKIE_PATH,
        domain=settings.cookie_domain,
        secure=settings.cookie_secure,
        httponly=True,
        samesite=settings.cookie_samesite,
    )


def clear_refresh_cookie(response: Response, settings: Settings) -> None:
    """清理 Refresh Cookie"""
    response.delete_cookie(
        key=settings.jwt_refresh_cookie_name,
        path=REFRESH_COOKIE_PATH,
        domain=settings.cookie_domain,
        secure=settings.cookie_secure,
        httponly=True,
        samesite=settings.cookie_samesite,
    )
