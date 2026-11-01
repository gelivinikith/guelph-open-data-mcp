"""Chat tests: simulated Claude replies (real SDK message types) driving the real tools in-process."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

import httpx
import pytest
from anthropic.types import Message, TextBlock, ToolUseBlock, Usage

sys.path.insert(0, str(Path(__file__).parent))
SAMPLE = Path(__file__).parent / "data" / "police_sample.csv"


def msg(content, stop):
    return Message(id="msg_test", type="message", role="assistant", model="claude-haiku-5-5", content=content,
                   stop_reason=stop, stop_sequence=None, usage=Usage(input_tokens=1000, output_tokens=100))


class FakeClaude:
    """Plays back a script of replies and records every request it receives."""

    def __init__(self, script):
        self.script, self.requests = list(script), []
        self.messages = self

    async def create(self, **kwargs):
        self.requests.append(kwargs)
        return self.script.pop(0)


@pytest.fixture
def app_factory(monkeypatch):
    def make(script, **env):
        monkeypatch.setenv("GUELPH_POLICE_DATA", str(SAMPLE))
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        import guelph_open_data_mcp.http_app as http_app
        importlib.reload(http_app)  # pick up limit settings
        from guelph_open_data_mcp.chat import ChatService
        from guelph_open_data_mcp.server import build_server

        fake = FakeClaude(script)
        app = http_app.create_app(chat=ChatService(build_server(), anthropic_client=fake))
        return app, fake
    return make


def police_script():
    return [
        msg([TextBlock(type="text", text="Let me check."),
             ToolUseBlock(type="tool_use", id="tu_1", name="police_calls_summary", input={"group_by": "year"})], "tool_use"),
        msg([TextBlock(type="text", text="**3,600 calls** in the sample, 300 a year.\n\n| Year | Calls |\n| --- | --- |\n| 2014 | 300 |\n\nSource: https://www.guelphpolice.ca/about-gps/open-data/")], "end_turn"),
    ]


async def post(app, path, **kw):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        return await c.post(path, **kw)


async def get(app, path, **kw):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        return await c.get(path, **kw)


async def test_chat_runs_real_tool_and_returns_answer(app_factory):
    app, fake = app_factory(police_script())
    r = await post(app, "/api/chat", json={"messages": [{"role": "user", "content": "How many police calls per year?"}]})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["tools_used"] == ["police_calls_summary"]
    assert "3,600 calls" in data["answer"]
    # Claude was given the 7 tools and a system prompt; the second request carried the real tool result.
    first, second = fake.requests
    assert {t["name"] for t in first["tools"]} >= {"search_datasets", "count_by_ward", "police_calls_summary"}
    assert "unofficial" in first["system"]
    result = second["messages"][-1]["content"][0]
    assert result["type"] == "tool_result" and result["tool_use_id"] == "tu_1"
    assert '"total_calls_matching": 3600' in result["content"]
    assert second["messages"][-2]["role"] == "assistant"  # Claude's tool request echoed back


async def test_history_is_cleaned_and_bounded(app_factory):
    from guelph_open_data_mcp.chat import ChatService
    hist = [{"role": "assistant", "content": "hi"}] + [{"role": "user", "content": "x" * 5000}]
    out = ChatService.clean_history(hist)
    assert out[0]["role"] == "user" and len(out[0]["content"]) == 600


async def test_per_visitor_limit(app_factory):
    app, _ = app_factory(police_script() + police_script(), CHAT_VISITOR_LIMIT="2")
    body = {"messages": [{"role": "user", "content": "calls per year?"}]}
    codes = [(await post(app, "/api/chat", json=body, headers={"x-forwarded-for": "198.51.100.7"})).status_code for _ in range(3)]
    assert codes == [200, 200, 429]


async def test_service_cap(app_factory):
    app, _ = app_factory(police_script(), CHAT_SERVICE_LIMIT="1")
    body = {"messages": [{"role": "user", "content": "calls per year?"}]}
    assert (await post(app, "/api/chat", json=body)).status_code == 200
    r = await post(app, "/api/chat", json=body, headers={"x-forwarded-for": "203.0.113.50"})
    assert r.status_code == 429 and "this hour" in r.json()["error"]


async def test_visitor_message_says_day(app_factory):
    app, _ = app_factory(police_script(), CHAT_VISITOR_LIMIT="1")
    body = {"messages": [{"role": "user", "content": "calls per year?"}]}
    h = {"x-forwarded-for": "198.51.100.9"}
    assert (await post(app, "/api/chat", json=body, headers=h)).status_code == 200
    r = await post(app, "/api/chat", json=body, headers=h)
    assert r.status_code == 429 and "1 questions per day" in r.json()["error"]


async def test_bad_requests(app_factory):
    app, _ = app_factory([])
    assert (await post(app, "/api/chat", content=b"not json")).status_code == 400
    r = await post(app, "/api/chat", json={"messages": [{"role": "assistant", "content": "only me"}]})
    assert r.status_code == 400 and "question" in r.json()["error"]


async def test_upstream_failure_is_friendly(app_factory):
    class Boom(FakeClaude):
        async def create(self, **kw):
            raise RuntimeError("api down")
    app, _ = app_factory([])
    from guelph_open_data_mcp.chat import ChatService
    from guelph_open_data_mcp.server import build_server
    import guelph_open_data_mcp.http_app as http_app
    app = http_app.create_app(chat=ChatService(build_server(), anthropic_client=Boom([])))
    r = await post(app, "/api/chat", json={"messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 502 and "try again" in r.json()["error"]


async def test_chat_off_without_api_key(app_factory, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    import guelph_open_data_mcp.http_app as http_app
    from guelph_open_data_mcp.chat import ChatService
    from guelph_open_data_mcp.server import build_server
    app = http_app.create_app(chat=ChatService(build_server()))
    r = await post(app, "/api/chat", json={"messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 503
    assert (await get(app, "/healthz")).json()["chat"] is False


async def test_pages(app_factory):
    app, _ = app_factory([])
    home = await get(app, "/")
    assert home.status_code == 200 and "Ask Guelph Data" in home.text and "Unofficial" in home.text
    about = await get(app, "/about")
    assert "Open Data License" in about.text


async def test_mcp_token(app_factory):
    app, _ = app_factory([], MCP_TOKEN="s3cret")
    init = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    hdr = {"accept": "application/json, text/event-stream"}
    assert (await post(app, "/mcp", json=init, headers=hdr)).status_code == 401
    assert (await post(app, "/mcp", json=init, headers={**hdr, "authorization": "Bearer wrong"})).status_code == 401
