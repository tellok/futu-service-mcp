"""One owner per provider and channel. No trading operations or business rules."""

import asyncio
import json
import os
import secrets
import tempfile
import time
from collections import deque
from pathlib import Path

import httpx
from websockets.asyncio.client import connect

CONFIG = Path(os.getenv("CONFIG_DIR", "/config"))
DATA = Path(os.getenv("DATA_DIR", "/data"))
# Legacy deployments may change the default. Callers can only select known providers.
PROVIDER = os.getenv("FUTU_PROVIDER", "futu").strip().lower()
DOMAINS = {"futu": "futunn.com", "moomoo": "moomoo.com"}
if PROVIDER not in DOMAINS:
    raise SystemExit("FUTU_PROVIDER must be futu or moomoo")


class Broker:
    def __init__(self, provider):
        self.name = provider
        domain = DOMAINS[provider]
        self.api = f"https://webapi.{domain}"
        self.sockets = {
            key: f"wss://webapi-{key}.{domain}/ws" for key in ("quote", "trade")
        }
        suffix = "" if provider == "futu" else ".moomoo"
        self.oauth = CONFIG / f"oauth{suffix}.json"
        self.subscriptions = DATA / f"subscriptions{suffix}.json"


BROKERS = {name: Broker(name) for name in DOMAINS}


def read_oauth(broker):
    auth = json.loads(broker.oauth.read_text())
    # Only legacy Futu files may omit the provider.
    if not isinstance(auth, dict) or auth.get("provider", "futu") != broker.name:
        raise ValueError("OAuth provider mismatch")
    return auth


class DirectConnection(connect):
    """Never authenticate a redirected WebSocket peer."""

    def process_redirect(self, exc):
        return exc


def save(path, doc):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(json.dumps(doc).encode())
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


class Failure(Exception):
    def __init__(self, kind, code=None):
        self.kind = kind
        self.code = str(code)[:48] if code is not None else None


class Futu:
    def __init__(self, broker):
        self.broker = broker
        self.client = httpx.AsyncClient(
            base_url=broker.api, timeout=12, trust_env=False, follow_redirects=False
        )
        self.lock = asyncio.Lock()
        self.until = 0
        self.key = None

    async def token(self):
        async with self.lock:
            if time.monotonic() < self.until:
                return self.key
            try:
                auth = read_oauth(self.broker)
                body = {k: auth[k] for k in ("client_id", "refresh_token")}
                resp = await self.client.post(
                    "/oauth2/token", data=dict(body, grant_type="refresh_token")
                )
                if resp.is_redirect:
                    raise Failure("rejected", resp.status_code)
                if resp.status_code >= 500:
                    raise Failure("unavailable")
                value = resp.json()
                if (
                    resp.is_error
                    or not value.get("access_token")
                    or ":write" in value.get("scope", "")
                ):
                    raise Failure("reauthorize")
                self.key = value["access_token"]
                self.until = time.monotonic() + max(0, int(value["expires_in"]) - 120)
                return self.key
            except (OSError, ValueError, KeyError, TypeError):
                raise Failure("reauthorize") from None

    async def query(self, route, params):
        # Only internal route constants and validated decimal IDs reach this method.
        r = await self.client.request(
            "POST" if route.endswith("/detail") else "GET",
            "/api/v1.0/accounts/" + route,
            headers={"Authorization": "Bearer " + await self.token()},
            **({"json": params} if route.endswith("/detail") else {"params": params}),
        )
        if r.status_code == 401:
            self.until = 0
            raise Failure("reauthorize")
        if r.status_code == 429 or r.status_code >= 500:
            raise Failure("unavailable", r.status_code)
        if not r.is_success:
            raise Failure("rejected", r.status_code)
        value = r.json()
        if value.get("s") != "ok" or "d" not in value:
            raise Failure("rejected", value.get("errcode", value.get("code")))
        return value["d"]


class Channel:
    def __init__(self, name, api, capacity):
        self.name, self.api = name, api
        self.path = api.broker.subscriptions
        self.groups = {}
        if name == "quote" and self.path.exists():
            self.groups = json.loads(self.path.read_text())
        self.changed = asyncio.Event()
        self.condition = asyncio.Condition()
        self.stream = secrets.token_hex(8)
        self.seq = self.size = 0
        self.capacity = capacity
        self.items = deque()
        self.state = "idle"
        self.problem = None

    def desired(self):
        return {tuple(item) for group in self.groups.values() for item in group}

    def replace(self, group, entries):
        groups = dict(self.groups)
        if entries:
            groups[group] = sorted(set(entries))
        else:
            groups.pop(group, None)
        if sum(map(len, groups.values())) > 400:
            raise Failure("too_large")
        if groups != self.groups or self.state == "rejected":
            save(self.path, groups)
            self.groups = groups
            self.state = "pending"
            self.changed.set()
        return {"state": self.state, "group": group, "requested": groups.get(group, [])}

    def status(self):
        return dict(
            state=self.state,
            problem=self.problem,
            groups=self.groups,
            cursor=f"{self.stream}:{self.seq}",
        )

    async def emit(self, frame):
        n = len(json.dumps(frame, ensure_ascii=False).encode())
        if n > 150000:
            frame, n = {"gap": "frame_too_large"}, 100
        async with self.condition:
            self.seq += 1
            self.items.append((self.seq, n, frame))
            self.size += n
            while len(self.items) > self.capacity or self.size > 4_000_000:
                self.size -= self.items.popleft()[1]
            self.condition.notify_all()

    async def read(self, cursor, limit, wait):
        async with self.condition:
            start = self.items[0][0] - 1 if self.items else self.seq
            gap = False
            if cursor:
                stream, offset = cursor.split(":")
                gap = stream != self.stream or not start <= int(offset) <= self.seq
                if not gap:
                    start = int(offset)
            if wait and start == self.seq and not gap:
                try:
                    await asyncio.wait_for(
                        self.condition.wait_for(lambda: self.seq > start), wait
                    )
                except TimeoutError:
                    pass
            frames, size = [], 0
            for seq, n, frame in self.items:
                if seq <= start:
                    continue
                if len(frames) >= limit or size + n > 180000:
                    break
                frames.append(frame)
                size += n
                start = seq
            return dict(
                events=frames,
                cursor=f"{self.stream}:{start}",
                gap=gap,
                state=self.state,
                more=start < self.seq,
            )

    async def receive(self, ws):
        msg = json.loads(await ws.recv())
        if "event_type" in msg or ("type" in msg and "ret_code" not in msg):
            await self.emit(msg)
            return None
        if msg.get("ret_code", 0) != 0 or msg.get("error"):
            raise Failure("rejected", msg.get("ret_code"))
        return msg

    async def send(self, ws, action, **body):
        rid = secrets.token_hex(8)
        await ws.send(json.dumps(dict(id=rid, action=action, **body)))
        async with asyncio.timeout(15):
            while True:
                msg = await self.receive(ws)
                if msg is None:
                    continue
                result = msg.get("data") or msg
                if result.get("id") not in (None, rid):
                    continue
                if result.get("code") or msg.get("skipped") or result.get("skipped"):
                    raise Failure("rejected", result.get("code") or "skipped")
                if action in ("auth", "refresh") and not result.get("session_id"):
                    raise Failure("rejected")
                if action in ("subscribe", "unsubscribe") and result.get("id") != rid:
                    raise Failure("rejected")
                return

    async def login(self, ws, action):
        await self.send(
            ws,
            action,
            data={
                "authorization": "Bearer " + await self.api.token(),
                **({"auth_type": "oauth2"} if action == "auth" else {}),
            },
        )
        return time.monotonic() + 290

    async def session(self, ws):
        refresh = await self.login(ws, "auth")
        active = set()
        while True:
            self.changed.clear()
            want = self.desired()
            for action, delta in (
                ("unsubscribe", active - want),
                ("subscribe", want - active),
            ):
                if delta:
                    body = {}
                    for kind, symbol, period, adjust in sorted(delta):
                        item = (
                            dict(symbol=symbol, period=period, adjust=adjust)
                            if kind == "kline"
                            else symbol
                        )
                        body.setdefault(kind, []).append(item)
                    await self.send(ws, action, **body)
            active = want
            if self.changed.is_set():
                continue
            if not want and self.name == "quote":
                return
            self.state, self.problem = "connected", None
            while not self.changed.is_set():
                if time.monotonic() >= refresh:
                    refresh = await self.login(ws, "refresh")
                try:
                    await asyncio.wait_for(self.receive(ws), 0.5)
                except TimeoutError:
                    pass

    async def run(self):
        delay = 1
        while True:
            if self.name == "quote" and not self.groups:
                self.state, self.problem = "idle", None
                self.changed.clear()
                await self.changed.wait()
            if self.name == "quote" and not self.groups:
                continue
            self.changed.clear()
            self.state = "connecting"
            try:
                await self.api.token()
                async with DirectConnection(
                    self.api.broker.sockets[self.name],
                    proxy=None,
                    open_timeout=12,
                    ping_interval=20,
                    ping_timeout=15,
                    close_timeout=3,
                ) as ws:
                    await self.session(ws)
                delay = 1
            except Exception as exc:
                if self.state == "connected":
                    delay = 1
                self.problem = exc.kind if isinstance(exc, Failure) else "unavailable"
                self.state = (
                    "rejected" if self.problem == "rejected" else "reconnecting"
                )
                await self.emit(
                    {
                        "gap": self.problem,
                        "code": exc.code if isinstance(exc, Failure) else None,
                    }
                )
                try:
                    await asyncio.wait_for(
                        self.changed.wait(), 60 if self.state == "rejected" else delay
                    )
                except TimeoutError:
                    pass
                delay = min(delay * 2, 60)
