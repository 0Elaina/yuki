# 数据库设计约定

## 数据库引擎与迁移工具

- **数据库**：PostgreSQL（异步驱动 `asyncpg`，ORM 为 `SQLAlchemy 2.0 async`）
- **迁移工具**：`Alembic`（async 模板，`backend/alembic/`）
- **事务边界**：数据库会话依赖不自动提交，写操作由业务层显式 `commit`；严禁将外部网络 I/O（如 RustFS 传输、第三方 AI/OAuth 请求）包裹在数据库事务内

## 表与字段规范

- **命名风格**：表名与字段名统一使用小写蛇形命名（`snake_case`），业务表名优先使用复数形式（如 `user_accounts`、`auth_sessions`、`user_identities`）
- **实体声明**：每个 ORM 实体显式声明全部字段，不在 `Base` 上抽取公共字段基类
- **主键策略**：默认使用 PostgreSQL 原生 `UUID` 类型，在应用层由 `uuid_utils.uuid7()` 生成时间有序 UUIDv7（按表业务特征有明确收益时可另行指定）
- **时间字段**：统一使用 `TIMESTAMPTZ`（带时区时间戳），应用层写入与比较统一使用 UTC（`datetime.now(UTC)`），不使用无时区 `TIMESTAMP`
- **字符串与枚举**：字符串枚举字段统一存 `VARCHAR`（长度适度宽于业务上限），不使用数据库层 `ENUM` 类型或易变的业务规则 `CHECK` 约束
- **删除策略**：按表语义决定（如账号与审计类表保留状态或软删除时间戳，临时会话与过期临时文件直接硬删除），不做全库一刀切软删除
- **注释规范**：SQL `COMMENT` 统一使用简明中文与半角符号，不写字符串枚举取值清单或易变业务规则；若存在整数枚举则必须注明完整映射

## 约束与索引命名约定

`Base.metadata` 统一绑定以下 PostgreSQL 约束命名规范，确保 Alembic 自动生成迁移时名称稳定可维护：

| 约束/索引类型 | 命名模式 |
| --- | --- |
| 主键（PK） | `pk_<table_name>` |
| 唯一约束（UNIQUE） | `uq_<table_name>_<column_names>` |
| 外键（FK） | `fk_<table_name>_<column_names>_<referred_table_name>` |
| 普通索引（INDEX） | `ix_<table_name>_<column_names>` |
| 检查约束（CHECK） | `ck_<table_name>_<constraint_name>` |
