"""Streaming HTTP + websocket reverse proxy (same code as the agent's appdock_agent/proxy.py)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable

import aiohttp
from aiohttp import web

_LOGGER = logging.getLogger(__name__)

# Headers that belong to one connection and must not be forwarded.
HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te",
    "trailer", "transfer-encoding", "upgrade", "host", "content-length",
}
WS_HANDSHAKE = {
    "sec-websocket-key", "sec-websocket-version", "sec-websocket-extensions",
    "sec-websocket-protocol", "sec-websocket-accept",
}
MAX_BUFFERED = 4 * 1024 * 1024


def forward_headers(headers, drop: Iterable[str] = ()) -> dict[str, str]:
    skip = HOP_BY_HOP | {d.lower() for d in drop}
    return {k: v for k, v in headers.items() if k.lower() not in skip}


def is_websocket(request: web.Request) -> bool:
    return (
        request.headers.get("Upgrade", "").lower() == "websocket"
        and "upgrade" in request.headers.get("Connection", "").lower()
    )


async def proxy_http(
    request: web.Request, session: aiohttp.ClientSession, url: str,
    headers: dict[str, str],
) -> web.StreamResponse:
    data = None
    if request.body_exists:
        data = request.content
        if request.content_length is not None:
            # Keep the length, so the body isn't sent chunked: some apps' web servers
            # (File editor's, for one) can't read chunked request bodies.
            headers = {**headers, "Content-Length": str(request.content_length)}
    async with session.request(
        request.method, url, params=request.query, headers=headers, data=data,
        allow_redirects=False,
    ) as upstream:
        # Sessions use auto_decompress=False, so Content-Encoding stays accurate.
        out_headers = forward_headers(upstream.headers)
        length = upstream.content_length
        streaming = (
            length is None or length > MAX_BUFFERED
            or upstream.headers.get("Content-Type", "").startswith("text/event-stream")
        )
        if not streaming:
            body = await upstream.read()
            return web.Response(status=upstream.status, headers=out_headers, body=body)
        response = web.StreamResponse(status=upstream.status, headers=out_headers)
        if length is not None:
            response.content_length = length
        await response.prepare(request)
        try:
            async for chunk in upstream.content.iter_any():
                await response.write(chunk)
        except (aiohttp.ClientError, ConnectionResetError) as err:
            _LOGGER.debug("Stream to %s ended: %s", url, err)
        await response.write_eof()
        return response


async def proxy_websocket(
    request: web.Request, session: aiohttp.ClientSession, url: str,
    headers: dict[str, str],
) -> web.WebSocketResponse:
    protocols = [p.strip() for p in request.headers.get("Sec-WebSocket-Protocol", "").split(",") if p.strip()]
    upstream_headers = {k: v for k, v in headers.items() if k.lower() not in WS_HANDSHAKE}
    async with session.ws_connect(
        url, headers=upstream_headers, protocols=protocols, autoping=False,
        params=request.query, max_msg_size=0,
    ) as upstream:
        client = web.WebSocketResponse(
            protocols=[upstream.protocol] if upstream.protocol else (), autoping=False,
            max_msg_size=0,
        )
        await client.prepare(request)
        await pump_websockets(client, upstream)
        return client


async def pump_websockets(a, b) -> None:
    """Copy frames both ways until either side closes."""

    async def copy(src, dst) -> None:
        async for msg in src:
            if msg.type == aiohttp.WSMsgType.TEXT:
                await dst.send_str(msg.data)
            elif msg.type == aiohttp.WSMsgType.BINARY:
                await dst.send_bytes(msg.data)
            elif msg.type == aiohttp.WSMsgType.PING:
                await dst.ping(msg.data)
            elif msg.type == aiohttp.WSMsgType.PONG:
                await dst.pong(msg.data)
            else:
                break
        if not dst.closed:
            await dst.close()

    tasks = [asyncio.ensure_future(copy(a, b)), asyncio.ensure_future(copy(b, a))]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
