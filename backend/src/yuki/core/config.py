from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Literal, Self

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_DEV_JWT_PLACEHOLDER = "dev-only-insecure-jwt-secret-change-me"
_FORBIDDEN_PROD_JWT_SECRETS = frozenset(
    {
        "",
        _DEV_JWT_PLACEHOLDER,
        "replace-with-strong-random-jwt-secret",
    }
)

BASE_ENV_CONFIG = SettingsConfigDict(
    env_file=".env",
    env_file_encoding="utf-8",
    extra="ignore",
)


class AppEnv(StrEnum):
    """应用运行环境"""

    DEVELOPMENT = "development"
    TESTING = "testing"
    PRODUCTION = "production"


class Settings(BaseSettings):
    """后端全局基础设施与安全配置(业务模块专属配置在各模块内独立声明 BaseSettings)"""

    model_config = BASE_ENV_CONFIG

    # 应用基础
    app_name: str = "yuki"
    app_env: AppEnv = AppEnv.DEVELOPMENT
    app_base_url: str = "http://localhost:8000"
    web_base_url: str = "http://localhost:3000"
    console_base_url: str = "http://localhost:3001"
    cors_origins: list[str] = Field(
        default_factory=lambda: ["http://localhost:3000", "http://localhost:3001"]
    )

    # 应用日志
    log_level: str = "INFO"
    log_to_file: bool = True
    log_dir: Path = Path("logs")
    log_json: bool = False
    log_rotation: str = "20 MB"
    log_retention: str = "14 days"

    # PostgreSQL 数据库
    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/yuki_dev"
    database_echo: bool = False
    database_pool_size: int = Field(default=10, ge=1)
    database_max_overflow: int = Field(default=20, ge=0)

    # Redis 缓存与限流
    redis_url: str = "redis://localhost:6379/2"
    redis_key_prefix: str = "yuki:"

    # JWT 与 Refresh Cookie 会话传输(Access 全端走 Bearer, 仅 Web Refresh 走 HttpOnly Cookie)
    jwt_secret_key: SecretStr = SecretStr(_DEV_JWT_PLACEHOLDER)
    jwt_algorithm: str = "HS256"
    jwt_access_ttl_minutes: int = Field(default=20, ge=1)
    jwt_refresh_ttl_days: int = Field(default=14, ge=1)
    jwt_refresh_cookie_name: str = "yuki_refresh_token"
    cookie_secure: bool = False
    cookie_samesite: Literal["lax", "strict", "none"] = "lax"
    cookie_domain: str | None = None

    # BYOK 静态加密主密钥(与 JWT 密钥严格隔离)
    byok_encryption_key: SecretStr = SecretStr("")

    # RustFS(S3 兼容对象存储, 区分内网端点与客户端预签名端点)
    s3_endpoint_url: str = "http://localhost:9000"
    s3_public_endpoint_url: str = "http://localhost:9000"
    s3_access_key: SecretStr = SecretStr("")
    s3_secret_key: SecretStr = SecretStr("")
    s3_public_bucket: str = "yuki-public-dev"
    s3_private_bucket: str = "yuki-private-dev"
    s3_region: str = "us-east-1"
    s3_presign_ttl_seconds: int = Field(default=900, ge=60, le=86400)

    @property
    def is_production(self) -> bool:
        return self.app_env is AppEnv.PRODUCTION

    @property
    def is_testing(self) -> bool:
        return self.app_env is AppEnv.TESTING

    @property
    def limits_redis_uri(self) -> str:
        """转换为 limits 异步 Redis 存储所需的协议前缀"""
        if self.redis_url.startswith("async+"):
            return self.redis_url
        return f"async+{self.redis_url}"

    @model_validator(mode="after")
    def validate_production_security(self) -> Self:
        if self.cookie_samesite == "none" and not self.cookie_secure:
            raise ValueError("COOKIE_SAMESITE=none 时必须启用 COOKIE_SECURE=true")
        if self.is_production:
            jwt_secret = self.jwt_secret_key.get_secret_value().strip()
            if jwt_secret in _FORBIDDEN_PROD_JWT_SECRETS or len(jwt_secret.encode("utf-8")) < 32:
                raise ValueError("生产环境必须配置至少 32 字节的非占位 JWT_SECRET_KEY")
            if not self.cookie_secure:
                raise ValueError("生产环境必须启用 COOKIE_SECURE=true")
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """获取缓存后的全局配置实例"""
    return Settings()
