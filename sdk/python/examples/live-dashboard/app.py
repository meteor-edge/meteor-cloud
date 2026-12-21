"""Live dashboard inside your own application.

A FastAPI service that uses the MeteorCloud SDK the way a real app would: it
publishes readings (a built-in demo publisher), then reads them back to show
live charts and a CSV export on its own web page. The browser never sees the
MeteorCloud token; it only talks to this service.

    GET /                  the dashboard page
    GET /api/config        stream and the numeric fields of its latest message
    GET /api/history       one field, bucketed, to draw a chart (SDK aggregate)
    GET /api/live          Server-Sent Events: every new message (SDK subscribe)
    GET /api/export.csv    raw messages of a time range as CSV (SDK query, page by page)
    GET /healthz           liveness for the device agent's health check

MeteorCloud provides METEORCLOUD_ENDPOINT and the token file when it deploys
the container; on a laptop set them yourself (see README.md).
"""

from __future__ import annotations

import asyncio
import base64
import csv
import io
import json
import logging
import math
import os
import random
import re
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response, StreamingResponse

from meteorcloud import Message, MeteorCloudError
from meteorcloud.aio import AsyncMeteorClient

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("live-dashboard")
logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per SDK request otherwise

STREAM = os.environ.get("DASHBOARD_STREAM", "demo.metrics")
DEMO_PUBLISH = os.environ.get("DEMO_PUBLISH", "true").lower() in ("1", "true", "yes")
DEMO_INTERVAL = float(os.environ.get("DEMO_INTERVAL_SECONDS", "2"))
DEMO_BACKFILL_MINUTES = int(os.environ.get("DEMO_BACKFILL_MINUTES", "60"))
PASSWORD = os.environ.get("DASHBOARD_PASSWORD", "")
MAX_EXPORT_MINUTES = 7 * 24 * 60
MAX_EXPORT_ROWS = 200_000
STATIC = Path(__file__).parent / "static"
FIELD = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def bucket_for(minutes: int) -> str:
    """A bucket width that gives a chart 60 to 360 points."""
    if minutes <= 60:
        return "30s"
    if minutes <= 6 * 60:
        return "1m"
    if minutes <= 24 * 60:
        return "5m"
    return "1h"


def is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def numeric_fields(data: dict[str, Any]) -> list[str]:
    """Top-level numbers of a payload that can be charted (booleans and odd key names are not)."""
    return [k for k, v in data.items() if is_number(v) and FIELD.fullmatch(k)]


class LiveHub:
    """One SDK subscription shared by every open page.

    Each browser gets its own queue; a page that cannot keep up loses old
    messages instead of slowing the others down.
    """

    def __init__(self, client: AsyncMeteorClient, stream: str) -> None:
        self.client = client
        self.stream = stream
        self.listeners: set[asyncio.Queue[dict[str, Any]]] = set()

    def listen(self) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=200)
        self.listeners.add(queue)
        return queue

    def leave(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        self.listeners.discard(queue)

    def broadcast(self, message: dict[str, Any]) -> None:
        for queue in list(self.listeners):
            if queue.full():
                with suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
            queue.put_nowait(message)

    async def run(self) -> None:
        while True:
            try:
                async with await self.client.telemetry.subscribe(self.stream) as sub:
                    log.info("live subscription to %s started", self.stream)
                    async for event in sub:
                        self.broadcast({"t": event.time.isoformat(), "device_id": event.device_id, "data": event.data})
            except asyncio.CancelledError:
                raise
            except MeteorCloudError as error:
                log.warning("live subscription failed (%s); retrying in 5 s", error)
                await asyncio.sleep(5)


def demo_reading(at: datetime) -> dict[str, float]:
    """A plausible room reading at time ``at``: slow waves plus a little noise."""
    t = at.timestamp()
    return {
        "temperature": round(21 + 2 * math.sin(t / 900) + random.uniform(-0.2, 0.2), 2),
        "humidity": round(45 + 5 * math.cos(t / 1400) + random.uniform(-0.8, 0.8), 1),
        "power": round(800 + 300 * math.sin(t / 500) + random.uniform(-40, 40)),
    }


async def demo_backfill(client: AsyncMeteorClient, stream: str, minutes: int) -> None:
    """Fill an empty stream with the last ``minutes`` of readings, so the charts start full."""
    now = datetime.now(UTC)
    page = await client.telemetry.query(stream, start=now - timedelta(minutes=minutes), limit=1)
    if page.events or minutes <= 0:
        return
    messages = [
        Message(data=demo_reading(now - timedelta(seconds=15 * i)), time=now - timedelta(seconds=15 * i))
        for i in range(minutes * 4, 0, -1)
    ]
    for chunk in range(0, len(messages), 100):
        await client.telemetry.publish_many(stream, messages[chunk : chunk + 100])
    log.info("demo: backfilled %d readings over %d minutes", len(messages), minutes)


async def demo_publisher(client: AsyncMeteorClient, stream: str, interval: float) -> None:
    """Publish a reading every few seconds, so the page has something to show."""
    try:
        await demo_backfill(client, stream, DEMO_BACKFILL_MINUTES)
    except MeteorCloudError as error:
        log.warning("demo backfill failed: %s", error)
    while True:
        try:
            await client.telemetry.publish(stream, demo_reading(datetime.now(UTC)))
        except MeteorCloudError as error:
            log.warning("demo publish failed: %s", error)
        await asyncio.sleep(interval)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    client = getattr(app.state, "client", None) or AsyncMeteorClient.from_env()
    app.state.client = client
    app.state.hub = LiveHub(client, STREAM)
    if not PASSWORD:
        log.warning("DASHBOARD_PASSWORD is not set: anyone who reaches this port sees and exports the data")
    tasks = [asyncio.create_task(app.state.hub.run())]
    if DEMO_PUBLISH:
        tasks.append(asyncio.create_task(demo_publisher(client, STREAM, DEMO_INTERVAL)))
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        for task in tasks:
            with suppress(asyncio.CancelledError):
                await task
        await client.close()


app = FastAPI(title="MeteorCloud live dashboard example", lifespan=lifespan)


@app.middleware("http")
async def require_password(request: Request, call_next: Any) -> Response:
    """HTTP Basic auth with DASHBOARD_PASSWORD (any user name); /healthz stays open for the agent.

    A real app puts its own login here and decides which data each of its users may see.
    """
    if PASSWORD and request.url.path != "/healthz":
        supplied = ""
        header = request.headers.get("authorization", "")
        if header.lower().startswith("basic "):
            with suppress(ValueError, UnicodeDecodeError):
                supplied = base64.b64decode(header[6:]).decode().partition(":")[2]
        if not secrets.compare_digest(supplied.encode(), PASSWORD.encode()):
            return Response(status_code=401, headers={"WWW-Authenticate": 'Basic realm="dashboard"'})
    return await call_next(request)


def _client(request: Request) -> AsyncMeteorClient:
    return request.app.state.client


def _platform_error(error: MeteorCloudError) -> HTTPException:
    return HTTPException(status_code=502, detail=f"MeteorCloud: {error}")


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")


@app.get("/api/config")
async def config(request: Request) -> dict[str, Any]:
    try:
        page = await _client(request).telemetry.query(STREAM, order="desc", limit=1)
    except MeteorCloudError as error:
        raise _platform_error(error) from error
    latest = page.events[0].data if page.events else {}
    return {"stream": STREAM, "fields": numeric_fields(latest)}


@app.get("/api/history")
async def history(
    request: Request,
    field: str = Query(pattern=FIELD.pattern),
    minutes: int = Query(60, ge=5, le=MAX_EXPORT_MINUTES),
) -> dict[str, Any]:
    start = datetime.now(UTC) - timedelta(minutes=minutes)
    bucket = bucket_for(minutes)
    try:
        buckets = await _client(request).telemetry.aggregate(STREAM, field, function="avg", bucket=bucket, start=start)
    except MeteorCloudError as error:
        raise _platform_error(error) from error
    return {
        "field": field,
        "bucket": bucket,
        "points": [{"t": b.start.isoformat(), "v": b.value} for b in buckets if b.value is not None],
    }


@app.get("/api/live")
async def live(request: Request) -> StreamingResponse:
    hub: LiveHub = request.app.state.hub
    queue = hub.listen()

    async def events() -> AsyncIterator[str]:
        try:
            yield ": connected\n\n"
            while True:
                try:
                    message = await asyncio.wait_for(queue.get(), timeout=15)
                except TimeoutError:
                    yield ": keep-alive\n\n"  # keeps proxies from closing an idle stream
                    continue
                yield f"data: {json.dumps(message)}\n\n"
        finally:
            hub.leave(queue)

    return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-store"})


@app.get("/api/export.csv")
async def export_csv(
    request: Request,
    minutes: int = Query(60, ge=1, le=MAX_EXPORT_MINUTES),
    fields: str = Query("", max_length=1100),
) -> StreamingResponse:
    """Raw messages, oldest first: time, device_id, then the chosen fields (all numbers when empty).

    Only numbers are written, so a device can't put a spreadsheet formula in a cell.
    Past MAX_EXPORT_ROWS the file ends with a line that says it was cut.
    """
    client = _client(request)
    end = datetime.now(UTC)
    start = end - timedelta(minutes=minutes)
    columns = list(dict.fromkeys(f for f in fields.split(",") if f))
    if len(columns) > 16 or not all(FIELD.fullmatch(c) for c in columns):
        raise HTTPException(status_code=422, detail="fields: at most 16 names of A-Z a-z 0-9 _ -")
    if not columns:
        columns = (await config(request))["fields"]
    # The first page is read before the response starts, so a refusal is a 502 with a reason.
    try:
        first = await client.telemetry.query(STREAM, start=start, end=end, limit=1000)
    except MeteorCloudError as error:
        raise _platform_error(error) from error

    async def events() -> AsyncIterator[Any]:
        page = first
        while True:
            for event in page.events:
                yield event
            if not page.next_cursor:
                return
            page = await client.telemetry.query(STREAM, start=start, end=end, limit=1000, cursor=page.next_cursor)

    async def rows() -> AsyncIterator[str]:
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator="\n")
        writer.writerow(["time", "device_id", *columns])
        written = 0
        try:
            async for event in events():
                if written == MAX_EXPORT_ROWS:
                    buffer.write(f"# cut at {MAX_EXPORT_ROWS} rows: pick a shorter range for the rest\n")
                    break
                values = (event.data.get(c) for c in columns)
                writer.writerow(
                    [event.time.isoformat(), event.device_id or "", *(v if is_number(v) else "" for v in values)]
                )
                written += 1
                if buffer.tell() > 64 * 1024:
                    yield buffer.getvalue()
                    buffer.seek(0)
                    buffer.truncate()
        except MeteorCloudError as error:
            log.warning("export stopped: %s", error)
            buffer.write(f"# export stopped: {error}\n")
        yield buffer.getvalue()

    name = f"{STREAM}-{end.strftime('%Y%m%dT%H%MZ')}-{minutes}m.csv"
    return StreamingResponse(
        rows(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"},
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8080")))
