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
