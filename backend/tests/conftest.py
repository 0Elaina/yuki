import math
import os
import re
import time
from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI
from limits import parse
from limits.aio.storage import MemoryStorage
from limits.aio.strategies import MovingWindowRateLimiter
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from yuki.core.config import AppEnv, Settings
from yuki.core.database import Base, create_engine, create_session_factory
from yuki.core.mail import EmailMessage, MailDeliveryError
from yuki.core.rate_limit import RateLimitDecision
from yuki.core.redis import create_redis_client
from yuki.main import create_app
from yuki.modules.auth import models as _auth_models  # noqa: F401
from yuki.modules.users import models as _users_models  # noqa: F401

_CODE_RE = re.compile(r"\b(\d{6})\b")


class MemoryRateLimiter:
    """测试期内存滑动窗口限流器(无需外部 Redis, 保留 fail_open=False 真实限流逻辑)"""

    def __init__(self) -> None:
        self._limiter = MovingWindowRateLimiter(MemoryStorage())

    async def hit(
        self,
        rule: str,
        scope: str,
        identifier: str,
        *,
        fail_open: bool = True,
    ) -> RateLimitDecision:
        _ = fail_open
        limit_item = parse(rule)
        if await self._limiter.hit(limit_item, scope, identifier):
            return RateLimitDecision(allowed=True)
        stats = await self._limiter.get_window_stats(limit_item, scope, identifier)
        retry_after = max(1, math.ceil(stats.reset_time - time.time()))
        return RateLimitDecision(allowed=False, retry_after=retry_after)


class CaptureMailSender:
    """测试期内存邮件捕获器(支持按需模拟通道投递故障)"""

    def __init__(self) -> None:
        self.messages: list[EmailMessage] = []
        self.fail_next: bool = False

    async def send(self, message: EmailMessage) -> None:
        if self.fail_next:
            self.fail_next = False
            raise MailDeliveryError("simulated mail delivery error")
        self.messages.append(message)

    def latest_code_for(self, email: str) -> str:
        target = email.strip().lower()
        for msg in reversed(self.messages):
            if msg.to.strip().lower() == target:
                matched = _CODE_RE.search(msg.text_body)
                if matched:
                    return matched.group(1)
        raise AssertionError(f"未找到发送给 {email} 的 6 位验证码邮件")


def _resolve_test_db_url() -> str | None:
    return os.environ.get("TEST_DATABASE_URL")


def _resolve_test_redis_url() -> str | None:
    return os.environ.get("TEST_REDIS_URL")


_TEST_REDIS_PREFIX = "yuki_test:"


@pytest.fixture
def mail_sender() -> CaptureMailSender:
    return CaptureMailSender()


@pytest.fixture
async def db_engine() -> AsyncIterator[AsyncEngine]:
    url = _resolve_test_db_url()
    if not url:
        pytest.skip("未配置 TEST_DATABASE_URL, 跳过 PostgreSQL 集成测试")

    db_name = (make_url(url).database or "").lower()
    if "test" not in db_name:
        raise RuntimeError(
            f"TEST_DATABASE_URL 必须指向名称含 test 的独立测试库, 拒绝操作: {db_name!r}"
        )

    settings = Settings(
        app_env=AppEnv.TESTING,
        log_to_file=False,
        database_url=url,
        jwt_secret_key=SecretStr("integration-test-jwt-secret-key-0123456789"),
    )
    engine = create_engine(settings)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.execute(
            text("TRUNCATE TABLE auth_sessions, user_identities, user_accounts CASCADE")
        )
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
def db_session_factory(db_engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return create_session_factory(db_engine)


@pytest.fixture
async def redis_client() -> AsyncIterator[Redis]:
    url = _resolve_test_redis_url()
    if not url:
        pytest.skip("未配置 TEST_REDIS_URL, 跳过 Redis 集成测试")

    settings = Settings(
        app_env=AppEnv.TESTING,
        log_to_file=False,
        redis_url=url,
        redis_key_prefix=_TEST_REDIS_PREFIX,
    )
    client = create_redis_client(settings)
    try:
        yield client
    finally:
        keys = [k async for k in client.scan_iter(match=f"{_TEST_REDIS_PREFIX}*")]
        if keys:
            await client.delete(*keys)
        await client.aclose()


def _build_integration_app(
    *,
    db_engine: AsyncEngine,
    db_session_factory: async_sessionmaker[AsyncSession],
    redis_client: Redis,
    mail_sender: CaptureMailSender,
) -> FastAPI:
    db_url = _resolve_test_db_url()
    redis_url = _resolve_test_redis_url()
    assert db_url is not None and redis_url is not None
    settings = Settings(
        app_env=AppEnv.TESTING,
        log_to_file=False,
        database_url=db_url,
        redis_url=redis_url,
        redis_key_prefix=_TEST_REDIS_PREFIX,
        jwt_secret_key=SecretStr("integration-test-jwt-secret-key-0123456789"),
    )
    app = create_app(settings)
    app.state.db_engine = db_engine
    app.state.session_factory = db_session_factory
    app.state.redis = redis_client
    app.state.rate_limiter = MemoryRateLimiter()
    app.state.mail_sender = mail_sender
    return app


@pytest.fixture
def pg_app(
    db_engine: AsyncEngine,
    db_session_factory: async_sessionmaker[AsyncSession],
    redis_client: Redis,
    mail_sender: CaptureMailSender,
) -> FastAPI:
    return _build_integration_app(
        db_engine=db_engine,
        db_session_factory=db_session_factory,
        redis_client=redis_client,
        mail_sender=mail_sender,
    )


@pytest.fixture
async def pg_client(pg_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=pg_app),
        base_url="http://test",
    ) as client:
        yield client


@pytest.fixture
def oauth_app(
    db_engine: AsyncEngine,
    db_session_factory: async_sessionmaker[AsyncSession],
    redis_client: Redis,
    mail_sender: CaptureMailSender,
) -> FastAPI:
    return _build_integration_app(
        db_engine=db_engine,
        db_session_factory=db_session_factory,
        redis_client=redis_client,
        mail_sender=mail_sender,
    )


@pytest.fixture
async def oauth_client(oauth_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=oauth_app),
        base_url="http://test",
        follow_redirects=False,
    ) as client:
        yield client
