from dataclasses import dataclass
from http import HTTPStatus


@dataclass(frozen=True, slots=True)
class ApiCode:
    """业务状态码定义"""

    http_status: HTTPStatus | int
    code: str
    message: str


class CommonApiCode:
    """跨模块公共业务码"""

    SUCCESS = ApiCode(HTTPStatus.OK, "SUCCESS", "响应成功")
    BAD_REQUEST = ApiCode(HTTPStatus.BAD_REQUEST, "BAD_REQUEST", "请求参数错误")
    VALIDATION_ERROR = ApiCode(HTTPStatus.UNPROCESSABLE_ENTITY, "VALIDATION_ERROR", "参数校验失败")
    UNAUTHORIZED = ApiCode(HTTPStatus.UNAUTHORIZED, "UNAUTHORIZED", "未登录或登录状态已失效")
    FORBIDDEN = ApiCode(HTTPStatus.FORBIDDEN, "FORBIDDEN", "无权执行该操作")
    NOT_FOUND = ApiCode(HTTPStatus.NOT_FOUND, "NOT_FOUND", "请求资源不存在")
    METHOD_NOT_ALLOWED = ApiCode(
        HTTPStatus.METHOD_NOT_ALLOWED, "METHOD_NOT_ALLOWED", "不支持该请求方法"
    )
    CONFLICT = ApiCode(HTTPStatus.CONFLICT, "CONFLICT", "资源状态冲突")
    TOO_MANY_REQUESTS = ApiCode(
        HTTPStatus.TOO_MANY_REQUESTS, "TOO_MANY_REQUESTS", "请求过于频繁, 请稍后重试"
    )
    INTERNAL_ERROR = ApiCode(HTTPStatus.INTERNAL_SERVER_ERROR, "INTERNAL_ERROR", "系统内部错误")
    UPSTREAM_ERROR = ApiCode(HTTPStatus.BAD_GATEWAY, "UPSTREAM_ERROR", "外部服务响应异常")
    SERVICE_UNAVAILABLE = ApiCode(
        HTTPStatus.SERVICE_UNAVAILABLE, "SERVICE_UNAVAILABLE", "服务暂不可用"
    )
