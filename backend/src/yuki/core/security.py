from __future__ import annotations

import base64
import os
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Any
from uuid import UUID

import jwt
from anyio import to_thread
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from jwt import InvalidTokenError as PyJWTError
from pwdlib import PasswordHash
from uuid_utils import uuid7

if TYPE_CHECKING:
    from yuki.core.config import Settings

_AES_GCM_NONCE_BYTES = 12
_AES_256_KEY_BYTES = 32
_password_hasher = PasswordHash.recommended()


class AccountType(StrEnum):
    """账号类型(划分 C 端与 B 端)"""

    USER = "user"
    ADMIN = "admin"


class Role(StrEnum):
    """互斥单角色(不设 superadmin 三级体系)"""

    USER = "user"
    ADMIN = "admin"


class TokenType(StrEnum):
    """JWT 令牌用途标识"""

    ACCESS = "access"
    REFRESH = "refresh"


class AuthTransport(StrEnum):
    """刷新令牌传输承载方式"""

    COOKIE = "cookie"
    BODY = "body"


class InvalidTokenError(ValueError):
    """令牌无效、过期或类型不匹配"""


@dataclass(frozen=True, slots=True)
class AuthPrincipal:
    """无状态 Access JWT 解析后的公共认证主体"""

    user_id: UUID
    account_type: AccountType
    role: Role
    session_id: UUID
    jti: UUID


@dataclass(frozen=True, slots=True)
class RefreshTokenClaims:
    """Refresh JWT 解析结果"""

    user_id: UUID
    session_id: UUID
    jti: UUID
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class IssuedToken:
    """签发后的令牌与元数据"""

    token: str
    jti: UUID
    expires_at: datetime


def _new_uuid7() -> UUID:
    return UUID(bytes=uuid7().bytes)


def create_access_token(
    *,
    user_id: UUID,
    account_type: AccountType,
    role: Role,
    session_id: UUID,
    settings: Settings,
) -> IssuedToken:
    """签发无状态 Access JWT"""
    now = datetime.now(UTC)
    expires_at = now + timedelta(minutes=settings.jwt_access_ttl_minutes)
    jti = _new_uuid7()
    payload: dict[str, Any] = {
        "sub": str(user_id),
        "account_type": account_type.value,
        "role": role.value,
        "sid": str(session_id),
        "jti": str(jti),
        "typ": TokenType.ACCESS.value,
        "iat": now,
        "exp": expires_at,
    }
    token = jwt.encode(
        payload,
        settings.jwt_secret_key.get_secret_value(),
        algorithm=settings.jwt_algorithm,
    )
    return IssuedToken(token=token, jti=jti, expires_at=expires_at)


def create_refresh_token(
    *,
    user_id: UUID,
    session_id: UUID,
    settings: Settings,
) -> IssuedToken:
    """签发 Refresh JWT(仅 jti 持久化至 auth_sessions)"""
    now = datetime.now(UTC)
    expires_at = now + timedelta(days=settings.jwt_refresh_ttl_days)
    jti = _new_uuid7()
    payload: dict[str, Any] = {
        "sub": str(user_id),
        "sid": str(session_id),
        "jti": str(jti),
        "typ": TokenType.REFRESH.value,
        "iat": now,
        "exp": expires_at,
    }
    token = jwt.encode(
        payload,
        settings.jwt_secret_key.get_secret_value(),
        algorithm=settings.jwt_algorithm,
    )
    return IssuedToken(token=token, jti=jti, expires_at=expires_at)


def _decode_jwt(token: str, expected_type: TokenType, settings: Settings) -> dict[str, Any]:
    try:
        payload: dict[str, Any] = jwt.decode(
            token,
            settings.jwt_secret_key.get_secret_value(),
            algorithms=[settings.jwt_algorithm],
            options={"require": ["sub", "sid", "jti", "typ", "exp", "iat"]},
        )
    except PyJWTError as exc:
        raise InvalidTokenError("令牌无效或已过期") from exc

    if payload.get("typ") != expected_type.value:
        raise InvalidTokenError("令牌类型不匹配")
    return payload


def decode_access_token(token: str, settings: Settings) -> AuthPrincipal:
    """无状态校验 Access JWT 并还原公共认证主体"""
    payload = _decode_jwt(token, TokenType.ACCESS, settings)
    try:
        return AuthPrincipal(
            user_id=UUID(str(payload["sub"])),
            account_type=AccountType(str(payload["account_type"])),
            role=Role(str(payload["role"])),
            session_id=UUID(str(payload["sid"])),
            jti=UUID(str(payload["jti"])),
        )
    except (KeyError, ValueError) as exc:
        raise InvalidTokenError("访问令牌声明格式错误") from exc


def decode_refresh_token(token: str, settings: Settings) -> RefreshTokenClaims:
    """校验 Refresh JWT 签名与有效期(jti 比对由会话层执行)"""
    payload = _decode_jwt(token, TokenType.REFRESH, settings)
    try:
        exp_ts = float(payload["exp"])
        return RefreshTokenClaims(
            user_id=UUID(str(payload["sub"])),
            session_id=UUID(str(payload["sid"])),
            jti=UUID(str(payload["jti"])),
            expires_at=datetime.fromtimestamp(exp_ts, tz=UTC),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise InvalidTokenError("刷新令牌声明格式错误") from exc


def hash_password(plain_password: str) -> str:
    """使用 Argon2 生成密码哈希"""
    return _password_hasher.hash(plain_password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """校验明文密码与 Argon2 哈希"""
    return _password_hasher.verify(plain_password, hashed_password)


async def hash_password_async(plain_password: str) -> str:
    """在工作线程中执行 Argon2 哈希, 避免阻塞事件循环"""
    return await to_thread.run_sync(hash_password, plain_password)


async def verify_password_async(plain_password: str, hashed_password: str) -> bool:
    """在工作线程中执行 Argon2 验密, 避免阻塞事件循环"""
    return await to_thread.run_sync(verify_password, plain_password, hashed_password)


def _load_aes_gcm(key_b64: str) -> AESGCM:
    if not key_b64:
        raise ValueError("未配置 BYOK_ENCRYPTION_KEY")
    try:
        key_bytes = base64.urlsafe_b64decode(key_b64.encode("ascii"))
    except ValueError as exc:
        raise ValueError("BYOK_ENCRYPTION_KEY 不是合法的 Base64 编码") from exc
    if len(key_bytes) != _AES_256_KEY_BYTES:
        raise ValueError("BYOK_ENCRYPTION_KEY 解码后必须为 32 字节(256 位)")
    return AESGCM(key_bytes)


def encrypt_secret(plaintext: str, key_b64: str) -> str:
    """使用 AES-256-GCM 加密敏感凭据(如 BYOK API Key)"""
    aesgcm = _load_aes_gcm(key_b64)
    nonce = os.urandom(_AES_GCM_NONCE_BYTES)
    ciphertext = aesgcm.encrypt(nonce, plaintext.encode("utf-8"), None)
    return base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii")


def decrypt_secret(token: str, key_b64: str) -> str:
    """解密 AES-256-GCM 密文"""
    aesgcm = _load_aes_gcm(key_b64)
    try:
        raw = base64.urlsafe_b64decode(token.encode("ascii"))
    except ValueError as exc:
        raise ValueError("密文格式错误") from exc
    if len(raw) <= _AES_GCM_NONCE_BYTES:
        raise ValueError("密文长度不合法")
    nonce, ciphertext = raw[:_AES_GCM_NONCE_BYTES], raw[_AES_GCM_NONCE_BYTES:]
    try:
        plaintext = aesgcm.decrypt(nonce, ciphertext, None)
    except InvalidTag as exc:
        raise ValueError("密文校验失败或密钥不匹配") from exc
    return plaintext.decode("utf-8")
