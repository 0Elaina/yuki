from __future__ import annotations

import inspect
import logging
import sys
from typing import TYPE_CHECKING

from asgi_correlation_id import correlation_id
from loguru import logger

if TYPE_CHECKING:
    from loguru import Record

    from yuki.core.config import Settings

_CONSOLE_FORMAT = (
    "<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | "
    "<level>{level: <8}</level> | "
    "<cyan>{extra[request_id]}</cyan> | "
    "<cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - "
    "<level>{message}</level>"
)

_FILE_FORMAT = (
    "{time:YYYY-MM-DD HH:mm:ss.SSS} | "
    "{level: <8} | "
    "{extra[request_id]} | "
    "{name}:{function}:{line} - "
    "{message}"
)

_INTERCEPTED_LOGGERS = (
    "uvicorn",
    "uvicorn.error",
    "uvicorn.access",
    "fastapi",
    "sqlalchemy.engine",
    "taskiq",
)


def _format_sanitized_message(record: logging.LogRecord) -> str:
    """格式化标准库日志并在 uvicorn.access 中剥离查询串(防止 OAuth code/state 等敏感参数落盘)"""
    if record.name == "uvicorn.access" and isinstance(record.args, tuple) and len(record.args) >= 3:
        args = list(record.args)
        if isinstance(args[2], str) and "?" in args[2]:
            args[2] = args[2].split("?", 1)[0]
            return str(record.msg) % tuple(args)
    return record.getMessage()


class _InterceptHandler(logging.Handler):
    """将标准库 logging 记录转发至 loguru"""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            level: str | int = logger.level(record.levelname).name
        except ValueError:
            level = record.levelno

        frame, depth = inspect.currentframe(), 0
        while frame is not None and (depth == 0 or frame.f_code.co_filename == logging.__file__):
            frame = frame.f_back
            depth += 1

        logger.opt(depth=depth, exception=record.exc_info).log(
            level, _format_sanitized_message(record)
        )


def _patch_request_id(record: Record) -> None:
    record["extra"]["request_id"] = correlation_id.get() or "-"


def setup_logging(settings: Settings) -> None:
    """初始化全局 loguru 日志并接管标准库 logging"""
    level = settings.log_level.upper()
    use_json = settings.log_json or settings.is_production

    logger.remove()
    logger.configure(patcher=_patch_request_id)

    logger.add(
        sys.stderr,
        level=level,
        format=_CONSOLE_FORMAT,
        colorize=not use_json,
        serialize=use_json,
        backtrace=not settings.is_production,
        diagnose=False,
    )

    if settings.log_to_file and not settings.is_testing:
        settings.log_dir.mkdir(parents=True, exist_ok=True)
        logger.add(
            settings.log_dir / "app.log",
            level=level,
            format=_FILE_FORMAT,
            serialize=use_json,
            rotation=settings.log_rotation,
            retention=settings.log_retention,
            compression="gz",
            encoding="utf-8",
            enqueue=True,
            backtrace=not settings.is_production,
            diagnose=False,
        )

    handler = _InterceptHandler()
    logging.basicConfig(handlers=[handler], level=0, force=True)
    for logger_name in _INTERCEPTED_LOGGERS:
        stdlib_logger = logging.getLogger(logger_name)
        stdlib_logger.handlers = [handler]
        stdlib_logger.propagate = False

    # 关闭 httpx/httpcore 的 INFO 完整 URL 日志, 避免第三方请求查询串落盘
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
