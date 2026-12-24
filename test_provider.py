"""Run once per provider. No requests to a live account."""

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import httpx
from websockets.asyncio.server import serve
from websockets.exceptions import InvalidStatus

import admin
import channel


class ProviderTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.name = os.getenv("FUTU_PROVIDER", "futu")
        self.domain = "moomoo.com" if self.name == "moomoo" else "futunn.com"
        self.base = "https://webapi." + self.domain
        self.broker = channel.BROKERS[self.name]
        self.assertEqual(self.broker.api, self.base)
        self.assertEqual(channel.PROVIDER, self.name)
        suffix = ".moomoo" if self.name == "moomoo" else ""
        self.assertEqual(self.broker.subscriptions.name, f"subscriptions{suffix}.json")
        self.assertEqual(self.broker.oauth.name, f"oauth{suffix}.json")
        self.path = Path(folder.name) / self.broker.oauth.name
        self.enterContext(patch.object(self.broker, "oauth", self.path))

    async def test_oauth_and_data_endpoints(self):
        urls = []

        def post(url, **kwargs):
            urls.append(url)
            self.assertFalse(kwargs["follow_redirects"])
            if url.endswith("/register"):
                body = {"client_id": "test-client"}
            else:
                self.assertEqual(kwargs["data"]["code"], "test-code")
                body = {
                    "refresh_token": "mock-refresh",
                    "scope": "quote:read trade:read",
                }
            return httpx.Response(200, json=body, request=httpx.Request("POST", url))

        def callback(_):
            url = urlsplit(urls[-1])
            self.assertEqual(
                url.scheme + "://" + url.netloc + url.path,
                self.base + "/oauth2/authorize/confirm",
            )
            params = parse_qs(url.query)
            self.assertEqual(params["scope"], ["quote:read trade:read"])
            return (
                params["redirect_uri"][0]
                + "?code=test-code&state="
                + params["state"][0]
            )

        with (
            patch("admin.httpx.post", post),
            patch("admin.getpass.getpass", callback),
            patch("builtins.print", urls.append),
        ):
            admin.login()
        self.assertEqual(urls[0], self.base + "/oauth2/register")
        self.assertEqual(urls[2], self.base + "/oauth2/token")
        self.assertEqual(channel.read_oauth(self.broker)["provider"], self.name)

        def upstream(req):
            self.assertEqual(str(req.url).split(req.url.path)[0], self.base)
            if req.url.path == "/oauth2/token":
                self.assertEqual(
                    parse_qs(req.content.decode())["refresh_token"], ["mock-refresh"]
                )
                return httpx.Response(
                    200, json={"access_token": "mock-access", "expires_in": 7200}
                )
            self.assertEqual(req.headers["authorization"], "Bearer mock-access")
            return httpx.Response(200, json={"s": "ok", "d": []})

        with patch("channel.httpx.AsyncClient", wraps=httpx.AsyncClient) as factory:
            api = channel.Futu(self.broker)
            self.assertEqual(factory.call_args.kwargs["base_url"], self.base)
            self.assertFalse(factory.call_args.kwargs["follow_redirects"])
        await api.client.aclose()
        async with httpx.AsyncClient(
            base_url=self.base, transport=httpx.MockTransport(upstream)
        ) as client:
            api.client = client
            self.assertEqual(await api.query("authorized_trd_accs", {}), [])
            for name in ("quote", "trade"):
                self.assertEqual(
                    self.broker.sockets[name], f"wss://webapi-{name}.{self.domain}/ws"
                )
                ch = channel.Channel(name, api, 5)
                with patch.object(ch, "send") as send:
                    for action in ("auth", "refresh"):
                        await ch.login(None, action)
                        self.assertEqual(
                            send.call_args.kwargs["data"]["authorization"],
                            "Bearer mock-access",
                        )

    async def test_fail_closed(self):
        api = channel.Futu(self.broker)
        self.addAsyncCleanup(api.client.aclose)
        other = "futu" if self.name == "moomoo" else "moomoo"
        with (
            patch.object(api.client, "post") as send,
            patch("admin.httpx.post") as register,
        ):
            for provider in [other, None] if self.name == "moomoo" else [other]:
                data = {"client_id": "wrong", "refresh_token": "wrong"}
                if provider:
                    data["provider"] = provider
                self.path.write_text(json.dumps(data))
                with self.assertRaises(channel.Failure):
                    await api.token()
                with self.assertRaises(ValueError):
                    admin.login()
            send.assert_not_called()
            register.assert_not_called()

    async def test_ws_redirect_refused(self):
        reached = asyncio.Event()

        async def target(ws):
            reached.set()

        async with serve(target, "127.0.0.1", 0) as dest:

            def redirect(conn, req):
                res = conn.respond(302, "redirect")
                res.headers["Location"] = (
                    f"ws://127.0.0.1:{dest.sockets[0].getsockname()[1]}/"
                )
                return res

            async with serve(
                target, "127.0.0.1", 0, process_request=redirect
            ) as source:
                with self.assertRaises(InvalidStatus):
                    async with channel.DirectConnection(
                        f"ws://127.0.0.1:{source.sockets[0].getsockname()[1]}/",
                        proxy=None,
                    ):
                        self.fail("redirect accepted")
                self.assertFalse(reached.is_set())

    def test_unknown_provider(self):
        p = subprocess.run(
            [sys.executable, "-c", "import channel"],
            capture_output=True,
            env=dict(os.environ, FUTU_PROVIDER="invalid"),
        )
        self.assertNotEqual(p.returncode, 0)
        self.assertIn(b"FUTU_PROVIDER", p.stderr)
