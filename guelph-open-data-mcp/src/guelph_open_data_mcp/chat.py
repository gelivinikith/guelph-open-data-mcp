"""Public chat: answers plain-language questions with Claude, using this server's tools.

The tools run in this same process through an in-memory MCP session, so the chat works the same
on a laptop and in the cloud, and the /mcp endpoint can stay private. Claude decides which tools
to call; this module runs them and feeds the results back until Claude writes its answer.
"""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Any

from mcp import Client
from mcp.server.mcpserver import MCPServer

log = logging.getLogger("guelph_open_data_mcp.usage")

DEFAULT_MODEL = os.environ.get("CHAT_MODEL", "claude-haiku-5-5")
MAX_STEPS = 6  # tool rounds per question
MAX_TOOL_RESULT_CHARS = 20_000  # keeps each tool result (and cost) bounded
MAX_QUESTION_CHARS = 600
MAX_HISTORY_MESSAGES = 8

SYSTEM_PROMPT = """\
You are "Ask Guelph Data", a public assistant that answers questions about City of Guelph
(Ontario, Canada) open data and Guelph Police calls for service (2014-2025), using the tools
provided. You are an unofficial project, not the City of Guelph or the Guelph Police Service.

Rules:
- Answer only from tool results. Never guess numbers. If the data can't answer the question,
  say so and suggest what the data does cover.
- Before querying a dataset, use describe_dataset to learn its real field names.
- Keep answers short and plain: lead with the answer and its number, then one or two lines of
  context. Use a small table only when comparing several items.
- End every answer with a "Source:" line naming the dataset(s) with their portal_page links.
  For police answers, cite https://www.guelphpolice.ca/about-gps/open-data/.
- Police data are calls for service, not confirmed crimes; say so when relevant. Don't speculate
  about individuals, and don't try to identify people or private addresses.
- If a field is empty or unclear (for example an undocumented code), say that rather than
  inventing a meaning.
- Politely decline questions unrelated to Guelph data.
"""


class ChatError(RuntimeError):
    pass


class ChatService:
    def __init__(self, server: MCPServer, anthropic_client: Any = None, model: str = DEFAULT_MODEL):
        self.server = server
        self.model = model
        self._client = anthropic_client
        self._tools: list[dict] | None = None

    @property
    def configured(self) -> bool:
        return self._client is not None or bool(os.environ.get("ANTHROPIC_API_KEY"))

    def _anthropic(self):
        if self._client is None:
            if not os.environ.get("ANTHROPIC_API_KEY"):
                raise ChatError("The chat isn't configured yet (no ANTHROPIC_API_KEY).")
            import anthropic

            self._client = anthropic.AsyncAnthropic()
        return self._client

    async def _tool_defs(self, session: Client) -> list[dict]:
        if self._tools is None:
            listed = (await session.list_tools()).tools
            self._tools = [
                {"name": t.name, "description": t.description or "", "input_schema": t.input_schema}
                for t in listed
            ]
        return self._tools

    @staticmethod
    def clean_history(messages: list[dict]) -> list[dict]:
        """Keep the last few plain-text turns; the browser sends the conversation each time."""
        out = []
        for m in messages[-MAX_HISTORY_MESSAGES:]:
            role, content = m.get("role"), m.get("content")
            if role in ("user", "assistant") and isinstance(content, str) and content.strip():
                limit = MAX_QUESTION_CHARS if role == "user" else 4000
                out.append({"role": role, "content": content.strip()[:limit]})
        while out and out[0]["role"] != "user":
            out.pop(0)
        if not out or out[-1]["role"] != "user":
            raise ChatError("Please type a question.")
        return out

    async def answer(self, messages: list[dict]) -> dict[str, Any]:
        client = self._anthropic()
        conv: list[dict] = self.clean_history(messages)
        question = conv[-1]["content"]
        used: list[dict] = []
        usage = {"input_tokens": 0, "output_tokens": 0}
        start = time.perf_counter()
        async with Client(self.server) as session:
            tools = await self._tool_defs(session)
            for _ in range(MAX_STEPS):
                resp = await client.messages.create(
                    model=self.model, max_tokens=1500, system=SYSTEM_PROMPT, tools=tools, messages=conv
                )
                usage["input_tokens"] += getattr(resp.usage, "input_tokens", 0) or 0
                usage["output_tokens"] += getattr(resp.usage, "output_tokens", 0) or 0
                if resp.stop_reason != "tool_use":
                    text = "".join(b.text for b in resp.content if b.type == "text").strip()
                    break
                conv.append({"role": "assistant", "content": [b.model_dump(exclude_none=True) for b in resp.content]})
                results = []
                for block in resp.content:
                    if block.type != "tool_use":
                        continue
                    used.append({"tool": block.name, "arguments": block.input})
                    r = await session.call_tool(block.name, block.input)
                    payload = r.structured_content if r.structured_content is not None else [
                        getattr(c, "text", "") for c in r.content
                    ]
                    body = json.dumps(payload, ensure_ascii=False, default=str)
                    if len(body) > MAX_TOOL_RESULT_CHARS:
                        body = body[:MAX_TOOL_RESULT_CHARS] + " ...[truncated]"
                    results.append({"type": "tool_result", "tool_use_id": block.id, "content": body,
                                    "is_error": bool(r.is_error)})
                conv.append({"role": "user", "content": results})
            else:
                text = ("I couldn't finish looking that up within my step limit. "
                        "Try asking a narrower question, for example about one dataset or one year.")
        log.info(json.dumps({
            "event": "chat", "ms": round((time.perf_counter() - start) * 1000), "model": self.model,
            "question": question[:200], "tools": [u["tool"] for u in used], **usage,
        }, ensure_ascii=False))
        return {"answer": text, "tools_used": used, "usage": usage}
