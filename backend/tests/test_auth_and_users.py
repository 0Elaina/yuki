import asyncio

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from yuki.cli import create_admin_account
from yuki.common.exceptions import BusinessException
from yuki.core.config import AppEnv, Settings
from yuki.core.security import AccountType, AuthTransport, Role, decode_access_token
from yuki.modules.auth import service as auth_service
from yuki.modules.auth.config import AuthSettings, get_auth_settings
from yuki.modules.auth.schemas import ChangePasswordRequest, LoginRequest
from yuki.modules.users.constants import UserStatus
from yuki.modules.users.repository import get_user_by_username


async def test_register_profile_and_case_insensitive_username(
    pg_client: httpx.AsyncClient,
) -> None:
    # 1. 合法注册(body 模式)直接返回双令牌与资料
    r_reg = await pg_client.post(
        "/api/v1/auth/register",
        json={
            "username": "Alice_01",
            "password": "Pass@2026!",
            "display_name": "Alice",
            "email": "alice@example.com",
            "token_transport": "body",
        },
    )
    assert r_reg.status_code == 200, r_reg.text
    reg_data = r_reg.json()["data"]
    assert reg_data["token_transport"] == "body"
    assert reg_data["refresh_token"]
    assert reg_data["user"]["username"] == "Alice_01"
    assert reg_data["user"]["account_type"] == "user"
    assert reg_data["user"]["role"] == "user"
    assert reg_data["user"]["has_password"] is True

    # 2. 大小写不敏感查重拦截
    r_dup = await pg_client.post(
        "/api/v1/auth/register",
        json={"username": "alice_01", "password": "Pass@2026!", "token_transport": "body"},
    )
    assert r_dup.status_code == 409
    assert r_dup.json()["code"] == "AUTH_USERNAME_TAKEN"

    # 3. 用户名/密码非法字符(中文或空白)在入口被拒
    r_bad_user = await pg_client.post(
        "/api/v1/auth/register",
        json={"username": "中文名", "password": "Pass@2026!"},
    )
    assert r_bad_user.status_code == 422
    r_bad_pass = await pg_client.post(
        "/api/v1/auth/register",
        json={"username": "bob_01", "password": "has space 123"},
    )
    assert r_bad_pass.status_code == 422

    # 4. GET/PATCH /users/me(含 avatar_url 与显式清空 email)
    headers = {"Authorization": f"Bearer {reg_data['access_token']}"}
    r_me = await pg_client.get("/api/v1/users/me", headers=headers)
    assert r_me.status_code == 200 and r_me.json()["data"]["email"] == "alice@example.com"

    r_patch = await pg_client.patch(
        "/api/v1/users/me",
        headers=headers,
        json={
            "display_name": "Alice Updated",
            "avatar_url": "https://s3.yuki.example.com/public/a.webp",
            "email": None,
        },
    )
    assert r_patch.status_code == 200
    patched = r_patch.json()["data"]
    assert patched["display_name"] == "Alice Updated"
    assert patched["avatar_url"] == "https://s3.yuki.example.com/public/a.webp"
    assert patched["email"] is None

    # 5. display_name=null、空白与非法 URL 必须返回 422, 不得误清空已有头像
    r_null_name = await pg_client.patch(
        "/api/v1/users/me", headers=headers, json={"display_name": None}
    )
    assert r_null_name.status_code == 422
    for bad_avatar in ("   ", "https://:443", "https://example.com:abc"):
        r_bad_avatar = await pg_client.patch(
            "/api/v1/users/me", headers=headers, json={"avatar_url": bad_avatar}
        )
        assert r_bad_avatar.status_code == 422, bad_avatar
    r_check = await pg_client.get("/api/v1/users/me", headers=headers)
    assert r_check.json()["data"]["avatar_url"] == "https://s3.yuki.example.com/public/a.webp"


async def test_cookie_transport_refresh_rotation_and_reuse_detection(
    pg_client: httpx.AsyncClient,
) -> None:
    r_reg = await pg_client.post(
        "/api/v1/auth/register",
        json={"username": "web_user", "password": "WebPass#123", "token_transport": "cookie"},
    )
    assert r_reg.status_code == 200
    body = r_reg.json()["data"]
    assert body["token_transport"] == "cookie"
    assert body["refresh_token"] is None
    set_cookie = r_reg.headers.get("set-cookie", "")
    assert "HttpOnly" in set_cookie and "Path=/api/v1/auth" in set_cookie

    first_cookie = r_reg.cookies.get("yuki_refresh_token")
    assert first_cookie

    # 1. Cookie 正常刷新轮换 jti
    r_ref1 = await pg_client.post(
        "/api/v1/auth/refresh",
        json={"token_transport": "cookie"},
    )
    assert r_ref1.status_code == 200
    assert r_ref1.json()["data"]["token_transport"] == "cookie"
    assert r_ref1.json()["data"]["refresh_token"] is None
    second_cookie = r_ref1.cookies.get("yuki_refresh_token")
    assert second_cookie and second_cookie != first_cookie

    # 2. 重放已淘汰的旧 refresh token -> 触发重放检测, 撤销当前会话并返回 401
    r_replay = await pg_client.post(
        "/api/v1/auth/refresh",
        json={"token_transport": "body", "refresh_token": first_cookie},
    )
    assert r_replay.status_code == 401
    assert r_replay.json()["code"] == "AUTH_SESSION_INVALID"

    # 3. 该会话已被熔断撤销, 即使使用轮换后的 second_cookie 也无法再刷新
    r_after_revoke = await pg_client.post(
        "/api/v1/auth/refresh",
        json={"token_transport": "body", "refresh_token": second_cookie},
    )
    assert r_after_revoke.status_code == 401


async def test_multi_sessions_password_change_and_logout(
    pg_client: httpx.AsyncClient,
) -> None:
    r_dev1 = await pg_client.post(
        "/api/v1/auth/register",
        json={"username": "multi_user", "password": "OldPass!123", "token_transport": "body"},
    )
    dev1 = r_dev1.json()["data"]

    r_dev2 = await pg_client.post(
        "/api/v1/auth/login",
        json={"username": "MULTI_USER", "password": "OldPass!123", "token_transport": "body"},
    )
    assert r_dev2.status_code == 200
    dev2 = r_dev2.json()["data"]

    h1 = {"Authorization": f"Bearer {dev1['access_token']}"}
    h2 = {"Authorization": f"Bearer {dev2['access_token']}"}

    # 查看会话列表应有 2 条, 且正确标注 is_current
    r_list = await pg_client.get("/api/v1/auth/sessions", headers=h1)
    assert r_list.status_code == 200
    sessions = r_list.json()["data"]
    assert len(sessions) == 2
    assert sum(1 for item in sessions if item["is_current"]) == 1

    # 设备 1 修改密码: 保留设备 1 会话, 撤销设备 2 会话
    r_wrong = await pg_client.post(
        "/api/v1/auth/password",
        headers=h1,
        json={"current_password": "WrongPassword1", "new_password": "NewPass!456"},
    )
    assert r_wrong.status_code == 400 and r_wrong.json()["code"] == "AUTH_CURRENT_PASSWORD_INVALID"

    r_chg = await pg_client.post(
        "/api/v1/auth/password",
        headers=h1,
        json={"current_password": "OldPass!123", "new_password": "NewPass!456"},
    )
    assert r_chg.status_code == 200

    # 设备 2 刷新失败(已被撤销), 设备 1 刷新仍成功
    assert (
        await pg_client.post(
            "/api/v1/auth/refresh",
            json={"token_transport": "body", "refresh_token": dev2["refresh_token"]},
        )
    ).status_code == 401
    r_dev1_ref = await pg_client.post(
        "/api/v1/auth/refresh",
        json={"token_transport": "body", "refresh_token": dev1["refresh_token"]},
    )
    assert r_dev1_ref.status_code == 200

    # 设备 1 退出登录并验证刷新失效
    r_logout = await pg_client.post("/api/v1/auth/logout", headers=h1)
    assert r_logout.status_code == 200
    assert (
        await pg_client.post(
            "/api/v1/auth/refresh",
            json={
                "token_transport": "body",
                "refresh_token": r_dev1_ref.json()["data"]["refresh_token"],
            },
        )
    ).status_code == 401

    # 登出后再用新密码登录(h2 仅作对照不复用)
    _ = h2
    assert (
        await pg_client.post(
            "/api/v1/auth/login",
            json={"username": "multi_user", "password": "NewPass!456", "token_transport": "body"},
        )
    ).status_code == 200


async def test_disabled_account_registration_toggle_and_admin_cli(
    pg_app: FastAPI,
    pg_client: httpx.AsyncClient,
    db_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    # 1. CLI 创建管理员账号并校验幂等防覆写
    async with db_session_factory() as session:
        admin = await create_admin_account(
            session,
            username="RootAdmin",
            password="AdminPass!2026",
            display_name="Owner",
        )
        assert admin.account_type == AccountType.ADMIN.value
        assert admin.role == Role.ADMIN.value

        with pytest.raises(ValueError, match="已存在"):
            await create_admin_account(session, username="rootadmin", password="AdminPass!2026")

    # 2. 管理员共用同一登录接口获得 B 端令牌
    r_login = await pg_client.post(
        "/api/v1/auth/login",
        json={"username": "rootadmin", "password": "AdminPass!2026", "token_transport": "body"},
    )
    assert r_login.status_code == 200
    login_data = r_login.json()["data"]
    assert login_data["user"]["account_type"] == "admin"
    assert login_data["user"]["role"] == "admin"

    # 3. 禁用账号后既不能刷新、不能登录, 也不能用未过期的旧 Access Token 改密
    async with db_session_factory() as session:
        acc = await get_user_by_username(session, "RootAdmin")
        assert acc is not None
        acc.status = UserStatus.DISABLED.value
        await session.commit()

    r_chg_disabled = await pg_client.post(
        "/api/v1/auth/password",
        headers={"Authorization": f"Bearer {login_data['access_token']}"},
        json={"current_password": "AdminPass!2026", "new_password": "AdminPass!2027"},
    )
    assert r_chg_disabled.status_code == 403
    assert r_chg_disabled.json()["code"] == "AUTH_ACCOUNT_DISABLED"

    r_ref = await pg_client.post(
        "/api/v1/auth/refresh",
        json={"token_transport": "body", "refresh_token": login_data["refresh_token"]},
    )
    assert r_ref.status_code == 403 and r_ref.json()["code"] == "AUTH_ACCOUNT_DISABLED"

    r_relogin = await pg_client.post(
        "/api/v1/auth/login",
        json={"username": "RootAdmin", "password": "AdminPass!2026", "token_transport": "body"},
    )
    assert r_relogin.status_code == 403 and r_relogin.json()["code"] == "AUTH_ACCOUNT_DISABLED"

    # 4. 关闭注册开关时拒绝注册
    pg_app.dependency_overrides[get_auth_settings] = lambda: AuthSettings(
        auth_registration_enabled=False
    )
    try:
        r_closed = await pg_client.post(
            "/api/v1/auth/register",
            json={"username": "newcomer", "password": "Pass@2026!"},
        )
        assert r_closed.status_code == 403
        assert r_closed.json()["code"] == "AUTH_REGISTRATION_DISABLED"
    finally:
        pg_app.dependency_overrides.clear()


async def test_login_and_change_password_concurrency_and_password_rate_limit(
    pg_app: FastAPI,
    pg_client: httpx.AsyncClient,
    db_session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    r_reg = await pg_client.post(
        "/api/v1/auth/register",
        json={"username": "race_user", "password": "OldPass!123", "token_transport": "body"},
    )
    assert r_reg.status_code == 200
    reg_data = r_reg.json()["data"]
    user_headers = {"Authorization": f"Bearer {reg_data['access_token']}"}

    # 1. 双数据库会话交错: 登录在验密阶段暂停期间改密提交, 恢复后旧密码登录必须被行锁复检拒绝
    login_started = asyncio.Event()
    allow_login_continue = asyncio.Event()
    real_verify = auth_service.verify_password_async

    async def _slow_login_verify(plain: str, hashed: str) -> bool:
        if plain == "OldPass!123" and not login_started.is_set():
            login_started.set()
            await allow_login_continue.wait()
        return await real_verify(plain, hashed)

    monkeypatch.setattr(auth_service, "verify_password_async", _slow_login_verify)
    settings = Settings(
        app_env=AppEnv.TESTING,
        log_to_file=False,
        jwt_secret_key=SecretStr("integration-test-jwt-secret-key-0123456789"),
    )

    async def _run_interleaved_login() -> None:
        async with db_session_factory() as login_session:
            await auth_service.login_with_password(
                login_session,
                payload=LoginRequest(
                    username="race_user",
                    password="OldPass!123",
                    token_transport=AuthTransport.BODY,
                ),
                settings=settings,
                ip_address="127.0.0.1",
                user_agent="test-race",
            )

    login_task = asyncio.create_task(_run_interleaved_login())
    await login_started.wait()

    # 另一条独立数据库会话在此时完成改密并提交(传入真实当前 session_id 以验证保留当前设备会话)
    reg_session_id = decode_access_token(reg_data["access_token"], settings).session_id
    async with db_session_factory() as chg_session:
        account = await get_user_by_username(chg_session, "race_user")
        assert account is not None
        await auth_service.change_password(
            chg_session,
            user_id=account.id,
            current_session_id=reg_session_id,
            payload=ChangePasswordRequest(
                current_password="OldPass!123",
                new_password="NewPass!456",
            ),
        )

    allow_login_continue.set()
    with pytest.raises(BusinessException) as exc_info:
        await login_task
    assert exc_info.value.api_code.code == "AUTH_INVALID_CREDENTIALS"

    # 验证改密后保留的当前注册会话仍可正常刷新
    r_keep = await pg_client.post(
        "/api/v1/auth/refresh",
        json={"token_transport": "body", "refresh_token": reg_data["refresh_token"]},
    )
    assert r_keep.status_code == 200

    # 恢复原验密函数并验证改密接口按 user_id 限流生效
    monkeypatch.setattr(auth_service, "verify_password_async", real_verify)
    pg_app.dependency_overrides[get_auth_settings] = lambda: AuthSettings(
        auth_password_rate_limit="2/minute"
    )
    try:
        for _ in range(2):
            r_try = await pg_client.post(
                "/api/v1/auth/password",
                headers=user_headers,
                json={"current_password": "WrongPass!1", "new_password": "Another!789"},
            )
            assert r_try.status_code == 400
        r_limited = await pg_client.post(
            "/api/v1/auth/password",
            headers=user_headers,
            json={"current_password": "WrongPass!1", "new_password": "Another!789"},
        )
        assert r_limited.status_code == 429
        assert "retry-after" in r_limited.headers
    finally:
        pg_app.dependency_overrides.clear()
