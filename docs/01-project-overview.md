# 项目概览与架构设计

## 项目定位

`yuki` 是一个以个人自用为核心、兼顾公开部署的多功能在线工具箱。设计目标为高实用性、低运维负担、强跨端复用与低外部成本：

- 优先沉淀高频实用工具与高价值外部 API 封装，不做同质化聊天套壳
- 单体后端统一承载业务、鉴权、对象存储签名与异步任务调度，避免过早微服务化
- Web 端与 Flutter 端共用同一套服务端 API（REST、SSE 与 S3 预签名直传），保证跨端能力与数据一致

## 仓库顶层划分

项目采用单仓组织，按职责边界隔离各端，具体内部源码组织遵循各技术栈原生范式：

| 顶层位置 | 职责说明 |
| --- | --- |
| `backend/` | 单体后端 API 服务与 Taskiq 异步 Worker |
| `frontend/` | pnpm Monorepo，承载 C 端 Web 工具箱、管理后台及跨应用共享包 |
| `flutter/` | 跨平台客户端（Android、Linux、Windows），承载 C 端工具与数据同步 |
| `docs/` | 长期稳定架构、需求、工程、数据库与接口归档文档 |

## 技术栈与组件选型

### 后端核心栈

| 领域 | 选型 | 职责与依据 |
| --- | --- | --- |
| 语言与包管理 | Python 3.12 + uv | 现代异步生态完善，媒体/文档/AI 工具链齐全，依赖锁定快 |
| Web 框架与基础能力 | FastAPI + uvicorn + pydantic-settings + email-validator + orjson + fastapi-pagination + asgi-correlation-id + uuid-utils | 原生异步、强类型校验、高性能 JSON、标准分页、请求 ID 追踪、UUIDv7 主键与 OpenAPI 自动生成 |
| 关系型数据库 | PostgreSQL + SQLAlchemy 2.0 (async) + asyncpg + Alembic | 成熟稳健，支持显式实体声明与平滑 schema 迁移 |
| 缓存与限流 | Redis + limits（async-redis） | 承接标准化异步限流、OAuth 一次性授权码/state、Taskiq Broker 与短时状态 |
| 异步任务与定时 | Taskiq（Redis Broker + 独立 Worker） | 原生 `async/await`，隔离 FFmpeg/文档转换等重计算任务，并承接定时清理 |
| 对象存储与类型检测 | RustFS（S3 兼容协议）+ aioboto3 + filetype | 全异步预签名 URL 直传/下载，避免大文件穿透 API 进程，配合真实文件头 MIME 检测 |
| 认证与加密 | PyJWT + pwdlib[argon2] + Authlib + cryptography | 无状态 JWT、Argon2 密码哈希、Google/GitHub OAuth、AES-GCM 密钥加密 |
| 外部调用与重试 | openai + google-genai + fish-audio-sdk + httpx + tenacity | 官方 SDK 承接标准 AI/语音协议，httpx 补足通用异步请求，tenacity 提供指数退避重试 |
| 媒体与文档引擎 | FFmpeg、pypandoc（Pandoc）、PyMuPDF + pymupdf4llm、Pillow、WeasyPrint + markdown-it-py | 覆盖音视频转码提取、文档/PDF/Markdown 双向互转与服务端图片处理 |
| 应用日志 | loguru | 极简配置，内置持久化滚动日志与异步写入，控制磁盘占用且严禁记录凭据与密钥 |
| 开发与质量工具 | ruff + basedpyright + pytest + pytest-asyncio | 统一代码检查/格式化、严格静态类型检查与轻量异步测试 |

### 前端与客户端栈

| 端 | 已确认基线 | 说明 |
| --- | --- | --- |
| Web（`frontend/`） | Next.js + TypeScript + Tailwind CSS + pnpm Monorepo | 承载 C 端前台与完整管理后台，共享 API 客户端、工具逻辑与基础组件；组件库与 i18n 方案在前端开发前确定 |
| Flutter（`flutter/`） | Flutter（Android / Linux / Windows） | 共用后端 OpenAPI 契约与预签名直传链路，不含管理后台；状态管理与路由方案在客户端开发前确定 |

## 系统模块拓扑

```mermaid
flowchart TB
    subgraph clients["多端客户端"]
        web_c["Web C 端前台 (Next.js)"]
        web_m["Web 管理后台 (Next.js)"]
        flutter_app["Flutter 客户端 (Android/Linux/Windows)"]
    end

    proxy["反向代理与 HTTPS (Caddy / Nginx)"]

    subgraph backend_svc["单体后端 (backend/)"]
        api["FastAPI API 服务"]
        worker["Taskiq 异步 Worker 与定时调度"]
    end

    subgraph modules["核心业务域"]
        m_auth["认证与账号 (JWT / OAuth / Session)"]
        m_tools["工具注册与配置 (开关 / 可见性 / 配额)"]
        m_storage["对象存储网关 (预签名 / 配额 / 审核)"]
        m_jobs["异步任务引擎 (媒体 / 文档 / 转换)"]
        m_byok["BYOK 凭证与外部 API 代理 (TTS / ASR / AI 解析)"]
        m_ops["审计日志与站点运维"]
    end

    subgraph infra["基础设施"]
        pg["PostgreSQL"]
        redis["Redis"]
        rustfs_pub["RustFS 公开桶 (图床/头像)"]
        rustfs_pri["RustFS 私有桶 (受控文件与 temp/ 生命周期)"]
    end

    ext_api["外部第三方 API (Google / GitHub / Fish Audio / LLM / Whisper)"]

    web_c --> proxy
    web_m --> proxy
    flutter_app --> proxy
    proxy --> api

    api --> m_auth
    api --> m_tools
    api --> m_storage
    api --> m_jobs
    api --> m_byok
    api --> m_ops

    m_jobs --> redis
    redis --> worker
    worker --> pg
    worker --> rustfs_pri
    worker --> ext_api

    api --> pg
    api --> redis
    m_storage -. 签发预签名 URL .-> rustfs_pub
    m_storage -. 签发预签名 URL .-> rustfs_pri
    m_byok --> ext_api

    web_c -. 预签名直传/下载 .-> rustfs_pub
    web_c -. 预签名直传/下载 .-> rustfs_pri
    web_m -. 预签名直传/下载 .-> rustfs_pub
    flutter_app -. 预签名直传/下载 .-> rustfs_pub
    flutter_app -. 预签名直传/下载 .-> rustfs_pri
```

## 核心跨端数据流

### 1. 认证与跨端会话流

- **Access Token**：短效无状态 JWT，日常接口仅验签与校验声明，不回查数据库或 Redis
- **Refresh Token**：长效 JWT，表 `auth_sessions` 仅记录会话元数据与当前有效 `jti`（不存令牌原文）；刷新时比对 `jti` 并轮换，支持单端退出与全端撤销
- **传输适配**：所有业务接口全端统一使用 `Authorization: Bearer <access_token>`（Web 端 Access Token 仅存内存，免除业务接口 CSRF 风险）；Refresh Token 在单套认证路由内由请求体显式传入 `token_transport`（`cookie` / `body`）指定载体（Web 走限定路径的 `HttpOnly + Secure + SameSite=Lax` Cookie，Flutter 走 JSON Body 并存于系统安全存储），响应体回显 `token_transport` 字段
- **OAuth 统一回调**：后端执行 Authorization Code + PKCE 流程，认证成功后在 Redis 签发短效一次性授权码并重定向回对应端（Web 路由、Android Deep Link 或桌面端 `127.0.0.1` Loopback），客户端凭一次性授权码换取 JWT，避免令牌暴露在 URL 中

### 2. 文件直传与重任务流水线

1. 客户端向后端申请上传凭证，后端校验身份、工具开关、文件大小与配额后签发 RustFS 预签名 PUT URL
2. 客户端直传文件至 RustFS 对应桶与前缀（公开桶或私有桶 `temp/`）
3. 客户端通知后端确认上传；后端通过 `HeadObject` 核验对象存在性、实际字节数与基础元数据后再写入业务记录或投递 Taskiq 任务
4. 重计算任务（FFmpeg 音视频、PDF/文档互转、AI 增强解析）由独立 Taskiq Worker 异步拉取私有桶输入、执行处理并回写结果至私有桶 `temp/`，客户端通过轮询或 SSE 获取进度与短效预签名下载链接
