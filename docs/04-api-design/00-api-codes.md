# 公共响应规范与业务码

## 统一响应体

所有非流式 JSON 接口统一使用 `ApiResponse` 结构返回；`requestId` 不放入响应体，由响应头 `X-Request-ID` 与服务端日志上下文承载。

- 常规响应始终包含 `code`、`message`、`data`（无返回数据时 `data` 为 `null`）
- `errors` 仅在存在字段级校验错误时输出，每项包含 `field` 与 `message`

**成功响应示例**

```json
{
  "code": "SUCCESS",
  "message": "响应成功",
  "data": {}
}
```

**参数校验失败示例**

```json
{
  "code": "VALIDATION_ERROR",
  "message": "参数校验失败",
  "data": null,
  "errors": [
    {
      "field": "username",
      "message": "Field required"
    }
  ]
}
```

## 通用分页结构

列表分页接口的 `data` 字段统一采用 `PageData` 结构，查询参数默认 `page=1`、`size=20`（上限 `100`）：

```json
{
  "code": "SUCCESS",
  "message": "响应成功",
  "data": {
    "items": [],
    "total": 0,
    "page": 1,
    "size": 20,
    "pages": 0
  }
}
```

## 公共业务码（`CommonApiCode`）

各业务模块在对应模块文档中声明自有业务码；以下为全局公共业务码：

| HTTP 状态码 | 业务码 | 默认提示 |
| --- | --- | --- |
| 200 | `SUCCESS` | 响应成功 |
| 400 | `BAD_REQUEST` | 请求参数错误 |
| 422 | `VALIDATION_ERROR` | 参数校验失败 |
| 401 | `UNAUTHORIZED` | 未登录或登录状态已失效 |
| 403 | `FORBIDDEN` | 无权执行该操作 |
| 404 | `NOT_FOUND` | 请求资源不存在 |
| 405 | `METHOD_NOT_ALLOWED` | 不支持该请求方法 |
| 409 | `CONFLICT` | 资源状态冲突 |
| 429 | `TOO_MANY_REQUESTS` | 请求过于频繁, 请稍后重试 |
| 500 | `INTERNAL_ERROR` | 系统内部错误 |
| 502 | `UPSTREAM_ERROR` | 外部服务响应异常 |
| 503 | `SERVICE_UNAVAILABLE` | 服务暂不可用 |
