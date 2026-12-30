from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from asgi_correlation_id import CorrelationIdMiddleware
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from loguru import logger

from yuki.core.config import Settings, get_settings
from yuki.core.database import create_engine, create_session_factory
from yuki.core.exceptions import register_exception_handlers
from yuki.core.logging import setup_logging
from yuki.core.mail import create_email_sender
from yuki.core.rate_limit import create_rate_limiter
from yuki.core.redis import create_redis_client
from yuki.core.storage import create_storage
from yuki.core.taskiq import broker
from yuki.router import root_router


def create_app(settings: Settings | None = None) -> FastAPI:
    """组装 FastAPI 应用实例(配置、日志、生命周期、中间件、异常与根路由)"""
    resolved_settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        setup_logging(resolved_settings)
        db_engine = create_engine(resolved_settings)
        redis_client = create_redis_client(resolved_settings)

        app.state.settings = resolved_settings
        app.state.db_engine = db_engine
        app.state.session_factory = create_session_factory(db_engine)
        app.state.redis = redis_client
        app.state.rate_limiter = create_rate_limiter(resolved_settings)
        app.state.storage = create_storage(resolved_settings)
        app.state.mail_sender = create_email_sender(resolved_settings)

        broker_started = False
        if not resolved_settings.is_testing and not broker.is_worker_process:
            await broker.startup()
            broker_started = True

        logger.info("应用启动完成 [env={}]", resolved_settings.app_env.value)
        try:
            yield
        finally:
            if broker_started:
                await broker.shutdown()
            await redis_client.aclose()
            await db_engine.dispose()
            logger.info("应用已优雅关闭")

    app = FastAPI(
        title=resolved_settings.app_name,
        lifespan=lifespan,
        docs_url=None if resolved_settings.is_production else "/docs",
        redoc_url=None if resolved_settings.is_production else "/redoc",
        openapi_url=None if resolved_settings.is_production else "/openapi.json",
    )
    app.state.settings = resolved_settings

    app.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Request-ID"],
    )
    app.add_middleware(CorrelationIdMiddleware, header_name="X-Request-ID")

    register_exception_handlers(app)
    app.include_router(root_router)
    return app


app = create_app()
