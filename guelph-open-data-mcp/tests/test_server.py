"""End-to-end tests: a real MCP client session against the server.

Map-layer tests replay responses recorded from the live City of Guelph services on
31 October 2026 (tests/fixtures). Police tests use a 3,600-row sample of the combined file
(300 random calls per year); set GUELPH_POLICE_CSV to also run them on the full 877,605 rows.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from mcp import Client

sys.path.insert(0, str(Path(__file__).parent))
from guelph_open_data_mcp.arcgis import GuelphClient  # noqa: E402
from guelph_open_data_mcp.police import PoliceData  # noqa: E402
from guelph_open_data_mcp.server import build_server  # noqa: E402
from replay import Replay  # noqa: E402
from scenario import HYDRANTS, BUS_STOPS, SPORTS_FIELDS, TREES, WILDLIFE_GARDENS  # noqa: E402

SAMPLE = Path(__file__).parent / "data" / "police_sample.csv"
FULL = os.environ.get("GUELPH_POLICE_CSV")


def make(police_path=SAMPLE):
    rp = Replay()
    return rp, build_server(GuelphClient(rp.client()), PoliceData(police_path))


async def call(server, name, args):
    async with Client(server) as c:
        r = await c.call_tool(name, args)
    assert not r.is_error, r.content
    return r.structured_content


async def test_tools_are_listed_and_read_only():
    _, server = make()
    async with Client(server) as c:
        tools = (await c.list_tools()).tools
    names = {t.name for t in tools}
    assert names == {
        "search_datasets", "describe_dataset", "query_dataset", "count_by_category",
        "count_by_ward", "police_calls_summary", "police_call_types",
    }
    assert all(t.annotations and t.annotations.read_only_hint for t in tools)


async def test_search_finds_trees():
    _, server = make()
    out = await call(server, "search_datasets", {"query": "trees", "limit": 5})
    assert out["total_matches"] == 1
    ds = out["datasets"][0]
    assert ds["title"] == "Trees" and ds["id"] == TREES
    assert ds["license"] == "Open Data License"
    assert ds["portal_page"].endswith(TREES)


async def test_describe_reports_schema_count_gaps_and_profile():
    _, server = make()
    out = await call(server, "describe_dataset", {"dataset_id": TREES})
    assert out["service_status"] == "ok"
    assert out["feature_count"] == 58024
    assert "SPECIES_COMMON" in [f["name"] for f in out["layer"]["fields"]]
    assert "no summary" in out["metadata_gaps"]
    assert out["profile"]["records_sampled"] == 100
    assert any(f.startswith("DT_PLANTED") for f in out["profile"]["mostly_empty_fields"])
    assert out["profile"]["example_record"]["DT_PLANTED"] == "2014-09-26"  # epoch ms -> ISO date


async def test_describe_flags_sparse_hydrant_model_field():
    _, server = make()
    out = await call(server, "describe_dataset", {"dataset_id": HYDRANTS})
    assert any(f.startswith("MODEL") for f in out["profile"]["mostly_empty_fields"])


async def test_broken_layer_is_reported_not_raised():
    _, server = make()
    out = await call(server, "describe_dataset", {"dataset_id": WILDLIFE_GARDENS})
    assert out["service_status"].startswith("unavailable")
    assert "Layer not found" in out["service_status"]
    assert out["dataset"]["title"] == "Wildlife Gardens"


async def test_count_by_category_trims_and_totals():
    _, server = make()
    out = await call(server, "count_by_category", {"dataset_id": SPORTS_FIELDS, "field": "type", "top": 10})
    assert out["field"] == "Type"  # case-insensitive field match
    assert out["total_features"] == 123 and out["distinct_values"] == 11
    assert len(out["top"]) == 10 and out["remaining_count"] == 1
    assert out["top"][0] == {"value": "MINI SOCCER", "count": 31}


async def test_query_dataset_filters_orders_and_limits():
    _, server = make()
    out = await call(server, "query_dataset", {
        "dataset_id": SPORTS_FIELDS, "where": "Lights = 'Yes'", "fields": "FieldName,Type,Surface1,Lights",
        "limit": 10, "order_by": "FieldName",
    })
    assert out["records_matching"] == 20 and out["records_returned"] == 10
    names = [r["FieldName"] for r in out["records"]]
    assert names == sorted(names)
    assert all(r["Lights"] == "YES" for r in out["records"])


async def test_count_by_ward_hydrants():
    _, server = make()
    out = await call(server, "count_by_ward", {"dataset_id": HYDRANTS})
    by_ward = {w["ward"]: w["count"] for w in out["wards"]}
    assert by_ward == {"1": 571, "2": 510, "3": 387, "4": 558, "5": 712, "6": 799}
    assert out["total_features"] == 3545 and out["sum_across_wards"] == 3537
    ward5 = next(w for w in out["wards"] if w["ward"] == "5")
    assert ward5["ward_name"] == "St. Andrew's" and ward5["per_1000_residents"] == 30.14


async def test_count_by_ward_bus_stops_all_inside_city():
    _, server = make()
    out = await call(server, "count_by_ward", {"dataset_id": BUS_STOPS})
    assert out["sum_across_wards"] == out["total_features"] == 651


async def test_helpful_errors():
    _, server = make()
    bad_id = await call(server, "describe_dataset", {"dataset_id": "not-an-id"})
    assert "not a dataset id" in bad_id["error"]
    bad_field = await call(server, "count_by_category", {"dataset_id": TREES, "field": "COLOUR"})
    assert "Available fields" in bad_field["error"] and "SPECIES_COMMON" in bad_field["error"]


async def test_police_sample_by_year():
    _, server = make()
    out = await call(server, "police_calls_summary", {"group_by": "year"})
    assert out["total_calls_matching"] == 3600
    assert [g["calls"] for g in out["groups"]] == [300] * 12
    assert any("not confirmed crimes" in n for n in out["notes"])


async def test_police_filters_and_median_metric():
    _, server = make()
    out = await call(server, "police_calls_summary", {
        "group_by": "year", "year_from": 2020, "year_to": 2025, "metric": "median_response_minutes",
    })
    assert [g["value"] for g in out["groups"]] == [2020, 2021, 2022, 2023, 2024, 2025]
    assert all(isinstance(g["median_response_minutes"], float) for g in out["groups"])
    street = await call(server, "police_calls_summary", {"group_by": "street", "street_contains": "gordon", "top": 5})
    assert all("GORDON" in g["value"] for g in street["groups"])


async def test_police_not_configured():
    _, server = make(police_path="/nonexistent/file.csv")
    out = await call(server, "police_calls_summary", {})
    assert "GUELPH_POLICE_DATA" in out["error"]


@pytest.mark.skipif(not FULL, reason="set GUELPH_POLICE_CSV to test the full combined file")
async def test_police_full_file_totals():
    _, server = make(police_path=FULL)
    out = await call(server, "police_calls_summary", {"group_by": "year"})
    by_year = {g["value"]: g["calls"] for g in out["groups"]}
    assert out["total_calls_matching"] == 877605
    assert by_year[2014] == 63981 and by_year[2024] == 80085 and by_year[2025] == 85062


async def test_network_failure_returns_error_not_crash():
    import httpx

    def boom(request):
        raise httpx.ConnectError("no route", request=request)

    server = build_server(GuelphClient(httpx.AsyncClient(transport=httpx.MockTransport(boom))), PoliceData(SAMPLE))
    out = await call(server, "search_datasets", {"query": "parks"})
    assert out["error"].startswith("Could not reach explore.guelph.ca")


async def test_retries_once_after_connection_hiccup():
    import httpx
    calls = {"n": 0}

    def flaky(request):
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectError("blip", request=request)
        return httpx.Response(200, json={"count": 3545}, request=request)

    client = GuelphClient(httpx.AsyncClient(transport=httpx.MockTransport(flaky)))
    assert await client.count("https://gismaps.guelph.ca/x/FeatureServer/3") == 3545
    assert calls["n"] == 2
