from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from yuki.common.exceptions import BusinessException
from yuki.core.config import AppEnv, Settings
from yuki.modules.auth import oauth_service
from yuki.modules.auth.config import AuthSettings, get_auth_settings
from yuki.modules.auth.constants import OAuthProvider
from yuki.modules.auth.oauth_client import OAuthUserProfile, validate_oauth_redirect_uri
from yuki.modules.users.constants import UserStatus
from yuki.modules.users.repository import get_user_by_username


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


def test_redirect_uri_allowlist_and_open_redirect_defense() -> None:
    settings = Settings(app_env=AppEnv.TESTING, log_to_file=False)
    auth_settings = _oauth_auth_settings()

    # Web 白名单、Android Deep Link 与 RFC 8252 桌面 Loopback 均放行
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

    # 开放重定向、端口越界、用户信息注入、非法协议与片段全部拦截
    for invalid_uri in (
        "https://evil.example/cb",
        "http://localhost:3000.evil.com/cb",
        "http://localhost:3000@evil.com/cb",
        "http://127.0.0.1:80/cb",
        "http://127.0.0.1/cb",
        "http://localhost:3000/cb#frag",
        "evil://auth/callback",
        "javascript:alert(1)",
        "http://localhost:3000/cb\r\nX-Injected: 1",
    ):
        with pytest.raises(BusinessException) as exc_info:
            validate_oauth_redirect_uri(invalid_uri, settings=settings, auth_settings=auth_settings)
        assert exc_info.value.api_code.code == "AUTH_OAUTH_REDIRECT_URI_INVALID", invalid_uri


async def test_oauth_providers_login_ticket_exchange_and_replay_defense(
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
    )

    async def _fake_fetch(**_: object) -> OAuthUserProfile:
        return google_profile

    monkeypatch.setattr(oauth_service, "fetch_oauth_profile", _fake_fetch)
    try:
        # 1. 公开查询已启用平台
        r_prov = await oauth_client.get("/api/v1/auth/oauth/providers")
        assert r_prov.status_code == 200
        assert r_prov.json()["data"]["providers"] == ["google", "github"]

        # 2. Android Deep Link 发起 Google 授权(含 S256 PKCE)
        r_auth = await oauth_client.post(
            "/api/v1/auth/oauth/google/authorize",
            json={"redirect_uri": "yuki://auth/callback"},
        )
        assert r_auth.status_code == 200
        auth_url = r_auth.json()["data"]["authorize_url"]
        auth_qs = parse_qs(urlsplit(auth_url).query)
        assert auth_qs["code_challenge_method"] == ["S256"]
        state = auth_qs["state"][0]

        # 3. 回调自动创建账号并签发 60s 一次性 ticket
        r_cb = await oauth_client.get(
            "/api/v1/auth/oauth/google/callback",
            params={"code": "provider-code-1", "state": state},
        )
        assert r_cb.status_code == 302
        loc = r_cb.headers["location"]
        assert loc.startswith("yuki://auth/callback?")
        ticket = parse_qs(urlsplit(loc).query)["ticket"][0]

        # 4. 同一 state 重放必须返回 401 JSON(Redis GETDEL 原子消费)
        r_state_replay = await oauth_client.get(
            "/api/v1/auth/oauth/google/callback",
            params={"code": "provider-code-1", "state": state},
        )
        assert r_state_replay.status_code == 401
        assert r_state_replay.json()["code"] == "AUTH_OAUTH_STATE_INVALID"

        # 5. 使用一次性 ticket 换取 body 模式双令牌
        r_ex = await oauth_client.post(
            "/api/v1/auth/oauth/exchange",
            json={"ticket": ticket, "token_transport": "body"},
        )
        assert r_ex.status_code == 200
        ex_data = r_ex.json()["data"]
        assert ex_data["token_transport"] == "body"
        assert ex_data["refresh_token"]
        assert ex_data["user"]["username"] == "elaina"
        assert ex_data["user"]["has_password"] is False
        first_user_id = ex_data["user"]["id"]

        # 6. 同一 ticket 重放必须 401
        r_ticket_replay = await oauth_client.post(
            "/api/v1/auth/oauth/exchange",
            json={"ticket": ticket, "token_transport": "body"},
        )
        assert r_ticket_replay.status_code == 401
        assert r_ticket_replay.json()["code"] == "AUTH_OAUTH_TICKET_INVALID"

        # 7. 再次通过同一 Google 身份走 Web Cookie 模式登录: 命中原账号不重复建号
        r_auth2 = await oauth_client.post(
            "/api/v1/auth/oauth/google/authorize",
            json={"redirect_uri": "http://localhost:3000/auth/callback"},
        )
        state2 = parse_qs(urlsplit(r_auth2.json()["data"]["authorize_url"]).query)["state"][0]
        r_cb2 = await oauth_client.get(
            "/api/v1/auth/oauth/google/callback",
            params={"code": "provider-code-2", "state": state2},
        )
        ticket2 = parse_qs(urlsplit(r_cb2.headers["location"]).query)["ticket"][0]
        r_ex2 = await oauth_client.post(
            "/api/v1/auth/oauth/exchange",
            json={"ticket": ticket2, "token_transport": "cookie"},
        )
        assert r_ex2.status_code == 200
        assert r_ex2.json()["data"]["user"]["id"] == first_user_id
        assert r_ex2.json()["data"]["refresh_token"] is None
        assert "HttpOnly" in r_ex2.headers.get("set-cookie", "")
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
        # 1. 关闭注册开关时, 首次 OAuth 登录重定向携带 AUTH_REGISTRATION_DISABLED
        r_auth = await oauth_client.post(
            "/api/v1/auth/oauth/github/authorize",
            json={"redirect_uri": "http://127.0.0.1:45678/callback"},
        )
        state = parse_qs(urlsplit(r_auth.json()["data"]["authorize_url"]).query)["state"][0]
        r_cb = await oauth_client.get(
            "/api/v1/auth/oauth/github/callback",
            params={"code": "gh-code", "state": state},
        )
        assert r_cb.status_code == 302
        qs = parse_qs(urlsplit(r_cb.headers["location"]).query)
        assert qs["error"] == ["AUTH_REGISTRATION_DISABLED"]

        # 2. 用户在第三方页点取消授权 -> 重定向携带 AUTH_OAUTH_DENIED
        r_auth2 = await oauth_client.post(
            "/api/v1/auth/oauth/github/authorize",
            json={"redirect_uri": "http://127.0.0.1:45678/callback"},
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


async def test_oauth_manual_bind_conflict_unbind_guard_and_disabled_account(
    oauth_app: FastAPI,
    oauth_client: httpx.AsyncClient,
    db_session_factory: async_sessionmaker[AsyncSession],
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
    )

    async def _fake_fetch(**_: object) -> OAuthUserProfile:
        return github_profile

    monkeypatch.setattr(oauth_service, "fetch_oauth_profile", _fake_fetch)
    try:
        # 1. 纯 OAuth 注册登录(无密码, 仅 1 个 GitHub 身份)
        r_a = await oauth_client.post(
            "/api/v1/auth/oauth/github/authorize",
            json={"redirect_uri": "http://localhost:3000/cb"},
        )
        st = parse_qs(urlsplit(r_a.json()["data"]["authorize_url"]).query)["state"][0]
        r_cb = await oauth_client.get(
            "/api/v1/auth/oauth/github/callback", params={"code": "c1", "state": st}
        )
        tk = parse_qs(urlsplit(r_cb.headers["location"]).query)["ticket"][0]
        r_ex = await oauth_client.post(
            "/api/v1/auth/oauth/exchange", json={"ticket": tk, "token_transport": "body"}
        )
        h_oauth_only = {"Authorization": f"Bearer {r_ex.json()['data']['access_token']}"}

        # 禁止解绑最后一种登录方式
        r_unbind_last = await oauth_client.delete(
            "/api/v1/auth/identities/github", headers=h_oauth_only
        )
        assert r_unbind_last.status_code == 400
        assert r_unbind_last.json()["code"] == "AUTH_LAST_LOGIN_METHOD"

        # 补设密码后可成功解绑 GitHub
        r_set_pw = await oauth_client.post(
            "/api/v1/auth/password",
            headers=h_oauth_only,
            json={"new_password": "OAuthPass!123"},
        )
        assert r_set_pw.status_code == 200
        r_unbind_ok = await oauth_client.delete(
            "/api/v1/auth/identities/github", headers=h_oauth_only
        )
        assert r_unbind_ok.status_code == 200
        r_empty = await oauth_client.get("/api/v1/auth/identities", headers=h_oauth_only)
        assert r_empty.json()["data"] == []

        # 2. 用户 A(密码注册)手动绑定 GitHub, 随后用户 B 尝试抢绑同一 GitHub 被冲突拦截
        r_u1 = await oauth_client.post(
            "/api/v1/auth/register",
            json={"username": "user_bind_a", "password": "Pass@2026!", "token_transport": "body"},
        )
        h_a = {"Authorization": f"Bearer {r_u1.json()['data']['access_token']}"}

        r_bind_a = await oauth_client.post(
            "/api/v1/auth/identities/github/bind",
            headers=h_a,
            json={"redirect_uri": "http://localhost:3000/settings"},
        )
        assert r_bind_a.status_code == 200
        st_a = parse_qs(urlsplit(r_bind_a.json()["data"]["authorize_url"]).query)["state"][0]
        r_cb_a = await oauth_client.get(
            "/api/v1/auth/oauth/github/callback", params={"code": "c2", "state": st_a}
        )
        assert r_cb_a.status_code == 302
        assert parse_qs(urlsplit(r_cb_a.headers["location"]).query)["bound"] == ["github"]

        # 重复发起同平台绑定前置返回 409
        r_bind_dup = await oauth_client.post(
            "/api/v1/auth/identities/github/bind",
            headers=h_a,
            json={"redirect_uri": "http://localhost:3000/settings"},
        )
        assert r_bind_dup.status_code == 409
        assert r_bind_dup.json()["code"] == "AUTH_OAUTH_PROVIDER_ALREADY_BOUND"

        # 用户 B 尝试绑定同一个 GitHub 账号 -> 回调返回冲突错误
        r_u2 = await oauth_client.post(
            "/api/v1/auth/register",
            json={"username": "user_bind_b", "password": "Pass@2026!", "token_transport": "body"},
        )
        h_b = {"Authorization": f"Bearer {r_u2.json()['data']['access_token']}"}
        r_bind_b = await oauth_client.post(
            "/api/v1/auth/identities/github/bind",
            headers=h_b,
            json={"redirect_uri": "http://localhost:3000/settings"},
        )
        st_b = parse_qs(urlsplit(r_bind_b.json()["data"]["authorize_url"]).query)["state"][0]
        r_cb_b = await oauth_client.get(
            "/api/v1/auth/oauth/github/callback", params={"code": "c3", "state": st_b}
        )
        assert parse_qs(urlsplit(r_cb_b.headers["location"]).query)["error"] == [
            "AUTH_OAUTH_IDENTITY_CONFLICT"
        ]

        # 3. 禁用用户 A 后, OAuth 登录回调与解绑均拒绝
        async with db_session_factory() as session:
            acc = await get_user_by_username(session, "user_bind_a")
            assert acc is not None
            acc.status = UserStatus.DISABLED.value
            await session.commit()

        r_auth_dis = await oauth_client.post(
            "/api/v1/auth/oauth/github/authorize",
            json={"redirect_uri": "http://localhost:3000/cb"},
        )
        st_dis = parse_qs(urlsplit(r_auth_dis.json()["data"]["authorize_url"]).query)["state"][0]
        r_cb_dis = await oauth_client.get(
            "/api/v1/auth/oauth/github/callback", params={"code": "c4", "state": st_dis}
        )
        assert parse_qs(urlsplit(r_cb_dis.headers["location"]).query)["error"] == [
            "AUTH_ACCOUNT_DISABLED"
        ]
        r_unbind_dis = await oauth_client.delete("/api/v1/auth/identities/github", headers=h_a)
        assert r_unbind_dis.status_code == 403
        assert r_unbind_dis.json()["code"] == "AUTH_ACCOUNT_DISABLED"
    finally:
        oauth_app.dependency_overrides.clear()
