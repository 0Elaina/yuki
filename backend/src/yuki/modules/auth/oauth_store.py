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
    """存于 Redis 的短期 OAuth 授权态(含 PKCE 校验器与模式)"""

    provider: OAuthProvider
    mode: OAuthMode
    code_verifier: str
    redirect_uri: str
    user_id: UUID | None = None


class OAuthTicketPayload(BaseModel):
    """存于 Redis 的 60 秒一次性跨端换票凭据"""

    user_id: UUID
    provider: OAuthProvider


async def save_oauth_state(
    redis_client: Redis,
    *,
    settings: Settings,
    payload: OAuthStatePayload,
    ttl_seconds: int,
) -> str:
    """生成随机 state 并写入 Redis(失败直接报 503, 绝不降级)"""
    state = secrets.token_urlsafe(32)
    key = redis_key(settings, "oauth", "state", state)
    try:
        await redis_client.set(key, payload.model_dump_json(), ex=ttl_seconds)
    except _REDIS_ERRORS as exc:
        logger.warning("写入 OAuth state 到 Redis 失败: {}", type(exc).__name__)
        raise BusinessException(CommonApiCode.SERVICE_UNAVAILABLE, cause=exc) from exc
    return state


async def consume_oauth_state(
    redis_client: Redis,
    *,
    settings: Settings,
    state: str,
) -> OAuthStatePayload | None:
    """原子读取并销毁 OAuth state(GETDEL 保证单次消费)"""
    key = redis_key(settings, "oauth", "state", state)
    try:
        raw = await redis_client.getdel(key)
    except _REDIS_ERRORS as exc:
        logger.warning("消费 OAuth state 失败: {}", type(exc).__name__)
        raise BusinessException(CommonApiCode.SERVICE_UNAVAILABLE, cause=exc) from exc
    if not raw:
        return None
    try:
        return OAuthStatePayload.model_validate_json(raw)
    except ValidationError:
        return None


async def save_oauth_ticket(
    redis_client: Redis,
    *,
    settings: Settings,
    payload: OAuthTicketPayload,
    ttl_seconds: int,
) -> str:
    """生成一次性换票 ticket 并写入 Redis"""
    ticket = secrets.token_urlsafe(32)
    key = redis_key(settings, "oauth", "ticket", ticket)
    try:
        await redis_client.set(key, payload.model_dump_json(), ex=ttl_seconds)
    except _REDIS_ERRORS as exc:
        logger.warning("写入 OAuth ticket 到 Redis 失败: {}", type(exc).__name__)
        raise BusinessException(CommonApiCode.SERVICE_UNAVAILABLE, cause=exc) from exc
    return ticket


async def consume_oauth_ticket(
    redis_client: Redis,
    *,
    settings: Settings,
    ticket: str,
) -> OAuthTicketPayload | None:
    """原子读取并销毁一次性换票 ticket(GETDEL 防止重放)"""
    key = redis_key(settings, "oauth", "ticket", ticket)
    try:
        raw = await redis_client.getdel(key)
    except _REDIS_ERRORS as exc:
        logger.warning("消费 OAuth ticket 失败: {}", type(exc).__name__)
        raise BusinessException(CommonApiCode.SERVICE_UNAVAILABLE, cause=exc) from exc
    if not raw:
        return None
    try:
        return OAuthTicketPayload.model_validate_json(raw)
    except ValidationError:
        return None
