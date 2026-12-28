from collections.abc import Sequence
from http import HTTPStatus
from typing import Any

from asgi_correlation_id import correlation_id
from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from loguru import logger
from starlette.exceptions import HTTPException as StarletteHTTPException

from yuki.common.codes import ApiCode, CommonApiCode
from yuki.common.exceptions import BusinessException
from yuki.common.response import ApiResponse, FieldError
from yuki.core.config import Settings

_HTTP_STATUS_CODE_MAP: dict[int, ApiCode] = {
    HTTPStatus.BAD_REQUEST: CommonApiCode.BAD_REQUEST,
    HTTPStatus.UNAUTHORIZED: CommonApiCode.UNAUTHORIZED,
    HTTPStatus.FORBIDDEN: CommonApiCode.FORBIDDEN,
    HTTPStatus.NOT_FOUND: CommonApiCode.NOT_FOUND,
    HTTPStatus.METHOD_NOT_ALLOWED: CommonApiCode.METHOD_NOT_ALLOWED,
    HTTPStatus.CONFLICT: CommonApiCode.CONFLICT,
    HTTPStatus.UNPROCESSABLE_ENTITY: CommonApiCode.VALIDATION_ERROR,
    HTTPStatus.TOO_MANY_REQUESTS: CommonApiCode.TOO_MANY_REQUESTS,
    HTTPStatus.BAD_GATEWAY: CommonApiCode.UPSTREAM_ERROR,
    HTTPStatus.SERVICE_UNAVAILABLE: CommonApiCode.SERVICE_UNAVAILABLE,
}

_REQUEST_LOC_PREFIXES = frozenset({"body", "query", "path", "header", "cookie"})


def _build_error_response(
    api_code: ApiCode,
    message: str | None = None,
    errors: list[FieldError] | None = None,
    headers: dict[str, str] | None = None,
) -> Response:
    body = ApiResponse.error(api_code=api_code, message=message, errors=errors)
    return Response(
        content=body.model_dump_json(),
        status_code=int(api_code.http_status),
        media_type="application/json",
        headers=headers,
    )


def _format_validation_errors(raw_errors: Sequence[Any]) -> list[FieldError]:
    field_errors: list[FieldError] = []
    for err in raw_errors:
        loc: Sequence[Any] = err.get("loc", ())
        parts = [str(part) for part in loc]
        if len(parts) > 1 and parts[0] in _REQUEST_LOC_PREFIXES:
            parts = parts[1:]
        field = ".".join(parts) if parts else "request"
        message = str(err.get("msg", "参数格式不正确"))
        field_errors.append(FieldError(field=field, message=message))
    return field_errors


def _build_unexpected_error_headers(request: Request) -> dict[str, str] | None:
    """为 ServerErrorMiddleware 路径补齐 X-Request-ID 与白名单 CORS 响应头"""
    headers: dict[str, str] = {}
    req_id = correlation_id.get()
    if req_id:
        headers["X-Request-ID"] = req_id

    origin = request.headers.get("origin")
    settings: Settings | None = getattr(request.app.state, "settings", None)
    if origin and settings and (origin in settings.cors_origins or "*" in settings.cors_origins):
        headers["Access-Control-Allow-Origin"] = origin
        headers["Access-Control-Allow-Credentials"] = "true"
        headers["Access-Control-Expose-Headers"] = "X-Request-ID"
        headers["Vary"] = "Origin"

    return headers or None


async def _handle_business_exception(_: Request, exc: Exception) -> Response:
    assert isinstance(exc, BusinessException)
    if exc.cause is not None:
        logger.warning(
            "业务异常 [{}]: {}, cause_type={}",
            exc.api_code.code,
            exc.message,
            type(exc.cause).__name__,
        )
    return _build_error_response(
        exc.api_code,
        message=exc.message,
        errors=exc.errors,
        headers=exc.headers,
    )


async def _handle_validation_exception(_: Request, exc: Exception) -> Response:
    assert isinstance(exc, RequestValidationError)
    errors = _format_validation_errors(exc.errors())
    return _build_error_response(CommonApiCode.VALIDATION_ERROR, errors=errors)


async def _handle_http_exception(_: Request, exc: Exception) -> Response:
    assert isinstance(exc, StarletteHTTPException)
    api_code = _HTTP_STATUS_CODE_MAP.get(
        exc.status_code,
        CommonApiCode.INTERNAL_ERROR if exc.status_code >= 500 else CommonApiCode.BAD_REQUEST,
    )
    headers = dict(exc.headers) if exc.headers else None
    return _build_error_response(api_code, headers=headers)


async def _handle_unexpected_exception(request: Request, exc: Exception) -> Response:
    logger.opt(exception=exc).error("未处理系统异常: {} {}", request.method, request.url.path)
    return _build_error_response(
        CommonApiCode.INTERNAL_ERROR,
        headers=_build_unexpected_error_headers(request),
    )


def register_exception_handlers(app: FastAPI) -> None:
    """向 FastAPI 应用注册全局异常处理器"""
    app.add_exception_handler(BusinessException, _handle_business_exception)
    app.add_exception_handler(RequestValidationError, _handle_validation_exception)
    app.add_exception_handler(StarletteHTTPException, _handle_http_exception)
    app.add_exception_handler(Exception, _handle_unexpected_exception)
