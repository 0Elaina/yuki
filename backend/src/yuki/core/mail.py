import asyncio
from dataclasses import dataclass
from email.message import EmailMessage as MimeEmailMessage
from email.utils import formataddr
from typing import Annotated, Protocol

import aiosmtplib
import httpx
from fastapi import Depends, Request
from loguru import logger

from yuki.core.config import MailProvider, Settings


class MailDeliveryError(RuntimeError):
    """邮件通道投递失败异常"""


@dataclass(frozen=True, slots=True)
class EmailMessage:
    """待发送的纯文本/可选 HTML 邮件载荷"""

    to: str
    subject: str
    text_body: str
    html_body: str | None = None


class EmailSender(Protocol):
    """公共异步邮件发送协议"""

    async def send(self, message: EmailMessage) -> None: ...


def _format_from_header(from_name: str, from_email: str) -> str:
    clean_name = from_name.strip()
    clean_email = from_email.strip()
    return formataddr((clean_name, clean_email)) if clean_name else clean_email


class ConsoleEmailSender:
    """开发与测试环境邮件输出(仅写入应用日志, 不做真实投递)"""

    def __init__(self, *, from_name: str, from_email: str) -> None:
        self._from_header = _format_from_header(from_name, from_email)

    async def send(self, message: EmailMessage) -> None:
        logger.info(
            "开发环境模拟发送邮件 [from={}] [to={}] [subject={}]\n{}",
            self._from_header,
            message.to,
            message.subject,
            message.text_body,
        )


class SmtpEmailSender:
    """基于 aiosmtplib 的标准异步 SMTP 发送器"""

    def __init__(
        self,
        *,
        from_name: str,
        from_email: str,
        host: str,
        port: int,
        username: str,
        password: str,
        use_tls: bool,
        start_tls: bool,
        timeout: float,
    ) -> None:
        self._from_header = _format_from_header(from_name, from_email)
        self._host = host
        self._port = port
        self._username = username or None
        self._password = password or None
        self._use_tls = use_tls
        self._start_tls = start_tls
        self._timeout = timeout

    async def send(self, message: EmailMessage) -> None:
        mime = MimeEmailMessage()
        mime["From"] = self._from_header
        mime["To"] = message.to
        mime["Subject"] = message.subject
        mime.set_content(message.text_body)
        if message.html_body is not None:
            mime.add_alternative(message.html_body, subtype="html")

        try:
            await asyncio.wait_for(
                aiosmtplib.send(
                    mime,
                    hostname=self._host,
                    port=self._port,
                    username=self._username,
                    password=self._password,
                    use_tls=self._use_tls,
                    start_tls=self._start_tls,
                    timeout=self._timeout,
                ),
                timeout=self._timeout,
            )
        except (aiosmtplib.SMTPException, OSError, TimeoutError) as exc:
            logger.warning("SMTP 邮件发送失败 [host={}] [error={}]", self._host, type(exc).__name__)
            raise MailDeliveryError("SMTP 邮件发送失败") from exc


class ResendEmailSender:
    """基于 Resend HTTP API 的异步邮件发送器"""

    def __init__(
        self,
        *,
        from_name: str,
        from_email: str,
        api_key: str,
        base_url: str,
        timeout: float,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._from_header = _format_from_header(from_name, from_email)
        self._api_key = api_key
        self._endpoint = f"{base_url.rstrip('/')}/emails"
        self._timeout = timeout
        self._transport = transport

    async def send(self, message: EmailMessage) -> None:
        payload: dict[str, object] = {
            "from": self._from_header,
            "to": [message.to],
            "subject": message.subject,
            "text": message.text_body,
        }
        if message.html_body is not None:
            payload["html"] = message.html_body

        try:
            async with httpx.AsyncClient(
                timeout=self._timeout,
                follow_redirects=False,
                transport=self._transport,
            ) as client:
                response = await client.post(
                    self._endpoint,
                    headers={
                        "Authorization": f"Bearer {self._api_key}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                )
        except httpx.HTTPError as exc:
            logger.warning("Resend 邮件发送网络异常 [error={}]", type(exc).__name__)
            raise MailDeliveryError("Resend 邮件发送失败") from exc

        if not (200 <= response.status_code < 300):
            logger.warning("Resend 邮件发送返回异常状态 [status={}]", response.status_code)
            raise MailDeliveryError(f"Resend 邮件发送失败(status={response.status_code})")


def create_email_sender(settings: Settings) -> EmailSender:
    """根据全局配置构造对应的邮件发送器"""
    if settings.mail_provider is MailProvider.SMTP:
        return SmtpEmailSender(
            from_name=settings.mail_from_name,
            from_email=settings.mail_from_email,
            host=settings.smtp_host.strip(),
            port=settings.smtp_port,
            username=settings.smtp_username.strip(),
            password=settings.smtp_password.get_secret_value(),
            use_tls=settings.smtp_use_tls,
            start_tls=settings.smtp_start_tls,
            timeout=settings.mail_timeout_seconds,
        )
    if settings.mail_provider is MailProvider.RESEND:
        return ResendEmailSender(
            from_name=settings.mail_from_name,
            from_email=settings.mail_from_email,
            api_key=settings.resend_api_key.get_secret_value().strip(),
            base_url=settings.resend_api_base_url,
            timeout=settings.mail_timeout_seconds,
        )
    return ConsoleEmailSender(
        from_name=settings.mail_from_name,
        from_email=settings.mail_from_email,
    )


def get_mail_sender(request: Request) -> EmailSender:
    """从应用生命周期状态获取邮件发送器"""
    sender: EmailSender = request.app.state.mail_sender
    return sender


MailSender = Annotated[EmailSender, Depends(get_mail_sender)]
