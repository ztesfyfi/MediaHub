"""Fail-closed HTTP/HTTPS egress proxy for Provider Runner.

The Runner is attached only to an internal Docker network. This proxy is the
sole service on that network with a second, externally routed network.
"""
from __future__ import annotations

import asyncio
import ipaddress
import os
import socket
from urllib.parse import urlsplit

LISTEN_HOST = "0.0.0.0"
LISTEN_PORT = 3128
MAX_HEADER_BYTES = 16 * 1024
CONNECT_TIMEOUT = 8
IDLE_TIMEOUT = 60
MAX_CONNECTIONS = 64


def _normalise_host(host: str) -> str:
    value = host.rstrip(".").encode("idna").decode("ascii").lower()
    if not value or len(value) > 253 or any(not part for part in value.split(".")):
        raise ValueError("invalid hostname")
    try:
        ipaddress.ip_address(value.strip("[]"))
    except ValueError:
        return value
    raise ValueError("IP literal destinations are not allowed")


def _allowed_host(host: str, rules: list[str]) -> bool:
    for rule in rules:
        candidate = rule.strip().lower().rstrip(".")
        if not candidate:
            continue
        if candidate.startswith("*."):
            suffix = candidate[2:]
            if host.endswith("." + suffix) and host != suffix:
                return True
        elif host == candidate:
            return True
    return False


def _allowed_domains() -> list[str]:
    return [
        item.strip()
        for item in os.environ.get("PROVIDER_EGRESS_ALLOWED_DOMAINS", "").split(",")
        if item.strip()
    ]


def _validated_addresses(infos: list[tuple]) -> list[tuple]:
    """Validate every DNS answer and return unique, pinned socket addresses."""
    unique = {}
    for family, socktype, proto, _, sockaddr in infos:
        address = ipaddress.ip_address(sockaddr[0])
        if not address.is_global:
            raise PermissionError("destination resolved to a non-public IP")
        unique[(family, socktype, proto, sockaddr)] = (family, socktype, proto, sockaddr)
    return list(unique.values())


async def _connect_public(host: str, port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    loop = asyncio.get_running_loop()
    infos = await asyncio.wait_for(
        loop.getaddrinfo(host, port, type=socket.SOCK_STREAM),
        timeout=CONNECT_TIMEOUT,
    )
    if not infos:
        raise OSError("destination did not resolve")

    # Reject mixed public/private DNS answers and connect to the exact
    # validated sockaddr so the OS cannot perform a second lookup.
    addresses = _validated_addresses(infos)
    last_error: OSError | None = None
    for family, socktype, proto, sockaddr in addresses:
        sock = socket.socket(family, socktype, proto)
        sock.setblocking(False)
        try:
            await asyncio.wait_for(loop.sock_connect(sock, sockaddr), timeout=CONNECT_TIMEOUT)
            return await asyncio.open_connection(sock=sock)
        except OSError as exc:
            last_error = exc
            sock.close()
        except BaseException:
            sock.close()
            raise
    raise OSError("unable to connect to validated destination") from last_error


async def _reply(writer: asyncio.StreamWriter, status: int, reason: str) -> None:
    writer.write(
        (
            f"HTTP/1.1 {status} {reason}\r\n"
            "Connection: close\r\n"
            "Content-Length: 0\r\n\r\n"
        ).encode("ascii")
    )
    await writer.drain()


async def _pipe(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
) -> None:
    while chunk := await asyncio.wait_for(reader.read(65536), timeout=IDLE_TIMEOUT):
        writer.write(chunk)
        await writer.drain()


async def _tunnel(
    client_reader: asyncio.StreamReader,
    client_writer: asyncio.StreamWriter,
    remote_reader: asyncio.StreamReader,
    remote_writer: asyncio.StreamWriter,
) -> None:
    tasks = {
        asyncio.create_task(_pipe(client_reader, remote_writer)),
        asyncio.create_task(_pipe(remote_reader, client_writer)),
    }
    done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    for task in pending:
        task.cancel()
    await asyncio.gather(*done, *pending, return_exceptions=True)


async def _read_headers(reader: asyncio.StreamReader) -> tuple[bytes, list[bytes]]:
    block = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=10)
    if len(block) > MAX_HEADER_BYTES:
        raise ValueError("headers too large")
    lines = block[:-4].split(b"\r\n")
    if not lines or len(lines) > 65:
        raise ValueError("invalid headers")
    return lines[0], lines[1:]


async def _handle(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    rules: list[str],
) -> None:
    remote_writer: asyncio.StreamWriter | None = None
    try:
        request_line, headers = await _read_headers(reader)
        try:
            method, target, version = request_line.decode("ascii").split(" ", 2)
        except (UnicodeDecodeError, ValueError):
            await _reply(writer, 400, "Bad Request")
            return
        if (
            not method
            or not method.isascii()
            or not method.replace("-", "").isalnum()
            or version not in {"HTTP/1.0", "HTTP/1.1"}
        ):
            await _reply(writer, 400, "Bad Request")
            return

        if method.upper() == "CONNECT":
            try:
                parsed = urlsplit("//" + target)
                host = _normalise_host(parsed.hostname or "")
                port = parsed.port or 443
            except ValueError:
                await _reply(writer, 400, "Bad Request")
                return
            if (
                parsed.username is not None
                or parsed.password is not None
                or parsed.path
                or parsed.query
                or parsed.fragment
            ):
                await _reply(writer, 400, "Bad Request")
                return
            if port != 443 or not _allowed_host(host, rules):
                print(f"egress denied CONNECT host={host!r} port={port} allowlist={rules!r}", flush=True)
                await _reply(writer, 403, "Forbidden")
                return
            remote_reader, remote_writer = await _connect_public(host, port)
            writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await writer.drain()
            await _tunnel(reader, writer, remote_reader, remote_writer)
            return

        parsed = urlsplit(target)
        if parsed.scheme.lower() != "http" or not parsed.hostname:
            await _reply(writer, 403, "Forbidden")
            return
        host = _normalise_host(parsed.hostname)
        port = parsed.port or 80
        if port != 80 or parsed.username is not None or parsed.password is not None:
            await _reply(writer, 403, "Forbidden")
            return
        if not _allowed_host(host, rules):
            await _reply(writer, 403, "Forbidden")
            return

        host_header = None
        forwarded_headers = []
        for line in headers:
            name, separator, value = line.partition(b":")
            if (
                not separator
                or not name
                or not name.isascii()
                or not all(
                    48 <= byte <= 57
                    or 65 <= byte <= 90
                    or 97 <= byte <= 122
                    or byte == 45
                    for byte in name
                )
            ):
                await _reply(writer, 400, "Bad Request")
                return
            lower_name = name.lower()
            if lower_name == b"host":
                if host_header is not None:
                    await _reply(writer, 400, "Bad Request")
                    return
                host_header = value.strip().decode("latin-1").lower()
            if lower_name not in {b"proxy-authorization", b"proxy-connection", b"connection"}:
                forwarded_headers.append(line)
        expected_host = host if port == 80 else f"{host}:{port}"
        if host_header and host_header.rstrip(".") not in {expected_host, expected_host + ":80"}:
            await _reply(writer, 400, "Host mismatch")
            return
        if not host_header:
            forwarded_headers.append(f"Host: {expected_host}".encode("ascii"))
        forwarded_headers.append(b"Connection: close")

        remote_reader, remote_writer = await _connect_public(host, port)
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        remote_writer.write(
            f"{method} {path} {version}\r\n".encode("ascii")
            + b"\r\n".join(forwarded_headers)
            + b"\r\n\r\n"
        )
        await remote_writer.drain()
        await _tunnel(reader, writer, remote_reader, remote_writer)
    except PermissionError as exc:
        print(f"egress denied: {exc}", flush=True)
        await _reply(writer, 403, "Forbidden")
    except (ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
        await _reply(writer, 400, "Bad Request")
    except (OSError, asyncio.TimeoutError):
        await _reply(writer, 502, "Bad Gateway")
    finally:
        if remote_writer is not None:
            remote_writer.close()
            await remote_writer.wait_closed()
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass


async def main() -> None:
    rules = _allowed_domains()
    if not rules:
        print("Provider egress proxy started with an empty allowlist (all requests denied).")
    semaphore = asyncio.Semaphore(MAX_CONNECTIONS)

    async def client_connected(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        async with semaphore:
            await _handle(reader, writer, rules)

    server = await asyncio.start_server(
        client_connected,
        LISTEN_HOST,
        LISTEN_PORT,
        limit=MAX_HEADER_BYTES + 1,
    )
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
