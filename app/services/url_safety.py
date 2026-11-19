import ipaddress
from urllib.parse import urlsplit, urlunsplit


class UnsafeSourceUrl(ValueError):
    """Raised when a source URL is clearly unsafe or malformed."""


def validate_source_url(value: str) -> str:
    """Perform conservative lexical validation before storing a source URL.

    This is not the outbound SSRF boundary. A future probe/collector must resolve
    DNS itself, reject every non-public result, pin the selected IP for the
    connection, and re-check every redirect target.
    """
    candidate = value.strip()
    try:
        parsed = urlsplit(candidate)
        scheme = parsed.scheme.lower()
        host = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise UnsafeSourceUrl("URL 格式无效") from exc

    if scheme not in {"http", "https"}:
        raise UnsafeSourceUrl("只允许 http 或 https 地址")
    if not host:
        raise UnsafeSourceUrl("URL 缺少主机名")
    if parsed.username is not None or parsed.password is not None:
        raise UnsafeSourceUrl("URL 不允许包含用户名或密码")
    if parsed.fragment:
        raise UnsafeSourceUrl("URL 不允许包含 fragment")
    if port is not None and not (1 <= port <= 65535):
        raise UnsafeSourceUrl("URL 端口无效")

    normalized_host = host.rstrip(".").lower()
    if normalized_host in {"localhost", "localhost.localdomain"}:
        raise UnsafeSourceUrl("不允许 localhost 地址")
    if normalized_host.endswith((".localhost", ".local", ".internal", ".lan")):
        raise UnsafeSourceUrl("不允许本地域名")

    try:
        address = ipaddress.ip_address(normalized_host)
    except ValueError:
        address = None

    if address is not None and (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
    ):
        raise UnsafeSourceUrl("不允许私有、回环、链路本地或保留 IP 地址")

    netloc = normalized_host
    if port is not None:
        netloc = f"{netloc}:{port}"
    return urlunsplit((scheme, netloc, parsed.path or "/", parsed.query, ""))
