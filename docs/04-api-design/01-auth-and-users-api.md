# 账号与认证模块接口文档

## 模块业务码

| HTTP 状态码 | 业务码 | 默认提示 |
| --- | --- | --- |
| 403 | `AUTH_REGISTRATION_DISABLED` | 当前已关闭新用户注册 |
| 409 | `AUTH_USERNAME_TAKEN` | 用户名已被占用 |
| 401 | `AUTH_INVALID_CREDENTIALS` | 用户名或密码错误 |
| 403 | `AUTH_ACCOUNT_DISABLED` | 当前账号已被禁用 |
| 401 | `AUTH_REFRESH_TOKEN_REQUIRED` | 缺少刷新令牌 |
| 401 | `AUTH_SESSION_INVALID` | 会话已失效, 请重新登录 |
| 404 | `AUTH_SESSION_NOT_FOUND` | 目标会话不存在 |
| 400 | `AUTH_CURRENT_PASSWORD_INVALID` | 当前密码错误 |
| 400 | `AUTH_PASSWORD_UNCHANGED` | 新密码不能与当前密码相同 |
| 503 | `AUTH_OAUTH_PROVIDER_NOT_CONFIGURED` | 当前未启用该第三方登录方式 |
| 400 | `AUTH_OAUTH_REDIRECT_URI_INVALID` | 回调重定向地址不在允许范围内 |
| 401 | `AUTH_OAUTH_STATE_INVALID` | OAuth 状态已失效或已使用, 请重新发起授权 |
| 401 | `AUTH_OAUTH_TICKET_INVALID` | OAuth 换票凭据无效或已过期 |
| 400 | `AUTH_OAUTH_DENIED` | 已取消第三方授权 |
| 502 | `AUTH_OAUTH_EXCHANGE_FAILED` | 第三方身份认证响应异常, 请稍后重试 |
| 409 | `AUTH_OAUTH_PROVIDER_ALREADY_BOUND` | 当前账号已绑定该第三方平台 |
| 409 | `AUTH_OAUTH_IDENTITY_CONFLICT` | 该第三方账号已绑定到其他用户 |
| 404 | `AUTH_IDENTITY_NOT_FOUND` | 未绑定该第三方身份 |
| 400 | `AUTH_LAST_LOGIN_METHOD` | 至少须保留一种可用登录方式, 请先设置密码或绑定其他平台 |
| 404 | `USER_NOT_FOUND` | 用户不存在 |

## POST /api/v1/auth/register

使用用户名与密码注册普通账号（固定 `user`/`user`）并直接建会话签发访问与刷新令牌。

**请求参数**

| 字段 | 类型 | 位置(body/query/path/header) | 必填 | 说明（枚举须写全映射） |
| --- | --- | --- | --- | --- |
| username | string | body | ✅ | 3-32 位，仅英文字母、数字与 `_.-@+`，忽略大小写唯一 |
| password | string | body | ✅ | 8-128 位，仅英文字母、数字与半角可见符号（不含空白） |
| display_name | string | body | ❌ | 1-64 位展示名称，缺省同 `username` |
| email | string | body | ❌ | 可选联系邮箱 |
| token_transport | string | body | ❌ | 刷新令牌载体，默认 `body`（`cookie`: 下发 HttpOnly Cookie，`body`: 响应体返回） |

**响应示例**

```json
{
  "code": "SUCCESS",
  "message": "响应成功",
  "data": {
    "access_token": "eyJhbGciOiJIUzI1NiIs...",
    "token_type": "bearer",
    "expires_in": 1200,
    "token_transport": "body",
    "refresh_token": "eyJhbGciOiJIUzI1NiIs...",
    "user": {
      "id": "01940b12-8a40-7000-8000-000000000001",
      "username": "Alice_01",
      "display_name": "Alice",
      "email": "alice@example.com",
      "avatar_url": null,
      "account_type": "user",
      "role": "user",
      "status": "active",
      "has_password": true,
      "last_login_at": "2026-12-28T02:30:00Z",
      "created_at": "2026-12-28T02:30:00Z"
    }
  }
}
```

**业务码**

| 状态码 | 业务码 |
| --- | --- |
| 200 | `SUCCESS` |
| 403 | `AUTH_REGISTRATION_DISABLED` |
| 409 | `AUTH_USERNAME_TAKEN` |
| 422 | `VALIDATION_ERROR` |
| 429 | `TOO_MANY_REQUESTS` |
| 503 | `SERVICE_UNAVAILABLE` |

## POST /api/v1/auth/login

C 端普通用户与 B 端管理员共用同一用户名密码登录入口，按 `token_transport` 下发令牌。

**请求参数**

| 字段 | 类型 | 位置(body/query/path/header) | 必填 | 说明（枚举须写全映射） |
| --- | --- | --- | --- | --- |
| username | string | body | ✅ | 登录用户名（忽略大小写匹配） |
| password | string | body | ✅ | 登录密码 |
| token_transport | string | body | ❌ | 刷新令牌载体，默认 `body`（`cookie`: 下发 HttpOnly Cookie 且响应体 `refresh_token` 为 `null`，`body`: 响应体返回） |

**响应示例**

```json
{
  "code": "SUCCESS",
  "message": "响应成功",
  "data": {
    "access_token": "eyJhbGciOiJIUzI1NiIs...",
    "token_type": "bearer",
    "expires_in": 1200,
    "token_transport": "cookie",
    "refresh_token": null,
    "user": {
      "id": "01940b12-8a40-7000-8000-000000000001",
      "username": "Alice_01",
      "display_name": "Alice",
      "email": null,
      "avatar_url": null,
      "account_type": "user",
      "role": "user",
      "status": "active",
      "has_password": true,
      "last_login_at": "2026-12-28T02:31:00Z",
      "created_at": "2026-12-28T02:30:00Z"
    }
  }
}
```

**业务码**

| 状态码 | 业务码 |
| --- | --- |
| 200 | `SUCCESS` |
| 401 | `AUTH_INVALID_CREDENTIALS` |
| 403 | `AUTH_ACCOUNT_DISABLED` |
| 422 | `VALIDATION_ERROR` |
| 429 | `TOO_MANY_REQUESTS` |
| 503 | `SERVICE_UNAVAILABLE` |

## POST /api/v1/auth/refresh

校验刷新令牌与 `auth_sessions.refresh_jti` 并执行原子轮换；检测到旧 `jti` 重放时立即撤销当前会话。

**请求参数**

| 字段 | 类型 | 位置(body/query/path/header) | 必填 | 说明（枚举须写全映射） |
| --- | --- | --- | --- | --- |
| token_transport | string | body | ❌ | 刷新令牌载体，默认 `body`（`cookie`: 读取并轮换 `yuki_refresh_token` Cookie，`body`: 读取并返回 JSON 字段） |
| refresh_token | string | body | ❌ | `token_transport=body` 时必填 |

**响应示例**

```json
{
  "code": "SUCCESS",
  "message": "响应成功",
  "data": {
    "access_token": "eyJhbGciOiJIUzI1NiIs...",
    "token_type": "bearer",
    "expires_in": 1200,
    "token_transport": "body",
    "refresh_token": "eyJhbGciOiJIUzI1NiIs...",
    "user": {
      "id": "01940b12-8a40-7000-8000-000000000001",
      "username": "Alice_01",
      "display_name": "Alice",
      "email": null,
      "avatar_url": null,
      "account_type": "user",
      "role": "user",
      "status": "active",
      "has_password": true,
      "last_login_at": "2026-12-28T02:31:00Z",
      "created_at": "2026-12-28T02:30:00Z"
    }
  }
}
```

**业务码**

| 状态码 | 业务码 |
| --- | --- |
| 200 | `SUCCESS` |
| 401 | `AUTH_REFRESH_TOKEN_REQUIRED` |
| 401 | `AUTH_SESSION_INVALID` |
| 403 | `AUTH_ACCOUNT_DISABLED` |
| 429 | `TOO_MANY_REQUESTS` |

## POST /api/v1/auth/logout

撤销当前访问令牌对应的登录会话，并清理浏览器的 Refresh Cookie。

**请求参数**

| 字段 | 类型 | 位置(body/query/path/header) | 必填 | 说明（枚举须写全映射） |
| --- | --- | --- | --- | --- |
| Authorization | string | header | ✅ | `Bearer <access_token>` |

**响应示例**

```json
{
  "code": "SUCCESS",
  "message": "响应成功",
  "data": null
}
```

**业务码**

| 状态码 | 业务码 |
| --- | --- |
| 200 | `SUCCESS` |
| 401 | `UNAUTHORIZED` |

## GET /api/v1/auth/sessions

查询当前账号名下全部未撤销且未过期的活动会话列表，并标注当前会话。

**请求参数**

| 字段 | 类型 | 位置(body/query/path/header) | 必填 | 说明（枚举须写全映射） |
| --- | --- | --- | --- | --- |
| Authorization | string | header | ✅ | `Bearer <access_token>` |

**响应示例**

```json
{
  "code": "SUCCESS",
  "message": "响应成功",
  "data": [
    {
      "id": "01940b12-8a40-7000-8000-000000000002",
      "token_transport": "cookie",
      "ip_address": "127.0.0.1",
      "user_agent": "Mozilla/5.0",
      "is_current": true,
      "created_at": "2026-12-28T02:30:00Z",
      "last_refreshed_at": null,
      "expires_at": "2027-01-11T02:30:00Z"
    }
  ]
}
```

**业务码**

| 状态码 | 业务码 |
| --- | --- |
| 200 | `SUCCESS` |
| 401 | `UNAUTHORIZED` |

## DELETE /api/v1/auth/sessions/{session_id}

踢除当前账号名下指定的单个活动会话；若踢除的是当前会话同时清理 Refresh Cookie。

**请求参数**

| 字段 | 类型 | 位置(body/query/path/header) | 必填 | 说明（枚举须写全映射） |
| --- | --- | --- | --- | --- |
| Authorization | string | header | ✅ | `Bearer <access_token>` |
| session_id | UUID | path | ✅ | 目标会话 ID |

**响应示例**

```json
{
  "code": "SUCCESS",
  "message": "响应成功",
  "data": null
}
```

**业务码**

| 状态码 | 业务码 |
| --- | --- |
| 200 | `SUCCESS` |
| 401 | `UNAUTHORIZED` |
| 404 | `AUTH_SESSION_NOT_FOUND` |

## POST /api/v1/auth/password

修改当前账号密码（纯 OAuth 账号首次补设密码时无需 `current_password`），成功后保留当前会话并撤销其他设备会话。

**请求参数**

| 字段 | 类型 | 位置(body/query/path/header) | 必填 | 说明（枚举须写全映射） |
| --- | --- | --- | --- | --- |
| Authorization | string | header | ✅ | `Bearer <access_token>` |
| current_password | string | body | ❌ | 已有密码的账号必填 |
| new_password | string | body | ✅ | 8-128 位，仅英文字母、数字与半角可见符号（不含空白） |

**响应示例**

```json
{
  "code": "SUCCESS",
  "message": "响应成功",
  "data": null
}
```

**业务码**

| 状态码 | 业务码 |
| --- | --- |
| 200 | `SUCCESS` |
| 400 | `AUTH_CURRENT_PASSWORD_INVALID` |
| 400 | `AUTH_PASSWORD_UNCHANGED` |
| 401 | `UNAUTHORIZED` |
| 401 | `AUTH_SESSION_INVALID` |
| 403 | `AUTH_ACCOUNT_DISABLED` |
| 404 | `USER_NOT_FOUND` |
| 422 | `VALIDATION_ERROR` |
| 429 | `TOO_MANY_REQUESTS` |
| 503 | `SERVICE_UNAVAILABLE` |

## GET /api/v1/users/me

查询当前已登录用户的基础个人资料。

**请求参数**

| 字段 | 类型 | 位置(body/query/path/header) | 必填 | 说明（枚举须写全映射） |
| --- | --- | --- | --- | --- |
| Authorization | string | header | ✅ | `Bearer <access_token>` |

**响应示例**

```json
{
  "code": "SUCCESS",
  "message": "响应成功",
  "data": {
    "id": "01940b12-8a40-7000-8000-000000000001",
    "username": "Alice_01",
    "display_name": "Alice",
    "email": "alice@example.com",
    "avatar_url": "https://s3.yuki.example.com/public/a.webp",
    "account_type": "user",
    "role": "user",
    "status": "active",
    "has_password": true,
    "last_login_at": "2026-12-28T02:31:00Z",
    "created_at": "2026-12-28T02:30:00Z"
  }
}
```

**业务码**

| 状态码 | 业务码 |
| --- | --- |
| 200 | `SUCCESS` |
| 401 | `UNAUTHORIZED` |
| 404 | `USER_NOT_FOUND` |

## PATCH /api/v1/users/me

按 PATCH 语义局部更新当前用户的展示名称、联系邮箱或头像地址（传 `null` 可清空邮箱或头像）。

**请求参数**

| 字段 | 类型 | 位置(body/query/path/header) | 必填 | 说明（枚举须写全映射） |
| --- | --- | --- | --- | --- |
| Authorization | string | header | ✅ | `Bearer <access_token>` |
| display_name | string | body | ❌ | 1-64 位非空白展示名称 |
| email | string \| null | body | ❌ | 合法邮箱格式，传 `null` 清空 |
| avatar_url | string \| null | body | ❌ | 合法 `http`/`https` URL（最长 512 字符），传 `null` 清空 |

**响应示例**

```json
{
  "code": "SUCCESS",
  "message": "响应成功",
  "data": {
    "id": "01940b12-8a40-7000-8000-000000000001",
    "username": "Alice_01",
    "display_name": "Alice Updated",
    "email": null,
    "avatar_url": "https://s3.yuki.example.com/public/a.webp",
    "account_type": "user",
    "role": "user",
    "status": "active",
    "has_password": true,
    "last_login_at": "2026-12-28T02:31:00Z",
    "created_at": "2026-12-28T02:30:00Z"
  }
}
```

**业务码**

| 状态码 | 业务码 |
| --- | --- |
| 200 | `SUCCESS` |
| 401 | `UNAUTHORIZED` |
| 404 | `USER_NOT_FOUND` |
| 422 | `VALIDATION_ERROR` |

## GET /api/v1/auth/oauth/providers

公开返回服务端当前已完整配置并启用的第三方 OAuth 平台列表。

**请求参数**

无请求参数

**响应示例**

```json
{
  "code": "SUCCESS",
  "message": "响应成功",
  "data": {
    "providers": ["google", "github"]
  }
}
```

**业务码**

| 状态码 | 业务码 |
| --- | --- |
| 200 | `SUCCESS` |

## POST /api/v1/auth/oauth/{provider}/authorize

发起 Google 或 GitHub OAuth2 PKCE 登录授权，写入 5 分钟有效 Redis `state`（绑定客户端 PKCE 挑战码）并返回跳转链接。

**请求参数**

| 字段 | 类型 | 位置(body/query/path/header) | 必填 | 说明（枚举须写全映射） |
| --- | --- | --- | --- | --- |
| provider | string | path | ✅ | 第三方平台（`google`: Google，`github`: GitHub） |
| redirect_uri | string | body | ✅ | 授权完成后的端上回调地址，须命中 Web 白名单、Android 自定义 Scheme 或 RFC 8252 桌面 Loopback |
| code_challenge | string | body | ✅ | 客户端生成的 S256 PKCE `code_challenge`（43-128 位 URL 安全 Base64 字符） |

**响应示例**

```json
{
  "code": "SUCCESS",
  "message": "响应成功",
  "data": {
    "authorize_url": "https://accounts.google.com/o/oauth2/v2/auth?response_type=code&client_id=..."
  }
}
```

**业务码**

| 状态码 | 业务码 |
| --- | --- |
| 200 | `SUCCESS` |
| 400 | `AUTH_OAUTH_REDIRECT_URI_INVALID` |
| 422 | `VALIDATION_ERROR` |
| 429 | `TOO_MANY_REQUESTS` |
| 503 | `AUTH_OAUTH_PROVIDER_NOT_CONFIGURED` |
| 503 | `SERVICE_UNAVAILABLE` |

## GET /api/v1/auth/oauth/{provider}/callback

第三方 OAuth 统一回调入口；原子消费 Redis `state` 后完成登录换票或身份绑定并 302 重定向回端上。

**请求参数**

| 字段 | 类型 | 位置(body/query/path/header) | 必填 | 说明（枚举须写全映射） |
| --- | --- | --- | --- | --- |
| provider | string | path | ✅ | 第三方平台（`google`: Google，`github`: GitHub） |
| code | string | query | ❌ | 第三方返回的授权码（取消授权时可为空） |
| state | string | query | ❌ | 发起授权时生成的防 CSRF 状态码（无效时直接返回 401 JSON） |
| error | string | query | ❌ | 第三方返回的错误标识（如 `access_denied`） |

**响应示例**

```json
{
  "code": "AUTH_OAUTH_STATE_INVALID",
  "message": "OAuth 状态已失效或已使用, 请重新发起授权",
  "data": null
}
```

> 正常及可信 `state` 下的业务错误均返回 `302 Found` 重定向至端上 `redirect_uri`，分别附带 `?ticket=<60s一次性凭据>`（登录或待确认绑定，两者在 Redis 命名空间严格隔离）或 `?error=<ApiCode.code>`（业务失败，如 `AUTH_OAUTH_DENIED`、`AUTH_REGISTRATION_DISABLED`、`AUTH_ACCOUNT_DISABLED`、`AUTH_OAUTH_EXCHANGE_FAILED`）。绑定模式不在无鉴权回调中写库，须由发起端持 `Bearer` 与 `code_verifier` 调用确认接口落库。

**业务码**

| 状态码 | 业务码 |
| --- | --- |
| 302 | `REDIRECT`（携带 `ticket` 或 `error` 查询参数） |
| 401 | `AUTH_OAUTH_STATE_INVALID` |
| 503 | `SERVICE_UNAVAILABLE` |

## POST /api/v1/auth/oauth/exchange

原子消费 60 秒一次性登录 `ticket`，校验客户端 PKCE `code_verifier` 及对应身份绑定仍归属当前账号后，按 `token_transport` 创建登录会话并返回标准令牌响应。

**请求参数**

| 字段 | 类型 | 位置(body/query/path/header) | 必填 | 说明（枚举须写全映射） |
| --- | --- | --- | --- | --- |
| ticket | string | body | ✅ | OAuth 登录回调重定向附带的一次性换票凭据 |
| code_verifier | string | body | ✅ | 与发起授权时 `code_challenge` 匹配的客户端 PKCE `code_verifier`（43-128 位） |
| token_transport | string | body | ❌ | 刷新令牌载体，默认 `body`（`cookie`: 下发 HttpOnly Cookie 且响应体 `refresh_token` 为 `null`，`body`: 响应体返回） |

**响应示例**

```json
{
  "code": "SUCCESS",
  "message": "响应成功",
  "data": {
    "access_token": "eyJhbGciOiJIUzI1NiIs...",
    "token_type": "bearer",
    "expires_in": 1200,
    "token_transport": "body",
    "refresh_token": "eyJhbGciOiJIUzI1NiIs...",
    "user": {
      "id": "01940b12-8a40-7000-8000-000000000001",
      "username": "elaina",
      "display_name": "Elaina",
      "email": "elaina@gmail.com",
      "avatar_url": "https://lh3.googleusercontent.com/a/avatar.png",
      "account_type": "user",
      "role": "user",
      "status": "active",
      "has_password": false,
      "last_login_at": "2026-12-29T06:25:00Z",
      "created_at": "2026-12-29T06:25:00Z"
    }
  }
}
```

**业务码**

| 状态码 | 业务码 |
| --- | --- |
| 200 | `SUCCESS` |
| 401 | `AUTH_OAUTH_TICKET_INVALID` |
| 403 | `AUTH_ACCOUNT_DISABLED` |
| 422 | `VALIDATION_ERROR` |
| 429 | `TOO_MANY_REQUESTS` |
| 503 | `SERVICE_UNAVAILABLE` |

## GET /api/v1/auth/identities

查询当前登录账号名下已绑定的第三方 OAuth 身份列表。

**请求参数**

| 字段 | 类型 | 位置(body/query/path/header) | 必填 | 说明（枚举须写全映射） |
| --- | --- | --- | --- | --- |
| Authorization | string | header | ✅ | `Bearer <access_token>` |

**响应示例**

```json
{
  "code": "SUCCESS",
  "message": "响应成功",
  "data": [
    {
      "provider": "github",
      "provider_username": "dev42",
      "provider_email": "dev@example.com",
      "created_at": "2026-12-29T06:25:00Z"
    }
  ]
}
```

**业务码**

| 状态码 | 业务码 |
| --- | --- |
| 200 | `SUCCESS` |
| 401 | `UNAUTHORIZED` |

## POST /api/v1/auth/identities/{provider}/bind

已登录用户发起手动绑定 Google 或 GitHub 身份，前置校验账号活跃态与未重复绑定，记录原会话与客户端 PKCE 挑战码后返回授权链接。

**请求参数**

| 字段 | 类型 | 位置(body/query/path/header) | 必填 | 说明（枚举须写全映射） |
| --- | --- | --- | --- | --- |
| Authorization | string | header | ✅ | `Bearer <access_token>` |
| provider | string | path | ✅ | 第三方平台（`google`: Google，`github`: GitHub） |
| redirect_uri | string | body | ✅ | 绑定完成后跳回的端上回调地址（须在白名单内） |
| code_challenge | string | body | ✅ | 客户端生成的 S256 PKCE `code_challenge`（43-128 位 URL 安全 Base64 字符） |

**响应示例**

```json
{
  "code": "SUCCESS",
  "message": "响应成功",
  "data": {
    "authorize_url": "https://github.com/login/oauth/authorize?response_type=code&client_id=..."
  }
}
```

**业务码**

| 状态码 | 业务码 |
| --- | --- |
| 200 | `SUCCESS` |
| 400 | `AUTH_OAUTH_REDIRECT_URI_INVALID` |
| 401 | `UNAUTHORIZED` |
| 403 | `AUTH_ACCOUNT_DISABLED` |
| 404 | `USER_NOT_FOUND` |
| 409 | `AUTH_OAUTH_PROVIDER_ALREADY_BOUND` |
| 422 | `VALIDATION_ERROR` |
| 429 | `TOO_MANY_REQUESTS` |
| 503 | `AUTH_OAUTH_PROVIDER_NOT_CONFIGURED` |
| 503 | `SERVICE_UNAVAILABLE` |

## POST /api/v1/auth/identities/bind/confirm

由发起绑定的已登录客户端携带 `Bearer`、回调一次性 `ticket` 与客户端 PKCE `code_verifier` 完成绑定落库（校验原用户、原会话仍有效及无身份冲突）。

**请求参数**

| 字段 | 类型 | 位置(body/query/path/header) | 必填 | 说明（枚举须写全映射） |
| --- | --- | --- | --- | --- |
| Authorization | string | header | ✅ | `Bearer <access_token>`（须与发起绑定时的用户与会话一致） |
| ticket | string | body | ✅ | 绑定回调重定向附带的一次性凭据 |
| code_verifier | string | body | ✅ | 与发起绑定时 `code_challenge` 匹配的客户端 PKCE `code_verifier`（43-128 位） |

**响应示例**

```json
{
  "code": "SUCCESS",
  "message": "响应成功",
  "data": {
    "provider": "github",
    "provider_username": "dev42",
    "provider_email": "dev@example.com",
    "created_at": "2026-12-29T06:25:00Z"
  }
}
```

**业务码**

| 状态码 | 业务码 |
| --- | --- |
| 200 | `SUCCESS` |
| 401 | `UNAUTHORIZED` |
| 401 | `AUTH_OAUTH_TICKET_INVALID` |
| 401 | `AUTH_SESSION_INVALID` |
| 403 | `AUTH_ACCOUNT_DISABLED` |
| 404 | `USER_NOT_FOUND` |
| 409 | `AUTH_OAUTH_PROVIDER_ALREADY_BOUND` |
| 409 | `AUTH_OAUTH_IDENTITY_CONFLICT` |
| 422 | `VALIDATION_ERROR` |
| 429 | `TOO_MANY_REQUESTS` |
| 503 | `SERVICE_UNAVAILABLE` |

## DELETE /api/v1/auth/identities/{provider}

解绑当前登录账号指定的第三方 OAuth 身份（行锁复检至少保留密码或另一 OAuth 身份）。

**请求参数**

| 字段 | 类型 | 位置(body/query/path/header) | 必填 | 说明（枚举须写全映射） |
| --- | --- | --- | --- | --- |
| Authorization | string | header | ✅ | `Bearer <access_token>` |
| provider | string | path | ✅ | 第三方平台（`google`: Google，`github`: GitHub） |

**响应示例**

```json
{
  "code": "SUCCESS",
  "message": "响应成功",
  "data": null
}
```

**业务码**

| 状态码 | 业务码 |
| --- | --- |
| 200 | `SUCCESS` |
| 400 | `AUTH_LAST_LOGIN_METHOD` |
| 401 | `UNAUTHORIZED` |
| 401 | `AUTH_SESSION_INVALID` |
| 403 | `AUTH_ACCOUNT_DISABLED` |
| 404 | `AUTH_IDENTITY_NOT_FOUND` |
| 404 | `USER_NOT_FOUND` |
