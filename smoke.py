"""Exercise the public MCP and SSE protocols against an isolated instance."""

import asyncio
import json
import os
import secrets
import socket
import tempfile
from pathlib import Path

import httpx
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


async def check(base_url, token):
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(headers=headers, trust_env=False) as client:
        async with (
            streamable_http_client(base_url + "/mcp", http_client=client) as (
                read,
                write,
                _,
            ),
            ClientSession(read, write) as session,
        ):
            init = await session.initialize()
            manifest = Path(__file__).with_name("package.json")
            assert (
                init.serverInfo.version == json.loads(manifest.read_text())["version"]
            )
            names = {tool.name for tool in (await session.list_tools()).tools}
            assert len(names) == 12
            for name in ("futu_status", "futu_get_skill_guide"):
                result = await session.call_tool(name, {})
                assert not result.isError and result.structuredContent["ok"]
            symbols = {"futu": "HK.00700", "moomoo": "US.AAPL"}
            for provider, symbol in symbols.items():
                result = await session.call_tool(
                    "futu_subscribe",
                    dict(
                        provider=provider,
                        group="smoke",
                        symbols=[symbol],
                        types=["quote"],
                    ),
                )
                assert (
                    not result.isError
                    and result.structuredContent["provider"] == provider
                )
            cursors = set()
            for provider, symbol in symbols.items():
                result = await session.call_tool("futu_status", {"provider": provider})
                quote = result.structuredContent["data"]["quote"]
                assert quote["groups"]["smoke"][0][1] == symbol
                cursors.add(quote["cursor"].split(":")[0])
            assert len(cursors) == 2
        for provider in symbols:
            async with client.stream(
                "GET", base_url + "/events/quote", params={"provider": provider}
            ) as response:
                response.raise_for_status()
                lines = response.aiter_lines()
                assert (await anext(lines)).startswith("id: ")
                batch = json.loads((await anext(lines)).removeprefix("data: "))
                assert batch["provider"] == provider
                assert batch["events"][0]["gap"] == "reauthorize"


async def main():
    with tempfile.TemporaryDirectory() as directory, socket.socket() as sock:
        os.environ.update(
            CONFIG_DIR=directory,
            DATA_DIR=directory,
            TRADE_STREAM="false",
            ALLOWED_HOSTS="127.0.0.1",
        )
        token = secrets.token_urlsafe(48)
        Path(directory, "gateway.env").write_text(f"futu-service.token={token}\n")
        sock.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config("service:app", log_level="warning"))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            while not server.started:
                if task.done():
                    await task
                    raise RuntimeError("Server stopped during startup")
                await asyncio.sleep(0.02)
            await check(url, token)
        finally:
            server.should_exit = True
            await task
    print("MCP and SSE OK")


if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(main(), timeout=30))
