import hashlib
import hmac
import secrets
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from loguru import logger
from redis.asyncio import Redis
from redis.exceptions import RedisError

from yuki.common.codes import CommonApiCode
from yuki.common.exceptions import BusinessException
from yuki.core.config import Settings
from yuki.core.mail import EmailMessage
from yuki.core.redis import redis_key
from yuki.modules.auth.constants import EMAIL_CODE_LENGTH, AuthApiCode, EmailCodePurpose
from yuki.modules.users.constants import normalize_email

_REDIS_ERRORS = (RedisError, OSError, TimeoutError)
_HMAC_DOMAIN = b"yuki-auth-email-code-v1"

# 原子校验并消费验证码: 命中时删除并返回绑定的 user_id, 失配时累加错误次数并在达上限后作废
_VERIFY_CONSUME_LUA = """
local key = KEYS[1]
local expected_digest = ARGV[1]
local expected_user_id = ARGV[2]
local max_attempts = tonumber(ARGV[3])

local values = redis.call('HMGET', key, 'digest', 'user_id')
local stored_digest = values[1]
local stored_user_id = values[2] or ''
if not stored_digest then
    return {0, ''}
end
if expected_user_id ~= '' and stored_user_id ~= expected_user_id then
    return {0, ''}
end
if stored_digest == expected_digest then
    redis.call('DEL', key)
    return {1, stored_user_id}
end

local attempts = redis.call('HINCRBY', key, 'attempts', 1)
if attempts >= max_attempts then
    redis.call('DEL', key)
end
return {0, ''}
"""


@dataclass(frozen=True, slots=True)
class EmailCodeVerifyResult:
    """验证码原子校验消费结果(携带签发时绑定的 user_id)"""

    verified: bool
    user_id: UUID | None = None


_PURPOSE_SUBJECTS: dict[EmailCodePurpose, str] = {
    EmailCodePurpose.REGISTER: "注册验证码",
    EmailCodePurpose.RESET_PASSWORD: "重置密码验证码",
    EmailCodePurpose.CHANGE_EMAIL: "更换邮箱验证码",
}


def _code_key(settings: Settings, purpose: EmailCodePurpose, email: str) -> str:
    return redis_key(settings, "auth", "email_code", purpose.value, email)


def _cooldown_key(settings: Settings, purpose: EmailCodePurpose, email: str) -> str:
    return redis_key(settings, "auth", "email_code_cd", purpose.value, email)


def _compute_code_digest(
    *,
    settings: Settings,
    purpose: EmailCodePurpose,
    email: str,
    code: str,
) -> str:
    key_material = hmac.new(
        settings.jwt_secret_key.get_secret_value().encode("utf-8"),
        _HMAC_DOMAIN,
        hashlib.sha256,
    ).digest()
    msg = f"{purpose.value}:{email}:{code}".encode()
    return hmac.new(key_material, msg, hashlib.sha256).hexdigest()


def generate_numeric_code() -> str:
    """使用密码学安全随机源生成固定长度数字验证码"""
    upper = 10**EMAIL_CODE_LENGTH
    return f"{secrets.randbelow(upper):0{EMAIL_CODE_LENGTH}d}"


def build_verification_email(
    *,
    app_name: str,
    to_email: str,
    purpose: EmailCodePurpose,
    code: str,
    ttl_seconds: int,
) -> EmailMessage:
    """构造标准验证码纯文本邮件"""
    action = _PURPOSE_SUBJECTS[purpose]
    ttl_minutes = max(1, ttl_seconds // 60)
    subject = f"[{app_name}] {action}"
    text_body = (
        f"您正在进行{action.removesuffix('验证码')}操作, 验证码为: {code}\n"
        f"验证码 {ttl_minutes} 分钟内有效, 请勿向他人泄露。\n"
        "如非本人操作, 请忽略本邮件。"
    )
    return EmailMessage(to=to_email, subject=subject, text_body=text_body)


async def acquire_email_code_cooldown(
    redis_client: Redis,
    *,
    settings: Settings,
    purpose: EmailCodePurpose,
    email: str,
    cooldown_seconds: int,
) -> None:
    """原子获取同用途同邮箱的重发冷却锁(未过期时拒绝重发)"""
    normalized = normalize_email(email)
    cd_key = _cooldown_key(settings, purpose, normalized)
    try:
        acquired = await redis_client.set(cd_key, "1", nx=True, ex=cooldown_seconds)
    except _REDIS_ERRORS as exc:
        logger.warning("写入邮箱验证码冷却锁失败: {}", type(exc).__name__)
        raise BusinessException(CommonApiCode.SERVICE_UNAVAILABLE, cause=exc) from exc
    if not acquired:
        raise BusinessException(AuthApiCode.AUTH_EMAIL_CODE_COOLDOWN)


async def save_email_code(
    redis_client: Redis,
    *,
    settings: Settings,
    purpose: EmailCodePurpose,
    email: str,
    code: str,
    ttl_seconds: int,
    user_id: UUID | None = None,
) -> None:
    """将验证码摘要与归属元数据写入 Redis"""
    normalized = normalize_email(email)
    key = _code_key(settings, purpose, normalized)
    digest = _compute_code_digest(
        settings=settings,
        purpose=purpose,
        email=normalized,
        code=code,
    )
    mapping: dict[Any, Any] = {
        "digest": digest,
        "attempts": "0",
        "user_id": str(user_id) if user_id is not None else "",
    }
    try:
        pipe = redis_client.pipeline(transaction=True)
        pipe.delete(key)
        pipe.hset(key, mapping=mapping)
        pipe.expire(key, ttl_seconds)
        await pipe.execute()
    except _REDIS_ERRORS as exc:
        logger.warning("写入邮箱验证码到 Redis 失败: {}", type(exc).__name__)
        raise BusinessException(CommonApiCode.SERVICE_UNAVAILABLE, cause=exc) from exc


async def clear_email_code(
    redis_client: Redis,
    *,
    settings: Settings,
    purpose: EmailCodePurpose,
    email: str,
    clear_cooldown: bool = True,
) -> None:
    """发信失败时清理刚写入的验证码键(按需决定是否同时释放冷却锁)"""
    normalized = normalize_email(email)
    keys = (
        (_code_key(settings, purpose, normalized), _cooldown_key(settings, purpose, normalized))
        if clear_cooldown
        else (_code_key(settings, purpose, normalized),)
    )
    try:
        await redis_client.delete(*keys)
    except _REDIS_ERRORS as exc:
        logger.warning("清理失败邮件验证码键异常: {}", type(exc).__name__)


async def verify_and_consume_email_code(
    redis_client: Redis,
    *,
    settings: Settings,
    purpose: EmailCodePurpose,
    email: str,
    code: str,
    max_attempts: int,
    user_id: UUID | None = None,
) -> EmailCodeVerifyResult:
    """原子校验并消费验证码(仅单次有效, 错误达上限立即销毁, 返回签发时绑定的 user_id)"""
    normalized = normalize_email(email)
    key = _code_key(settings, purpose, normalized)
    digest = _compute_code_digest(
        settings=settings,
        purpose=purpose,
        email=normalized,
        code=code,
    )
    expected_user_id = str(user_id) if user_id is not None else ""
    try:
        result: Any = await redis_client.eval(  # type: ignore[misc]
            _VERIFY_CONSUME_LUA,
            1,
            key,
            digest,
            expected_user_id,
            str(max_attempts),
        )
    except _REDIS_ERRORS as exc:
        logger.warning("校验邮箱验证码失败: {}", type(exc).__name__)
        raise BusinessException(CommonApiCode.SERVICE_UNAVAILABLE, cause=exc) from exc

    if not isinstance(result, list) or len(result) < 2 or int(result[0]) != 1:
        return EmailCodeVerifyResult(verified=False)

    raw_user_id = str(result[1] or "")
    if not raw_user_id:
        return EmailCodeVerifyResult(verified=True, user_id=None)
    try:
        return EmailCodeVerifyResult(verified=True, user_id=UUID(raw_user_id))
    except ValueError:
        return EmailCodeVerifyResult(verified=False)
