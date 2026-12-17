"""App web UIs get request bodies with their length, not chunked."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import aiohttp
import pytest
from aiohttp import web

from appdock_agent import proxy as agent_proxy

# The integration has its own copy of the proxy; load it without Home Assistant.
_spec = importlib.util.spec_from_file_location(
    "integration_proxy",
    Path(__file__).parents[2] / "custom_components" / "appdock" / "proxy.py")
integration_proxy = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(integration_proxy)


@pytest.mark.parametrize("proxy", [agent_proxy, integration_proxy], ids=["agent", "integration"])
async def test_post_body_keeps_its_length(aiohttp_client, aiohttp_server, proxy):
    seen = {}

    async def upstream_handler(request: web.Request) -> web.Response:
        seen["length"] = request.headers.get("Content-Length")
        seen["chunked"] = request.headers.get("Transfer-Encoding")
        seen["body"] = await request.read()
        return web.json_response({"ok": True})

    upstream_app = web.Application()
    upstream_app.router.add_post("/api/save", upstream_handler)
    upstream = await aiohttp_server(upstream_app)

    async def front(request: web.Request) -> web.StreamResponse:
        async with aiohttp.ClientSession(auto_decompress=False) as session:
            return await proxy.proxy_http(
                request, session, str(upstream.make_url("/api/save")),
                proxy.forward_headers(request.headers))

    front_app = web.Application()
    front_app.router.add_post("/api/save", front)
    client = await aiohttp_client(front_app)

    body = b"filename=heater.yaml&text=" + b"x" * 5000
    resp = await client.post("/api/save", data=body,
                             headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert resp.status == 200
    assert seen == {"length": str(len(body)), "chunked": None, "body": body}


def test_both_copies_are_the_same():
    agent = Path(agent_proxy.__file__).read_text().split('"""', 2)[2]
    integration = Path(integration_proxy.__file__).read_text().split('"""', 2)[2]
    assert agent == integration
