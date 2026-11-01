"""Build demo_conversation.md from recorded_tool_results.json (real tool output)."""
import json
from pathlib import Path

HERE = Path(__file__).parent
R = json.loads((HERE / "recorded_tool_results.json").read_text())

ANSWERS = [
    "Guelph publishes one tree dataset, **Trees**, under the City's Open Data License. Its catalog record has no description and was last updated on September 24, 2024.",
    "It maps **58,024 trees**. Each has a species (common and scientific name), trunk diameter (DBH), owner, planting date, nearest address, status and coordinates. Two caveats: the catalog record has no description, summary or update schedule, and the planting date is blank in 85% of the records sampled.",
    "56% are city trees (32,717). Another 14,744 are private, 10,326 are marked BOUNDARY and 237 UNKNOWN. The catalog doesn't define BOUNDARY, so I won't guess what it means; that's a question for the data owner.",
    "The Hydrants layer has 3,545 hydrants, but each record holds only an ID, a location ID and a model. The model is blank in 96% of the records sampled, so this layer tells you *where* hydrants are, not what kind they are.",
    "Ward 6 (St. James') has the most hydrants at 799, and Ward 3 (St. John's) the fewest at 387. Per resident, Ward 5 has the most (30.1 per 1,000) and Ward 3 the fewest (16.1). Eight hydrants sit outside every ward boundary.",
    "All 651 bus stops fall inside the city. Ward 1 (St. Patrick's) has the fewest: 61 stops, or 2.4 per 1,000 residents. Ward 5 has the most, with 127 stops (5.4 per 1,000).",
    "The city maps **123 sports fields** of 11 types. Soccer and softball dominate: 31 mini soccer, 24 senior soccer and 21 senior softball fields.",
    "20 fields have lights. The first 10 alphabetically include Centennial Park's hardball diamond and The Bowl, four fields at Eastview Community Park, and Hastings Stadium at Exhibition Park.",
    "Not right now. The Wildlife Gardens catalog record still exists, but the map layer it points to returns \"404 Layer not found,\" so there's no data to map. The City's GIS team would need to restore or relink it.",
    "Calls rose from 63,981 in 2014 to 85,062 in 2025, an increase of 33%, with dips in 2020 and 2024. These are calls for service, not confirmed crimes.",
    "The two biggest categories in 2025 were administrative 911 records: \"Filed 9-1-1 call\" (14,744) and \"Administrative notice (9-1-1 call)\" (14,684). Together they make up 35% of all calls. Vehicle stops came next with 8,848 (10%).",
    "Of the 24,362 noise-related calls from 2014 to 2025, **September** had the most by far: 4,105, or 17%, about double a typical month. That lines up with the start of the university term, which would be worth checking against the dates.",
]


def brief(tool, res):
    if "error" in res:
        return res
    if tool == "search_datasets":
        return {**res, "datasets": [{k: d[k] for k in ("id", "title", "description", "license", "record_last_updated", "portal_page")} for d in res["datasets"]]}
    if tool == "describe_dataset":
        out = {"title": res["dataset"]["title"], "metadata_gaps": res["metadata_gaps"], "service_status": res["service_status"]}
        if "layer" in res:
            out["fields"] = [f["name"] for f in res["layer"]["fields"]]
            out["feature_count"] = res["feature_count"]
            out["mostly_empty_fields"] = res["profile"]["mostly_empty_fields"]
        return out
    if tool == "count_by_ward":
        return {"dataset": res["dataset"], "wards": [{k: w[k] for k in ("ward", "ward_name", "count", "per_1000_residents")} for w in res["wards"]], "total_features": res["total_features"], "sum_across_wards": res["sum_across_wards"]}
    if tool == "query_dataset":
        return {k: res[k] for k in ("dataset", "records_matching", "records_returned")} | {"records": res["records"][:3] + ["..."]}
    if tool.startswith("police"):
        return {"total_calls_matching": res["total_calls_matching"], "groups": res["groups"][:12]}
    return {k: v for k, v in res.items() if k != "portal_page"}


lines = [
    "# Demo: an AI assistant answering questions with the Guelph open data server",
    "",
    "Each step shows a question, the tool call the assistant makes, and what the server returned.",
    "The tool results are **real output** from this server: City of Guelph services (recorded",
    "October 31, 2026) and the combined Guelph Police file (877,605 calls). They're trimmed for length;",
    "the full results are in `recorded_tool_results.json`. The answers are short written summaries of",
    "those results.",
    "",
]
for i, (r, a) in enumerate(zip(R, ANSWERS), 1):
    lines += [
        f"## {i}. {r['question']}",
        "",
        f"**Tool call:** `{r['tool']}`",
        "```json",
        json.dumps(r["arguments"], ensure_ascii=False),
        "```",
        "**Result (trimmed):**",
        "```json",
        json.dumps(brief(r["tool"], r["result"]), indent=1, ensure_ascii=False),
        "```",
        f"**Answer:** {a}",
        "",
    ]
(HERE / "demo_conversation.md").write_text("\n".join(lines))
print("wrote", len(R), "steps")
