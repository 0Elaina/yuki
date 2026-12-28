from functools import lru_cache

from pydantic_settings import BaseSettings

from yuki.core.config import BASE_ENV_CONFIG


class AuthSettings(BaseSettings):
    """认证模块专属配置"""

    model_config = BASE_ENV_CONFIG

    auth_registration_enabled: bool = True
    auth_login_rate_limit: str = "10/minute"
    auth_register_rate_limit: str = "5/minute"
    auth_refresh_rate_limit: str = "30/minute"
    auth_password_rate_limit: str = "10/minute"


@lru_cache(maxsize=1)
def get_auth_settings() -> AuthSettings:
    """获取缓存后的认证模块配置"""
    return AuthSettings()
