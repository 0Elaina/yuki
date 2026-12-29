from datetime import datetime

from pydantic import BaseModel, Field

from yuki.common.schemas import BaseSchema
from yuki.core.security import AuthTransport
from yuki.modules.auth.constants import OAuthProvider


class OAuthProvidersResponse(BaseModel):
    """服务端当前已启用的 OAuth 平台列表"""

    providers: list[OAuthProvider]


class OAuthAuthorizeRequest(BaseModel):
    """发起 OAuth 登录或绑定请求"""

    redirect_uri: str = Field(
        min_length=1,
        max_length=1024,
        description="授权完成后跳回的端上回调地址(须在白名单内)",
    )


class OAuthAuthorizeResponse(BaseModel):
    """OAuth 授权跳转地址响应"""

    authorize_url: str


class OAuthExchangeRequest(BaseModel):
    """使用 60 秒一次性 OAuth ticket 换取登录令牌请求"""

    ticket: str = Field(min_length=1, max_length=256, description="回调返回的一次性换票凭据")
    token_transport: AuthTransport = Field(
        default=AuthTransport.BODY,
        description="刷新令牌载体(cookie 或 body)",
    )


class UserIdentityItemResponse(BaseSchema):
    """当前账号已绑定的第三方身份条目"""

    provider: OAuthProvider
    provider_username: str | None
    provider_email: str | None
    created_at: datetime
