import asyncio
import ipaddress
import socket
from collections.abc import Iterable
from urllib.parse import urlparse

import httpcore
import httpx
from httpcore._backends.base import SOCKET_OPTION

_ALLOWED_HTTPS_SCHEMES = frozenset({"https"})
_ALLOWED_DEV_SCHEMES = frozenset({"https", "http"})


class UnsafeUrlError(ValueError):
    """外部目标地址不符合安全约束(协议非法或指向受限内网地址)"""


def _is_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return (not ip.is_global) or ip.is_multicast


async def _resolve_safe_ip(hostname: str, port: int) -> str:
    """解析主机并校验所有返回 IP 均不属于内网或受限网段, 返回首个可用安全 IP"""
    try:
        literal_ip = ipaddress.ip_address(hostname)
    except ValueError:
        literal_ip = None

    if literal_ip is not None:
        if _is_blocked_ip(literal_ip):
            raise UnsafeUrlError("禁止访问内网或受限地址")
        return str(literal_ip)

    loop = asyncio.get_running_loop()
    try:
        addr_infos = await loop.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise UnsafeUrlError("目标主机域名无法解析") from exc

    if not addr_infos:
        raise UnsafeUrlError("目标主机未返回有效网络地址")

    resolved_ips: list[str] = []
    for info in addr_infos:
        ip_raw = str(info[4][0])
        resolved_ip = ipaddress.ip_address(ip_raw)
        if _is_blocked_ip(resolved_ip):
            raise UnsafeUrlError("目标域名解析到内网或受限地址")
        resolved_ips.append(str(resolved_ip))

    return resolved_ips[0]


async def validate_outbound_url(url: str, *, allow_http: bool = False) -> str:
    """前置校验外呼 URL 协议与目标地址(用于保存自定义外部端点等输入校验)"""
    cleaned = url.strip()
    parsed = urlparse(cleaned)
    allowed_schemes = _ALLOWED_DEV_SCHEMES if allow_http else _ALLOWED_HTTPS_SCHEMES
    if parsed.scheme.lower() not in allowed_schemes:
        raise UnsafeUrlError("仅允许受支持的外部协议")

    hostname = parsed.hostname
    if not hostname:
        raise UnsafeUrlError("目标地址缺少主机名")

    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    await _resolve_safe_ip(hostname, port)
    return cleaned


class _SafeNetworkBackend(httpcore.AsyncNetworkBackend):
    """在 TCP 建连层固定本次校验通过的安全 IP(防 DNS Rebinding, 保留原域名用于 Host 与 TLS SNI)"""

    def __init__(self) -> None:
        self._inner: httpcore.AsyncNetworkBackend = httpcore.AnyIOBackend()  # type: ignore[assignment]

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,  # noqa: ASYNC109
        local_address: str | None = None,
        socket_options: Iterable[SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        verified_ip = await _resolve_safe_ip(host, port)
        return await self._inner.connect_tcp(
            host=verified_ip,
            port=port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,  # noqa: ASYNC109
        socket_options: Iterable[SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        raise UnsafeUrlError("禁止访问本地 Unix Socket")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


class _SafeAsyncHTTPTransport(httpx.AsyncHTTPTransport):
    """带协议白名单与建连期 SSRF 约束的异步传输层"""

    def __init__(self, *, allow_http: bool = False) -> None:
        super().__init__(trust_env=False)
        self._allowed_schemes = _ALLOWED_DEV_SCHEMES if allow_http else _ALLOWED_HTTPS_SCHEMES
        ssl_context = httpx.create_ssl_context(verify=True, trust_env=False)
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=ssl_context,
            network_backend=_SafeNetworkBackend(),
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.scheme.lower() not in self._allowed_schemes:
            raise UnsafeUrlError("仅允许受支持的外部协议")
        return await super().handle_async_request(request)


def create_http_client(
    *,
    allow_http: bool = False,
    timeout: float = 30.0,
    connect_timeout: float = 10.0,
) -> httpx.AsyncClient:
    """创建带显式超时、禁重定向且在建连层强制执行 SSRF 防护的异步 HTTP 客户端"""
    return httpx.AsyncClient(
        transport=_SafeAsyncHTTPTransport(allow_http=allow_http),
        timeout=httpx.Timeout(timeout, connect=connect_timeout),
        follow_redirects=False,
        trust_env=False,
    )
