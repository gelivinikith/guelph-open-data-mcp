"""Public HTTP deployment.

  /            "Ask Guelph Data" chat page for the public
  /api/chat    chat backend (Claude + this server's tools, run in-process)
  /mcp         MCP endpoint for AI apps; private when MCP_TOKEN is set
  /about       what this is, data licences
  /healthz     health check

Run with:  guelph-open-data-mcp-http   (reads PORT, default 8080)

Settings (environment variables):
  ANTHROPIC_API_KEY      enables the chat
  CHAT_MODEL             default claude-haiku-5-5
  CHAT_VISITOR_LIMIT     questions per visitor per window (default 20)
  CHAT_VISITOR_HOURS     length of the visitor window in hours (default 24, so 20 a day)
  CHAT_SERVICE_LIMIT     questions for the whole service per window (default 100)
  CHAT_SERVICE_HOURS     length of the service window in hours (default 1, so 100 an hour)
  MCP_TOKEN              if set, /mcp requires "Authorization: Bearer <token>"
  RATE_LIMIT_PER_MINUTE  /mcp requests per visitor per minute (default 60)
  GUELPH_POLICE_DATA     police data file (.parquet or .csv)
"""

from __future__ import annotations

import hmac
import logging
import os
import sys
import time
from collections import defaultdict, deque
from importlib.resources import files

from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response

from . import __version__
from .chat import ChatError, ChatService
from .server import build_server

RATE_LIMIT = int(os.environ.get("RATE_LIMIT_PER_MINUTE", "60"))
CHAT_VISITOR_LIMIT = int(os.environ.get("CHAT_VISITOR_LIMIT", "20"))
CHAT_VISITOR_HOURS = float(os.environ.get("CHAT_VISITOR_HOURS", "24"))
CHAT_SERVICE_LIMIT = int(os.environ.get("CHAT_SERVICE_LIMIT", "100"))
CHAT_SERVICE_HOURS = float(os.environ.get("CHAT_SERVICE_HOURS", "1"))


def period(hours: float) -> str:
    if hours == 24:
        return "day"
    if hours == 1:
        return "hour"
    return f"{hours:g} hours"

ABOUT = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>About Ask Guelph Data</title>
<style>body{{font:16px/1.6 system-ui,sans-serif;max-width:44rem;margin:3rem auto;padding:0 1rem;color:#1f2328}}
code{{background:#f3f4f6;padding:.1rem .3rem;border-radius:4px}}</style></head><body>
<h1>About Ask Guelph Data</h1>
<p>An unofficial, read-only service that answers questions about City of Guelph open data and Guelph Police
calls for service (2014&ndash;2025). Answers are written by Claude (Anthropic) from live data the service looks up.
It can make mistakes: check important figures against the linked sources.</p>
<p>Data: <a href="https://explore.guelph.ca">explore.guelph.ca</a> (City of Guelph Open Data License) and
<a href="https://www.guelphpolice.ca/about-gps/open-data/">Guelph Police Service open data</a>
(City of Guelph Open Government Licence). Not affiliated with or endorsed by the City of Guelph or the Guelph Police Service.</p>
<p>Questions are logged (first 200 characters, no names or accounts) to improve the service.</p>
<p>For AI apps: this service is also a Model Context Protocol server at <code>{mcp_url}</code>{mcp_note}.</p>
<p><a href="/">Back to the chat</a> &middot; version {version}</p></body></html>"""


def client_ip(scope_or_request) -> str:
    headers = scope_or_request.headers if isinstance(scope_or_request, Request) else {
        k.decode(): v.decode() for k, v in (scope_or_request.get("headers") or [])
    }
    forwarded = (headers.get("x-forwarded-for") or "").split(",")[0].strip()
    if forwarded:
        return forwarded
    client = scope_or_request.client if isinstance(scope_or_request, Request) else scope_or_request.get("client")
    return (client[0] if isinstance(client, tuple) else getattr(client, "host", None)) or "unknown"


class SlidingWindow:
    def __init__(self, limit: int, seconds: float) -> None:
        self.limit, self.seconds = limit, seconds
        self.hits: dict[str, deque] = defaultdict(deque)

    def _trim(self, key: str) -> deque:
        now, window = time.monotonic(), self.hits[key]
        while window and now - window[0] > self.seconds:
            window.popleft()
        return window

    def peek(self, key: str) -> bool:
        return len(self._trim(key)) < self.limit

    def allow(self, key: str) -> bool:
        now, window = time.monotonic(), self.hits[key]
        while window and now - window[0] > self.seconds:
            window.popleft()
        if len(window) >= self.limit:
            return False
        window.append(now)
        if len(self.hits) > 10000:
            for k in [k for k, v in self.hits.items() if not v][:5000]:
                del self.hits[k]
        return True


class McpGuard:
    """Rate limit and optional bearer-token check for /mcp only."""

    def __init__(self, app, per_minute: int, token: str | None) -> None:
        self.app, self.token = app, token
        self.window = SlidingWindow(per_minute, 60)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope["path"].startswith("/mcp"):
            return await self.app(scope, receive, send)
        if self.token:
            auth = dict(scope.get("headers") or []).get(b"authorization", b"").decode()
            if not hmac.compare_digest(auth, f"Bearer {self.token}"):
                resp = JSONResponse({"error": "This MCP endpoint is private during the pilot."}, status_code=401)
                return await resp(scope, receive, send)
        if not self.window.allow(client_ip(scope)):
            resp = JSONResponse({"error": "Rate limit reached. Try again in a minute."}, status_code=429,
                                headers={"Retry-After": "60"})
            return await resp(scope, receive, send)
        return await self.app(scope, receive, send)


def create_app(chat: ChatService | None = None):
    server = build_server()
    chat = chat or ChatService(server)
    per_visitor = SlidingWindow(CHAT_VISITOR_LIMIT, CHAT_VISITOR_HOURS * 3600)
    service = SlidingWindow(CHAT_SERVICE_LIMIT, CHAT_SERVICE_HOURS * 3600)
    page = files("guelph_open_data_mcp").joinpath("static/index.html").read_text(encoding="utf-8")
    mcp_token = os.environ.get("MCP_TOKEN") or None

    @server.custom_route("/", methods=["GET"], include_in_schema=False)
    async def index(request: Request) -> Response:
        return HTMLResponse(page, headers={"Cache-Control": "no-cache"})

    @server.custom_route("/about", methods=["GET"], include_in_schema=False)
    async def about(request: Request) -> Response:
        url = str(request.url.replace(path="/mcp", query=""))
        if request.headers.get("x-forwarded-proto") == "https":
            url = url.replace("http://", "https://", 1)
        note = " (private during the pilot)" if mcp_token else ""
        return HTMLResponse(ABOUT.format(mcp_url=url, mcp_note=note, version=__version__))

    @server.custom_route("/healthz", methods=["GET"], include_in_schema=False)
    async def health(request: Request) -> Response:
        return JSONResponse({"status": "ok", "version": __version__, "chat": chat.configured})

    @server.custom_route("/api/chat", methods=["POST"], include_in_schema=False)
    async def chat_endpoint(request: Request) -> Response:
        if not chat.configured:
            return JSONResponse({"error": "The chat isn't switched on yet."}, status_code=503)
        try:
            body = await request.json()
            messages = body.get("messages") if isinstance(body, dict) else None
            if not isinstance(messages, list):
                raise ValueError
        except Exception:
            return JSONResponse({"error": "Bad request."}, status_code=400)
        ip = client_ip(request)
        if not per_visitor.peek(ip):
            return JSONResponse({"error": f"You've reached the limit of {CHAT_VISITOR_LIMIT} questions per "
                                          f"{period(CHAT_VISITOR_HOURS)}. Please come back later."}, status_code=429)
        if not service.allow("all"):
            return JSONResponse({"error": "The service is busy and has reached its question limit for this "
                                          f"{period(CHAT_SERVICE_HOURS)}. Please try again later."}, status_code=429)
        per_visitor.allow(ip)
        try:
            result = await chat.answer(messages)
        except ChatError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        except Exception as exc:  # upstream API errors, timeouts
            logging.getLogger("guelph_open_data_mcp.usage").warning(f'{{"event": "chat_error", "error": "{type(exc).__name__}"}}')
            return JSONResponse({"error": "Sorry, something went wrong answering that. Please try again."},
                                status_code=502)
        return JSONResponse({"answer": result["answer"], "tools_used": [u["tool"] for u in result["tools_used"]]})

    allowed = [h.strip() for h in os.environ.get("ALLOWED_HOSTS", "").split(",") if h.strip()]
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=bool(allowed), allowed_hosts=allowed, allowed_origins=["*"] if allowed else []
    )
    app = server.streamable_http_app(
        stateless_http=True, json_response=True, host="0.0.0.0", transport_security=security,
        max_request_body_size=256 * 1024,
    )
    return McpGuard(app, RATE_LIMIT, mcp_token)


def main() -> None:
    import uvicorn

    logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(message)s")
    for noisy in ("httpx", "mcp", "uvicorn", "anthropic"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    port = int(os.environ.get("PORT", "8080"))
    uvicorn.run(create_app(), host="0.0.0.0", port=port, proxy_headers=True, forwarded_allow_ips="*",
                log_level="warning")


if __name__ == "__main__":
    main()
