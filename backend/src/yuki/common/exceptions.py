from yuki.common.codes import ApiCode
from yuki.common.response import FieldError


class BusinessException(Exception):
    """以 ApiCode 为核心的业务异常"""

    def __init__(
        self,
        api_code: ApiCode,
        message: str | None = None,
        errors: list[FieldError] | None = None,
        headers: dict[str, str] | None = None,
        cause: Exception | None = None,
    ) -> None:
        self.api_code = api_code
        self.message = message if message is not None else api_code.message
        self.errors = errors
        self.headers = headers
        self.cause = cause
        super().__init__(self.message)
