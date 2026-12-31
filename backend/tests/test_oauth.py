import asyncio
import secrets
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from authlib.integrations.httpx_client._compat import httpx2
from authlib.oauth2.rfc7636 import create_s256_code_challenge
from fastapi import FastAPI
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.conftest import CaptureMailSender
from yuki.common.exceptions import BusinessException
from yuki.core.config import AppEnv, Settings
from yuki.core.security import decode_access_token
from yuki.modules.auth import oauth_service
from yuki.modules.auth.config import AuthSettings, OAuthCredentials, get_auth_settings
from yuki.modules.auth.constants import OAuthProvider
from yuki.modules.auth.oauth_client import (
    OAuthUserProfile,
    fetch_oauth_profile,
    validate_oauth_redirect_uri,
)
from yuki.modules.auth.oauth_schemas import OAuthBindConfirmRequest
from yuki.modules.auth.oauth_store import OAuthBindTicketPayload, save_oauth_bind_ticket
from yuki.modules.users.constants import UserStatus
from yuki.modules.users.repository import get_user_by_email


def _oauth_auth_settings(*, registration_enabled: bool = True) -> AuthSettings:
    return AuthSettings(
        auth_registration_enabled=registration_enabled,
        google_client_id="google-cid",
        google_client_secret=SecretStr("google-secret"),
        github_client_id="github-cid",
        github_client_secret=SecretStr("github-secret"),
        oauth_allowed_redirect_schemes=["yuki"],
        oauth_allow_loopback_redirect=True,
    )


def _pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    return verifier, create_s256_code_challenge(verifier)


def test_redirect_uri_allowlist_and_open_redirect_defense() -> None:
    settings = Settings(app_env=AppEnv.TESTING, log_to_file=False)
    auth_settings = _oauth_auth_settings()

    for valid_uri in (
        "http://localhost:3000/auth/callback",
        "http://localhost:3001/console/callback?next=/",
        "yuki://auth/callback",
        "http://127.0.0.1:43210/auth/callback",
        "http://[::1]:54321/cb",
    ):
        assert (
            validate_oauth_redirect_uri(valid_uri, settings=settings, auth_settings=auth_settings)
            == valid_uri
        )

    for invalid_uri in (
        "https://evil.example/cb",
        "http://localhost:3000.evil.com/cb",
        "http://localhost:3000@evil.com/cb",
        "http://127.0.0.1:80/cb",
        "http://127.0.0.1/cb",
        "http://[::1/cb",
        "http://localhost:3000/cb#frag",
        "evil://auth/callback",
        "javascript:alert(1)",
        "http://localhost:3000/cb\r\nX-Injected: 1",
    ):
        with pytest.raises(BusinessException) as exc_info:
            validate_oauth_redirect_uri(invalid_uri, settings=settings, auth_settings=auth_settings)
        assert exc_info.value.api_code.code == "AUTH_OAUTH_REDIRECT_URI_INVALID", invalid_uri


async def test_fetch_oauth_profile_real_authlib_httpx2_and_timeout() -> None:
    """保留真实 Authlib AsyncOAuth2Client 与 httpx2.Timeout, 仅用 MockTransport 模拟上游端点"""

    def _github_handler(request: httpx2.Request) -> httpx2.Response:
        if str(request.url) == "https://github.com/login/oauth/access_token":
            return httpx2.Response(
                200,
                json={"access_token": "gho_test_token", "token_type": "bearer"},
            )
        if str(request.url) == "https://api.github.com/user":
            assert request.headers.get("authorization") == "Bearer gho_test_token"
            return httpx2.Response(
                200,
                json={
                    "id": 9001,
                    "login": "elaina_gh",
                    "name": "Elaina",
                    "email": None,
                    "avatar_url": "https://avatars.githubusercontent.com/u/9001",
                },
            )
        if str(request.url) == "https://api.github.com/user/emails":
            return httpx2.Response(
                200,
                json=[
                    {"email": "alt@example.com", "primary": False, "verified": True},
                    {"email": "primary@example.com", "primary": True, "verified": True},
                ],
            )
        return httpx2.Response(404)

    profile = await fetch_oauth_profile(
        provider=OAuthProvider.GITHUB,
        credentials=OAuthCredentials(client_id="cid", client_secret="sec"),
        callback_url="http://localhost:8000/api/v1/auth/oauth/github/callback",
        code="real-code",
        code_verifier="v" * 48,
        transport=httpx2.MockTransport(_github_handler),
    )
    assert profile.provider is OAuthProvider.GITHUB
    assert profile.provider_user_id == "9001"
    assert profile.username == "elaina_gh"
    assert profile.email == "primary@example.com"
    assert profile.email_verified is True
    assert profile.avatar_url == "https://avatars.githubusercontent.com/u/9001"

    def _google_cases_handler(request: httpx2.Request) -> httpx2.Response:
        if str(request.url) == "https://oauth2.googleapis.com/token":
            body = request.content.decode("utf-8")
            tok = "tok_ext" if "code=ext" in body else ("tok_hd" if "code=hd" in body else "tok_g")
            return httpx2.Response(200, json={"access_token": tok, "token_type": "bearer"})
        if str(request.url) == "https://openidconnect.googleapis.com/v1/userinfo":
            auth = request.headers.get("authorization", "")
            if auth == "Bearer tok_ext":
                return httpx2.Response(
                    200,
                    json={"sub": "g-ext", "email": "u@external.org", "email_verified": True},
                )
            if auth == "Bearer tok_hd":
                return httpx2.Response(
                    200,
                    json={
                        "sub": "g-hd",
                        "email": "u@corp.example",
                        "email_verified": True,
                        "hd": "corp.example",
                    },
                )
            return httpx2.Response(
                200,
                json={"sub": "g-gmail", "email": "u@gmail.com", "email_verified": True},
            )
        return httpx2.Response(404)

    g_ext = await fetch_oauth_profile(
        provider=OAuthProvider.GOOGLE,
        credentials=OAuthCredentials(client_id="cid", client_secret="sec"),
        callback_url="http://localhost:8000/api/v1/auth/oauth/google/callback",
        code="ext",
        code_verifier="v" * 48,
        transport=httpx2.MockTransport(_google_cases_handler),
    )
    assert g_ext.email == "u@external.org" and g_ext.email_verified is False

    g_hd = await fetch_oauth_profile(
        provider=OAuthProvider.GOOGLE,
        credentials=OAuthCredentials(client_id="cid", client_secret="sec"),
        callback_url="http://localhost:8000/api/v1/auth/oauth/google/callback",
        code="hd",
        code_verifier="v" * 48,
        transport=httpx2.MockTransport(_google_cases_handler),
    )
    assert g_hd.email == "u@corp.example" and g_hd.email_verified is True

    g_gmail = await fetch_oauth_profile(
        provider=OAuthProvider.GOOGLE,
        credentials=OAuthCredentials(client_id="cid", client_secret="sec"),
        callback_url="http://localhost:8000/api/v1/auth/oauth/google/callback",
        code="gmail",
        code_verifier="v" * 48,
        transport=httpx2.MockTransport(_google_cases_handler),
    )
    assert g_gmail.email == "u@gmail.com" and g_gmail.email_verified is True

    def _github_emails_502_handler(request: httpx2.Request) -> httpx2.Response:
        if str(request.url) == "https://github.com/login/oauth/access_token":
            return httpx2.Response(200, json={"access_token": "gho_502", "token_type": "bearer"})
        if str(request.url) == "https://api.github.com/user":
            return httpx2.Response(200, json={"id": 9002, "login": "gh_fail", "email": None})
        if str(request.url) == "https://api.github.com/user/emails":
            return httpx2.Response(502, text="bad gateway")
        return httpx2.Response(404)

    with pytest.raises(BusinessException) as gh_err:
        await fetch_oauth_profile(
            provider=OAuthProvider.GITHUB,
            credentials=OAuthCredentials(client_id="cid", client_secret="sec"),
            callback_url="http://localhost:8000/api/v1/auth/oauth/github/callback",
            code="gh-502",
            code_verifier="v" * 48,
            transport=httpx2.MockTransport(_github_emails_502_handler),
        )
    assert gh_err.value.api_code.code == "AUTH_OAUTH_EXCHANGE_FAILED"

    def _timeout_handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("upstream timed out", request=request)

    with pytest.raises(BusinessException) as exc_info:
        await fetch_oauth_profile(
            provider=OAuthProvider.GOOGLE,
            credentials=OAuthCredentials(client_id="cid", client_secret="sec"),
            callback_url="http://localhost:8000/api/v1/auth/oauth/google/callback",
            code="slow-code",
            code_verifier="v" * 48,
            transport=httpx2.MockTransport(_timeout_handler),
        )
    assert exc_info.value.api_code.code == "AUTH_OAUTH_EXCHANGE_FAILED"


async def test_oauth_login_pkce_ticket_exchange_replay_and_unbind_invalidation(
    oauth_app: FastAPI,
    oauth_client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    oauth_app.dependency_overrides[get_auth_settings] = _oauth_auth_settings

    google_profile = OAuthUserProfile(
        provider=OAuthProvider.GOOGLE,
        provider_user_id="google-sub-1001",
        email="elaina@gmail.com",
        username=None,
        display_name="Elaina",
        avatar_url="https://lh3.googleusercontent.com/a/avatar.png",
        email_verified=True,
    )

    async def _fake_fetch(**_: object) -> OAuthUserProfile:
        return google_profile

    monkeypatch.setattr(oauth_service, "fetch_oauth_profile", _fake_fetch)
    try:
        r_prov = await oauth_client.get("/api/v1/auth/oauth/providers")
        assert r_prov.status_code == 200
        assert r_prov.json()["data"]["providers"] == ["google", "github"]

        # 1. Android Deep Link 发起 Google 授权(带客户端 S256 PKCE)
        verifier1, challenge1 = _pkce_pair()
        r_auth = await oauth_client.post(
            "/api/v1/auth/oauth/google/authorize",
            json={"redirect_uri": "yuki://auth/callback", "code_challenge": challenge1},
        )
        assert r_auth.status_code == 200
        auth_qs = parse_qs(urlsplit(r_auth.json()["data"]["authorize_url"]).query)
        assert auth_qs["code_challenge_method"] == ["S256"]
        state = auth_qs["state"][0]

        r_cb = await oauth_client.get(
            "/api/v1/auth/oauth/google/callback",
            params={"code": "provider-code-1", "state": state},
        )
        assert r_cb.status_code == 302
        ticket = parse_qs(urlsplit(r_cb.headers["location"]).query)["ticket"][0]

        # 同一 state 重放必须返回 401 JSON
        r_state_replay = await oauth_client.get(
            "/api/v1/auth/oauth/google/callback",
            params={"code": "provider-code-1", "state": state},
        )
        assert r_state_replay.status_code == 401
        assert r_state_replay.json()["code"] == "AUTH_OAUTH_STATE_INVALID"

        # 2. 截获者使用错误 code_verifier 换票必须失败(且消耗一次性票)
        r_wrong_verifier = await oauth_client.post(
            "/api/v1/auth/oauth/exchange",
            json={
                "ticket": ticket,
                "code_verifier": secrets.token_urlsafe(48),
                "token_transport": "body",
            },
        )
        assert r_wrong_verifier.status_code == 401
        assert r_wrong_verifier.json()["code"] == "AUTH_OAUTH_TICKET_INVALID"

        # 3. 正确 verifier 换票成功(命中已创建的账号)
        verifier2, challenge2 = _pkce_pair()
        r_auth2 = await oauth_client.post(
            "/api/v1/auth/oauth/google/authorize",
            json={
                "redirect_uri": "http://localhost:3000/auth/callback",
                "code_challenge": challenge2,
            },
        )
        state2 = parse_qs(urlsplit(r_auth2.json()["data"]["authorize_url"]).query)["state"][0]
        r_cb2 = await oauth_client.get(
            "/api/v1/auth/oauth/google/callback",
            params={"code": "provider-code-2", "state": state2},
        )
        ticket2 = parse_qs(urlsplit(r_cb2.headers["location"]).query)["ticket"][0]

        r_ex2 = await oauth_client.post(
            "/api/v1/auth/oauth/exchange",
            json={
                "ticket": ticket2,
                "code_verifier": verifier2,
                "token_transport": "cookie",
            },
        )
        assert r_ex2.status_code == 200
        ex_data = r_ex2.json()["data"]
        assert ex_data["user"]["username"] == "elaina"
        assert ex_data["user"]["email"] == "elaina@gmail.com"
        assert ex_data["user"]["email_verified_at"] is not None
        assert ex_data["refresh_token"] is None
        assert "HttpOnly" in r_ex2.headers.get("set-cookie", "")
        h_user = {"Authorization": f"Bearer {ex_data['access_token']}"}

        # 4. 回调签发新登录票后:
        # 4a. 纯 OAuth 账号未设密码前禁止解绑唯一 Google 身份
        r_unbind_last = await oauth_client.delete("/api/v1/auth/identities/google", headers=h_user)
        assert r_unbind_last.status_code == 400
        assert r_unbind_last.json()["code"] == "AUTH_LAST_LOGIN_METHOD"

        # 4b. 签发新登录票后补设密码并解绑 Google -> 先前签发的登录票失效
        verifier3, challenge3 = _pkce_pair()
        r_auth3 = await oauth_client.post(
            "/api/v1/auth/oauth/google/authorize",
            json={
                "redirect_uri": "http://localhost:3000/auth/callback",
                "code_challenge": challenge3,
            },
        )
        state3 = parse_qs(urlsplit(r_auth3.json()["data"]["authorize_url"]).query)["state"][0]
        r_cb3 = await oauth_client.get(
            "/api/v1/auth/oauth/google/callback",
            params={"code": "provider-code-3", "state": state3},
        )
        ticket3 = parse_qs(urlsplit(r_cb3.headers["location"]).query)["ticket"][0]

        assert (
            await oauth_client.post(
                "/api/v1/auth/password",
                headers=h_user,
                json={"new_password": "OAuthPass!123"},
            )
        ).status_code == 200
        assert (
            await oauth_client.delete("/api/v1/auth/identities/google", headers=h_user)
        ).status_code == 200

        r_stale_ticket = await oauth_client.post(
            "/api/v1/auth/oauth/exchange",
            json={
                "ticket": ticket3,
                "code_verifier": verifier3,
                "token_transport": "body",
            },
        )
        assert r_stale_ticket.status_code == 401
        assert r_stale_ticket.json()["code"] == "AUTH_OAUTH_TICKET_INVALID"
    finally:
        oauth_app.dependency_overrides.clear()


async def test_oauth_registration_disabled_and_denied_callback(
    oauth_app: FastAPI,
    oauth_client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    oauth_app.dependency_overrides[get_auth_settings] = lambda: _oauth_auth_settings(
        registration_enabled=False
    )

    async def _fake_github(**_: object) -> OAuthUserProfile:
        return OAuthUserProfile(
            provider=OAuthProvider.GITHUB,
            provider_user_id="gh-9999",
            email="new@example.com",
            username="newcomer",
            display_name="Newcomer",
            avatar_url=None,
        )

    monkeypatch.setattr(oauth_service, "fetch_oauth_profile", _fake_github)
    try:
        _, challenge = _pkce_pair()
        r_auth = await oauth_client.post(
            "/api/v1/auth/oauth/github/authorize",
            json={
                "redirect_uri": "http://127.0.0.1:45678/callback",
                "code_challenge": challenge,
            },
        )
        state = parse_qs(urlsplit(r_auth.json()["data"]["authorize_url"]).query)["state"][0]
        r_cb = await oauth_client.get(
            "/api/v1/auth/oauth/github/callback",
            params={"code": "gh-code", "state": state},
        )
        assert r_cb.status_code == 302
        assert parse_qs(urlsplit(r_cb.headers["location"]).query)["error"] == [
            "AUTH_REGISTRATION_DISABLED"
        ]

        r_auth2 = await oauth_client.post(
            "/api/v1/auth/oauth/github/authorize",
            json={
                "redirect_uri": "http://127.0.0.1:45678/callback",
                "code_challenge": challenge,
            },
        )
        state2 = parse_qs(urlsplit(r_auth2.json()["data"]["authorize_url"]).query)["state"][0]
        r_denied = await oauth_client.get(
            "/api/v1/auth/oauth/github/callback",
            params={"error": "access_denied", "state": state2},
        )
        assert r_denied.status_code == 302
        assert parse_qs(urlsplit(r_denied.headers["location"]).query)["error"] == [
            "AUTH_OAUTH_DENIED"
        ]
    finally:
        oauth_app.dependency_overrides.clear()


async def test_oauth_bind_confirm_session_check_and_concurrent_conflict(
    oauth_app: FastAPI,
    oauth_client: httpx.AsyncClient,
    mail_sender: CaptureMailSender,
    db_session_factory: async_sessionmaker[AsyncSession],
    redis_client: Redis,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    oauth_app.dependency_overrides[get_auth_settings] = _oauth_auth_settings

    github_profile = OAuthUserProfile(
        provider=OAuthProvider.GITHUB,
        provider_user_id="gh-uid-42",
        email="dev@example.com",
        username="dev42",
        display_name="Dev 42",
        avatar_url=None,
        email_verified=True,
    )

    async def _fake_fetch(**_: object) -> OAuthUserProfile:
        return github_profile

    monkeypatch.setattr(oauth_service, "fetch_oauth_profile", _fake_fetch)
    try:
        # 1. 邮箱验证注册用户 A 与用户 B
        assert (
            await oauth_client.post(
                "/api/v1/auth/email-codes",
                json={"email": "bind_a@example.com", "purpose": "register"},
            )
        ).status_code == 200
        r_a = await oauth_client.post(
            "/api/v1/auth/register",
            json={
                "email": "bind_a@example.com",
                "code": mail_sender.latest_code_for("bind_a@example.com"),
                "password": "Pass@2026!",
                "token_transport": "body",
            },
        )
        assert (
            await oauth_client.post(
                "/api/v1/auth/email-codes",
                json={"email": "bind_b@example.com", "purpose": "register"},
            )
        ).status_code == 200
        r_b = await oauth_client.post(
            "/api/v1/auth/register",
            json={
                "email": "bind_b@example.com",
                "code": mail_sender.latest_code_for("bind_b@example.com"),
                "password": "Pass@2026!",
                "token_transport": "body",
            },
        )
        tok_a = r_a.json()["data"]["access_token"]
        tok_b = r_b.json()["data"]["access_token"]
        h_a = {"Authorization": f"Bearer {tok_a}"}
        h_b = {"Authorization": f"Bearer {tok_b}"}

        # 2. 用户 A 发起绑定 -> 回调仅签发 bind_ticket(此时数据库尚未写入绑定)
        ver_a, ch_a = _pkce_pair()
        r_bind_start = await oauth_client.post(
            "/api/v1/auth/identities/github/bind",
            headers=h_a,
            json={"redirect_uri": "http://localhost:3000/settings", "code_challenge": ch_a},
        )
        assert r_bind_start.status_code == 200
        st_a = parse_qs(urlsplit(r_bind_start.json()["data"]["authorize_url"]).query)["state"][0]
        r_cb_a = await oauth_client.get(
            "/api/v1/auth/oauth/github/callback", params={"code": "c1", "state": st_a}
        )
        assert r_cb_a.status_code == 302
        bind_ticket_a = parse_qs(urlsplit(r_cb_a.headers["location"]).query)["ticket"][0]

        # 确认前数据库未写入绑定
        assert (await oauth_client.get("/api/v1/auth/identities", headers=h_a)).json()["data"] == []

        # 跨用户(用户 B)试图拿 A 的 bind_ticket 提交必须被拒绝(同时消耗一次性票)
        r_hijack = await oauth_client.post(
            "/api/v1/auth/identities/bind/confirm",
            headers=h_b,
            json={"ticket": bind_ticket_a, "code_verifier": ver_a},
        )
        assert r_hijack.status_code == 401
        assert r_hijack.json()["code"] == "AUTH_OAUTH_TICKET_INVALID"

        # 2b. 原用户 A 重新通过完整 HTTP 路径(bind -> callback -> bind/confirm)成功绑定 GitHub
        ver_a2, ch_a2 = _pkce_pair()
        r_bind_a2 = await oauth_client.post(
            "/api/v1/auth/identities/github/bind",
            headers=h_a,
            json={"redirect_uri": "http://localhost:3000/settings", "code_challenge": ch_a2},
        )
        assert r_bind_a2.status_code == 200
        st_a2 = parse_qs(urlsplit(r_bind_a2.json()["data"]["authorize_url"]).query)["state"][0]
        r_cb_a2 = await oauth_client.get(
            "/api/v1/auth/oauth/github/callback", params={"code": "c1-ok", "state": st_a2}
        )
        assert r_cb_a2.status_code == 302
        bind_ticket_ok = parse_qs(urlsplit(r_cb_a2.headers["location"]).query)["ticket"][0]
        r_confirm_ok = await oauth_client.post(
            "/api/v1/auth/identities/bind/confirm",
            headers=h_a,
            json={"ticket": bind_ticket_ok, "code_verifier": ver_a2},
        )
        assert r_confirm_ok.status_code == 200
        assert r_confirm_ok.json()["data"]["provider"] == "github"
        assert r_confirm_ok.json()["data"]["provider_username"] == "dev42"

        # 2c. 随后解绑以清空 A 的 GitHub, 供下方双会话并发争用测试复用
        assert (
            await oauth_client.delete("/api/v1/auth/identities/github", headers=h_a)
        ).status_code == 200

        # 3. 并发双会话争用同一 GitHub 身份: 一方成功、另一方返回 409(无 MissingGreenlet)
        settings: Settings = oauth_app.state.settings
        p_a = decode_access_token(tok_a, settings)
        p_b = decode_access_token(tok_b, settings)
        v_ca, c_ca = _pkce_pair()
        v_cb, c_cb = _pkce_pair()
        t_ca = await save_oauth_bind_ticket(
            redis_client,
            settings=settings,
            payload=OAuthBindTicketPayload(
                user_id=p_a.user_id,
                session_id=p_a.session_id,
                provider=OAuthProvider.GITHUB,
                provider_user_id="gh-race-88",
                provider_username="race88",
                client_code_challenge=c_ca,
            ),
            ttl_seconds=60,
        )
        t_cb = await save_oauth_bind_ticket(
            redis_client,
            settings=settings,
            payload=OAuthBindTicketPayload(
                user_id=p_b.user_id,
                session_id=p_b.session_id,
                provider=OAuthProvider.GITHUB,
                provider_user_id="gh-race-88",
                provider_username="race88",
                client_code_challenge=c_cb,
            ),
            ttl_seconds=60,
        )

        async def _confirm_one(uid: object, sid: object, t: str, v: str) -> str:
            assert uid == p_a.user_id or uid == p_b.user_id
            async with db_session_factory() as s:
                try:
                    await oauth_service.confirm_oauth_bind(
                        s,
                        redis_client,
                        user_id=p_a.user_id if uid == p_a.user_id else p_b.user_id,
                        session_id=p_a.session_id if sid == p_a.session_id else p_b.session_id,
                        payload=OAuthBindConfirmRequest(ticket=t, code_verifier=v),
                        settings=settings,
                    )
                    return "OK"
                except BusinessException as exc:
                    return exc.api_code.code

        res_a, res_b = await asyncio.gather(
            _confirm_one(p_a.user_id, p_a.session_id, t_ca, v_ca),
            _confirm_one(p_b.user_id, p_b.session_id, t_cb, v_cb),
        )
        assert sorted([res_a, res_b]) == ["AUTH_OAUTH_IDENTITY_CONFLICT", "OK"]

        # 4. 发起绑定后退出登录 -> 原会话撤销, 确认绑定必须返回 AUTH_SESSION_INVALID
        v_lo, c_lo = _pkce_pair()
        t_lo = await save_oauth_bind_ticket(
            redis_client,
            settings=settings,
            payload=OAuthBindTicketPayload(
                user_id=p_a.user_id,
                session_id=p_a.session_id,
                provider=OAuthProvider.GOOGLE,
                provider_user_id="g-after-logout",
                client_code_challenge=c_lo,
            ),
            ttl_seconds=60,
        )
        assert (await oauth_client.post("/api/v1/auth/logout", headers=h_a)).status_code == 200
        r_after_logout = await oauth_client.post(
            "/api/v1/auth/identities/bind/confirm",
            headers=h_a,
            json={"ticket": t_lo, "code_verifier": v_lo},
        )
        assert r_after_logout.status_code == 401
        assert r_after_logout.json()["code"] == "AUTH_SESSION_INVALID"

        # 5. 禁用账号后无法解绑
        async with db_session_factory() as session:
            acc_b = await get_user_by_email(session, "bind_b@example.com")
            assert acc_b is not None
            acc_b.status = UserStatus.DISABLED.value
            await session.commit()
        r_unbind_dis = await oauth_client.delete("/api/v1/auth/identities/github", headers=h_b)
        assert r_unbind_dis.status_code == 403
        assert r_unbind_dis.json()["code"] == "AUTH_ACCOUNT_DISABLED"
    finally:
        oauth_app.dependency_overrides.clear()


async def test_oauth_verified_email_conflict_and_unverified_oauth_email_binding(
    oauth_app: FastAPI,
    oauth_client: httpx.AsyncClient,
    mail_sender: CaptureMailSender,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    oauth_app.dependency_overrides[get_auth_settings] = _oauth_auth_settings
    active_profile: dict[str, OAuthUserProfile] = {}

    async def _fake_fetch(**_: object) -> OAuthUserProfile:
        return active_profile["current"]

    monkeypatch.setattr(oauth_service, "fetch_oauth_profile", _fake_fetch)
    try:
        # 1. 本地先用 conflict@example.com 注册
        assert (
            await oauth_client.post(
                "/api/v1/auth/email-codes",
                json={"email": "conflict@example.com", "purpose": "register"},
            )
        ).status_code == 200
        assert (
            await oauth_client.post(
                "/api/v1/auth/register",
                json={
                    "email": "conflict@example.com",
                    "code": mail_sender.latest_code_for("conflict@example.com"),
                    "password": "Pass@2026!",
                },
            )
        ).status_code == 200

        # 2. 新的 Google 登录返回同个已验证邮箱 -> 拒绝自动建号并返回 AUTH_OAUTH_EMAIL_CONFLICT
        active_profile["current"] = OAuthUserProfile(
            provider=OAuthProvider.GOOGLE,
            provider_user_id="g-conflict-1",
            email="CONFLICT@example.com",
            username=None,
            display_name="Conflict",
            avatar_url=None,
            email_verified=True,
        )
        _, ch_c = _pkce_pair()
        r_auth_c = await oauth_client.post(
            "/api/v1/auth/oauth/google/authorize",
            json={"redirect_uri": "http://localhost:3000/cb", "code_challenge": ch_c},
        )
        st_c = parse_qs(urlsplit(r_auth_c.json()["data"]["authorize_url"]).query)["state"][0]
        r_cb_c = await oauth_client.get(
            "/api/v1/auth/oauth/google/callback", params={"code": "gc", "state": st_c}
        )
        assert r_cb_c.status_code == 302
        assert parse_qs(urlsplit(r_cb_c.headers["location"]).query)["error"] == [
            "AUTH_OAUTH_EMAIL_CONFLICT"
        ]

        # 3. 第三方未验证邮箱建号: email=null 正常建号, 随后无密码账号可直接验证码绑定邮箱
        active_profile["current"] = OAuthUserProfile(
            provider=OAuthProvider.GITHUB,
            provider_user_id="gh-unverified-1",
            email="unverified@example.com",
            username="nomailgh",
            display_name="NoMail",
            avatar_url=None,
            email_verified=False,
        )
        ver_u, ch_u = _pkce_pair()
        r_auth_u = await oauth_client.post(
            "/api/v1/auth/oauth/github/authorize",
            json={"redirect_uri": "http://localhost:3000/cb", "code_challenge": ch_u},
        )
        st_u = parse_qs(urlsplit(r_auth_u.json()["data"]["authorize_url"]).query)["state"][0]
        r_cb_u = await oauth_client.get(
            "/api/v1/auth/oauth/github/callback", params={"code": "gu", "state": st_u}
        )
        tk_u = parse_qs(urlsplit(r_cb_u.headers["location"]).query)["ticket"][0]
        r_ex_u = await oauth_client.post(
            "/api/v1/auth/oauth/exchange",
            json={"ticket": tk_u, "code_verifier": ver_u, "token_transport": "body"},
        )
        assert r_ex_u.status_code == 200
        user_u = r_ex_u.json()["data"]["user"]
        assert user_u["email"] is None and user_u["email_verified_at"] is None

        h_u = {"Authorization": f"Bearer {r_ex_u.json()['data']['access_token']}"}
        assert (
            await oauth_client.post(
                "/api/v1/auth/email/change-code",
                headers=h_u,
                json={"new_email": "verified.now@example.com"},
            )
        ).status_code == 200
        assert (
            await oauth_client.post(
                "/api/v1/auth/email/change",
                headers=h_u,
                json={
                    "new_email": "verified.now@example.com",
                    "code": mail_sender.latest_code_for("verified.now@example.com"),
                },
            )
        ).status_code == 200
        r_me_u = await oauth_client.get("/api/v1/users/me", headers=h_u)
        assert r_me_u.json()["data"]["email"] == "verified.now@example.com"
        assert r_me_u.json()["data"]["email_verified_at"] is not None
    finally:
        oauth_app.dependency_overrides.clear()


async def test_oauth_only_logout_blocks_first_password_and_disabled_provider_unbind_guard(
    oauth_app: FastAPI,
    oauth_client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    current_settings = _oauth_auth_settings()
    oauth_app.dependency_overrides[get_auth_settings] = lambda: current_settings

    profiles = {
        OAuthProvider.GOOGLE: OAuthUserProfile(
            provider=OAuthProvider.GOOGLE,
            provider_user_id="g-lock-1",
            email="lock@gmail.com",
            username=None,
            display_name="LockUser",
            avatar_url=None,
        ),
        OAuthProvider.GITHUB: OAuthUserProfile(
            provider=OAuthProvider.GITHUB,
            provider_user_id="gh-lock-1",
            email="lock@github.com",
            username="lockgh",
            display_name="LockGH",
            avatar_url=None,
        ),
    }

    async def _fake_fetch(*, provider: OAuthProvider, **_: object) -> OAuthUserProfile:
        return profiles[provider]

    monkeypatch.setattr(oauth_service, "fetch_oauth_profile", _fake_fetch)
    try:
        # 1. 纯 OAuth 登录 Google 并再手动绑定 GitHub(仍无密码)
        ver1, ch1 = _pkce_pair()
        r_a = await oauth_client.post(
            "/api/v1/auth/oauth/google/authorize",
            json={"redirect_uri": "http://localhost:3000/cb", "code_challenge": ch1},
        )
        st1 = parse_qs(urlsplit(r_a.json()["data"]["authorize_url"]).query)["state"][0]
        r_cb = await oauth_client.get(
            "/api/v1/auth/oauth/google/callback", params={"code": "g1", "state": st1}
        )
        tk1 = parse_qs(urlsplit(r_cb.headers["location"]).query)["ticket"][0]
        r_ex = await oauth_client.post(
            "/api/v1/auth/oauth/exchange",
            json={"ticket": tk1, "code_verifier": ver1, "token_transport": "body"},
        )
        headers = {"Authorization": f"Bearer {r_ex.json()['data']['access_token']}"}

        ver2, ch2 = _pkce_pair()
        r_b = await oauth_client.post(
            "/api/v1/auth/identities/github/bind",
            headers=headers,
            json={"redirect_uri": "http://localhost:3000/settings", "code_challenge": ch2},
        )
        st2 = parse_qs(urlsplit(r_b.json()["data"]["authorize_url"]).query)["state"][0]
        r_cb2 = await oauth_client.get(
            "/api/v1/auth/oauth/github/callback", params={"code": "gh1", "state": st2}
        )
        btk = parse_qs(urlsplit(r_cb2.headers["location"]).query)["ticket"][0]
        assert (
            await oauth_client.post(
                "/api/v1/auth/identities/bind/confirm",
                headers=headers,
                json={"ticket": btk, "code_verifier": ver2},
            )
        ).status_code == 200

        # 2. 停用 GitHub 平台后, 已停用平台不得计入剩余可用登录方式 -> 解绑 Google 必须被拒绝
        current_settings = AuthSettings(
            google_client_id="google-cid",
            google_client_secret=SecretStr("google-secret"),
            github_client_id="",
            github_client_secret=SecretStr(""),
        )
        r_unbind_blocked = await oauth_client.delete(
            "/api/v1/auth/identities/google", headers=headers
        )
        assert r_unbind_blocked.status_code == 400
        assert r_unbind_blocked.json()["code"] == "AUTH_LAST_LOGIN_METHOD"

        # 3. 纯 OAuth 账号退出登录后, 持未过期旧 Access Token 首次设密与解绑均返回 401 且状态不变
        assert (await oauth_client.post("/api/v1/auth/logout", headers=headers)).status_code == 200
        r_set_pw = await oauth_client.post(
            "/api/v1/auth/password",
            headers=headers,
            json={"new_password": "StolenPass!123"},
        )
        assert r_set_pw.status_code == 401
        assert r_set_pw.json()["code"] == "AUTH_SESSION_INVALID"

        r_unbind_revoked = await oauth_client.delete(
            "/api/v1/auth/identities/github", headers=headers
        )
        assert r_unbind_revoked.status_code == 401
        assert r_unbind_revoked.json()["code"] == "AUTH_SESSION_INVALID"

        r_ids = await oauth_client.get("/api/v1/auth/identities", headers=headers)
        assert sorted(item["provider"] for item in r_ids.json()["data"]) == ["github", "google"]

        r_me = await oauth_client.get("/api/v1/users/me", headers=headers)
        assert r_me.status_code == 200
        assert r_me.json()["data"]["has_password"] is False
    finally:
        oauth_app.dependency_overrides.clear()
