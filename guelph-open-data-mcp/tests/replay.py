"""Replay recorded responses from the live Guelph services.

Each fixture file holds one real HTTP exchange captured from explore.guelph.ca or
gismaps.guelph.ca. Requests are matched on method, URL, sorted query string and sorted form body.
Unknown requests are logged to tests/fixtures/_missing.json so they can be recorded.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from urllib.parse import parse_qsl, urlencode

import httpx

FIXTURES = Path(__file__).parent / "fixtures"


def request_key(method: str, url: str, body: bytes | str = b"") -> str:
    u = httpx.URL(url)
    query = urlencode(sorted(parse_qsl(u.query.decode() if isinstance(u.query, bytes) else str(u.query))))
    text = body.decode() if isinstance(body, bytes) else (body or "")
    form = urlencode(sorted(parse_qsl(text))) if text else ""
    base = f"{u.scheme}://{u.host}{u.path}"
    return f"{method.upper()} {base}?{query} {form}".strip()


def key_hash(key: str) -> str:
    return hashlib.sha1(key.encode()).hexdigest()[:16]


class Replay:
    def __init__(self, folder: Path = FIXTURES) -> None:
        self.folder = folder
        self.missing: list[dict] = []
        self.used: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        key = request_key(request.method, str(request.url), request.content)
        path = self.folder / f"{key_hash(key)}.json"
        if path.exists():
            rec = json.loads(path.read_text())
            self.used.append(rec["key"])
            return httpx.Response(rec["status"], json=rec["body"], request=request)
        u = httpx.URL(str(request.url))
        self.missing.append(
            {
                "key": key,
                "method": request.method,
                "url": f"{u.scheme}://{u.host}{u.path}",
                "params": dict(parse_qsl(str(u.query.decode() if isinstance(u.query, bytes) else u.query))),
                "form": dict(parse_qsl(request.content.decode())) if request.content else None,
            }
        )
        return httpx.Response(599, json={"error": {"code": 599, "message": "fixture missing"}}, request=request)

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))

    def dump_missing(self) -> None:
        (self.folder / "_missing.json").write_text(json.dumps(self.missing, indent=1))
