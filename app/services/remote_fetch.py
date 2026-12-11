import asyncio
import ipaddress
import socket
from urllib.parse import urljoin, urlsplit

import aiohttp
from aiohttp.abc import AbstractResolver

from app.services.url_safety import UnsafeSourceUrl, validate_source_url

MAX_RESPONSE_BYTES = 1_000_000
MAX_REDIRECTS = 5
TIMEOUT_SECONDS = 15
ALLOWED_PORTS = {80, 443}


def _public_addresses(host: str, port: int) -> list[dict]:
    try:
        literal = ipaddress.ip_address(host)
        addresses = [str(literal)]
    except ValueError:
        try:
            records = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise UnsafeSourceUrl("域名 DNS 解析失败") from exc
        addresses = list(dict.fromkeys(record[4][0] for record in records))

    if not addresses:
        raise UnsafeSourceUrl("域名没有可用解析地址")

    validated = []
    for raw in addresses:
        try:
            address = ipaddress.ip_address(raw.split("%", 1)[0])
        except ValueError as exc:
            raise UnsafeSourceUrl("DNS 返回了无效 IP 地址") from exc
        if not address.is_global:
            raise UnsafeSourceUrl("域名解析包含非公网 IP，已阻止请求")
        validated.append({
            "hostname": host,
            "host": str(address),
            "port": port,
            "family": socket.AF_INET6 if address.version == 6 else socket.AF_INET,
            "proto": socket.IPPROTO_TCP,
            "flags": socket.AI_NUMERICHOST,
        })
    return validated


class PinnedPublicResolver(AbstractResolver):
    """Resolver that returns pre-validated addresses, avoiding a second DNS lookup."""

    def __init__(self, addresses: list[dict]):
        self._addresses = addresses

    async def resolve(self, host, port=0, family=socket.AF_UNSPEC):
        return self._addresses

    async def close(self):
        return None


async def fetch_remote_config(url: str) -> dict:
    current = validate_source_url(url)
    timeout = aiohttp.ClientTimeout(total=TIMEOUT_SECONDS, connect=5, sock_read=8)
    headers = {
        "User-Agent": "okhttp/3.12.1",
        "Accept": "*/*",
        "Connection": "keep-alive",
    }
    history = []

    for hop in range(MAX_REDIRECTS + 1):
        current = validate_source_url(current)
        parsed = urlsplit(current)
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        if port not in ALLOWED_PORTS:
            raise UnsafeSourceUrl("远程配置只允许使用 80/443 端口")
        # Resolve once and reject unsafe answers before opening a socket. The same
        # validated addresses are handed to the resolver for the actual connection,
        # preventing both a second DNS lookup and DNS rebinding between the two.
        addresses = await asyncio.to_thread(_public_addresses, parsed.hostname, port)
        resolver = PinnedPublicResolver(addresses)
        connector = aiohttp.TCPConnector(
            resolver=resolver, use_dns_cache=False, ssl=True, limit=1
        )
        try:
            async with aiohttp.ClientSession(
                connector=connector, timeout=timeout, trust_env=False,
                auto_decompress=True, headers=headers
            ) as session:
                async with session.get(current, allow_redirects=False) as response:
                    if response.status in {301, 302, 303, 307, 308}:
                        location = response.headers.get("Location")
                        if not location:
                            raise ValueError("远程服务器返回了不完整的重定向")
                        if hop >= MAX_REDIRECTS:
                            raise ValueError("远程配置重定向次数超过限制")
                        target = validate_source_url(urljoin(current, location))
                        history.append({"status": response.status, "url": current, "location": target})
                        current = target
                        continue
                    if response.status < 200 or response.status >= 300:
                        raise ValueError(f"远程服务器返回 HTTP {response.status}")
                    content_length = response.headers.get("Content-Length", "").strip()
                    if content_length.isdigit() and int(content_length) > MAX_RESPONSE_BYTES:
                        raise ValueError("远程配置超过 1 MB 限制")
                    chunks = []
                    size = 0
                    async for chunk in response.content.iter_chunked(65536):
                        size += len(chunk)
                        if size > MAX_RESPONSE_BYTES:
                            raise ValueError("远程配置超过 1 MB 限制")
                        chunks.append(chunk)
                    body = b"".join(chunks)
                    encoding = response.charset or "utf-8"
                    try:
                        content = body.decode(encoding)
                    except (LookupError, UnicodeDecodeError):
                        content = body.decode("utf-8-sig", errors="replace")
                    return {
                        "final_url": current,
                        "status_code": response.status,
                        "content_type": response.headers.get("Content-Type", ""),
                        "content_length": len(body),
                        "etag": response.headers.get("ETag"),
                        "last_modified": response.headers.get("Last-Modified"),
                        "redirects": history,
                        "content": content,
                    }
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            raise ValueError(f"远程读取失败：{type(exc).__name__}") from exc
        finally:
            await resolver.close()
    raise ValueError("远程配置读取失败")
