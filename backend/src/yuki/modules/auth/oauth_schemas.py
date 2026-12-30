from datetime import datetime

from pydantic import BaseModel, Field

from yuki.common.schemas import BaseSchema
from yuki.core.security import AuthTransport
from yuki.modules.auth.constants import OAuthProvider

_PKCE_CHALLENGE_PATTERN = r"^[A-Za-z0-9_-]{43,128}$"
_PKCE_VERIFIER_PATTERN = r"^[A-Za-z0-9._~-]{43,128}$"


class OAuthProvidersResponse(BaseModel):
    """服务端当前已启用的 OAuth 平台列表"""

    providers: list[OAuthProvider]


class OAuthAuthorizeRequest(BaseModel):
    """发起 OAuth 登录或绑定请求(附带客户端 S256 PKCE code_challenge)"""

    redirect_uri: str = Field(
        min_length=1,
        max_length=1024,
        description="授权完成后跳回的端上回调地址(须在白名单内)",
    )
    code_challenge: str = Field(
        min_length=43,
        max_length=128,
        pattern=_PKCE_CHALLENGE_PATTERN,
        description="客户端生成的 S256 PKCE code_challenge",
    )


class OAuthAuthorizeResponse(BaseModel):
    """OAuth 授权跳转地址响应"""

    authorize_url: str


class OAuthExchangeRequest(BaseModel):
    """使用 60 秒一次性 OAuth ticket 与客户端 PKCE code_verifier 换取登录令牌"""

    ticket: str = Field(min_length=1, max_length=256, description="回调返回的一次性换票凭据")
    code_verifier: str = Field(
        min_length=43,
        max_length=128,
        pattern=_PKCE_VERIFIER_PATTERN,
        description="与发起授权时 code_challenge 对应的客户端 PKCE code_verifier",
    )
    token_transport: AuthTransport = Field(
        default=AuthTransport.BODY,
        description="刷新令牌载体(cookie 或 body)",
    )


class OAuthBindConfirmRequest(BaseModel):
    """携带发起端 Bearer 凭据、一次性绑定 ticket 与 PKCE verifier 完成身份绑定"""

    ticket: str = Field(min_length=1, max_length=256, description="绑定回调返回的一次性凭据")
    code_verifier: str = Field(
        min_length=43,
        max_length=128,
        pattern=_PKCE_VERIFIER_PATTERN,
        description="与发起绑定时 code_challenge 对应的客户端 PKCE code_verifier",
    )


class UserIdentityItemResponse(BaseSchema):
    """当前账号已绑定的第三方身份条目"""

    provider: OAuthProvider
    provider_username: str | None
    provider_email: str | None
    created_at: datetime
