import asyncio
import json
import logging
import os
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

import httpx
import uvicorn
from fastapi import FastAPI, Request, Security
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.security import HTTPBearer
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from starlette.routing import Route

from channel import BROKERS, PROVIDER, CONFIG, DATA, Channel, Failure, Futu

GUIDE = Path(__file__).with_name("SKILL.md").read_text()
URI = "skill://futu-service/futu-service/SKILL.md"
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("uvicorn.error")
VERSION = json.loads(Path(__file__).with_name("package.json").read_text())["version"]
server = Server("futu-service-mcp", version=VERSION)
manager = StreamableHTTPSessionManager(
    server, stateless=True, json_response=True, max_request_body_size=65536
)
Provider = Literal["futu", "moomoo"]
default_trade = os.getenv("TRADE_STREAM", "false")


class Session:
    def __init__(self, broker):
        self.api = Futu(broker)
        capacity = max(1, min(20000, int(os.getenv("BUFFER_EVENTS", "2000"))))
        self.channels = {
            name: Channel(name, self.api, capacity) for name in ("quote", "trade")
        }
        self.trade = (
            os.getenv(f"TRADE_STREAM_{broker.name.upper()}", default_trade).lower()
            == "true"
        )
        if not self.trade:
            self.channels["trade"].state = "disabled"


sessions = {name: Session(broker) for name, broker in BROKERS.items()}


class Empty(BaseModel):
    provider: Provider = Field(
        PROVIDER, description="服务商，账户和游标仅用于对应服务商"
    )
    model_config = ConfigDict(extra="forbid", strict=True)


class Account(Empty):
    account: str = Field(
        pattern=r"^[0-9]{1,30}$",
        description="账户列表中的 account_id_str，按字符串传入",
    )


Symbol = Annotated[str, Field(pattern=r"^[A-Z]{2,6}\.[A-Za-z0-9._-]{1,80}$")]


class Positions(Account):
    code: Symbol | None = Field(None, description="标的代码，留空返回全部")
    asset_category: str | None = Field(
        None, max_length=32, description="日本账户资产类别"
    )


class Funds(Account):
    currency: str = Field(pattern="^[A-Z]{3}$", description="资金展示币种")
    asset_category: str | None = Field(
        None, max_length=32, description="日本账户资产类别"
    )


class Page(Account):
    trd_market: str = Field(pattern="^[A-Z_]{1,20}$", description="交易市场，如 HK、US")
    page_flag: str | None = Field(
        None, max_length=4096, description="同账户同条件上一页返回的原始翻页标记"
    )
    page_size: int = Field(25, ge=1, le=100, description="每页记录数")


class History(Page):
    page_size: int = Field(25, ge=10, le=100, description="历史记录每页条数")
    code: Symbol | None = Field(None, description="可选标的代码")
    start: int | None = Field(None, ge=0, description="起始 Unix 微秒")
    end: int | None = Field(None, ge=0, description="结束 Unix 微秒")

    @model_validator(mode="after")
    def dates(self):
        if self.start is not None and self.end is not None and self.start > self.end:
            raise ValueError("start > end")
        return self


class Detail(Account):
    exchange: str = Field(pattern="^[A-Z0-9_]{1,32}$", description="订单返回的交易所")
    order_ids: list[Annotated[str, Field(min_length=1, max_length=100)]] = Field(
        min_length=1, max_length=50, description="同交易所订单编号列表"
    )


class Subscription(Empty):
    group: str = Field(
        pattern="^[A-Za-z0-9_-]{1,64}$", description="业务自选的稳定分组名，同名覆盖"
    )
    symbols: list[Symbol] = Field(
        max_length=400, description="完整标的清单，空数组删除本组"
    )
    types: list[Literal["quote", "ticker", "order_book", "kline"]] = Field(
        min_length=1, max_length=4, description="报价、逐笔、盘口或 K 线"
    )
    period: str = Field(
        "1m",
        pattern="^((1|3|5|10|15|30|60|120|180|240)m|1[DWMQY])$",
        description="K 线周期",
    )
    adjust: Literal["none", "forward"] = Field("none", description="K 线不复权或前复权")


class Read(Empty):
    channel: Literal["quote", "trade"] = Field(description="行情或交易事件通道")
    cursor: str | None = Field(
        None,
        pattern="^[a-f0-9]{16}:[0-9]{1,20}$",
        description="本通道上次返回的游标，省略从缓冲区最早处读",
    )
    limit: int = Field(20, ge=1, le=100, description="最多返回条数")
    wait: int = Field(0, ge=0, le=20, description="无新事件时最多等待秒数")


class Result(BaseModel):
    provider: Provider | None = None
    ok: bool
    data: dict | list | None = None
    error: str | None = None
    code: str | None = None
    retryable: bool = False
    hint: str | None = None


TOOLS = {
    "futu_accounts": (Empty, "列出已授权证券账户", "authorized_trd_accs"),
    "futu_positions": (Positions, "查询账户当前持仓", "positions"),
    "futu_funds": (Funds, "查询账户资金", "funds"),
    "futu_orders": (Page, "查询未完成及近期订单", "orders"),
    "futu_order_history": (History, "查询历史订单", "orders_history"),
    "futu_order_detail": (Detail, "按编号查询订单详情", "orders/detail"),
    "futu_fills": (Page, "查询当日成交", "order_fills"),
    "futu_fill_history": (History, "查询历史成交", "fills_history"),
    "futu_subscribe": (
        Subscription,
        "替换本组行情订阅，返回期望状态，需查看通道状态确认生效",
        None,
    ),
    "futu_status": (Empty, "查看通道状态、订阅分组和最新游标", None),
    "futu_events": (Read, "按游标读取短期缓冲中的服务商原始推送，gap 表示漏读", None),
    "futu_get_skill_guide": (Empty, "读取通道使用说明", None),
}
HINTS = dict(
    invalid="检查输入参数",
    rejected="核对服务商权限与请求条件",
    unavailable="稍后重试只读请求",
    reauthorize="检查 OAuth 凭据或重新授权",
    too_large="缩小查询或订阅范围",
    disabled="管理员需启用交易推送",
    internal="检查服务状态和存储",
)


async def dispatch(name, args):
    provider = None
    start = time.monotonic()
    try:
        if name not in TOOLS:
            raise Failure("invalid")
        model, _, route = TOOLS[name]
        obj = model.model_validate(args)
        provider = obj.provider
        session = sessions[provider]
        channels = session.channels
        if route:
            params = obj.model_dump(exclude_none=True, exclude={"provider"})
            account = params.pop("account", None)
            data = await session.api.query(
                f"{account}/{route}" if account else route, params
            )
        elif name == "futu_status":
            data = {k: v.status() for k, v in channels.items()}
        elif name == "futu_subscribe":
            entries = [
                (
                    kind,
                    symbol,
                    obj.period if kind == "kline" else "",
                    obj.adjust if kind == "kline" else "",
                )
                for symbol in obj.symbols
                for kind in obj.types
            ]
            data = channels["quote"].replace(obj.group, entries)
        elif name == "futu_events":
            if obj.channel == "trade" and not session.trade:
                raise Failure("disabled")
            data = await channels[obj.channel].read(obj.cursor, obj.limit, obj.wait)
        else:
            data = {"uri": URI, "text": GUIDE}
        result = Result(provider=provider, ok=True, data=data)
        if len(result.model_dump_json().encode()) > 200000:
            raise Failure("too_large")
        return result
    except Exception as exc:
        if isinstance(exc, Failure):
            kind, code = exc.kind, exc.code
        else:
            code = None
            kind = (
                "invalid"
                if isinstance(exc, ValidationError)
                else "unavailable"
                if isinstance(exc, httpx.HTTPError)
                else "internal"
            )
        return Result(
            provider=provider,
            ok=False,
            error=kind,
            code=code,
            retryable=kind == "unavailable",
            hint=HINTS[kind],
        )
    finally:
        log.info(
            "tool=%s ms=%d",
            name if name in TOOLS else "unknown",
            (time.monotonic() - start) * 1000,
        )


def description(name):
    return TOOLS[name][1] + f"。用法见 {URI} 或 futu_get_skill_guide({{}})"


@server.list_tools()
async def tools():
    return [
        types.Tool(
            name=n,
            description=description(n),
            inputSchema=m.model_json_schema(),
            outputSchema=Result.model_json_schema(),
            annotations=types.ToolAnnotations(
                readOnlyHint=n != "futu_subscribe",
                destructiveHint=False,
                idempotentHint=True,
                openWorldHint=True,
            ),
        )
        for n, (m, _, _) in TOOLS.items()
    ]


@server.call_tool(validate_input=False)
async def call(name, arguments):
    r = await dispatch(name, arguments)
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=r.model_dump_json())],
        structuredContent=r.model_dump(),
        isError=not r.ok,
    )


@server.list_resources()
async def resources():
    return [types.Resource(uri=URI, name="futu-service", mimeType="text/markdown")]


@server.read_resource()
async def resource(uri):
    if str(uri) != URI:
        raise ValueError("Unknown resource")
    return GUIDE


@asynccontextmanager
async def lifespan(app):
    tasks = [
        asyncio.create_task(c.run())
        for session in sessions.values()
        for k, c in session.channels.items()
        if k == "quote" or session.trade
    ]
    async with manager.run():
        try:
            yield
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await asyncio.gather(*(s.api.client.aclose() for s in sessions.values()))


app = FastAPI(
    title="Futu Service MCP", version=VERSION, lifespan=lifespan, redoc_url=None
)
hosts = set(os.getenv("ALLOWED_HOSTS", "localhost,127.0.0.1").split(","))
bearer = HTTPBearer(auto_error=False)


@app.exception_handler(RequestValidationError)
async def invalid(request, exc):
    result = Result(ok=False, error="invalid", hint=HINTS["invalid"])
    return JSONResponse(result.model_dump(), 422)


def secret():
    try:
        key = (
            (CONFIG / "gateway.env")
            .read_text()
            .strip()
            .removeprefix("futu-service.token=")
        )
        return key if len(key) >= 32 else None
    except OSError:
        return None


@app.middleware("http")
async def protect(request: Request, next_call):
    if (
        request.headers.get("host", "").split(":")[0].lower() not in hosts
        or request.url.hostname not in hosts
        or request.headers.get("origin")
        not in (None, str(request.base_url).rstrip("/"))
    ):
        return JSONResponse({"error": "forbidden"}, 403)
    if request.url.path not in (
        "/live",
        "/ready",
        "/docs",
        "/openapi.json",
        "/docs/oauth2-redirect",
    ):
        key = secret()
        if not key or not secrets.compare_digest(
            request.headers.get("authorization", "").encode(),
            ("Bearer " + key).encode(),
        ):
            return JSONResponse(
                {"error": "unauthorized"}, 401, headers={"WWW-Authenticate": "Bearer"}
            )
    return await next_call(request)


@app.get("/live", include_in_schema=False)
async def live():
    return {"live": True}


@app.get("/ready", include_in_schema=False)
async def ready(provider: Provider = PROVIDER):
    session = sessions[provider]
    try:
        ok = bool(secret() and os.access(DATA, os.W_OK))
        if ok:
            await session.api.token()
            ok = all(
                c.state in ("idle", "disabled", "connected")
                for c in session.channels.values()
            )
    except Exception:
        ok = False
    return JSONResponse({"provider": provider, "ready": ok}, 200 if ok else 503)


@app.get("/events/{channel}", include_in_schema=False)
async def stream(
    channel: Literal["quote", "trade"], request: Request, provider: Provider = PROVIDER
):
    session = sessions[provider]
    # Recheck gateway credential on every batch so rotation closes existing streams.
    if channel == "trade" and not session.trade:
        return JSONResponse({"error": "disabled"}, 409)
    cursor = request.headers.get("last-event-id")
    try:
        Read(channel=channel, cursor=cursor)
    except ValidationError:
        return JSONResponse({"error": "invalid"}, 400)
    auth = request.headers.get("authorization", "").encode()

    async def batches(position):
        while True:
            page = await session.channels[channel].read(position, 50, 12)
            page["provider"] = provider
            key = secret()
            if not key or not secrets.compare_digest(auth, ("Bearer " + key).encode()):
                return
            position = page["cursor"]
            payload = json.dumps(page, ensure_ascii=False, separators=(",", ":"))
            yield f"id: {position}\ndata: {payload}\n\n"

    return StreamingResponse(
        batches(cursor),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


class MCP:
    async def __call__(self, scope, receive, send):
        await manager.handle_request(scope, receive, send)


app.router.routes.append(Route("/mcp", MCP(), methods=["POST", "GET", "DELETE"]))


def mount(name, model):
    @app.post(
        "/api/tools/" + name,
        operation_id=name,
        summary=description(name),
        response_model=Result,
    )
    async def invoke(body: model, auth=Security(bearer)):
        return await dispatch(name, body.model_dump())


for key, (model, _, _) in TOOLS.items():
    mount(key, model)

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000, access_log=False, proxy_headers=False)
