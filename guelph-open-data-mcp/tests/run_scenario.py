"""Run the demo scenario through a real MCP client session against recorded responses."""
import asyncio, json, os, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
from mcp import Client
from guelph_open_data_mcp.arcgis import GuelphClient
from guelph_open_data_mcp.police import PoliceData
from guelph_open_data_mcp.server import build_server
from replay import Replay
from scenario import CALLS

async def run(out_path=None):
    rp = Replay()
    server = build_server(GuelphClient(rp.client()), PoliceData(os.environ.get("GUELPH_POLICE_CSV")))
    results = []
    async with Client(server) as c:
        tools = await c.list_tools()
        for q, name, args in CALLS:
            r = await c.call_tool(name, args)
            data = r.structured_content if r.structured_content is not None else [b.text for b in r.content]
            results.append({"question": q, "tool": name, "arguments": args, "result": data, "is_error": r.is_error})
    rp.dump_missing()
    uniq = {m["key"]: m for m in rp.missing}
    print("tools:", [t.name for t in tools.tools])
    print("missing fixtures:", len(uniq))
    for r in results:
        s = json.dumps(r["result"])[:160]
        print(f"- {r['tool']}: {s}")
    if out_path:
        Path(out_path).write_text(json.dumps(results, indent=1, ensure_ascii=False))
    return results

if __name__ == "__main__":
    asyncio.run(run(sys.argv[1] if len(sys.argv) > 1 else None))
