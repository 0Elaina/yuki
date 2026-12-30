# 工程与环境指南

## 本地开发环境约定

### 共享基础设施复用与隔离

本机所有项目的共享基础容器配置统一维护在 `/home/nep/01-Own/infra`，开发期直接复用该共享环境中的 PostgreSQL、Redis 与 RustFS 实例，**不在本项目内重复编排本地基础设施容器，也不新建独立数据库账号**。

项目级数据隔离遵循以下约定：

| 基础设施 | 隔离方式 | 约定说明 |
| --- | --- | --- |
| PostgreSQL | 独立数据库名 | 在共享实例中创建并使用独立库（如 `yuki_dev`），所有迁移仅作用于该库 |
| Redis | 独立 DB 号与统一键前缀 | 使用共享 Redis 的专用 DB `2`（避开 DB `0` 默认库与 DB `1`），并在应用层统一使用 `yuki:` 键前缀避免冲突 |
| RustFS（S3） | 独立双桶名 | 创建项目专用公开桶（如 `yuki-public-dev`）与私有桶（如 `yuki-private-dev`），私有桶为 `temp/` 前缀配置 S3 Lifecycle 自动清理规则 |

### 开发期运行方式

应用服务在宿主机原生运行以获得快速热重载，重计算任务通过独立 Worker 进程运行以贴近线上隔离形态：

- **后端 API（`backend/`）**：使用 `uv` 管理 Python 3.12 虚拟环境与依赖，通过 `uvicorn` 启动 FastAPI 开发服务
- **后端异步 Worker（`backend/`）**：使用 `uv` 独立启动 Taskiq Worker 进程与定时调度进程（消费同一 Redis Broker）
- **Web 前端（`frontend/`）**：使用 `pnpm` 在 Monorepo 根目录或对应子应用启动 Next.js 开发服务（C 端前台与管理后台可分别运行在不同本地端口）
- **Flutter 客户端（`flutter/`）**：使用本地 Flutter SDK 针对 Android、Linux 或 Windows 目标运行，开发期通过配置指向本地后端 API 地址

### 宿主机额外依赖

除 Python 3.12、uv、Node.js、pnpm 与 Flutter SDK 外，运行媒体与文档服务端工具需确保宿主机（或线上 Worker 容器镜像）已安装以下系统级二进制工具：

- `ffmpeg` / `ffprobe`（音视频转码、提取音频与媒体元数据探测）
- `pandoc`（Markdown 与 HTML/DOCX/EPUB 等结构化文档互转）

## 默认本地端口规划

| 服务 | 默认端口 | 说明 |
| --- | --- | --- |
| FastAPI 后端 API | `8000` | 统一提供 REST、SSE 与 OpenAPI 文档 |
| Web C 端前台 | `3000` | Next.js 开发服务，可配置反代或直连 `/api` |
| Web 管理后台 | `3001` | Next.js 管理台应用开发服务 |
| PostgreSQL / Redis / RustFS | 以共享 infra 配置为准 | 从 `/home/nep/01-Own/infra` 对应连接信息写入本机 `.env` |

## 环境变量与配置来源

- 所有敏感密钥与环境差异参数统一通过 `.env`（不入版本控制）注入，仓库内提供 `.env.example` 作为完整字段模板
- 禁止在源码、日志或文档中硬编码任何密钥、密码或 OAuth Secret

核心环境变量分组如下：

| 分组 | 变量示例 | 来源与说明 |
| --- | --- | --- |
| 应用基础 | `APP_ENV`、`APP_BASE_URL`、`WEB_BASE_URL`、`CONSOLE_BASE_URL`、`CORS_ORIGINS` | 标识运行环境及各端来源，用于 OAuth 重定向与跨域白名单校验 |
| 数据库 | `DATABASE_URL` | 指向本地共享 PostgreSQL 的 `yuki` 专用数据库（`postgresql+asyncpg://...`） |
| Redis | `REDIS_URL`、`REDIS_KEY_PREFIX` | 指向本地共享 Redis 专用 DB，同时供限流、OAuth 临时状态与 Taskiq 使用 |
| JWT 与加密 | `JWT_SECRET_KEY`、`JWT_ACCESS_TTL_MINUTES`、`JWT_REFRESH_TTL_DAYS`、`BYOK_ENCRYPTION_KEY` | Access/Refresh JWT 签名密钥与 BYOK 托管密钥的 AES-GCM 主密钥（独立密钥，不可混用） |
| 邮件发送 | `MAIL_PROVIDER`、`MAIL_FROM_EMAIL`、`MAIL_FROM_NAME`、`SMTP_HOST`/`PORT`/`USERNAME`/`PASSWORD`、`RESEND_API_KEY` | 开发默认 `console` 打日志；生产须配置 `smtp` 或 `resend` 通道及对应发信凭据 |
| OAuth | `GOOGLE_CLIENT_ID`、`GOOGLE_CLIENT_SECRET`、`GITHUB_CLIENT_ID`、`GITHUB_CLIENT_SECRET`、`OAUTH_ALLOWED_REDIRECT_SCHEMES` | Google Cloud Console 与 GitHub OAuth Apps 申请；限制允许回调的桌面/移动端 Scheme |
| RustFS（S3） | `S3_ENDPOINT_URL`、`S3_PUBLIC_ENDPOINT_URL`、`S3_ACCESS_KEY`、`S3_SECRET_KEY`、`S3_PUBLIC_BUCKET`、`S3_PRIVATE_BUCKET`、`S3_REGION` | 区分内网端点与面向客户端签发预签名 URL 的外部可访问端点，以及公开/私有两桶名称 |
| 初始管理员 | `uv run python -m yuki.cli create-admin` | 首次初始化空库后通过 CLI 幂等创建首位 `admin` 账号，不提供公网接口且拒绝覆写同名账号 |

## 线上部署拓扑

线上采用单机 Docker Compose 统一编排，前端与后端服务经同一反向代理（Caddy 或 Nginx）提供 HTTPS 与同源路由：

- **同源路由与 Cookie**：将 Web C 端、管理后台与 `/api/*` 挂载在同一主域（或同一顶层站点域）下，保证 Web 端 `HttpOnly + SameSite=Lax` Cookie 稳定工作且无需复杂跨站 Cookie 配置
- **RustFS 访问路径**：对外暴露对象存储访问域名或路径（如公开桶直链域名与预签名直传端点），为预签名端点配置精确的 `CORS` 允许来源（仅允许自有 Web 域名）
- **资源隔离与限制**：线上为 `worker` 容器单独配置 CPU 与内存上限，防止 FFmpeg 或文档转换峰值影响 API 与数据库稳定性
- **备份与日志**：PostgreSQL 定期执行逻辑备份；应用日志采用内置滚动轮转策略控制文件数与总磁盘占用，避免打满单机存储
