import asyncio
import base64
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Annotated
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlparse
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import Depends
from pydantic import SecretStr, ValidationError
from redis.exceptions import AuthenticationError
from redis.exceptions import ConnectionError as RedisConnectionError
from uuid_utils import uuid7

from yuki.common.auth import (
    AccountType,
    AuthPrincipal,
    CurrentPrincipal,
    OptionalPrincipal,
    Role,
    require_account_type,
    require_roles,
)
from yuki.common.codes import CommonApiCode
from yuki.common.exceptions import BusinessException
from yuki.common.response import ApiResponse
from yuki.common.schemas import BaseSchema
from yuki.core.config import AppEnv, MailProvider, Settings
from yuki.core.logging import _format_sanitized_message, setup_logging
from yuki.core.mail import (
    ConsoleEmailSender,
    EmailMessage,
    MailDeliveryError,
    ResendEmailSender,
    SmtpEmailSender,
    create_email_sender,
)
from yuki.core.net import UnsafeUrlError, create_http_client, validate_outbound_url
from yuki.core.rate_limit import create_rate_limiter
from yuki.core.security import (
    InvalidTokenError,
    create_access_token,
    create_refresh_token,
    decode_access_token,
    decode_refresh_token,
    decrypt_secret,
    encrypt_secret,
    hash_password,
    verify_password,
)
from yuki.core.storage import StorageDeleteError, create_storage
from yuki.core.taskiq import broker, result_backend
from yuki.main import create_app


def _test_settings(*, jwt_secret: str = "test-only-custom-jwt-secret-0123456789") -> Settings:
    return Settings(
        app_env=AppEnv.TESTING,
        log_to_file=False,
        jwt_secret_key=SecretStr(jwt_secret),
        s3_endpoint_url="http://rustfs-internal:9000",
        s3_public_endpoint_url="https://s3.yuki.example.com",
        s3_access_key=SecretStr("test-access"),
        s3_secret_key=SecretStr("test-secret"),
    )


def test_production_rejects_empty_and_placeholder_jwt_secrets() -> None:
    for bad_secret in (
        "",
        "short-secret",
        "dev-only-insecure-jwt-secret-change-me",
        "replace-with-strong-random-jwt-secret",
    ):
        with pytest.raises(ValidationError, match="JWT_SECRET_KEY"):
            Settings(
                app_env=AppEnv.PRODUCTION,
                jwt_secret_key=SecretStr(bad_secret),
                cookie_secure=True,
                mail_provider=MailProvider.RESEND,
                resend_api_key=SecretStr("re_test_key"),
                mail_from_email="noreply@yuki.example.com",
            )

    # 生产环境未开 cookie_secure 或任意环境 samesite=none 配 cookie_secure=false 均须拒绝
    with pytest.raises(ValidationError, match="COOKIE_SECURE"):
        Settings(
            app_env=AppEnv.PRODUCTION,
            jwt_secret_key=SecretStr("prod-random-secret-key-with-at-least-32-bytes-ok"),
            cookie_secure=False,
            mail_provider=MailProvider.RESEND,
            resend_api_key=SecretStr("re_test_key"),
            mail_from_email="noreply@yuki.example.com",
        )
    with pytest.raises(ValidationError, match="COOKIE_SAMESITE=none"):
        Settings(app_env=AppEnv.DEVELOPMENT, cookie_samesite="none", cookie_secure=False)

    # 生产环境禁止 console 邮件通道; smtp/resend 缺凭据或 TLS 冲突均须拒绝
    with pytest.raises(ValidationError, match="MAIL_PROVIDER=console"):
        Settings(
            app_env=AppEnv.PRODUCTION,
            jwt_secret_key=SecretStr("prod-random-secret-key-with-at-least-32-bytes-ok"),
            cookie_secure=True,
            mail_provider=MailProvider.CONSOLE,
        )
    with pytest.raises(ValidationError, match="SMTP_USE_TLS"):
        Settings(
            app_env=AppEnv.DEVELOPMENT,
            mail_provider=MailProvider.SMTP,
            smtp_host="smtp.example.com",
            smtp_use_tls=True,
            smtp_start_tls=True,
        )

    valid = Settings(
        app_env=AppEnv.PRODUCTION,
        jwt_secret_key=SecretStr("prod-random-secret-key-with-at-least-32-bytes-ok"),
        cookie_secure=True,
        mail_provider=MailProvider.RESEND,
        resend_api_key=SecretStr("re_test_key"),
        mail_from_email="noreply@yuki.example.com",
    )
    assert valid.is_production is True

    # 验证直接从 .env.example 加载开发配置可正常签发 JWT
    dev_from_template = Settings(_env_file=".env.example")  # type: ignore[call-arg]
    uid = UUID(bytes=uuid7().bytes)
    sid = UUID(bytes=uuid7().bytes)
    issued = create_access_token(
        user_id=uid,
        account_type=AccountType.USER,
        role=Role.USER,
        session_id=sid,
        settings=dev_from_template,
    )
    assert decode_access_token(issued.token, dev_from_template).user_id == uid


async def test_health_and_request_id_header() -> None:
    app = create_app(_test_settings())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.get("/health")
        assert resp.status_code == 200
        assert resp.json() == {"code": "SUCCESS", "message": "响应成功", "data": {"status": "ok"}}
        assert "x-request-id" in resp.headers

        valid_id = str(uuid4())
        resp_echo = await client.get("/health", headers={"X-Request-ID": valid_id})
        assert resp_echo.headers["x-request-id"] == valid_id

        resp_sanitized = await client.get("/health", headers={"X-Request-ID": "not-a-uuid"})
        assert resp_sanitized.headers["x-request-id"] != "not-a-uuid"


async def test_exception_handlers_cors_500_and_response_envelope() -> None:
    app = create_app(_test_settings())

    @app.get("/_test/biz")
    async def _biz() -> ApiResponse[None]:
        raise BusinessException(
            CommonApiCode.TOO_MANY_REQUESTS,
            headers={"Retry-After": "42"},
            cause=RuntimeError("do-not-dump-raw-secret"),
        )

    @app.get("/_test/val")
    async def _val(count: int) -> ApiResponse[int]:
        return ApiResponse.success(count)

    @app.get("/_test/boom")
    async def _boom() -> ApiResponse[None]:
        raise RuntimeError("sensitive internal trace")

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://test",
    ) as client:
        r_biz = await client.get("/_test/biz")
        assert r_biz.status_code == 429
        assert r_biz.headers["retry-after"] == "42"
        assert r_biz.json()["code"] == "TOO_MANY_REQUESTS"
        assert "errors" not in r_biz.json()

        r_val = await client.get("/_test/val")
        body_val = r_val.json()
        assert r_val.status_code == 422
        assert body_val["code"] == "VALIDATION_ERROR"
        assert body_val["errors"][0]["field"] == "count"

        r_404 = await client.get("/_test/not-found")
        assert r_404.status_code == 404
        assert r_404.json()["code"] == "NOT_FOUND"
        assert "x-request-id" in r_404.headers

        r_500 = await client.get("/_test/boom", headers={"Origin": "http://localhost:3000"})
        assert r_500.status_code == 500
        assert r_500.json() == {"code": "INTERNAL_ERROR", "message": "系统内部错误", "data": None}
        assert "sensitive" not in r_500.text
        assert "x-request-id" in r_500.headers
        assert r_500.headers["access-control-allow-origin"] == "http://localhost:3000"

        r_500_evil = await client.get("/_test/boom", headers={"Origin": "https://evil.example"})
        assert r_500_evil.status_code == 500
        assert "access-control-allow-origin" not in r_500_evil.headers


async def test_jwt_stateless_auth_uses_app_settings_and_rejects_malformed_headers() -> None:
    # 故意使用独立于全局默认值的密钥且不覆写 get_settings, 验证鉴权统一读取 app.state.settings
    settings = _test_settings(jwt_secret="isolated-app-instance-secret-key-987654321")
    app = create_app(settings)

    @app.get("/_test/me")
    async def _me(principal: CurrentPrincipal) -> ApiResponse[dict[str, str]]:
        return ApiResponse.success({"user_id": str(principal.user_id)})

    @app.get("/_test/optional")
    async def _opt(principal: OptionalPrincipal) -> ApiResponse[dict[str, str | None]]:
        return ApiResponse.success({"user_id": str(principal.user_id) if principal else None})

    @app.get("/_test/b-end")
    async def _b_end(
        principal: Annotated[AuthPrincipal, Depends(require_account_type(AccountType.ADMIN))],
        _role: Annotated[AuthPrincipal, Depends(require_roles(Role.ADMIN))],
    ) -> ApiResponse[dict[str, str]]:
        return ApiResponse.success({"account_type": principal.account_type.value})

    uid = UUID(bytes=uuid7().bytes)
    sid = UUID(bytes=uuid7().bytes)
    user_access = create_access_token(
        user_id=uid,
        account_type=AccountType.USER,
        role=Role.USER,
        session_id=sid,
        settings=settings,
    )
    admin_access = create_access_token(
        user_id=uid,
        account_type=AccountType.ADMIN,
        role=Role.ADMIN,
        session_id=sid,
        settings=settings,
    )
    refresh = create_refresh_token(user_id=uid, session_id=sid, settings=settings)

    assert decode_access_token(user_access.token, settings).jti == user_access.jti
    assert decode_refresh_token(refresh.token, settings).jti == refresh.jti
    with pytest.raises(InvalidTokenError):
        decode_access_token(refresh.token, settings)
    with pytest.raises(InvalidTokenError):
        decode_refresh_token(user_access.token, settings)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (await client.get("/_test/me")).status_code == 401
        r_me = await client.get(
            "/_test/me", headers={"Authorization": f"Bearer {user_access.token}"}
        )
        assert r_me.status_code == 200 and r_me.json()["data"]["user_id"] == str(uid)

        # 缺失 Authorization 时为游客; 格式错误或非 Bearer 方案一律 401
        r_guest = await client.get("/_test/optional")
        assert r_guest.status_code == 200 and r_guest.json()["data"]["user_id"] is None
        for bad_header in ("Bearer broken", "Bearer ", "Basic dXNlcjpwYXNz", ""):
            resp = await client.get("/_test/optional", headers={"Authorization": bad_header})
            assert resp.status_code == 401, bad_header

        assert (
            await client.get(
                "/_test/b-end", headers={"Authorization": f"Bearer {user_access.token}"}
            )
        ).status_code == 403
        assert (
            await client.get(
                "/_test/b-end", headers={"Authorization": f"Bearer {admin_access.token}"}
            )
        ).status_code == 200


def test_password_hash_byok_aes_gcm_and_base_schema() -> None:
    hashed = hash_password("yuki-pass-2026")
    assert verify_password("yuki-pass-2026", hashed)
    assert not verify_password("wrong-pass", hashed)

    key_b64 = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
    encrypted = encrypt_secret("sk-test-secret", key_b64)
    assert encrypted != "sk-test-secret"
    assert decrypt_secret(encrypted, key_b64) == "sk-test-secret"

    @dataclass
    class _FakeOrm:
        name: str

    class _DemoSchema(BaseSchema):
        name: str

    assert _DemoSchema.model_validate(_FakeOrm(name="yuki")).name == "yuki"


async def test_s3_presign_content_length_rfc5987_and_delete_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = create_storage(_test_settings())

    with pytest.raises(ValueError):
        await storage.presign_put(
            bucket=storage.private_bucket,
            key="temp/empty.bin",
            content_type="application/octet-stream",
            content_length=0,
        )

    put_url = await storage.presign_put(
        bucket=storage.private_bucket,
        key="temp/sample.pdf",
        content_type="application/pdf",
        content_length=1024,
    )
    assert put_url.startswith("https://s3.yuki.example.com/yuki-private-dev/temp/sample.pdf?")
    signed_headers = parse_qs(urlparse(put_url).query)["X-Amz-SignedHeaders"][0]
    assert "content-length" in signed_headers and "content-type" in signed_headers

    get_url = await storage.presign_get(
        bucket=storage.private_bucket,
        key="temp/sample.pdf",
        download_filename='简历 "2026"\r\n.pdf',
    )
    disposition = parse_qs(urlparse(get_url).query)["response-content-disposition"][0]
    assert "\r" not in disposition and "\n" not in disposition
    assert "filename*=UTF-8''" in disposition
    assert storage.public_object_url("avatar/u1.webp") == (
        "https://s3.yuki.example.com/yuki-public-dev/avatar/u1.webp"
    )

    monkeypatch.setattr(storage, "delete_objects", AsyncMock(return_value=["img/locked.png"]))
    with pytest.raises(StorageDeleteError) as exc_info:
        await storage.delete_object(bucket=storage.public_bucket, key="img/locked.png")
    assert exc_info.value.failed_keys == ["img/locked.png"]

    # 验证 copy_object 透传 CopySourceIfMatch 与 ContentType
    mock_copy = AsyncMock()

    @asynccontextmanager
    async def _fake_client(*, public_endpoint: bool = False) -> AsyncIterator[object]:
        assert public_endpoint is False

        class _Client:
            copy_object = mock_copy

        yield _Client()

    monkeypatch.setattr(storage, "_client", _fake_client)
    await storage.copy_object(
        source_bucket=storage.private_bucket,
        source_key="temp/u1.png",
        dest_bucket=storage.public_bucket,
        dest_key="img/u1.png",
        content_type="image/png",
        source_etag='"etag-v1"',
    )
    mock_copy.assert_awaited_once_with(
        CopySource={"Bucket": storage.private_bucket, "Key": "temp/u1.png"},
        Bucket=storage.public_bucket,
        Key="img/u1.png",
        ContentType="image/png",
        MetadataDirective="REPLACE",
        CopySourceIfMatch='"etag-v1"',
    )


async def test_rate_limiter_never_flips_denied_request_and_supports_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    limiter = create_rate_limiter(_test_settings())

    # 1. 已判超限后 get_window_stats 失败, 仍必须拒绝(仅省略 retry_after)
    monkeypatch.setattr(limiter._limiter, "hit", AsyncMock(return_value=False))
    monkeypatch.setattr(
        limiter._limiter,
        "get_window_stats",
        AsyncMock(side_effect=RedisConnectionError("redis down")),
    )
    decision = await limiter.hit("5/minute", "auth.login", "1.2.3.4", fail_open=True)
    assert decision.allowed is False
    assert decision.retry_after is None
    assert decision.storage_unavailable is False

    # 2. 存储故障时按 fail_open 策略区分放行与拒绝
    monkeypatch.setattr(
        limiter._limiter,
        "hit",
        AsyncMock(side_effect=RedisConnectionError("redis down")),
    )
    d_open = await limiter.hit("5/minute", "general", "1.2.3.4", fail_open=True)
    assert d_open.allowed is True and d_open.storage_unavailable is True

    d_closed = await limiter.hit("5/minute", "auth.login", "1.2.3.4", fail_open=False)
    assert d_closed.allowed is False and d_closed.storage_unavailable is True

    # 3. 认证错误属于配置故障, 即使 fail_open=True 也不得静默放行
    monkeypatch.setattr(
        limiter._limiter,
        "hit",
        AsyncMock(side_effect=AuthenticationError("invalid password")),
    )
    with pytest.raises(AuthenticationError):
        await limiter.hit("5/minute", "general", "1.2.3.4", fail_open=True)


def test_uvicorn_access_log_strips_query_string_and_taskiq_limits() -> None:
    record = logging.LogRecord(
        name="uvicorn.access",
        level=logging.INFO,
        pathname="",
        lineno=0,
        msg='%s - "%s %s HTTP/%s" %d',
        args=(
            "127.0.0.1:5000",
            "GET",
            "/api/v1/auth/oauth/google/callback?code=sec&state=st",
            "1.1",
            302,
        ),
        exc_info=None,
    )
    sanitized = _format_sanitized_message(record)
    assert "/api/v1/auth/oauth/google/callback" in sanitized
    assert "code=sec" not in sanitized and "state=st" not in sanitized

    setup_logging(_test_settings())
    assert logging.getLogger("httpx").level == logging.WARNING
    assert logging.getLogger("httpcore").level == logging.WARNING

    assert result_backend.result_ex_time == 3600
    assert broker.maxlen == 10_000


async def test_ssrf_validation_and_transport_connect_enforcement() -> None:
    assert await validate_outbound_url("https://1.1.1.1/v1") == "https://1.1.1.1/v1"

    blocked_urls = [
        "http://1.1.1.1/v1",
        "https://127.0.0.1:8000/health",
        "https://10.0.0.1/internal",
        "https://100.64.0.1/cgnat",
        "https://169.254.169.254/latest/meta-data",
        "https://224.0.0.1/multicast",
        "https://[::1]/local",
        "https://[::ffff:127.0.0.1]/mapped",
        "https://[::ffff:100.64.0.1]/mapped-cgnat",
        "ftp://1.1.1.1/file",
    ]
    for bad_url in blocked_urls:
        with pytest.raises(UnsafeUrlError):
            await validate_outbound_url(bad_url)

    # 验证建连传输层直接阻断内网地址与非允许协议
    async with create_http_client() as client:
        assert client.follow_redirects is False
        with pytest.raises(UnsafeUrlError):
            await client.get("http://1.1.1.1/v1")
        with pytest.raises(UnsafeUrlError):
            await client.get("https://127.0.0.1:8000/health")
        with pytest.raises(UnsafeUrlError):
            await client.get("https://169.254.169.254/latest/meta-data")


async def test_mail_senders_console_smtp_and_resend() -> None:
    msg = EmailMessage(
        to="user@example.com",
        subject="Yuki 验证码",
        text_body="您的验证码是 123456",
    )

    console_sender = create_email_sender(_test_settings())
    assert isinstance(console_sender, ConsoleEmailSender)
    await console_sender.send(msg)

    smtp_settings = Settings(
        app_env=AppEnv.TESTING,
        mail_provider=MailProvider.SMTP,
        mail_from_email="noreply@yuki.example.com",
        mail_from_name="Yuki",
        smtp_host="smtp.example.com",
        smtp_port=587,
        smtp_username="mailer",
        smtp_password=SecretStr("secret"),
    )
    smtp_sender = create_email_sender(smtp_settings)
    assert isinstance(smtp_sender, SmtpEmailSender)
    with patch("yuki.core.mail.aiosmtplib.send", new_callable=AsyncMock) as mock_smtp:
        await smtp_sender.send(msg)
        mock_smtp.assert_awaited_once()
        sent_mime = mock_smtp.call_args.args[0]
        assert sent_mime["To"] == "user@example.com"
        assert sent_mime["Subject"] == "Yuki 验证码"
        assert mock_smtp.call_args.kwargs["hostname"] == "smtp.example.com"

    with (
        patch("yuki.core.mail.aiosmtplib.send", side_effect=OSError("connect failed")),
        pytest.raises(MailDeliveryError),
    ):
        await smtp_sender.send(msg)

    async def _hanging_smtp(*_: object, **__: object) -> None:
        await asyncio.sleep(1.0)

    fast_timeout_smtp = SmtpEmailSender(
        from_name="Yuki",
        from_email="noreply@yuki.example.com",
        host="smtp.example.com",
        port=587,
        username="",
        password="",
        use_tls=False,
        start_tls=True,
        timeout=0.05,
    )
    with (
        patch("yuki.core.mail.aiosmtplib.send", side_effect=_hanging_smtp),
        pytest.raises(MailDeliveryError),
    ):
        await fast_timeout_smtp.send(msg)

    captured_auth: list[str] = []

    def _resend_handler(request: httpx.Request) -> httpx.Response:
        captured_auth.append(request.headers.get("authorization", ""))
        return httpx.Response(200, json={"id": "email_123"})

    resend_sender = ResendEmailSender(
        from_name="Yuki",
        from_email="noreply@yuki.example.com",
        api_key="re_live_secret",
        base_url="https://api.resend.com",
        timeout=5.0,
        transport=httpx.MockTransport(_resend_handler),
    )
    await resend_sender.send(msg)
    assert captured_auth == ["Bearer re_live_secret"]

    failing_resend = ResendEmailSender(
        from_name="Yuki",
        from_email="noreply@yuki.example.com",
        api_key="re_live_secret",
        base_url="https://api.resend.com",
        timeout=5.0,
        transport=httpx.MockTransport(lambda _: httpx.Response(502, text="bad gateway")),
    )
    with pytest.raises(MailDeliveryError):
        await failing_resend.send(msg)
