import re
import secrets

from yuki.modules.users.constants import USERNAME_MAX_LENGTH, USERNAME_MIN_LENGTH

_NON_USERNAME_CHARS = re.compile(r"[^A-Za-z0-9_.-]")
USERNAME_GENERATION_RETRIES = 5


def build_base_username(
    *,
    preferred: str | None = None,
    email: str | None = None,
    fallback_prefix: str = "user",
) -> str:
    """从首选名或邮箱前缀清洗出合法 ASCII 用户名基底"""
    raw_seed = preferred
    if not raw_seed and email and "@" in email:
        raw_seed = email.split("@", 1)[0]
    cleaned = _NON_USERNAME_CHARS.sub("", raw_seed or "").strip("._-")
    if len(cleaned) < USERNAME_MIN_LENGTH:
        cleaned = f"{fallback_prefix}_user"
    return cleaned[:USERNAME_MAX_LENGTH]


def with_random_suffix(base: str) -> str:
    """为用户名基底追加随机后缀以规避唯一约束碰撞"""
    suffix = f"_{secrets.token_hex(3)}"
    max_prefix = USERNAME_MAX_LENGTH - len(suffix)
    return f"{base[:max_prefix]}{suffix}"
