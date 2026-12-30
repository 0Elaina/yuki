# 账号与认证模块数据库设计

## user_accounts 表

存储系统主账号基础信息、密码凭据哈希、端类型与互斥单角色及账号状态。

**字段**

| 字段名 | 类型 | 约束(PK/FK/UNIQUE/NOT NULL/DEFAULT) | 说明（枚举须写全映射） |
| --- | --- | --- | --- |
| id | UUID | PK, NOT NULL | 主账号 ID（应用层 UUIDv7） |
| username | VARCHAR(64) | NOT NULL | 登录用户名（3-32 位英文字母、数字与常见半角符号，保留展示大小写） |
| display_name | VARCHAR(128) | NOT NULL | 展示名称 |
| email | VARCHAR(320) | NULL | 登录邮箱（小写归一化存储，非空时按 `lower(email)` 全局唯一，纯 OAuth 无已验证邮箱或未配邮箱的管理员可为空） |
| email_verified_at | TIMESTAMPTZ | NULL | 邮箱验证时间（UTC，空表示尚未绑定已验证邮箱） |
| avatar_url | VARCHAR(512) | NULL | 头像访问地址 |
| password_hash | VARCHAR(255) | NULL | Argon2 密码哈希（纯 OAuth 账号可为空） |
| account_type | VARCHAR(32) | NOT NULL | 账号类型（`user`: C 端普通账号，`admin`: B 端管理账号） |
| role | VARCHAR(32) | NOT NULL | 互斥单角色（`user`: 普通用户，`admin`: 管理员） |
| status | VARCHAR(32) | NOT NULL | 账号状态（`active`: 正常，`disabled`: 已禁用） |
| last_login_at | TIMESTAMPTZ | NULL | 最近登录时间（UTC） |
| created_at | TIMESTAMPTZ | NOT NULL, DEFAULT now() | 创建时间（UTC） |
| updated_at | TIMESTAMPTZ | NOT NULL, DEFAULT now() | 更新时间（UTC） |

**索引**

| 索引名 | 类型 | 字段 | 理由（必须说明具体查询场景） |
| --- | --- | --- | --- |
| uq_user_accounts_lower_username | 唯一函数索引 | `lower(username)` | 自动生成用户名防冲突、CLI 创建管理员查重与按用户名忽略大小写登录查询 |
| uq_user_accounts_lower_email | 部分唯一函数索引 | `lower(email) WHERE email IS NOT NULL` | 邮箱注册/换绑/OAuth 建号判重、按邮箱登录及找回密码查询 |
| ix_user_accounts_status | 普通索引 | `status` | 后续管理后台按账号状态筛选用户列表 |

**关系**

| 关系 | 目标表 | 关联字段 | 说明 |
| --- | --- | --- | --- |
| 1:N | user_identities | `user_identities.user_id` | 一个主账号可绑定多个第三方 OAuth 平台身份 |
| 1:N | auth_sessions | `auth_sessions.user_id` | 一个主账号可在多端同时持有多个登录会话 |

**建表 SQL**

```sql
CREATE TABLE user_accounts (
    id UUID NOT NULL,
    username VARCHAR(64) NOT NULL,
    display_name VARCHAR(128) NOT NULL,
    email VARCHAR(320),
    email_verified_at TIMESTAMPTZ,
    avatar_url VARCHAR(512),
    password_hash VARCHAR(255),
    account_type VARCHAR(32) NOT NULL,
    role VARCHAR(32) NOT NULL,
    status VARCHAR(32) NOT NULL,
    last_login_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT pk_user_accounts PRIMARY KEY (id)
);

CREATE UNIQUE INDEX uq_user_accounts_lower_username ON user_accounts (lower(username));
CREATE UNIQUE INDEX uq_user_accounts_lower_email ON user_accounts (lower(email)) WHERE email IS NOT NULL;
CREATE INDEX ix_user_accounts_status ON user_accounts (status);

COMMENT ON TABLE user_accounts IS '用户主账号表';
COMMENT ON COLUMN user_accounts.id IS '主账号 ID';
COMMENT ON COLUMN user_accounts.username IS '登录用户名';
COMMENT ON COLUMN user_accounts.display_name IS '展示名称';
COMMENT ON COLUMN user_accounts.email IS '登录邮箱';
COMMENT ON COLUMN user_accounts.email_verified_at IS '邮箱验证时间';
COMMENT ON COLUMN user_accounts.avatar_url IS '头像地址';
COMMENT ON COLUMN user_accounts.password_hash IS '密码哈希';
COMMENT ON COLUMN user_accounts.account_type IS '账号类型';
COMMENT ON COLUMN user_accounts.role IS '互斥单角色';
COMMENT ON COLUMN user_accounts.status IS '账号状态';
COMMENT ON COLUMN user_accounts.last_login_at IS '最近登录时间';
COMMENT ON COLUMN user_accounts.created_at IS '创建时间';
COMMENT ON COLUMN user_accounts.updated_at IS '更新时间';
```

## user_identities 表

存储主账号与 Google、GitHub 等第三方 OAuth 身份之间的绑定关系。

**字段**

| 字段名 | 类型 | 约束(PK/FK/UNIQUE/NOT NULL/DEFAULT) | 说明（枚举须写全映射） |
| --- | --- | --- | --- |
| id | UUID | PK, NOT NULL | 身份绑定 ID（应用层 UUIDv7） |
| user_id | UUID | FK, NOT NULL | 关联 `user_accounts.id`（级联删除） |
| provider | VARCHAR(32) | NOT NULL | 第三方身份提供方（`google` / `github`） |
| provider_user_id | VARCHAR(128) | NOT NULL | 第三方平台用户唯一标识 |
| provider_email | VARCHAR(320) | NULL | 第三方平台返回邮箱（仅供参考，不用于自动合并） |
| provider_username | VARCHAR(128) | NULL | 第三方平台用户名 |
| created_at | TIMESTAMPTZ | NOT NULL, DEFAULT now() | 创建时间（UTC） |
| updated_at | TIMESTAMPTZ | NOT NULL, DEFAULT now() | 更新时间（UTC） |

**索引**

| 索引名 | 类型 | 字段 | 理由（必须说明具体查询场景） |
| --- | --- | --- | --- |
| uq_user_identities_provider_uid | 唯一约束 | `(provider, provider_user_id)` | OAuth 回调登录按外部平台唯一标识精确匹配本地账号并防止重复绑定 |
| uq_user_identities_user_provider | 唯一约束 | `(user_id, provider)` | 约束单个本地账号在同一 OAuth 平台最多绑定一个外部身份 |
| ix_user_identities_user_id | 普通索引 | `user_id` | 查询当前账号已绑定的 OAuth 身份列表及解绑前检查剩余登录方式 |

**关系**

| 关系 | 目标表 | 关联字段 | 说明 |
| --- | --- | --- | --- |
| N:1 | user_accounts | `user_id -> user_accounts.id` | 多个第三方 OAuth 身份归属同一个主账号 |

**建表 SQL**

```sql
CREATE TABLE user_identities (
    id UUID NOT NULL,
    user_id UUID NOT NULL,
    provider VARCHAR(32) NOT NULL,
    provider_user_id VARCHAR(128) NOT NULL,
    provider_email VARCHAR(320),
    provider_username VARCHAR(128),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT pk_user_identities PRIMARY KEY (id),
    CONSTRAINT fk_user_identities_user_id_user_accounts FOREIGN KEY (user_id)
        REFERENCES user_accounts (id) ON DELETE CASCADE,
    CONSTRAINT uq_user_identities_provider_uid UNIQUE (provider, provider_user_id),
    CONSTRAINT uq_user_identities_user_provider UNIQUE (user_id, provider)
);

CREATE INDEX ix_user_identities_user_id ON user_identities (user_id);

COMMENT ON TABLE user_identities IS '第三方 OAuth 身份绑定表';
COMMENT ON COLUMN user_identities.id IS '身份绑定 ID';
COMMENT ON COLUMN user_identities.user_id IS '关联主账号 ID';
COMMENT ON COLUMN user_identities.provider IS '第三方身份提供方';
COMMENT ON COLUMN user_identities.provider_user_id IS '第三方平台用户唯一标识';
COMMENT ON COLUMN user_identities.provider_email IS '第三方平台返回邮箱';
COMMENT ON COLUMN user_identities.provider_username IS '第三方平台用户名';
COMMENT ON COLUMN user_identities.created_at IS '创建时间';
COMMENT ON COLUMN user_identities.updated_at IS '更新时间';
```

## auth_sessions 表

存储多端登录会话元数据与当前有效 Refresh JWT 的 `jti`（不存令牌原文），支撑轮换、重放检测与设备撤销。

**字段**

| 字段名 | 类型 | 约束(PK/FK/UNIQUE/NOT NULL/DEFAULT) | 说明（枚举须写全映射） |
| --- | --- | --- | --- |
| id | UUID | PK, NOT NULL | 会话 ID（对应 JWT `sid`，应用层 UUIDv7） |
| user_id | UUID | FK, NOT NULL | 关联 `user_accounts.id`（级联删除） |
| refresh_jti | UUID | UNIQUE, NOT NULL | 当前有效刷新令牌的 `jti`（轮换时原子更新） |
| token_transport | VARCHAR(16) | NOT NULL | 刷新令牌载体（`cookie`: Web HttpOnly Cookie，`body`: 客户端 JSON Body） |
| ip_address | VARCHAR(64) | NULL | 登录客户端 IP |
| user_agent | VARCHAR(512) | NULL | 登录客户端 User-Agent |
| expires_at | TIMESTAMPTZ | NOT NULL | 会话过期时间（UTC） |
| revoked_at | TIMESTAMPTZ | NULL | 会话撤销时间（为空表示未撤销） |
| last_refreshed_at | TIMESTAMPTZ | NULL | 最近一次刷新令牌时间（UTC） |
| created_at | TIMESTAMPTZ | NOT NULL, DEFAULT now() | 创建时间（UTC） |

**索引**

| 索引名 | 类型 | 字段 | 理由（必须说明具体查询场景） |
| --- | --- | --- | --- |
| uq_auth_sessions_refresh_jti | 唯一索引 | `refresh_jti` | 保证刷新令牌 `jti` 全局唯一，防止异常碰撞 |
| ix_auth_sessions_user_active | 普通复合索引 | `(user_id, revoked_at, expires_at)` | 查询用户活动会话列表及修改密码/禁用账号时批量撤销该用户活动会话 |
| ix_auth_sessions_expires_at | 普通索引 | `expires_at` | 后续定时任务按过期时间批量清理历史过期会话记录 |

**关系**

| 关系 | 目标表 | 关联字段 | 说明 |
| --- | --- | --- | --- |
| N:1 | user_accounts | `user_id -> user_accounts.id` | 一条登录会话归属于一个主账号 |

**建表 SQL**

```sql
CREATE TABLE auth_sessions (
    id UUID NOT NULL,
    user_id UUID NOT NULL,
    refresh_jti UUID NOT NULL,
    token_transport VARCHAR(16) NOT NULL,
    ip_address VARCHAR(64),
    user_agent VARCHAR(512),
    expires_at TIMESTAMPTZ NOT NULL,
    revoked_at TIMESTAMPTZ,
    last_refreshed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT pk_auth_sessions PRIMARY KEY (id),
    CONSTRAINT fk_auth_sessions_user_id_user_accounts FOREIGN KEY (user_id)
        REFERENCES user_accounts (id) ON DELETE CASCADE
);

CREATE UNIQUE INDEX uq_auth_sessions_refresh_jti ON auth_sessions (refresh_jti);
CREATE INDEX ix_auth_sessions_user_active ON auth_sessions (user_id, revoked_at, expires_at);
CREATE INDEX ix_auth_sessions_expires_at ON auth_sessions (expires_at);

COMMENT ON TABLE auth_sessions IS '认证会话表';
COMMENT ON COLUMN auth_sessions.id IS '会话 ID';
COMMENT ON COLUMN auth_sessions.user_id IS '关联主账号 ID';
COMMENT ON COLUMN auth_sessions.refresh_jti IS '当前有效刷新令牌 JTI';
COMMENT ON COLUMN auth_sessions.token_transport IS '刷新令牌传输方式';
COMMENT ON COLUMN auth_sessions.ip_address IS '登录客户端 IP';
COMMENT ON COLUMN auth_sessions.user_agent IS '登录客户端 User-Agent';
COMMENT ON COLUMN auth_sessions.expires_at IS '会话过期时间';
COMMENT ON COLUMN auth_sessions.revoked_at IS '会话撤销时间';
COMMENT ON COLUMN auth_sessions.last_refreshed_at IS '最近刷新时间';
COMMENT ON COLUMN auth_sessions.created_at IS '创建时间';
```
