# Yuki 项目上下文

## 项目简介

`yuki` 是一个以个人自用为主、同时公开部署的多功能在线工具箱，围绕个人高频需求持续扩展，不以商业化或用户增长为目标。系统采用单体后端架构，由同一套服务端 API 同时服务 Web 前端与 Flutter 跨端客户端。

## 技术栈总览

- **后端（`backend/`）**：Python 3.12、FastAPI、uv、SQLAlchemy 2.0（async）、asyncpg、Alembic、Taskiq（Redis Worker 与定时调度）、PyJWT、pwdlib（Argon2）、Authlib、cryptography（AES-GCM）、aioboto3、aiosmtplib、loguru、limits、tenacity、orjson、filetype、email-validator、httpx、fastapi-pagination、asgi-correlation-id、uuid-utils（UUIDv7）
- **外部 AI 与语音 SDK**：openai、google-genai、fish-audio-sdk
- **媒体与文档引擎**：FFmpeg、Pandoc（pypandoc）、PyMuPDF（pymupdf4llm）、Pillow、WeasyPrint、markdown-it-py
- **后端开发工具链**：ruff、basedpyright、pytest、pytest-asyncio
- **数据与存储基础设施**：PostgreSQL、Redis、RustFS（S3 兼容对象存储）
- **Web 前端（`frontend/`）**：pnpm Monorepo、Next.js、TypeScript、Tailwind CSS（承载 C 端工具箱前台与管理后台，共享内部包；组件库、i18n 等细化选型在前端实现阶段确认）
- **跨端客户端（`flutter/`）**：Flutter（目标平台 Android、Linux、Windows，聚焦 C 端工具与账号/BYOK/文件同步，不含管理后台；具体状态管理与路由选型在客户端实现阶段确认）

## 文档索引

- [项目概览与架构拓扑](docs/01-project-overview.md)：项目定位、技术栈细化、端与模块拓扑、核心数据流
- [功能需求与边界](docs/02-feature-requirements.md)：账号认证、权限角色、工具能力边界、对象存储规则与管理能力
- [工程与环境指南](docs/05-engineering-guide.md)：本地共享基础设施隔离规范、环境变量来源、服务与部署拓扑
- [AI 与外部 API 设计](docs/06-ai-design.md)：BYOK 凭证安全模型、Provider 适配层、语音与文档 AI 增强流水线
- [数据库设计约定](docs/03-database-design/00-conventions.md)：PostgreSQL 主键（UUIDv7）、时间字段、约束命名与事务边界规范
- [账号与认证表设计](docs/03-database-design/01-auth-and-users.md)：`user_accounts`、`user_identities`、`auth_sessions` 字段、索引与建表 SQL
- [公共响应规范与业务码](docs/04-api-design/00-api-codes.md)：统一响应体 `ApiResponse`、分页结构与全局公共业务码 `CommonApiCode`
- [账号与认证接口文档](docs/04-api-design/01-auth-and-users-api.md)：`/api/v1/auth/*` 与 `/api/v1/users/me` 请求、响应与业务码契约
- 其余业务模块数据表与接口文档（`docs/03-database-design/`、`docs/04-api-design/`）：按约定随迁移与业务接口代码落地后归档

## 长期架构与开发约定

- **账号类型与角色命名**：账号体系由 `account_type`（`user` / `admin`，划分 C 端与 B 端）与互斥单角色 `role`（初期同样为 `user` / `admin`，不设 `superadmin` 三级体系）共同构成，另含未登录游客；权限控制收口于路由与鉴权依赖层，业务服务与接口路径不混入角色词
- **无状态认证与会话**：Access Token 为纯无状态 JWT；Refresh Token 同为 JWT，持久化表 `auth_sessions` 仅存刷新令牌 `jti` 与会话元数据，不存令牌原文
- **账号、邮箱认证与 OAuth**：`user_accounts` 存储主账号（`LOWER(username)` 全局唯一、`LOWER(email) WHERE email IS NOT NULL` 部分唯一，并记录 `email_verified_at`），`user_identities` 存储第三方 OAuth 身份；公开注册采用 6 位邮箱验证码并由后端自动生成唯一 `username`，登录同时支持邮箱或用户名，支持自助邮箱找回密码与登录后验证码换绑邮箱（发信底座支持 `smtp` / `resend` 及开发态 `console`）；Google / GitHub OAuth 严格按 `(provider, provider_user_id)` 匹配且不自动合并账号，首次建号若第三方已验证邮箱与站内冲突则拒绝建号并引导原账号登录后手动绑定
- **跨端契约统一**：所有业务接口全端统一走 `Authorization: Bearer` 认证；认证刷新链路在单套接口内通过请求体显式传入 `token_transport`（`cookie` / `body`）决定刷新令牌载体（Web 走 `HttpOnly` Cookie，Flutter 走 JSON Body），且响应体回显 `token_transport` 字段；OAuth 回调统一经后端短效一次性授权码（Redis）换取 JWT，兼容 Web、Android Deep Link 与桌面端 Loopback
- **RustFS 两桶与预签名直传**：文件上传下载统一走 S3 预签名 URL 直传，后端负责鉴权、配额、签发与元数据校验；公开桶（读公开、写预签名）承接图床外链与头像，私有桶（读写预签名）承接受控文件并在 `temp/` 前缀启用生命周期自动清理
- **BYOK 安全边界**：第三方 AI/媒体 API 均由用户自带 Key（BYOK）；登录用户可经 AES-GCM 加密托管实现跨端同步且永不回传明文，亦支持单次请求临时透传不落库；自定义外部端点统一经 `core/net.py` 执行 SSRF 地址校验
- **配置分层**：底座 `core/config.py` 仅承接全局基础设施与安全基础配置，业务模块专属环境变量在各自模块内独立声明 `BaseSettings` 并复用 `BASE_ENV_CONFIG`
- **本地开发基础设施**：直接复用本机共享容器 `/home/nep/01-Own/infra`（PostgreSQL、Redis、RustFS），仅做库名、Redis DB/前缀与 RustFS 桶名级数据隔离，不新建重复容器或数据库账号
- **Git 协作规则**：采用单主干短分支（仅常驻 `main`，开发切 `feat/<scope>`、`fix/<scope>`、`refactor/<scope>`、`chore/<scope>`、`docs/<scope>`、`ci/<scope>` 短分支，合并回 `main` 时采用 Merge 或 Fast-Forward 保留小步历史并删除源分支）；提交信息遵循 `type(scope): 简短中文摘要`（端级用 `backend`/`frontend`/`flutter`，模块级用业务模块名，全仓或文档可省 `scope`）
