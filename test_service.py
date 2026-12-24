import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from websockets.asyncio.server import serve

tmp = tempfile.TemporaryDirectory()
root = Path(tmp.name)
os.environ.update(
    CONFIG_DIR=tmp.name,
    DATA_DIR=tmp.name,
    TRADE_STREAM="false",
    ALLOWED_HOSTS="testserver",
)
import channel
import service

(root / "gateway.env").write_text("futu-service.token=" + "x" * 48)
broker = channel.BROKERS[channel.PROVIDER]
api = service.sessions[channel.PROVIDER].api
broker.oauth.write_text(
    json.dumps(
        {
            "client_id": "test",
            "refresh_token": "stub",
            **({"provider": "moomoo"} if channel.PROVIDER == "moomoo" else {}),
        }
    )
)


class Tests(unittest.IsolatedAsyncioTestCase):
    async def test_rest(self):
        calls = []

        def handle(req):
            if req.url.path == "/oauth2/token":
                return httpx.Response(
                    200, json={"access_token": "mock", "expires_in": 7200}
                )
            self.assertEqual(req.headers["authorization"], "Bearer mock")
            calls.append((req.method, req.url.path))
            return httpx.Response(200, json={"s": "ok", "d": {"ok": 1}})

        args = {"account": "123"}
        page = dict(args, trd_market="HK")
        requests = [
            {},
            args,
            dict(args, currency="HKD"),
            page,
            page,
            dict(args, exchange="HK", order_ids=["1"]),
            page,
            page,
        ]
        async with httpx.AsyncClient(
            base_url=broker.api, transport=httpx.MockTransport(handle)
        ) as c:
            with patch.object(api, "client", c):
                for key, params in zip(service.TOOLS, requests):
                    self.assertTrue((await service.dispatch(key, params)).ok)
                self.assertFalse(
                    (
                        await service.dispatch(
                            "futu_orders", dict(page, account="../x")
                        )
                    ).ok
                )
                self.assertFalse((await service.dispatch("futu_buy", {})).ok)
        self.assertEqual(len(calls), 8)
        self.assertEqual(
            [x for x in calls if x[0] == "POST"],
            [("POST", "/api/v1.0/accounts/123/orders/detail")],
        )
        api.until = 0

    async def test_concurrent_providers(self):
        from contextlib import ExitStack
        from unittest.mock import AsyncMock

        with ExitStack() as stack:
            clients = {}
            for name, session in service.sessions.items():
                clients[name] = stack.enter_context(
                    patch.object(session.api, "query", AsyncMock(return_value=[name]))
                )
            results = await asyncio.gather(
                *(
                    service.dispatch(
                        "futu_positions", {"provider": name, "account": "123"}
                    )
                    for name in clients
                )
            )
            for result, name in zip(results, clients):
                self.assertEqual(result.provider, name)
                self.assertEqual(result.data, [name])
                clients[name].assert_awaited_once_with("123/positions", {})
            invalid = await service.dispatch("futu_accounts", {"provider": "other"})
            self.assertEqual(invalid.error, "invalid")
            for client in clients.values():
                self.assertEqual(client.await_count, 1)

    async def test_buffer(self):
        ch = channel.Channel("trade", api, 2)
        cursor = ch.status()["cursor"]
        for i in range(3):
            await ch.emit({"event_id": i})
        page = await ch.read(cursor, 1, 0)
        self.assertTrue(page["gap"] and page["more"])
        self.assertEqual(
            (await ch.read(page["cursor"], 1, 0))["events"], [{"event_id": 2}]
        )
        self.assertTrue(
            (await channel.Channel("trade", api, 2).read(cursor, 1, 0))["gap"]
        )
        self.assertTrue(
            (await ch.read(None, 5, 0))["events"] == [{"event_id": 1}, {"event_id": 2}]
        )

    async def test_ws(self):
        class Fake:
            broker = channel.BROKERS[channel.PROVIDER]

            async def token(self):
                return "test"

        actions = []

        async def upstream(ws):
            async for raw in ws:
                msg = json.loads(raw)
                action = msg["action"]
                actions.append(action)
                if action == "auth":
                    self.assertEqual(
                        msg["data"],
                        dict(auth_type="oauth2", authorization="Bearer test"),
                    )
                    await ws.send(json.dumps(dict(session_id="1", id=msg["id"])))
                    if ws.request.path == "/trade":
                        await ws.send('{"event_type":"EVENT_FILL","event_id":"42"}')
                else:
                    self.assertEqual(msg["quote"], ["HK.00700"])
                    await ws.send(
                        json.dumps(
                            {"ret_code": 0, "data": {"id": msg["id"], "code": 0}}
                        )
                    )
                    if action == "subscribe":
                        await ws.send('{"type":"QUOTE","symbol":"HK.00700"}')
                        if actions.count("subscribe") == 1:
                            await ws.close()

        async with serve(upstream, "127.0.0.1", 0) as srv:
            base = "ws://127.0.0.1:" + str(srv.sockets[0].getsockname()[1])
            with patch.dict(
                broker.sockets, {"quote": base + "/quote", "trade": base + "/trade"}
            ):
                ch = channel.Channel("quote", Fake(), 50)
                tr = channel.Channel("trade", Fake(), 50)
                entry = [("quote", "HK.00700", "", "")]
                ch.replace("a", entry)
                ch.replace("b", entry)
                ch = channel.Channel("quote", Fake(), 50)
                tasks = [asyncio.create_task(x.run()) for x in (ch, tr)]
                try:
                    async with asyncio.timeout(7):
                        while ch.seq < 3 or tr.seq < 1:
                            await asyncio.sleep(0.05)
                        frames = (await ch.read(None, 10, 0))["events"]
                        self.assertIn("gap", frames[1])
                        self.assertEqual(
                            (await tr.read(None, 1, 0))["events"][0]["event_id"], "42"
                        )
                        ch.replace("a", [])
                        await asyncio.sleep(0.6)
                        self.assertNotIn("unsubscribe", actions)
                        ch.replace("b", [])
                        while ch.state != "idle":
                            await asyncio.sleep(0.05)
                        self.assertEqual(actions.count("unsubscribe"), 1)
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)

    def test_http(self):
        with TestClient(service.app) as c:
            headers = {"Authorization": "Bearer " + "x" * 48}
            self.assertEqual(c.get("/live").status_code, 200)
            self.assertEqual(c.post("/mcp").status_code, 401)
            self.assertEqual(c.get("/docs").status_code, 200)
            self.assertEqual(c.get("/live", headers={"Host": "other"}).status_code, 403)
            url = "/api/tools/futu_status"
            self.assertEqual(c.post(url, json={}).status_code, 401)
            self.assertTrue(c.post(url, headers=headers, json={}).json()["ok"])
            for name in service.sessions:
                self.assertEqual(
                    c.post(url, headers=headers, json={"provider": name}).json()[
                        "provider"
                    ],
                    name,
                )
            self.assertEqual(c.get("/ready?provider=other").status_code, 422)
            self.assertEqual(
                c.get("/events/quote?provider=other", headers=headers).status_code, 422
            )
            self.assertEqual(len(c.get("/openapi.json").json()["paths"]), 12)
            self.assertEqual(
                c.post(url, headers=headers, json={"extra": 1}).json()["error"],
                "invalid",
            )
            (root / "gateway.env").write_text("futu-service.token=" + "y" * 48)
            self.assertEqual(c.post(url, json={}, headers=headers).status_code, 401)
            (root / "gateway.env").write_text("futu-service.token=" + "x" * 48)


if __name__ == "__main__":
    unittest.main()
