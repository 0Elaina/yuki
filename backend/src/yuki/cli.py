import argparse
import asyncio
import getpass
import re
import sys
from datetime import UTC, datetime

from pydantic import EmailStr, TypeAdapter, ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from yuki.core.config import Settings, get_settings
from yuki.core.database import create_engine, create_session_factory
from yuki.core.security import AccountType, Role, hash_password
from yuki.modules.auth.constants import (
    PASSWORD_MAX_LENGTH,
    PASSWORD_MIN_LENGTH,
    PASSWORD_PATTERN,
)
from yuki.modules.users.constants import (
    EMAIL_MAX_LENGTH,
    UQ_USER_ACCOUNTS_LOWER_EMAIL,
    USERNAME_MAX_LENGTH,
    USERNAME_MIN_LENGTH,
    USERNAME_PATTERN,
    UserStatus,
    normalize_email,
)
from yuki.modules.users.models import UserAccount
from yuki.modules.users.repository import (
    create_user_account,
    get_user_by_email,
    get_user_by_username,
)

_USERNAME_RE = re.compile(USERNAME_PATTERN)
_PASSWORD_RE = re.compile(PASSWORD_PATTERN)
_EMAIL_ADAPTER = TypeAdapter(EmailStr)


def _validate_optional_email(raw_email: str | None) -> str | None:
    if raw_email is None or not raw_email.strip():
        return None
    try:
        validated = str(_EMAIL_ADAPTER.validate_python(raw_email.strip()))
    except ValidationError as exc:
        raise ValueError(f"邮箱格式无效: {raw_email}") from exc
    normalized = normalize_email(validated)
    if len(normalized) > EMAIL_MAX_LENGTH:
        raise ValueError(f"邮箱长度不能超过 {EMAIL_MAX_LENGTH} 字符")
    return normalized


def _validate_credentials(username: str, password: str) -> None:
    if (
        not (USERNAME_MIN_LENGTH <= len(username) <= USERNAME_MAX_LENGTH)
        or _USERNAME_RE.fullmatch(username) is None
    ):
        raise ValueError("用户名须为 3-32 位英文字母、数字或 _.-+ (不含 @ 与空白)")
    if (
        not (PASSWORD_MIN_LENGTH <= len(password) <= PASSWORD_MAX_LENGTH)
        or _PASSWORD_RE.fullmatch(password) is None
    ):
        raise ValueError("密码须为 8-128 位英文字母、数字或常见半角符号")


async def create_admin_account(
    session: AsyncSession,
    *,
    username: str,
    password: str,
    display_name: str | None = None,
    email: str | None = None,
) -> UserAccount:
    """幂等创建 B 端管理员账号(已存在同名账号时拒绝覆写)"""
    clean_username = username.strip()
    _validate_credentials(clean_username, password)
    normalized_email = _validate_optional_email(email)

    existing = await get_user_by_username(session, clean_username)
    if existing is not None:
        raise ValueError(f"用户名已存在, 拒绝覆写: {clean_username}")
    if normalized_email is not None:
        existing_email = await get_user_by_email(session, normalized_email)
        if existing_email is not None:
            raise ValueError(f"邮箱已存在, 拒绝覆写: {normalized_email}")

    now = datetime.now(UTC)
    try:
        account = await create_user_account(
            session,
            username=clean_username,
            display_name=(display_name or clean_username).strip(),
            email=normalized_email,
            email_verified_at=now if normalized_email is not None else None,
            password_hash=hash_password(password),
            account_type=AccountType.ADMIN,
            role=Role.ADMIN,
            status=UserStatus.ACTIVE,
        )
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        if UQ_USER_ACCOUNTS_LOWER_EMAIL in str(exc.orig or exc):
            raise ValueError(f"邮箱已存在, 拒绝覆写: {normalized_email}") from exc
        raise ValueError(f"用户名已存在, 拒绝覆写: {clean_username}") from exc

    return account


async def _run_create_admin(
    *,
    username: str,
    password: str,
    display_name: str | None,
    email: str | None,
    settings: Settings,
) -> int:
    engine = create_engine(settings)
    session_factory = create_session_factory(engine)
    try:
        async with session_factory() as session:
            account = await create_admin_account(
                session,
                username=username,
                password=password,
                display_name=display_name,
                email=email,
            )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    finally:
        await engine.dispose()

    print(f"管理员账号创建成功: id={account.id}, username={account.username}")
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="yuki-cli", description="Yuki 后端运维命令行工具")
    subparsers = parser.add_subparsers(dest="command", required=True)

    admin_parser = subparsers.add_parser("create-admin", help="初始化管理员账号")
    admin_parser.add_argument("--username", default=None, help="管理员用户名")
    admin_parser.add_argument("--password", default=None, help="管理员密码(省略时交互式安全输入)")
    admin_parser.add_argument("--display-name", default=None, help="展示名称")
    admin_parser.add_argument(
        "--email", default=None, help="可选登录邮箱(提供时查重并自动标记为已验证)"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    settings = get_settings()
    if args.command == "create-admin":
        username: str = args.username or input("管理员用户名: ").strip()
        password: str = args.password or getpass.getpass("管理员密码: ")
        if not args.password:
            confirm = getpass.getpass("再次输入密码: ")
            if password != confirm:
                print("两次输入的密码不一致", file=sys.stderr)
                return 1
        return asyncio.run(
            _run_create_admin(
                username=username,
                password=password,
                display_name=args.display_name,
                email=args.email,
                settings=settings,
            )
        )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
