from __future__ import annotations

from typing import Any

from pydantic import BaseModel, SerializerFunctionWrapHandler, model_serializer

from yuki.common.codes import ApiCode, CommonApiCode


class FieldError(BaseModel):
    """字段级错误明细"""

    field: str
    message: str


class ApiResponse[T](BaseModel):
    """统一接口响应体(不含 requestId, 由响应头与日志上下文承载)"""

    code: str
    message: str
    data: T | None = None
    errors: list[FieldError] | None = None

    @model_serializer(mode="wrap")
    def _serialize(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        payload: dict[str, Any] = handler(self)
        if payload.get("errors") is None:
            payload.pop("errors", None)
        return payload

    @classmethod
    def success(
        cls,
        data: T | None = None,
        message: str | None = None,
        api_code: ApiCode = CommonApiCode.SUCCESS,
    ) -> ApiResponse[T]:
        return cls(
            code=api_code.code,
            message=message if message is not None else api_code.message,
            data=data,
        )

    @classmethod
    def error(
        cls,
        api_code: ApiCode,
        message: str | None = None,
        errors: list[FieldError] | None = None,
    ) -> ApiResponse[None]:
        return ApiResponse[None](
            code=api_code.code,
            message=message if message is not None else api_code.message,
            data=None,
            errors=errors,
        )
