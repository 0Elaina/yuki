import secrets
from uuid import UUID

from loguru import logger
from pydantic import BaseModel, ValidationError
from redis.asyncio import Redis
from redis.exceptions import RedisError

from yuki.common.codes import CommonApiCode
from yuki.common.exceptions import BusinessException
from yuki.core.config import Settings
from yuki.core.redis import redis_key
from yuki.modules.auth.constants import OAuthMode, OAuthProvider

_REDIS_ERRORS = (RedisError, OSError, TimeoutError)


class OAuthStatePayload(BaseModel):
    """存于 Redis 的短期 OAuth 授权态(含上游 PKCE 与客户端 PKCE 挑战码)"""

    provider: OAuthProvider
    mode: OAuthMode
    code_verifier: str
    client_code_challenge: str
    redirect_uri: str
    user_id: UUID | None = None
    session_id: UUID | None = None


class OAuthTicketPayload(BaseModel):
    """存于 Redis 的 60 秒一次性跨端登录换票凭据"""

    user_id: UUID
    identity_id: UUID
    provider: OAuthProvider
    client_code_challenge: str


class OAuthBindTicketPayload(BaseModel):
    """存于 Redis 的 60 秒一次性待确认绑定凭据(需发起端带 Bearer 与 verifier 提交)"""

    user_id: UUID
    session_id: UUID
    provider: OAuthProvider
    provider_user_id: str
    provider_email: str | None = None
    provider_username: str | None = None
    client_code_challenge: str


async def _save_payload(
    redis_client: Redis,
    *,
    settings: Settings,
    namespace: str,
    payload: BaseModel,
    ttl_seconds: int,
) -> str:
    token = secrets.token_urlsafe(32)
    key = redis_key(settings, "oauth", namespace, token)
    try:
        await redis_client.set(key, payload.model_dump_json(), ex=ttl_seconds)
    except _REDIS_ERRORS as exc:
        logger.warning("写入 OAuth {} 到 Redis 失败: {}", namespace, type(exc).__name__)
        raise BusinessException(CommonApiCode.SERVICE_UNAVAILABLE, cause=exc) from exc
    return token


async def _consume_payload[T: BaseModel](
    redis_client: Redis,
    *,
    settings: Settings,
    namespace: str,
    token: str,
    model_cls: type[T],
) -> T | None:
    key = redis_key(settings, "oauth", namespace, token)
    try:
        raw = await redis_client.getdel(key)
    except _REDIS_ERRORS as exc:
        logger.warning("消费 OAuth {} 失败: {}", namespace, type(exc).__name__)
        raise BusinessException(CommonApiCode.SERVICE_UNAVAILABLE, cause=exc) from exc
    if not raw:
        return None
    try:
        return model_cls.model_validate_json(raw)
    except ValidationError:
        return None


async def save_oauth_state(
    redis_client: Redis,
    *,
    settings: Settings,
    payload: OAuthStatePayload,
    ttl_seconds: int,
) -> str:
    """生成随机 state 并写入 Redis(失败直接报 503, 绝不降级)"""
    return await _save_payload(
        redis_client,
        settings=settings,
        namespace="state",
        payload=payload,
        ttl_seconds=ttl_seconds,
    )


async def consume_oauth_state(
    redis_client: Redis,
    *,
    settings: Settings,
    state: str,
) -> OAuthStatePayload | None:
    """原子读取并销毁 OAuth state(GETDEL 保证单次消费)"""
    return await _consume_payload(
        redis_client,
        settings=settings,
        namespace="state",
        token=state,
        model_cls=OAuthStatePayload,
    )


async def save_oauth_ticket(
    redis_client: Redis,
    *,
    settings: Settings,
    payload: OAuthTicketPayload,
    ttl_seconds: int,
) -> str:
    """生成一次性登录换票 ticket 并写入 Redis"""
    return await _save_payload(
        redis_client,
        settings=settings,
        namespace="ticket",
        payload=payload,
        ttl_seconds=ttl_seconds,
    )


async def consume_oauth_ticket(
    redis_client: Redis,
    *,
    settings: Settings,
    ticket: str,
) -> OAuthTicketPayload | None:
    """原子读取并销毁一次性登录换票 ticket(GETDEL 防止重放)"""
    return await _consume_payload(
        redis_client,
        settings=settings,
        namespace="ticket",
        token=ticket,
        model_cls=OAuthTicketPayload,
    )


async def save_oauth_bind_ticket(
    redis_client: Redis,
    *,
    settings: Settings,
    payload: OAuthBindTicketPayload,
    ttl_seconds: int,
) -> str:
    """生成一次性绑定确认 ticket 并写入独立命名空间"""
    return await _save_payload(
        redis_client,
        settings=settings,
        namespace="bind_ticket",
        payload=payload,
        ttl_seconds=ttl_seconds,
    )


async def consume_oauth_bind_ticket(
    redis_client: Redis,
    *,
    settings: Settings,
    ticket: str,
) -> OAuthBindTicketPayload | None:
    """原子读取并销毁一次性绑定确认 ticket(与登录 ticket 命名空间隔离)"""
    return await _consume_payload(
        redis_client,
        settings=settings,
        namespace="bind_ticket",
        token=ticket,
        model_cls=OAuthBindTicketPayload,
    )
