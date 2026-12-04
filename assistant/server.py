"""FastAPI server: REST under /api, one WebSocket at /ws. See docs/api-contract.md.

Run with ``python -m assistant.server`` (or ``python -m assistant --web``).
Binds to 127.0.0.1 only.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

from fastapi import Depends, FastAPI, HTTPException, Request, UploadFile, WebSocket
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field
from starlette.websockets import WebSocketDisconnect

from assistant.config import ROOT, TUI_REFRESH_INTERVAL
from assistant.service import (
    BadRequestError, ConflictError, InvalidValueError, NotFoundError,
    ReZoneService, ServiceError, UnsupportedFileError, build_default_service,
)

logger = logging.getLogger(__name__)

HOST = "127.0.0.1"
DEFAULT_PORT = 8765
VITE_DEV_PORT = 5173
FRONTEND_DIST = ROOT / "frontend" / "dist"
ALLOWED_HOSTNAMES = {"localhost", "127.0.0.1"}
WS_QUEUE_SIZE = 256
STATE_COALESCE_SECS = 0.05


# ── Origin / Host guard ───────────────────────────────────────────────

def allowed_origins(port: int, extra_ports: tuple[int, ...] = (VITE_DEV_PORT,)) -> set[str]:
    return {
        f"http://{host}:{p}"
        for host in ALLOWED_HOSTNAMES
        for p in (port, *extra_ports)
    }


class LocalOnlyMiddleware:
    """Reject HTTP and WebSocket requests that look like they come from a web
    page other than ours.

    - If an Origin header is present it must be in the allowed set.
    - The Host hostname must be localhost or 127.0.0.1. A same-origin GET
      from a DNS-rebinding page carries no Origin header, but it does carry
      the attacker's hostname in Host.
    """

    def __init__(self, app, origins: set[str]) -> None:
        self.app = app
        self.origins = origins

    def _violation(self, headers: dict[bytes, bytes]) -> Optional[str]:
        origin = headers.get(b"origin")
        if origin is not None and origin.decode("latin-1").lower() not in self.origins:
            return "Origin not allowed"
        host = headers.get(b"host", b"").decode("latin-1").lower()
        hostname = host.rsplit(":", 1)[0] if ":" in host else host
        if hostname not in ALLOWED_HOSTNAMES:
            return "Host not allowed"
        return None

    async def __call__(self, scope, receive, send) -> None:
        kind = scope["type"]
        if kind in ("http", "websocket"):
            headers = {k.lower(): v for k, v in scope.get("headers", [])}
            reason = self._violation(headers)
            if reason:
                if kind == "websocket":
                    await receive()  # websocket.connect
                    await send({"type": "websocket.close", "code": 1008})
                else:
                    await JSONResponse({"detail": reason}, status_code=403)(
                        scope, receive, send)
                return
        await self.app(scope, receive, send)


# ── WebSocket hub ─────────────────────────────────────────────────────

class _Connection:
    def __init__(self, ws: WebSocket) -> None:
        self.ws = ws
        self.queue: asyncio.Queue[str] = asyncio.Queue(maxsize=WS_QUEUE_SIZE)
        self.overflow = False


class Hub:
    """Fans service events out to WebSocket clients.

    ``publish`` may be called from any thread. Everything else runs on the
    event loop.
    """

    def __init__(self, service: ReZoneService) -> None:
        self._service = service
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._conns: set[_Connection] = set()
        self._push_scheduled = False

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def publish(self, event: dict) -> None:
        """Thread-safe entry point, registered as the service listener."""
        loop = self._loop
        if loop is None:
            return
        try:
            loop.call_soon_threadsafe(self._dispatch, event)
        except RuntimeError:
            pass  # loop already closed (shutdown)

    # event-loop side

    def _dispatch(self, event: dict) -> None:
        if event.get("type") == "state_changed":
            self.request_state_push()
        else:
            self._broadcast(json.dumps(event))

    def request_state_push(self) -> None:
        """Coalesce bursts of changes (one per indexed chunk) into one push."""
        if self._push_scheduled or not self._conns or self._loop is None:
            return
        self._push_scheduled = True
        self._loop.call_later(STATE_COALESCE_SECS, self._push_state)

    def _push_state(self) -> None:
        self._push_scheduled = False
        self.push_state_now()

    def push_state_now(self) -> None:
        if self._conns:
            self._broadcast(self._state_message())

    def _state_message(self) -> str:
        return json.dumps({"type": "state", "data": self._service.get_state()})

    def _broadcast(self, text: str) -> None:
        for conn in list(self._conns):
            self._enqueue(conn, text)

    @staticmethod
    def _enqueue(conn: _Connection, text: str) -> None:
        try:
            conn.queue.put_nowait(text)
        except asyncio.QueueFull:
            conn.overflow = True  # slow client: its sender drops the connection

    async def serve(self, ws: WebSocket) -> None:
        await ws.accept()
        conn = _Connection(ws)
        self._enqueue(conn, self._state_message())  # first message: state
        self._conns.add(conn)
        sender = asyncio.create_task(self._sender(conn))
        try:
            while True:
                # Server-to-client only; read to notice the disconnect.
                await ws.receive_text()
        except WebSocketDisconnect:
            pass
        except Exception:
            logger.debug("websocket receive ended", exc_info=True)
        finally:
            self._conns.discard(conn)
            sender.cancel()

    async def _sender(self, conn: _Connection) -> None:
        try:
            while not conn.overflow:
                text = await conn.queue.get()
                await conn.ws.send_text(text)
            await conn.ws.close(code=1013)
        except asyncio.CancelledError:
            raise
        except Exception:
            self._conns.discard(conn)

    async def close_all(self) -> None:
        for conn in list(self._conns):
            try:
                await conn.ws.close(code=1001)
            except Exception:
                pass
        self._conns.clear()


# ── request models ────────────────────────────────────────────────────

class NameBody(BaseModel):
    name: str = Field(min_length=1, max_length=200)


class RecordingBody(BaseModel):
    on: bool


class ScopeBody(BaseModel):
    ids: Optional[list[str]] = None
    all: Optional[bool] = None


class ModelBody(BaseModel):
    name: str = Field(min_length=1, max_length=50)


class ApiSettingsBody(BaseModel):
    """PUT /api/model/api. No length or format constraints here on purpose:
    validation is done in assistant.settings, whose messages never contain
    the submitted value (pydantic's own errors can echo it in ``input``)."""
    endpoint: Optional[str] = None
    model: Optional[str] = None
    apiKey: Optional[str] = None
    clearKey: bool = False


class QuestionBody(BaseModel):
    text: str = Field(min_length=1, max_length=10000)


def _download_headers(filename: str) -> dict[str, str]:
    fallback = re.sub(r"[^A-Za-z0-9._ -]", "_", filename)
    return {
        "Content-Disposition":
            f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(filename)}"
    }


# ── app ───────────────────────────────────────────────────────────────

def create_app(service: Optional[ReZoneService] = None, *,
               port: int = DEFAULT_PORT,
               frontend_dist: Optional[Path] = None) -> FastAPI:
    """Build the app. ``service`` defaults to the real wiring (heavy imports)."""
    service = service or build_default_service()
    hub = Hub(service)
    dist = Path(frontend_dist) if frontend_dist is not None else FRONTEND_DIST

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        loop = asyncio.get_running_loop()
        hub.bind(loop)
        service.add_listener(hub.publish)

        async def start_service() -> None:
            try:
                await loop.run_in_executor(None, service.start)
            except Exception:
                logger.exception("service failed to start")
            hub.publish({"type": "state_changed"})

        start_task = asyncio.create_task(start_service())

        async def tick_loop() -> None:
            # Fixed cadence, so a push happens every TUI_REFRESH_INTERVAL
            # (0.5 s) while recording, answering or ingesting.
            due = loop.time() + TUI_REFRESH_INTERVAL
            while True:
                await asyncio.sleep(max(0.0, due - loop.time()))
                due = max(due + TUI_REFRESH_INTERVAL, loop.time())
                try:
                    if await loop.run_in_executor(None, service.tick):
                        hub.push_state_now()
                except Exception:
                    logger.exception("tick failed")

        ticker = asyncio.create_task(tick_loop())
        try:
            yield
        finally:
            ticker.cancel()
            await hub.close_all()
            try:  # a model load cannot be interrupted; give it a bounded wait
                await asyncio.wait_for(asyncio.shield(start_task), timeout=30)
            except Exception:
                pass
            await loop.run_in_executor(None, service.shutdown)
            service.remove_listener(hub.publish)

    app = FastAPI(title="ReZone", lifespan=lifespan)
    app.add_middleware(LocalOnlyMiddleware, origins=allowed_origins(port))
    app.state.service = service
    app.state.hub = hub

    # error mapping: always {detail: string}

    def _err(status: int):
        async def handler(_request: Request, exc: Exception) -> JSONResponse:
            return JSONResponse({"detail": str(exc)}, status_code=status)
        return handler

    app.add_exception_handler(NotFoundError, _err(404))
    app.add_exception_handler(ConflictError, _err(409))
    app.add_exception_handler(BadRequestError, _err(400))
    app.add_exception_handler(UnsupportedFileError, _err(415))
    app.add_exception_handler(InvalidValueError, _err(422))
    app.add_exception_handler(ServiceError, _err(500))

    @app.exception_handler(RequestValidationError)
    async def _validation(_request: Request, exc: RequestValidationError) -> JSONResponse:
        # Only loc and msg are used. Never e["input"] or e["ctx"]: they can hold
        # the submitted value, which may be the API key.
        parts = []
        for e in exc.errors():
            loc = ".".join(str(p) for p in e.get("loc", ()) if p != "body")
            parts.append(f"{loc}: {e.get('msg', 'invalid')}" if loc else e.get("msg", "invalid"))
        return JSONResponse({"detail": "; ".join(parts) or "Invalid request"}, status_code=422)

    def ready() -> ReZoneService:
        if service.start_error:
            raise HTTPException(503, f"Startup failed: {service.start_error}")
        if not service.ready:
            raise HTTPException(503, "Starting up: loading models.")
        return service

    svc = Depends(ready)

    # state

    @app.get("/api/state")
    def get_state() -> dict:
        return service.get_state()  # works while starting (reports it in warnings)

    # workspaces

    @app.post("/api/workspaces")
    def create_workspace(body: NameBody, s: ReZoneService = svc) -> dict:
        name = body.name.strip()
        if not name:
            raise HTTPException(422, "name: must not be blank")
        return s.create_workspace(name)

    @app.post("/api/workspaces/{ws_id}/activate")
    def activate_workspace(ws_id: str, s: ReZoneService = svc) -> dict:
        s.activate_workspace(ws_id)
        return s.get_state()

    @app.patch("/api/workspaces/{ws_id}")
    def rename_workspace(ws_id: str, body: NameBody, s: ReZoneService = svc) -> dict:
        name = body.name.strip()
        if not name:
            raise HTTPException(422, "name: must not be blank")
        return s.rename_workspace(ws_id, name)

    @app.delete("/api/workspaces/{ws_id}")
    def delete_workspace(ws_id: str, s: ReZoneService = svc) -> dict:
        s.delete_workspace(ws_id)
        return s.get_state()

    @app.get("/api/workspaces/{ws_id}/transcript")
    def get_transcript(ws_id: str, s: ReZoneService = svc) -> list[dict]:
        return s.get_transcript(ws_id)

    @app.get("/api/workspaces/{ws_id}/export")
    def export_workspace(ws_id: str, s: ReZoneService = svc) -> Response:
        filename, text = s.export_markdown(ws_id)
        return Response(
            content=text,
            media_type="text/markdown; charset=utf-8",
            headers=_download_headers(filename),
        )

    @app.post("/api/workspaces/{ws_id}/upload")
    def upload(ws_id: str, file: UploadFile, s: ReZoneService = svc) -> dict:
        stored = s.upload_file(ws_id, file.filename, file.file)
        return {"file": stored}

    # recording, scope, model

    @app.put("/api/recording")
    def put_recording(body: RecordingBody, s: ReZoneService = svc) -> dict:
        s.set_recording(body.on)
        return s.get_state()

    @app.put("/api/scope")
    def put_scope(body: ScopeBody, s: ReZoneService = svc) -> dict:
        if body.all:
            s.set_scope(all_=True)
        elif body.ids is not None:
            s.set_scope(ids=body.ids)
        else:
            raise HTTPException(422, "Send {ids: string[]} or {all: true}")
        return s.get_state()

    @app.put("/api/model")
    def put_model(body: ModelBody, s: ReZoneService = svc) -> dict:
        s.set_model(body.name)
        return s.get_state()

    @app.post("/api/model/refresh")
    def refresh_model(s: ReZoneService = svc) -> dict:
        s.refresh_model()   # sync endpoint: runs in the threadpool, may take ~8 s
        return s.get_state()

    @app.put("/api/model/api")
    def put_model_api(body: ApiSettingsBody, s: ReZoneService = svc) -> dict:
        s.save_api_settings(
            endpoint=body.endpoint,
            model=body.model,
            api_key=body.apiKey,
            clear_key=body.clearKey,
        )
        return s.get_state()

    # questions

    @app.post("/api/questions")
    def post_question(body: QuestionBody, s: ReZoneService = svc) -> dict:
        text = body.text.strip()
        if not text:
            raise HTTPException(422, "text: must not be blank")
        return {"id": s.ask(text)}

    @app.post("/api/cancel")
    def post_cancel(s: ReZoneService = svc) -> dict:
        s.cancel()
        return s.get_state()

    # websocket

    @app.websocket("/ws")
    async def websocket_endpoint(ws: WebSocket) -> None:
        await hub.serve(ws)

    # static frontend (production), registered last so it never shadows /api

    index_file = dist / "index.html"
    if index_file.is_file():
        dist_root = dist.resolve()

        @app.get("/{path:path}", include_in_schema=False)
        def frontend(path: str) -> Response:
            if path == "api" or path.startswith("api/") or path == "ws":
                raise HTTPException(404, "Not Found")
            if path:
                try:
                    candidate = (dist_root / path).resolve()
                    if candidate.is_file() and candidate.is_relative_to(dist_root):
                        return FileResponse(candidate)
                except (OSError, ValueError):
                    pass  # odd path (e.g. NUL byte): fall through to the SPA
            return FileResponse(index_file)

    return app


# ── entry point ───────────────────────────────────────────────────────

def main(argv: Optional[list[str]] = None, port: Optional[int] = None) -> None:
    if port is None:
        parser = argparse.ArgumentParser(description="ReZone web server (127.0.0.1 only)")
        parser.add_argument("--port", type=int, default=DEFAULT_PORT)
        port = parser.parse_args(argv).port

    import uvicorn

    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    app = create_app(port=port)
    print(f"ReZone listening on http://{HOST}:{port}")
    uvicorn.run(app, host=HOST, port=port, log_level="info")


if __name__ == "__main__":
    main()
