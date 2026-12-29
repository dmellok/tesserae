"""Connection-time public address checks for strict Playwright contexts.

Each context gets a loopback-only SOCKS5 listener. Chromium and Playwright
keep the original URL, Host and TLS identity. Only the checked IP is dialled.
There is no UDP, BIND, direct fallback or operator-mode exception here.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import socket
import threading
from collections.abc import Iterator
from concurrent.futures import Future

from app import net_guard

_MAX_CONNECTIONS = 64


async def _destination(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> tuple[str, int]:
    version, count = await reader.readexactly(2)
    if version != 5 or 0 not in await reader.readexactly(count):
        raise ValueError("unsupported SOCKS greeting")
    writer.write(b"\x05\x00")
    await writer.drain()
    if await reader.readexactly(3) != b"\x05\x01\x00":
        raise ValueError("expected SOCKS5 CONNECT")
    kind = (await reader.readexactly(1))[0]
    if kind == 3:
        size = (await reader.readexactly(1))[0]
        host = (await reader.readexactly(size)).decode("ascii")
    elif kind in (1, 4):
        host = str(ipaddress.ip_address(await reader.readexactly(4 if kind == 1 else 16)))
    else:
        raise ValueError("unknown address type")
    port = int.from_bytes(await reader.readexactly(2), "big")
    if not host or not port:
        raise ValueError("empty destination")
    return host, port


async def _connect(host: str, port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    addresses = await asyncio.to_thread(net_guard.resolve_checked, host, port, allow_local=False)
    for address in addresses:
        try:
            async with asyncio.timeout(4):
                return await asyncio.open_connection(address, port, flags=socket.AI_NUMERICHOST)
        except OSError:
            continue
    raise OSError("no reachable public address")


async def _copy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    while data := await reader.read(65536):
        writer.write(data)
        await writer.drain()


async def _forward(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    async with asyncio.timeout(10):
        host, port = await _destination(reader, writer)
        upstream, remote = await _connect(host, port)
    try:
        writer.write(b"\x05\x00\x00\x01" + bytes(6))
        await writer.drain()
        transfers = [
            asyncio.create_task(_copy(reader, remote)),
            asyncio.create_task(_copy(upstream, writer)),
        ]
        try:
            await asyncio.wait(transfers, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in transfers:
                task.cancel()
            await asyncio.gather(*transfers, return_exceptions=True)
    finally:
        remote.close()


@contextlib.contextmanager
def public_proxy() -> Iterator[str]:
    """Run only for the lifetime of one synchronous browser context."""
    ready: Future[tuple[int, asyncio.AbstractEventLoop, asyncio.Event]] = Future()

    async def serve() -> None:
        active = 0

        async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            nonlocal active
            if active >= _MAX_CONNECTIONS:
                writer.close()
                return
            active += 1
            try:
                await _forward(reader, writer)
            except (OSError, ValueError, asyncio.IncompleteReadError):
                # Denied destinations and malformed handshakes close without a tunnel.
                pass
            finally:
                active -= 1
                writer.close()

        stop = asyncio.Event()
        async with await asyncio.start_server(handle, "127.0.0.1", 0) as server:
            ready.set_result((server.sockets[0].getsockname()[1], asyncio.get_running_loop(), stop))
            await stop.wait()

    def run() -> None:
        try:
            asyncio.run(serve())  # cancels remaining connections at context teardown
        except Exception as exc:
            if ready.done():
                raise
            ready.set_exception(exc)

    thread = threading.Thread(target=run, name="tesserae-render-network", daemon=True)
    thread.start()
    port, loop, stop = ready.result()
    try:
        yield f"socks5://127.0.0.1:{port}"
    finally:
        loop.call_soon_threadsafe(stop.set)
        thread.join(timeout=2)  # system DNS may still be returning
