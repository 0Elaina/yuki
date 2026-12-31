import hmac
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from authlib.common.errors import AuthlibBaseError
from authlib.integrations.httpx_client import AsyncOAuth2Client
from authlib.integrations.httpx_client._compat import httpx2
from authlib.oauth2.rfc7636 import create_s256_code_challenge
from loguru import logger
from pydantic import HttpUrl, TypeAdapter, ValidationError

from yuki.common.exceptions import BusinessException
from yuki.core.config import Settings
from yuki.modules.auth.config import AuthSettings, OAuthCredentials
from yuki.modules.auth.constants import AuthApiCode, OAuthProvider
from yuki.modules.users.constants import AVATAR_URL_MAX_LENGTH

_HTTP_TIMEOUT = httpx2.Timeout(15.0, connect=5.0)
_GITHUB_API_HEADERS = {
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
}
_GITHUB_EMAILS_URL = "https://api.github.com/user/emails"
_GOOGLE_MANAGED_EMAIL_DOMAINS = ("@gmail.com", "@googlemail.com")
_HTTP_URL_ADAPTER = TypeAdapter(HttpUrl)


@dataclass(frozen=True, slots=True)
class _ProviderSpec:
    authorize_url: str
    token_url: str
    userinfo_url: str
    scope: str


@dataclass(frozen=True, slots=True)
class OAuthUserProfile:
    """从第三方 OAuth 平台拉取并归一化后的用户资料"""

    provider: OAuthProvider
    provider_user_id: str
    email: str | None
    username: str | None
    display_name: str | None
    avatar_url: str | None
    email_verified: bool = False


_PROVIDER_SPECS: dict[OAuthProvider, _ProviderSpec] = {
    OAuthProvider.GOOGLE: _ProviderSpec(
        authorize_url="https://accounts.google.com/o/oauth2/v2/auth",
        token_url="https://oauth2.googleapis.com/token",
        userinfo_url="https://openidconnect.googleapis.com/v1/userinfo",
        scope="openid email profile",
    ),
    OAuthProvider.GITHUB: _ProviderSpec(
        authorize_url="https://github.com/login/oauth/authorize",
        token_url="https://github.com/login/oauth/access_token",
        userinfo_url="https://api.github.com/user",
        scope="read:user user:email",
    ),
}


def verify_pkce_s256(code_verifier: str, expected_challenge: str) -> bool:
    """按 RFC 7636 S256 常量时间校验客户端 PKCE 持有证明"""
    computed = create_s256_code_challenge(code_verifier)
    return hmac.compare_digest(computed, expected_challenge)


def _extract_origin(raw_url: str) -> tuple[str, str, int] | None:
    try:
        parsed = urlsplit(raw_url.strip())
        port = parsed.port
    except ValueError:
        return None
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or not parsed.hostname:
        return None
    effective_port = port if port is not None else (443 if scheme == "https" else 80)
    return (scheme, parsed.hostname.lower(), effective_port)


def validate_oauth_redirect_uri(
    redirect_uri: str,
    *,
    settings: Settings,
    auth_settings: AuthSettings,
) -> str:
    """校验跨端回调重定向地址(覆盖 Web 白名单、Android 自定义 Scheme 与 RFC 8252 桌面 Loopback)"""
    cleaned = redirect_uri.strip()
    if not cleaned or any(ch.isspace() or ord(ch) < 0x20 for ch in cleaned):
        raise BusinessException(AuthApiCode.AUTH_OAUTH_REDIRECT_URI_INVALID)

    try:
        parsed = urlsplit(cleaned)
        port = parsed.port
    except ValueError as exc:
        raise BusinessException(AuthApiCode.AUTH_OAUTH_REDIRECT_URI_INVALID) from exc

    scheme = parsed.scheme.lower()
    if not scheme or parsed.username is not None or parsed.password is not None or parsed.fragment:
        raise BusinessException(AuthApiCode.AUTH_OAUTH_REDIRECT_URI_INVALID)

    if scheme in {"http", "https"}:
        if not parsed.hostname:
            raise BusinessException(AuthApiCode.AUTH_OAUTH_REDIRECT_URI_INVALID)

        host = parsed.hostname.lower()
        if (
            auth_settings.oauth_allow_loopback_redirect
            and scheme == "http"
            and host in {"127.0.0.1", "::1"}
            and port is not None
            and 1024 <= port <= 65535
        ):
            return cleaned

        allowed_origins = {
            origin
            for candidate in (
                settings.web_base_url,
                settings.console_base_url,
                *settings.cors_origins,
            )
            if (origin := _extract_origin(candidate)) is not None
        }
        target_origin = _extract_origin(cleaned)
        if target_origin is None or target_origin not in allowed_origins:
            raise BusinessException(AuthApiCode.AUTH_OAUTH_REDIRECT_URI_INVALID)
        return cleaned

    allowed_schemes = {item.lower() for item in auth_settings.oauth_allowed_redirect_schemes}
    if scheme in allowed_schemes and (parsed.netloc or parsed.path):
        return cleaned

    raise BusinessException(AuthApiCode.AUTH_OAUTH_REDIRECT_URI_INVALID)


def append_redirect_params(redirect_uri: str, params: dict[str, str]) -> str:
    """向已通过白名单校验的回调地址安全追加查询参数"""
    parts = urlsplit(redirect_uri)
    merged = [*parse_qsl(parts.query, keep_blank_values=True), *params.items()]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(merged), ""))


def build_callback_url(provider: OAuthProvider, settings: Settings) -> str:
    """构造注册在 OAuth 平台的后端固定回调地址"""
    base = settings.app_base_url.rstrip("/")
    return f"{base}/api/v1/auth/oauth/{provider.value}/callback"


def build_authorize_url(
    *,
    provider: OAuthProvider,
    credentials: OAuthCredentials,
    callback_url: str,
    state: str,
    code_verifier: str,
) -> str:
    """使用 Authlib 构造带 S256 PKCE 挑战码的第三方授权链接"""
    spec = _PROVIDER_SPECS[provider]
    client = AsyncOAuth2Client(
        client_id=credentials.client_id,
        client_secret=credentials.client_secret,
        scope=spec.scope,
        redirect_uri=callback_url,
        code_challenge_method="S256",
    )
    authorize_url, _ = client.create_authorization_url(
        spec.authorize_url,
        state=state,
        code_verifier=code_verifier,
    )
    return str(authorize_url)


def _sanitize_avatar_url(raw: Any) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        validated = str(_HTTP_URL_ADAPTER.validate_python(raw.strip()))
    except ValidationError:
        return None
    return validated if len(validated) <= AVATAR_URL_MAX_LENGTH else None


async def _fetch_github_primary_email(client: AsyncOAuth2Client) -> str | None:
    resp = await client.get(_GITHUB_EMAILS_URL, headers=_GITHUB_API_HEADERS)
    if resp.status_code != 200:
        raise BusinessException(AuthApiCode.AUTH_OAUTH_EXCHANGE_FAILED)
    items: Any = resp.json()
    if not isinstance(items, list):
        raise BusinessException(AuthApiCode.AUTH_OAUTH_EXCHANGE_FAILED)

    for item in items:
        if (
            isinstance(item, dict)
            and item.get("primary") is True
            and item.get("verified") is True
            and isinstance(item.get("email"), str)
        ):
            return item["email"]
    return None


async def fetch_oauth_profile(
    *,
    provider: OAuthProvider,
    credentials: OAuthCredentials,
    callback_url: str,
    code: str,
    code_verifier: str,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> OAuthUserProfile:
    """使用 Authlib AsyncOAuth2Client(底层 httpx2)换取令牌并拉取归一化资料"""
    spec = _PROVIDER_SPECS[provider]
    client_kwargs: dict[str, Any] = {
        "client_id": credentials.client_id,
        "client_secret": credentials.client_secret,
        "redirect_uri": callback_url,
        "code_challenge_method": "S256",
        "timeout": _HTTP_TIMEOUT,
        "follow_redirects": False,
    }
    if transport is not None:
        client_kwargs["transport"] = transport

    try:
        async with AsyncOAuth2Client(**client_kwargs) as client:
            token = await client.fetch_token(
                spec.token_url,
                code=code,
                code_verifier=code_verifier,
                headers={"Accept": "application/json"},
            )
            if not token.get("access_token"):
                raise BusinessException(AuthApiCode.AUTH_OAUTH_EXCHANGE_FAILED)

            headers = _GITHUB_API_HEADERS if provider is OAuthProvider.GITHUB else None
            userinfo_resp = await client.get(spec.userinfo_url, headers=headers)
            if userinfo_resp.status_code != 200:
                raise BusinessException(AuthApiCode.AUTH_OAUTH_EXCHANGE_FAILED)
            data: Any = userinfo_resp.json()
            if not isinstance(data, dict):
                raise BusinessException(AuthApiCode.AUTH_OAUTH_EXCHANGE_FAILED)

            if provider is OAuthProvider.GOOGLE:
                raw_sub = data.get("sub")
                if not raw_sub:
                    raise BusinessException(AuthApiCode.AUTH_OAUTH_EXCHANGE_FAILED)
                email = data.get("email") if isinstance(data.get("email"), str) else None
                raw_hd = data.get("hd")
                hosted_domain = (
                    raw_hd.strip() if isinstance(raw_hd, str) and raw_hd.strip() else None
                )
                is_google_managed = bool(
                    email
                    and (
                        email.lower().endswith(_GOOGLE_MANAGED_EMAIL_DOMAINS)
                        or hosted_domain is not None
                    )
                )
                email_verified = bool(data.get("email_verified") is True and is_google_managed)
                name = data.get("name") if isinstance(data.get("name"), str) else None
                return OAuthUserProfile(
                    provider=provider,
                    provider_user_id=str(raw_sub),
                    email=email,
                    username=None,
                    display_name=name,
                    avatar_url=_sanitize_avatar_url(data.get("picture")),
                    email_verified=email_verified,
                )

            raw_id = data.get("id")
            if raw_id is None:
                raise BusinessException(AuthApiCode.AUTH_OAUTH_EXCHANGE_FAILED)
            login = data.get("login") if isinstance(data.get("login"), str) else None
            name = data.get("name") if isinstance(data.get("name"), str) else None
            public_email = data.get("email") if isinstance(data.get("email"), str) else None
            verified_primary_email = await _fetch_github_primary_email(client)
            email = verified_primary_email or public_email
            return OAuthUserProfile(
                provider=provider,
                provider_user_id=str(raw_id),
                email=email,
                username=login,
                display_name=name or login,
                avatar_url=_sanitize_avatar_url(data.get("avatar_url")),
                email_verified=verified_primary_email is not None,
            )
    except BusinessException:
        raise
    except (AuthlibBaseError, httpx2.HTTPError, ValueError) as exc:
        logger.warning(
            "OAuth 换取用户信息失败 [provider={}]: {}",
            provider.value,
            type(exc).__name__,
        )
        raise BusinessException(AuthApiCode.AUTH_OAUTH_EXCHANGE_FAILED, cause=exc) from exc
