from typing import Annotated

from fastapi import Depends, Request
from redis.asyncio import Redis

from yuki.core.config import Settings


def create_redis_client(settings: Settings) -> Redis:
    """创建原生异步 Redis 客户端"""
    return Redis.from_url(
        settings.redis_url,
        encoding="utf-8",
        decode_responses=True,
    )


def redis_key(settings: Settings, *parts: str) -> str:
    """按项目前缀拼接 Redis 键名以隔离共享实例数据"""
    suffix = ":".join(part.strip(":") for part in parts if part)
    return f"{settings.redis_key_prefix}{suffix}"


def get_redis(request: Request) -> Redis:
    """从应用生命周期状态获取共享异步 Redis 客户端"""
    client: Redis = request.app.state.redis
    return client


RedisClient = Annotated[Redis, Depends(get_redis)]
