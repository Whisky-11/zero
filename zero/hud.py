from __future__ import annotations
import asyncio, json, threading
import socketserver
from websockets.asyncio.server import broadcast, serve
from . import hud_api
from .hud_api import HudApiHandler, allowed_origins, origin_allowed


def _request_header(ws, name: str):
    """Read a handshake header across websockets versions: the asyncio API
    (>=13) exposes ws.request.headers; the legacy API exposed ws.request_headers."""
    req = getattr(ws, "request", None)
    headers = getattr(req, "headers", None) or getattr(ws, "request_headers", None)
    return headers.get(name) if headers is not None else None


class Hud:
    def __init__(self, ws_port: int = 8765, http_port: int = 9911, demo: bool = False) -> None:
        self._ws_port = ws_port; self._http_port = http_port
        self._clients = set(); self._loop = None
        if demo:
            hud_api.VAULT_ENABLED = False   # never serve private memory in a demo

    async def _handler(self, ws):
        # Second line of defence (the first is `origins=` on serve): any web page
        # can open ws://localhost:8765, so refuse browser origins other than the
        # HUD's own before the client can receive a single broadcast (transcripts).
        if not origin_allowed(_request_header(ws, "Origin"), self._http_port):
            await ws.close(code=1008, reason="origin not allowed")
            return
        self._clients.add(ws)
        try:
            await ws.send(json.dumps({"status": "connected"}))
            async for _ in ws:
                pass
        finally:
            self._clients.discard(ws)

    async def _serve(self):
        # `origins` (websockets.asyncio.server.serve, websockets>=13) rejects the
        # handshake with HTTP 403 for any Origin not listed; None = no Origin header
        # (local non-browser clients).
        origins = [*allowed_origins(self._http_port), None]
        async with serve(self._handler, "localhost", self._ws_port, origins=origins):
            await asyncio.Future()

    def _serve_http(self, port):
        # HudApiHandler serves ui/ statically AND the read-only vault/connections API.
        socketserver.ThreadingTCPServer.allow_reuse_address = True
        httpd = socketserver.ThreadingTCPServer(("127.0.0.1", port), HudApiHandler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def start(self) -> None:
        self._loop = asyncio.new_event_loop()
        threading.Thread(target=lambda: (asyncio.set_event_loop(self._loop),
                                         self._loop.run_until_complete(self._serve())),
                         daemon=True).start()
        if self._http_port:
            self._serve_http(self._http_port)

    def push_state(self, state: dict) -> None:
        if self._loop and self._clients:
            msg = json.dumps(state)
            self._loop.call_soon_threadsafe(lambda: broadcast(self._clients, msg))
