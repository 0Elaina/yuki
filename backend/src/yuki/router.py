import asyncio

from fastapi import APIRouter, Request, Response
from loguru import logger
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from yuki.common.codes import CommonApiCode
from yuki.common.response import ApiResponse
from yuki.modules.auth.router import router as auth_router
from yuki.modules.users.router import router as users_router

root_router = APIRouter()
api_v1_router = APIRouter(prefix="/api/v1")


async def _check_database(engine: AsyncEngine) -> str:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return "ok"
    except Exception as exc:
        logger.warning("数据库就绪探测失败: {!r}", exc)
        return "error"


async def _check_redis(redis_client: Redis) -> str:
    try:
        await redis_client.ping()  # type: ignore[misc]
        return "ok"
    except Exception as exc:
        logger.warning("Redis 就绪探测失败: {!r}", exc)
        return "error"


@root_router.get("/health", tags=["system"])
async def health_live() -> ApiResponse[dict[str, str]]:
    """存活探针(不依赖外部组件)"""
    return ApiResponse.success({"status": "ok"})


@root_router.get("/health/ready", tags=["system"])
async def health_ready(request: Request, response: Response) -> ApiResponse[dict[str, object]]:
    """就绪探针(并发探测 PostgreSQL 与 Redis 连通性)"""
    db_engine: AsyncEngine = request.app.state.db_engine
    redis_client: Redis = request.app.state.redis

    db_status, redis_status = await asyncio.gather(
        _check_database(db_engine),
        _check_redis(redis_client),
    )
    checks = {"database": db_status, "redis": redis_status}

    if db_status == "ok" and redis_status == "ok":
        return ApiResponse.success({"status": "ok", "checks": checks})

    response.status_code = int(CommonApiCode.SERVICE_UNAVAILABLE.http_status)
    return ApiResponse(
        code=CommonApiCode.SERVICE_UNAVAILABLE.code,
        message=CommonApiCode.SERVICE_UNAVAILABLE.message,
        data={"status": "degraded", "checks": checks},
    )


# 后续各业务模块的 v1 子路由统一挂载至 api_v1_router
api_v1_router.include_router(auth_router)
api_v1_router.include_router(users_router)
root_router.include_router(api_v1_router)
