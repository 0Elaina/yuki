import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from fastapi import Request
from limits import parse
from limits.aio.storage import RedisStorage
from limits.aio.strategies import MovingWindowRateLimiter
from limits.errors import StorageError
from loguru import logger
from redis.exceptions import (
    AuthenticationError,
)
from redis.exceptions import (
    ConnectionError as RedisConnectionError,
)
from redis.exceptions import (
    TimeoutError as RedisTimeoutError,
)

from yuki.common.codes import CommonApiCode
from yuki.common.exceptions import BusinessException
from yuki.core.config import Settings

_TRANSIENT_STORAGE_ERRORS = (
    StorageError,
    RedisConnectionError,
    RedisTimeoutError,
    OSError,
    TimeoutError,
)


class RateLimitKeyFn(Protocol):
    """限流维度键提取协议"""

    def __call__(self, request: Request) -> str: ...


@dataclass(frozen=True, slots=True)
class RateLimitDecision:
    """限流判定结果"""

    allowed: bool
    retry_after: int | None = None
    storage_unavailable: bool = False


def default_client_ip(request: Request) -> str:
    """读取客户端连接 IP(生产环境反代场景由 Uvicorn --proxy-headers 仅信任反代写入)"""
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


class AsyncRateLimiter:
    """基于 limits 异步滑动窗口的 Redis 限流器"""

    def __init__(self, settings: Settings) -> None:
        key_prefix = f"{settings.redis_key_prefix}ratelimit"
        self._storage = RedisStorage(
            uri=settings.limits_redis_uri,
            implementation="redispy",
            key_prefix=key_prefix,
        )
        self._limiter = MovingWindowRateLimiter(self._storage)

    async def hit(
        self,
        rule: str,
        scope: str,
        identifier: str,
        *,
        fail_open: bool = True,
    ) -> RateLimitDecision:
        """扣减一次额度, 已判超限绝不翻盘, 仅对存储连接故障执行降级策略"""
        limit_item = parse(rule)
        try:
            allowed = await self._limiter.hit(limit_item, scope, identifier)
        except AuthenticationError:
            raise
        except _TRANSIENT_STORAGE_ERRORS as exc:
            logger.warning(
                "限流存储不可用 [scope={}, fail_open={}]: {}",
                scope,
                fail_open,
                type(exc).__name__,
            )
            return RateLimitDecision(allowed=fail_open, storage_unavailable=True)

        if allowed:
            return RateLimitDecision(allowed=True)

        retry_after: int | None = None
        try:
            stats = await self._limiter.get_window_stats(limit_item, scope, identifier)
            retry_after = max(1, math.ceil(stats.reset_time - time.time()))
        except _TRANSIENT_STORAGE_ERRORS as exc:
            logger.warning("读取限流窗口重置时间失败 [scope={}]: {}", scope, type(exc).__name__)

        return RateLimitDecision(allowed=False, retry_after=retry_after)


def create_rate_limiter(settings: Settings) -> AsyncRateLimiter:
    """创建全局异步限流器实例"""
    return AsyncRateLimiter(settings)


async def enforce_rate_limit(
    request: Request,
    *,
    rule: str,
    scope: str,
    identifier: str,
    fail_open: bool = True,
) -> None:
    """执行一次限流校验并在超限或故障拒绝时抛出标准业务异常"""
    limiter: AsyncRateLimiter = request.app.state.rate_limiter
    decision = await limiter.hit(
        rule=rule,
        scope=scope,
        identifier=identifier,
        fail_open=fail_open,
    )
    if not decision.allowed:
        if decision.storage_unavailable:
            raise BusinessException(CommonApiCode.SERVICE_UNAVAILABLE)
        headers = (
            {"Retry-After": str(decision.retry_after)} if decision.retry_after is not None else None
        )
        raise BusinessException(CommonApiCode.TOO_MANY_REQUESTS, headers=headers)


def rate_limit(
    rule: str,
    *,
    scope: str,
    key_fn: RateLimitKeyFn = default_client_ip,
    fail_open: bool = True,
) -> Callable[..., object]:
    """生成 FastAPI 路由级限流依赖(防爆破路由可显式传 fail_open=False)"""
    parse(rule)

    async def _dependency(request: Request) -> None:
        await enforce_rate_limit(
            request,
            rule=rule,
            scope=scope,
            identifier=key_fn(request),
            fail_open=fail_open,
        )

    return _dependency
