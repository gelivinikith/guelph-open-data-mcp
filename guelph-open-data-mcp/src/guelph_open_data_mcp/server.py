"""MCP server: lets an AI assistant find, understand and query City of Guelph open data."""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import time
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from .arcgis import ArcGISError, GuelphClient
from . import __version__
from .police import PoliceData

INSTRUCTIONS = """\
Tools for City of Guelph (Ontario, Canada) open data.

How to work:
1. Find data with search_datasets (catalog of about 40 map datasets: parks, trees, hydrants,
   bus stops, wards, zoning, addresses, facilities...). Use the returned id in other tools.
2. Call describe_dataset before querying, to learn the real field names and the feature count.
   Many catalog records have no written description, so the field list is often the best guide.
3. Use count_by_category for "how many ... by type", count_by_ward for "how many ... per ward",
   and query_dataset to look at individual records. Filters use SQL syntax on the layer's
   fields, e.g. SPECIES_COMMON = 'SUGAR MAPLE' or OWNER LIKE '%CITY%'.
4. Police calls for service 2014-2025 are in police_calls_summary (if configured).

Always say which dataset an answer came from and link its portal_page. Say when a field is
empty or unclear rather than guessing what it means. Catalog view counts measure use (page
opens plus map loads), not unique visitors.
"""

usage_log = logging.getLogger("guelph_open_data_mcp.usage")
PROFILE_SAMPLE = 100


def audited(fn):
    """Log each tool call (name, arguments, duration, success) for usage review. The data is public
    and the tools take no personal information, so arguments are logged, truncated."""

    @functools.wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> dict[str, Any]:
        start = time.perf_counter()
        out = await fn(*args, **kwargs)
        usage_log.info(
            json.dumps(
                {
                    "event": "tool_call",
                    "tool": fn.__name__,
                    "ms": round((time.perf_counter() - start) * 1000),
                    "ok": not (isinstance(out, dict) and "error" in out),
                    "args": {k: str(v)[:120] for k, v in kwargs.items()},
                    "error": (out.get("error") or out.get("service_status", "")[:300] or None)
                    if isinstance(out, dict) and ("error" in out or str(out.get("service_status", "ok")) != "ok")
                    else None,
                }
            )
        )
        return out

    return wrapper
READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=True, idempotentHint=True)


def _gaps(item: dict) -> list[str]:
    gaps = []
    if not item.get("description") or len(item["description"]) < 100:
        gaps.append("no meaningful description (under 100 characters)")
    if not item.get("summary"):
        gaps.append("no summary")
    if not item.get("license"):
        gaps.append("no license stated")
    text = f"{item.get('description') or ''} {item.get('summary') or ''}".lower()
    if not any(w in text for w in ("daily", "weekly", "monthly", "annual", "updated", "update")):
        gaps.append("update frequency not stated")
    return gaps


def build_server(client: GuelphClient | None = None, police: PoliceData | None = None) -> MCPServer:
    client = client or GuelphClient()
    police = police or PoliceData()
    mcp = MCPServer(
        name="guelph-open-data",
        title="City of Guelph Open Data",
        instructions=INSTRUCTIONS,
        version=__version__,
        website_url="https://explore.guelph.ca",
    )

    def fail(exc: Exception) -> dict[str, Any]:
        return {"error": str(exc)}

    @mcp.tool(annotations=READ_ONLY)
    @audited
    async def search_datasets(query: str = "", limit: int = 10) -> dict[str, Any]:
        """Search the City of Guelph open data catalog (explore.guelph.ca).

        Leave query empty to list every dataset. Returns each dataset's id, title, summary,
        description, tags, license, date the catalog record was last updated, and portal link.
        """
        try:
            return await client.search(query, limit)
        except ArcGISError as exc:
            return fail(exc)

    @mcp.tool(annotations=READ_ONLY)
    @audited
    async def describe_dataset(dataset_id: str) -> dict[str, Any]:
        """Get a dataset's catalog record plus its live layer: field names and types, geometry,
        number of features, gaps in its metadata, and a quick profile of the first 100 records
        (fields that are mostly empty, and one example record). Call this before querying."""
        try:
            item = await client.get_item(dataset_id)
        except ArcGISError as exc:
            return fail(exc)
        out: dict[str, Any] = {"dataset": item, "metadata_gaps": _gaps(item)}
        try:
            _, layer = await client.resolve(dataset_id)
            out["layer"] = layer
            out["feature_count"] = await client.count(layer["layer_url"])
            out["service_status"] = "ok"
            sample = await client.query(layer, "1=1", "*", PROFILE_SAMPLE)
            if sample:
                empty = []
                for f in layer["fields"]:
                    if f["type"] in ("OID", "GlobalID") or f["name"] in ("Shape__Area", "Shape__Length"):
                        continue
                    blanks = sum(1 for r in sample if r.get(f["name"]) in (None, "", " "))
                    if blanks / len(sample) >= 0.5:
                        empty.append(f"{f['name']} ({round(100 * blanks / len(sample))}% empty)")
                out["profile"] = {
                    "records_sampled": len(sample),
                    "mostly_empty_fields": empty,
                    "example_record": sample[0],
                }
        except ArcGISError as exc:
            out["service_status"] = f"unavailable: {exc}"
        return out

    @mcp.tool(annotations=READ_ONLY)
    @audited
    async def query_dataset(
        dataset_id: str, where: str = "1=1", fields: str = "*", limit: int = 25, order_by: str = ""
    ) -> dict[str, Any]:
        """Return records (attributes only, no geometry) from a dataset's live layer.

        where: SQL filter on the layer's fields, e.g. "OWNER = 'CITY'" (default all records).
        fields: comma-separated field names, or * for all. limit: 1-200.
        order_by: a field name, optionally followed by ASC or DESC.
        """
        try:
            item, layer = await client.resolve(dataset_id)
            rows = await client.query(layer, where, fields, limit, order_by)
            matching = await client.count(layer["layer_url"], where)
        except ArcGISError as exc:
            return fail(exc)
        return {
            "dataset": item["title"],
            "portal_page": item["portal_page"],
            "where": where,
            "records_matching": matching,
            "records_returned": len(rows),
            "records": rows,
        }

    @mcp.tool(annotations=READ_ONLY)
    @audited
    async def count_by_category(
        dataset_id: str, field: str, where: str = "1=1", top: int = 15
    ) -> dict[str, Any]:
        """Count a dataset's features grouped by one field (e.g. trees by SPECIES_COMMON),
        largest groups first. Optional where filter in SQL syntax."""
        try:
            item, layer = await client.resolve(dataset_id)
            result = await client.group_count(layer, field, where, top)
        except ArcGISError as exc:
            return fail(exc)
        return {"dataset": item["title"], "portal_page": item["portal_page"], "where": where, **result}

    @mcp.tool(annotations=READ_ONLY)
    @audited
    async def count_by_ward(dataset_id: str, where: str = "1=1") -> dict[str, Any]:
        """Count a dataset's features inside each of Guelph's six wards, with 2022 ward population
        and a rate per 1,000 residents. Uses the official Wards boundaries."""
        try:
            item, layer = await client.resolve(dataset_id)
            result = await client.count_by_ward(layer, where)
        except ArcGISError as exc:
            return fail(exc)
        return {"dataset": item["title"], "portal_page": item["portal_page"], "where": where, **result}

    @mcp.tool(annotations=READ_ONLY)
    @audited
    async def police_calls_summary(
        group_by: Literal[
            "year", "month", "month_of_year", "weekday", "hour", "call_type", "street", "disposition"
        ] = "year",
        year_from: int = 2014,
        year_to: int = 2025,
        call_type_contains: str = "",
        street_contains: str = "",
        metric: Literal["calls", "median_response_minutes"] = "calls",
        top: int = 15,
    ) -> dict[str, Any]:
        """Summarize Guelph Police calls for service, 2014-2025 (877,605 calls).

        Group by year, month, month_of_year, weekday, hour, call_type, street or disposition.
        Filter by years, by text in the call type (e.g. "NOISE", "THEFT") or street name
        (e.g. "GORDON ST"). metric: number of calls, or median response time in minutes.
        """
        try:
            return await asyncio.to_thread(
                police.summarize, group_by, year_from, year_to, call_type_contains,
                street_contains, metric, top,
            )
        except (FileNotFoundError, ValueError) as exc:
            return fail(exc)

    @mcp.tool(annotations=READ_ONLY)
    @audited
    async def police_call_types(contains: str = "") -> dict[str, Any]:
        """List police call types (normalized across years) with their total number of calls.
        Use this to find the exact wording before filtering police_calls_summary."""
        try:
            types = await asyncio.to_thread(police.call_types, contains)
        except FileNotFoundError as exc:
            return fail(exc)
        return {"call_types": types[:100], "total_types": len(types)}

    return mcp


def main() -> None:
    build_server().run("stdio")


if __name__ == "__main__":
    main()
