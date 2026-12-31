import asyncio
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.conftest import CaptureMailSender
from yuki.cli import create_admin_account
from yuki.common.exceptions import BusinessException
from yuki.core.config import AppEnv, Settings
from yuki.core.security import AccountType, AuthTransport, Role, decode_access_token, hash_password
from yuki.modules.auth import email_service
from yuki.modules.auth import service as auth_service
from yuki.modules.auth.config import AuthSettings, get_auth_settings
from yuki.modules.auth.constants import EmailCodePurpose
from yuki.modules.auth.email_code_store import save_email_code
from yuki.modules.auth.schemas import ChangeEmailRequest, ChangePasswordRequest, LoginRequest
from yuki.modules.users.constants import UserStatus
from yuki.modules.users.repository import (
    create_user_account,
    get_user_by_email,
    get_user_by_username,
)


async def _register_by_email(
    client: httpx.AsyncClient,
    mail_sender: CaptureMailSender,
    *,
    email: str,
    password: str,
    display_name: str | None = None,
    token_transport: str = "body",
) -> httpx.Response:
    r_code = await client.post(
        "/api/v1/auth/email-codes",
        json={"email": email, "purpose": "register"},
    )
    assert r_code.status_code == 200, r_code.text
    code = mail_sender.latest_code_for(email)
    body: dict[str, Any] = {
        "email": email,
        "code": code,
        "password": password,
        "token_transport": token_transport,
    }
    if display_name is not None:
        body["display_name"] = display_name
    return await client.post("/api/v1/auth/register", json=body)


async def test_email_register_auto_username_profile_and_dual_identifier_login(
    pg_client: httpx.AsyncClient,
    mail_sender: CaptureMailSender,
) -> None:
    # 1. 发送验证码并完成注册(自动生成唯一用户名, 写入 email_verified_at)
    r_reg = await _register_by_email(
        pg_client,
        mail_sender,
        email="Alice.Dev@Example.com",
        password="Pass@2026!",
        display_name="Alice",
        token_transport="body",
    )
    assert r_reg.status_code == 200, r_reg.text
    reg_data = r_reg.json()["data"]
    assert reg_data["token_transport"] == "body"
    assert reg_data["refresh_token"]
    assert reg_data["user"]["email"] == "alice.dev@example.com"
    assert reg_data["user"]["email_verified_at"] is not None
    assert reg_data["user"]["username"] == "alice.dev"
    assert reg_data["user"]["account_type"] == "user"
    assert reg_data["user"]["role"] == "user"
    assert reg_data["user"]["has_password"] is True

    # 2. 相同邮箱(忽略大小写)发码直接拒绝 409
    r_dup = await pg_client.post(
        "/api/v1/auth/email-codes",
        json={"email": "ALICE.DEV@example.com", "purpose": "register"},
    )
    assert r_dup.status_code == 409
    assert r_dup.json()["code"] == "AUTH_EMAIL_TAKEN"

    # 3. 邮箱前缀相同的另一邮箱注册时, 自动追加随机后缀规避用户名冲突
    r_reg2 = await _register_by_email(
        pg_client,
        mail_sender,
        email="alice.dev@other.org",
        password="Pass@2026!",
    )
    assert r_reg2.status_code == 200, r_reg2.text
    user2_username = r_reg2.json()["data"]["user"]["username"]
    assert user2_username.startswith("alice.dev_") and user2_username != "alice.dev"

    # 4. 登录同时支持邮箱与自动生成的用户名(均大小写不敏感)
    r_login_email = await pg_client.post(
        "/api/v1/auth/login",
        json={
            "identifier": "ALICE.DEV@EXAMPLE.COM",
            "password": "Pass@2026!",
            "token_transport": "body",
        },
    )
    assert r_login_email.status_code == 200

    r_login_user = await pg_client.post(
        "/api/v1/auth/login",
        json={
            "identifier": "ALICE.DEV",
            "password": "Pass@2026!",
            "token_transport": "body",
        },
    )
    assert r_login_user.status_code == 200
    assert r_login_user.json()["data"]["user"]["id"] == reg_data["user"]["id"]

    # 5. 非法密码与非法验证码在入口被拒
    r_bad_pass = await pg_client.post(
        "/api/v1/auth/register",
        json={"email": "bob@example.com", "code": "123456", "password": "has space 123"},
    )
    assert r_bad_pass.status_code == 422
    r_bad_code = await pg_client.post(
        "/api/v1/auth/register",
        json={"email": "bob@example.com", "code": "abcdef", "password": "Pass@2026!"},
    )
    assert r_bad_code.status_code == 422

    # 6. GET/PATCH /users/me 仅可更新 display_name/avatar_url, 不能直接改写 email
    headers = {"Authorization": f"Bearer {reg_data['access_token']}"}
    r_patch = await pg_client.patch(
        "/api/v1/users/me",
        headers=headers,
        json={
            "display_name": "Alice Updated",
            "avatar_url": "https://s3.yuki.example.com/public/a.webp",
            "email": "hijack@evil.example",
        },
    )
    assert r_patch.status_code == 200
    patched = r_patch.json()["data"]
    assert patched["display_name"] == "Alice Updated"
    assert patched["avatar_url"] == "https://s3.yuki.example.com/public/a.webp"
    assert patched["email"] == "alice.dev@example.com"

    # display_name=null、空白与非法 URL 返回 422, 不得误清空已有头像
    assert (
        await pg_client.patch("/api/v1/users/me", headers=headers, json={"display_name": None})
    ).status_code == 422
    for bad_avatar in ("   ", "https://:443", "https://example.com:abc"):
        assert (
            await pg_client.patch(
                "/api/v1/users/me", headers=headers, json={"avatar_url": bad_avatar}
            )
        ).status_code == 422
    r_check = await pg_client.get("/api/v1/users/me", headers=headers)
    assert r_check.json()["data"]["avatar_url"] == "https://s3.yuki.example.com/public/a.webp"


async def test_email_code_cooldown_max_attempts_and_delivery_failure_rollback(
    pg_app: FastAPI,
    pg_client: httpx.AsyncClient,
    mail_sender: CaptureMailSender,
) -> None:
    pg_app.dependency_overrides[get_auth_settings] = lambda: AuthSettings(
        auth_email_code_max_attempts=2,
        auth_email_code_cooldown_seconds=60,
    )
    try:
        # 1. 发信失败返回 503 且释放冷却锁, 可立即重试成功
        mail_sender.fail_next = True
        r_fail = await pg_client.post(
            "/api/v1/auth/email-codes",
            json={"email": "retry@example.com", "purpose": "register"},
        )
        assert r_fail.status_code == 503
        assert r_fail.json()["code"] == "AUTH_EMAIL_SEND_FAILED"

        r_ok = await pg_client.post(
            "/api/v1/auth/email-codes",
            json={"email": "retry@example.com", "purpose": "register"},
        )
        assert r_ok.status_code == 200
        real_code = mail_sender.latest_code_for("retry@example.com")

        # 2. 冷却期内重发返回 429
        r_cd = await pg_client.post(
            "/api/v1/auth/email-codes",
            json={"email": "retry@example.com", "purpose": "register"},
        )
        assert r_cd.status_code == 429
        assert r_cd.json()["code"] == "AUTH_EMAIL_CODE_COOLDOWN"

        # 3. 连续输错 2 次后验证码自动作废, 即使随后输入正确验证码也失败
        wrong_code = "000000" if real_code != "000000" else "999999"
        for _ in range(2):
            r_wrong = await pg_client.post(
                "/api/v1/auth/register",
                json={"email": "retry@example.com", "code": wrong_code, "password": "Pass@2026!"},
            )
            assert r_wrong.status_code == 400
            assert r_wrong.json()["code"] == "AUTH_EMAIL_CODE_INVALID"

        r_burned = await pg_client.post(
            "/api/v1/auth/register",
            json={"email": "retry@example.com", "code": real_code, "password": "Pass@2026!"},
        )
        assert r_burned.status_code == 400
        assert r_burned.json()["code"] == "AUTH_EMAIL_CODE_INVALID"
    finally:
        pg_app.dependency_overrides.clear()


async def test_unverified_email_rejected_and_reset_password_suppresses_delivery_failure(
    pg_client: httpx.AsyncClient,
    mail_sender: CaptureMailSender,
    db_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    # 1. 未验证邮箱不可用于邮箱登录与找回密码, 但账号仍可通过用户名登录
    async with db_session_factory() as session:
        await create_user_account(
            session,
            username="unverified_user",
            display_name="Unverified",
            email="unverified@example.com",
            email_verified_at=None,
            password_hash=hash_password("Pass@2026!"),
        )
        await session.commit()

    r_unverified_login = await pg_client.post(
        "/api/v1/auth/login",
        json={"identifier": "unverified@example.com", "password": "Pass@2026!"},
    )
    assert r_unverified_login.status_code == 401
    assert r_unverified_login.json()["code"] == "AUTH_INVALID_CREDENTIALS"

    assert (
        await pg_client.post(
            "/api/v1/auth/login",
            json={"identifier": "unverified_user", "password": "Pass@2026!"},
        )
    ).status_code == 200

    before_msgs = len(mail_sender.messages)
    r_unverified_reset = await pg_client.post(
        "/api/v1/auth/email-codes",
        json={"email": "unverified@example.com", "purpose": "reset_password"},
    )
    assert r_unverified_reset.status_code == 200
    assert len(mail_sender.messages) == before_msgs

    # 2. 已验证账号在找回密码通道故障时仍返回 200 且保留冷却(与不存在邮箱行为一致, 防枚举)
    r_reg = await _register_by_email(
        pg_client,
        mail_sender,
        email="verified.reset@example.com",
        password="Pass@2026!",
    )
    assert r_reg.status_code == 200

    mail_sender.fail_next = True
    r_reset_fail = await pg_client.post(
        "/api/v1/auth/email-codes",
        json={"email": "verified.reset@example.com", "purpose": "reset_password"},
    )
    assert r_reset_fail.status_code == 200

    r_reset_cd = await pg_client.post(
        "/api/v1/auth/email-codes",
        json={"email": "verified.reset@example.com", "purpose": "reset_password"},
    )
    assert r_reset_cd.status_code == 429
    assert r_reset_cd.json()["code"] == "AUTH_EMAIL_CODE_COOLDOWN"

    # 3. 未验证邮箱账号本人可通过 change-code + change 完成同址验证(不被 UNCHANGED/TAKEN 阻断)
    r_unverified_tok = await pg_client.post(
        "/api/v1/auth/login",
        json={"identifier": "unverified_user", "password": "Pass@2026!"},
    )
    h_unverified = {"Authorization": f"Bearer {r_unverified_tok.json()['data']['access_token']}"}
    assert (
        await pg_client.post(
            "/api/v1/auth/email/change-code",
            headers=h_unverified,
            json={"new_email": "unverified@example.com"},
        )
    ).status_code == 200
    assert (
        await pg_client.post(
            "/api/v1/auth/email/change",
            headers=h_unverified,
            json={
                "new_email": "unverified@example.com",
                "code": mail_sender.latest_code_for("unverified@example.com"),
                "current_password": "Pass@2026!",
            },
        )
    ).status_code == 200
    assert (
        await pg_client.post(
            "/api/v1/auth/login",
            json={"identifier": "unverified@example.com", "password": "Pass@2026!"},
        )
    ).status_code == 200

    # 4. 跨账号找回密码拦截: A 收码后换绑邮箱, B 注册该旧邮箱后, A 的旧找回码不得重置 B 的密码
    r_a = await _register_by_email(
        pg_client,
        mail_sender,
        email="transfer@example.com",
        password="UserAPass!1",
    )
    assert r_a.status_code == 200
    h_a = {"Authorization": f"Bearer {r_a.json()['data']['access_token']}"}

    assert (
        await pg_client.post(
            "/api/v1/auth/email-codes",
            json={"email": "transfer@example.com", "purpose": "reset_password"},
        )
    ).status_code == 200
    a_reset_code = mail_sender.latest_code_for("transfer@example.com")

    assert (
        await pg_client.post(
            "/api/v1/auth/email/change-code",
            headers=h_a,
            json={"new_email": "a.moved@example.com"},
        )
    ).status_code == 200
    assert (
        await pg_client.post(
            "/api/v1/auth/email/change",
            headers=h_a,
            json={
                "new_email": "a.moved@example.com",
                "code": mail_sender.latest_code_for("a.moved@example.com"),
                "current_password": "UserAPass!1",
            },
        )
    ).status_code == 200

    r_b = await _register_by_email(
        pg_client,
        mail_sender,
        email="userb.init@example.com",
        password="UserBPass!2",
    )
    assert r_b.status_code == 200
    b_data = r_b.json()["data"]
    h_b = {"Authorization": f"Bearer {b_data['access_token']}"}
    assert (
        await pg_client.post(
            "/api/v1/auth/email/change-code",
            headers=h_b,
            json={"new_email": "transfer@example.com"},
        )
    ).status_code == 200
    assert (
        await pg_client.post(
            "/api/v1/auth/email/change",
            headers=h_b,
            json={
                "new_email": "transfer@example.com",
                "code": mail_sender.latest_code_for("transfer@example.com"),
                "current_password": "UserBPass!2",
            },
        )
    ).status_code == 200

    r_cross_reset = await pg_client.post(
        "/api/v1/auth/password/reset",
        json={
            "email": "transfer@example.com",
            "code": a_reset_code,
            "new_password": "HijackPass!9",
        },
    )
    assert r_cross_reset.status_code == 400
    assert r_cross_reset.json()["code"] == "AUTH_EMAIL_CODE_INVALID"

    # B 的会话与原密码保持完好
    assert (
        await pg_client.post(
            "/api/v1/auth/refresh",
            json={"token_transport": "body", "refresh_token": b_data["refresh_token"]},
        )
    ).status_code == 200
    assert (
        await pg_client.post(
            "/api/v1/auth/login",
            json={"identifier": "transfer@example.com", "password": "UserBPass!2"},
        )
    ).status_code == 200


async def test_cookie_transport_refresh_rotation_and_reuse_detection(
    pg_client: httpx.AsyncClient,
    mail_sender: CaptureMailSender,
) -> None:
    r_reg = await _register_by_email(
        pg_client,
        mail_sender,
        email="web_user@example.com",
        password="WebPass#123",
        token_transport="cookie",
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
    r_ref1 = await pg_client.post("/api/v1/auth/refresh", json={"token_transport": "cookie"})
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


async def test_multi_sessions_password_change_reset_and_email_change(
    pg_client: httpx.AsyncClient,
    mail_sender: CaptureMailSender,
) -> None:
    r_dev1 = await _register_by_email(
        pg_client,
        mail_sender,
        email="multi@example.com",
        password="OldPass!123",
        token_transport="body",
    )
    dev1 = r_dev1.json()["data"]

    r_dev2 = await pg_client.post(
        "/api/v1/auth/login",
        json={
            "identifier": "multi@example.com",
            "password": "OldPass!123",
            "token_transport": "body",
        },
    )
    assert r_dev2.status_code == 200
    dev2 = r_dev2.json()["data"]

    h1 = {"Authorization": f"Bearer {dev1['access_token']}"}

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

    assert (
        await pg_client.post(
            "/api/v1/auth/password",
            headers=h1,
            json={"current_password": "OldPass!123", "new_password": "NewPass!456"},
        )
    ).status_code == 200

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

    # 再开设备 3, 验证换绑邮箱(错误密码不消耗验证码 -> 正确密码与验证码成功后撤其他设备)
    r_dev3 = await pg_client.post(
        "/api/v1/auth/login",
        json={"identifier": "multi", "password": "NewPass!456", "token_transport": "body"},
    )
    assert r_dev3.status_code == 200
    dev3 = r_dev3.json()["data"]

    r_same_email = await pg_client.post(
        "/api/v1/auth/email/change-code",
        headers=h1,
        json={"new_email": "multi@example.com"},
    )
    assert r_same_email.status_code == 400 and r_same_email.json()["code"] == "AUTH_EMAIL_UNCHANGED"

    assert (
        await pg_client.post(
            "/api/v1/auth/email/change-code",
            headers=h1,
            json={"new_email": "multi.new@example.com"},
        )
    ).status_code == 200
    change_code = mail_sender.latest_code_for("multi.new@example.com")

    r_bad_pw = await pg_client.post(
        "/api/v1/auth/email/change",
        headers=h1,
        json={
            "new_email": "multi.new@example.com",
            "code": change_code,
            "current_password": "WrongPassword1",
        },
    )
    assert r_bad_pw.status_code == 400
    assert r_bad_pw.json()["code"] == "AUTH_CURRENT_PASSWORD_INVALID"

    # 密码错误未消耗验证码, 改用正确密码立即成功
    r_chg_email = await pg_client.post(
        "/api/v1/auth/email/change",
        headers=h1,
        json={
            "new_email": "multi.new@example.com",
            "code": change_code,
            "current_password": "NewPass!456",
        },
    )
    assert r_chg_email.status_code == 200

    # 设备 3 被撤销, 设备 1 仍可刷新, 且邮箱已更新
    assert (
        await pg_client.post(
            "/api/v1/auth/refresh",
            json={"token_transport": "body", "refresh_token": dev3["refresh_token"]},
        )
    ).status_code == 401
    r_me = await pg_client.get("/api/v1/users/me", headers=h1)
    assert r_me.json()["data"]["email"] == "multi.new@example.com"

    # 忘记密码防枚举: 未注册邮箱首次返回 200 不发信, 冷却内第二次同样返回 429
    before_count = len(mail_sender.messages)
    r_ghost1 = await pg_client.post(
        "/api/v1/auth/email-codes",
        json={"email": "nobody@example.com", "purpose": "reset_password"},
    )
    assert r_ghost1.status_code == 200
    assert len(mail_sender.messages) == before_count
    r_ghost2 = await pg_client.post(
        "/api/v1/auth/email-codes",
        json={"email": "nobody@example.com", "purpose": "reset_password"},
    )
    assert r_ghost2.status_code == 429
    assert r_ghost2.json()["code"] == "AUTH_EMAIL_CODE_COOLDOWN"

    # 真实邮箱重置密码 -> 撤销全部会话(含设备 1), 旧密码失效、新密码登录成功
    assert (
        await pg_client.post(
            "/api/v1/auth/email-codes",
            json={"email": "multi.new@example.com", "purpose": "reset_password"},
        )
    ).status_code == 200
    reset_code = mail_sender.latest_code_for("multi.new@example.com")
    assert (
        await pg_client.post(
            "/api/v1/auth/password/reset",
            json={
                "email": "multi.new@example.com",
                "code": reset_code,
                "new_password": "ResetPass!789",
            },
        )
    ).status_code == 200

    # 设备 1 的旧会话已被撤销, 既无法刷新也无法再发起换绑邮箱
    assert (
        await pg_client.post(
            "/api/v1/auth/refresh",
            json={
                "token_transport": "body",
                "refresh_token": r_dev1_ref.json()["data"]["refresh_token"],
            },
        )
    ).status_code == 401
    r_revoked_chg = await pg_client.post(
        "/api/v1/auth/email/change-code",
        headers=h1,
        json={"new_email": "another@example.com"},
    )
    assert r_revoked_chg.status_code == 401
    assert r_revoked_chg.json()["code"] == "AUTH_SESSION_INVALID"

    assert (
        await pg_client.post(
            "/api/v1/auth/login",
            json={
                "identifier": "multi.new@example.com",
                "password": "NewPass!456",
                "token_transport": "body",
            },
        )
    ).status_code == 401
    assert (
        await pg_client.post(
            "/api/v1/auth/login",
            json={
                "identifier": "multi.new@example.com",
                "password": "ResetPass!789",
                "token_transport": "body",
            },
        )
    ).status_code == 200


async def test_disabled_account_registration_toggle_and_admin_cli(
    pg_app: FastAPI,
    pg_client: httpx.AsyncClient,
    db_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    # 1. CLI 创建管理员账号(采用 EmailStr 返回的规范地址并自动标记已验证, 同时校验用户名与邮箱查重)
    async with db_session_factory() as session:
        admin = await create_admin_account(
            session,
            username="RootAdmin",
            password="AdminPass!2026",
            display_name="Owner",
            email="Owner <Owner@Example.com>",
        )
        assert admin.account_type == AccountType.ADMIN.value
        assert admin.role == Role.ADMIN.value
        assert admin.email == "owner@example.com"
        assert admin.email_verified_at is not None

        with pytest.raises(ValueError, match="用户名已存在"):
            await create_admin_account(session, username="rootadmin", password="AdminPass!2026")
        with pytest.raises(ValueError, match="邮箱已存在"):
            await create_admin_account(
                session,
                username="SecondAdmin",
                password="AdminPass!2026",
                email="OWNER@example.com",
            )
        with pytest.raises(ValueError, match="不含 @"):
            await create_admin_account(
                session,
                username="bad@admin",
                password="AdminPass!2026",
            )

    # 2. 管理员既可用短用户名登录, 也可用邮箱登录
    r_login = await pg_client.post(
        "/api/v1/auth/login",
        json={"identifier": "rootadmin", "password": "AdminPass!2026", "token_transport": "body"},
    )
    assert r_login.status_code == 200
    login_data = r_login.json()["data"]
    assert login_data["user"]["account_type"] == "admin"
    assert login_data["user"]["role"] == "admin"

    r_login_email = await pg_client.post(
        "/api/v1/auth/login",
        json={
            "identifier": "owner@example.com",
            "password": "AdminPass!2026",
            "token_transport": "body",
        },
    )
    assert r_login_email.status_code == 200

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
        json={"identifier": "RootAdmin", "password": "AdminPass!2026", "token_transport": "body"},
    )
    assert r_relogin.status_code == 403 and r_relogin.json()["code"] == "AUTH_ACCOUNT_DISABLED"

    # 4. 关闭注册开关时发码与注册均被拒绝
    pg_app.dependency_overrides[get_auth_settings] = lambda: AuthSettings(
        auth_registration_enabled=False
    )
    try:
        r_closed_code = await pg_client.post(
            "/api/v1/auth/email-codes",
            json={"email": "newcomer@example.com", "purpose": "register"},
        )
        assert r_closed_code.status_code == 403
        assert r_closed_code.json()["code"] == "AUTH_REGISTRATION_DISABLED"

        r_closed = await pg_client.post(
            "/api/v1/auth/register",
            json={"email": "newcomer@example.com", "code": "123456", "password": "Pass@2026!"},
        )
        assert r_closed.status_code == 403
        assert r_closed.json()["code"] == "AUTH_REGISTRATION_DISABLED"
    finally:
        pg_app.dependency_overrides.clear()


async def test_login_and_change_password_concurrency_and_password_rate_limit(
    pg_app: FastAPI,
    pg_client: httpx.AsyncClient,
    mail_sender: CaptureMailSender,
    db_session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    r_reg = await _register_by_email(
        pg_client,
        mail_sender,
        email="race_user@example.com",
        password="OldPass!123",
        token_transport="body",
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
                    identifier="race_user@example.com",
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
        account = await get_user_by_email(chg_session, "race_user@example.com")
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

    # 2. 双数据库会话交错: 旧邮箱登录在验密暂停期间换绑完成, 恢复后旧邮箱登录必须被行锁复检拒绝
    email_login_started = asyncio.Event()
    allow_email_login_continue = asyncio.Event()

    async def _slow_email_login_verify(plain: str, hashed: str) -> bool:
        if plain == "NewPass!456" and not email_login_started.is_set():
            email_login_started.set()
            await allow_email_login_continue.wait()
        return await real_verify(plain, hashed)

    monkeypatch.setattr(auth_service, "verify_password_async", _slow_email_login_verify)
    app_settings: Settings = pg_app.state.settings
    redis_cli = pg_app.state.redis

    async def _run_old_email_login() -> None:
        async with db_session_factory() as login_session:
            await auth_service.login_with_password(
                login_session,
                payload=LoginRequest(
                    identifier="race_user@example.com",
                    password="NewPass!456",
                    token_transport=AuthTransport.BODY,
                ),
                settings=app_settings,
                ip_address="127.0.0.1",
                user_agent="test-email-race",
            )

    email_login_task = asyncio.create_task(_run_old_email_login())
    await email_login_started.wait()

    async with db_session_factory() as chg_email_session:
        account = await get_user_by_email(chg_email_session, "race_user@example.com")
        assert account is not None
        await save_email_code(
            redis_cli,
            settings=app_settings,
            purpose=EmailCodePurpose.CHANGE_EMAIL,
            email="race_user.new@example.com",
            code="654321",
            ttl_seconds=300,
            user_id=account.id,
        )
        await email_service.change_email(
            chg_email_session,
            redis_cli,
            user_id=account.id,
            current_session_id=reg_session_id,
            payload=ChangeEmailRequest(
                new_email="race_user.new@example.com",
                code="654321",
                current_password="NewPass!456",
            ),
            settings=app_settings,
            auth_settings=AuthSettings(),
        )

    allow_email_login_continue.set()
    with pytest.raises(BusinessException) as email_exc:
        await email_login_task
    assert email_exc.value.api_code.code == "AUTH_INVALID_CREDENTIALS"
