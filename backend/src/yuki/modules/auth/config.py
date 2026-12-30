from dataclasses import dataclass
from functools import lru_cache

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings

from yuki.core.config import BASE_ENV_CONFIG
from yuki.modules.auth.constants import OAuthProvider


@dataclass(frozen=True, slots=True)
class OAuthCredentials:
    """单个 OAuth 平台的客户端凭据"""

    client_id: str
    client_secret: str


class AuthSettings(BaseSettings):
    """认证模块专属配置"""

    model_config = BASE_ENV_CONFIG

    auth_registration_enabled: bool = True
    auth_login_rate_limit: str = "10/minute"
    auth_register_rate_limit: str = "5/minute"
    auth_refresh_rate_limit: str = "30/minute"
    auth_password_rate_limit: str = "10/minute"
    auth_email_code_rate_limit: str = "10/minute"
    auth_password_reset_rate_limit: str = "10/minute"
    auth_email_change_rate_limit: str = "10/minute"
    auth_oauth_authorize_rate_limit: str = "20/minute"
    auth_oauth_exchange_rate_limit: str = "20/minute"

    # 邮箱验证码生命周期与防爆破限制
    auth_email_code_ttl_seconds: int = Field(default=600, ge=60, le=1800)
    auth_email_code_cooldown_seconds: int = Field(default=60, ge=10, le=300)
    auth_email_code_max_attempts: int = Field(default=5, ge=1, le=20)

    # Google / GitHub OAuth 凭据
    google_client_id: str = ""
    google_client_secret: SecretStr = SecretStr("")
    github_client_id: str = ""
    github_client_secret: SecretStr = SecretStr("")

    # OAuth 临时态与跨端回调白名单
    oauth_state_ttl_seconds: int = Field(default=300, ge=60, le=900)
    oauth_ticket_ttl_seconds: int = Field(default=60, ge=15, le=300)
    oauth_allowed_redirect_schemes: list[str] = Field(default_factory=lambda: ["yuki"])
    oauth_allow_loopback_redirect: bool = True

    def get_oauth_credentials(self, provider: OAuthProvider) -> OAuthCredentials | None:
        """返回指定平台已配置的客户端凭据, 未完整配置时返回 None"""
        if provider is OAuthProvider.GOOGLE:
            cid = self.google_client_id.strip()
            secret = self.google_client_secret.get_secret_value().strip()
        elif provider is OAuthProvider.GITHUB:
            cid = self.github_client_id.strip()
            secret = self.github_client_secret.get_secret_value().strip()
        else:
            return None
        if not cid or not secret:
            return None
        return OAuthCredentials(client_id=cid, client_secret=secret)

    def enabled_oauth_providers(self) -> list[OAuthProvider]:
        """列出当前服务端已完整配置并启用的 OAuth 平台"""
        return [
            provider
            for provider in OAuthProvider
            if self.get_oauth_credentials(provider) is not None
        ]


@lru_cache(maxsize=1)
def get_auth_settings() -> AuthSettings:
    """获取缓存后的认证模块配置"""
    return AuthSettings()
