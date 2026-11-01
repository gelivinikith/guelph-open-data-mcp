"""Client for the City of Guelph open data portal (ArcGIS Hub) and its map services.

Two public APIs are used, neither needs a key:
  * Hub search API      https://explore.guelph.ca/api/search/v1/...   (catalog records)
  * ArcGIS REST layers  https://gismaps.guelph.ca/hosting/rest/...     (the data itself)
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import datetime, timezone
from typing import Any

import httpx

HUB = "https://explore.guelph.ca"
WARDS_LAYER = "https://gismaps.guelph.ca/hosting/rest/services/OpenData/OpenData1/FeatureServer/8"
USER_AGENT = "guelph-open-data-mcp/0.1 (+https://explore.guelph.ca)"
log = logging.getLogger("guelph_open_data_mcp.usage")
_ID_RE = re.compile(r"^([0-9a-f]{32})(?:_\d+)?$", re.I)


class ArcGISError(RuntimeError):
    """Raised when a service answers with an error payload or an unusable response."""


def _strip_html(text: str | None) -> str:
    if not text:
        return ""
    text = re.sub(r"<[^>]+>", " ", text)
    text = text.replace("&nbsp;", " ").replace("&amp;", "&")
    return re.sub(r"\s+", " ", text).strip()


def _iso(ms: Any) -> str | None:
    if ms in (None, ""):
        return None
    try:
        return datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc).date().isoformat()
    except (TypeError, ValueError, OSError):
        return None


def base_id(dataset_id: str) -> str:
    """Accept '20b0f4...c3e' or '20b0f4...c3e_7' and return the 32-character item id."""
    m = _ID_RE.match(dataset_id.strip())
    if not m:
        raise ArcGISError(
            f"'{dataset_id}' is not a dataset id. Use search_datasets to find ids "
            "(32 hexadecimal characters)."
        )
    return m.group(1).lower()


class GuelphClient:
    def __init__(self, http: httpx.AsyncClient | None = None) -> None:
        # The HTTP client is created on first use, inside the running event loop, so it works the
        # same whether the server runs under Claude Desktop (stdio) or the web server (uvicorn).
        self._http = http
        self._items: dict[str, dict] = {}
        self._layers: dict[str, dict] = {}
        self._wards: list[dict] | None = None

    @property
    def http(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient(
                timeout=httpx.Timeout(30.0), headers={"User-Agent": USER_AGENT}, follow_redirects=True
            )
        return self._http

    async def aclose(self) -> None:
        if self._http is not None:
            await self._http.aclose()

    # ------------------------------------------------------------------ http
    async def _send(self, method: str, url: str, **kw: Any) -> httpx.Response:
        """One retry after a short pause on a connection hiccup; the exact error is logged."""
        for attempt in (1, 2):
            try:
                return await self.http.request(method, url, **kw)
            except httpx.TransportError as exc:
                detail = f"{type(exc).__name__}: {str(exc)[:200] or repr(exc)}"
                log.warning(json.dumps({"event": "http_error", "host": httpx.URL(url).host,
                                        "attempt": attempt, "error": detail}))
                if attempt == 2:
                    raise ArcGISError(f"Could not reach {httpx.URL(url).host} ({detail})") from exc
                await asyncio.sleep(0.8)
        raise AssertionError("unreachable")

    async def _get(self, url: str, params: dict[str, Any] | None = None) -> dict:
        return self._check(await self._send("GET", url, params=params))

    async def _post(self, url: str, data: dict[str, Any]) -> dict:
        return self._check(await self._send("POST", url, data=data))

    @staticmethod
    def _check(resp: httpx.Response) -> dict:
        if resp.status_code >= 400:
            log.warning(json.dumps({"event": "http_status", "host": resp.request.url.host,
                                    "status": resp.status_code, "body": resp.text[:200]}))
            raise ArcGISError(f"HTTP {resp.status_code} from {resp.request.url.host}")
        try:
            body = resp.json()
        except ValueError as exc:
            raise ArcGISError("Service did not return JSON") from exc
        if isinstance(body, dict) and "error" in body:
            err = body["error"] or {}
            raise ArcGISError(f"{err.get('code', '')} {err.get('message', 'service error')}".strip())
        return body

    # --------------------------------------------------------------- catalog
    @staticmethod
    def summarize_item(feature: dict) -> dict:
        p = feature.get("properties", {})
        bid = base_id(str(feature.get("id", "")))
        description = _strip_html(p.get("description"))
        return {
            "id": bid,
            "title": p.get("title"),
            "type": p.get("type"),
            "summary": _strip_html(p.get("snippet")) or None,
            "description": (description[:600] + "...") if len(description) > 600 else (description or None),
            "tags": p.get("tags") or [],
            "record_last_updated": _iso(p.get("modified")),
            "license": _strip_html(p.get("licenseInfo")) or None,
            "views_recorded": p.get("numViews"),
            "service_url": p.get("url"),
            "portal_page": f"{HUB}/datasets/{bid}",
        }

    async def search(self, query: str = "", limit: int = 10) -> dict:
        limit = max(1, min(int(limit), 100))
        params: dict[str, Any] = {"limit": limit}
        if query.strip():
            params["q"] = query.strip()
        body = await self._get(f"{HUB}/api/search/v1/collections/dataset/items", params)
        items = [self.summarize_item(f) for f in body.get("features", [])]
        for it in items:
            self._items.setdefault(it["id"], it)
        return {"total_matches": body.get("numberMatched", len(items)), "datasets": items}

    async def get_item(self, dataset_id: str) -> dict:
        bid = base_id(dataset_id)
        if bid not in self._items:
            body = await self._get(f"{HUB}/api/search/v1/collections/all/items/{bid}")
            self._items[bid] = self.summarize_item(body)
        return self._items[bid]

    # ---------------------------------------------------------------- layers
    async def layer_info(self, service_url: str) -> dict:
        if service_url in self._layers:
            return self._layers[service_url]
        meta = await self._get(service_url, {"f": "json"})
        url = service_url
        # Some items point at a whole FeatureServer rather than one layer: use its first layer.
        if "fields" not in meta and meta.get("layers"):
            url = f"{service_url.rstrip('/')}/{meta['layers'][0]['id']}"
            meta = await self._get(url, {"f": "json"})
        info = {
            "layer_url": url,
            "layer_name": meta.get("name"),
            "geometry_type": (meta.get("geometryType") or "").replace("esriGeometry", "") or None,
            "max_record_count": meta.get("maxRecordCount"),
            "fields": [
                {
                    "name": f["name"],
                    "type": f.get("type", "").replace("esriFieldType", ""),
                    "alias": f.get("alias") if f.get("alias") != f["name"] else None,
                }
                for f in meta.get("fields", [])
            ],
        }
        self._layers[service_url] = info
        return info

    async def resolve(self, dataset_id: str) -> tuple[dict, dict]:
        item = await self.get_item(dataset_id)
        if not item.get("service_url"):
            raise ArcGISError(
                f"'{item['title']}' is a {item['type']} with no queryable map layer. "
                f"Open it at {item['portal_page']}."
            )
        try:
            layer = await self.layer_info(item["service_url"])
        except ArcGISError as exc:
            raise ArcGISError(
                f"The map layer behind '{item['title']}' is not reachable ({exc}). "
                f"The catalog record still exists at {item['portal_page']}."
            ) from exc
        return item, layer

    @staticmethod
    def match_field(layer: dict, name: str) -> str:
        names = {f["name"].lower(): f["name"] for f in layer["fields"]}
        found = names.get(name.strip().lower())
        if not found:
            raise ArcGISError(
                f"Field '{name}' is not in layer '{layer['layer_name']}'. "
                f"Available fields: {', '.join(f['name'] for f in layer['fields'])}"
            )
        return found

    async def count(self, layer_url: str, where: str = "1=1") -> int:
        body = await self._get(
            f"{layer_url}/query", {"where": where, "returnCountOnly": "true", "f": "json"}
        )
        return int(body.get("count", 0))

    async def query(
        self, layer: dict, where: str = "1=1", fields: str = "*", limit: int = 25, order_by: str = ""
    ) -> list[dict]:
        limit = max(1, min(int(limit), 200))
        if fields.strip() not in ("", "*"):
            fields = ",".join(self.match_field(layer, f) for f in fields.split(","))
        else:
            fields = "*"
        params = {
            "where": where or "1=1",
            "outFields": fields,
            "returnGeometry": "false",
            "resultRecordCount": str(limit),
            "f": "json",
        }
        if order_by.strip():
            parts = order_by.strip().split()
            direction = parts[1].upper() if len(parts) > 1 and parts[1].upper() in ("ASC", "DESC") else "ASC"
            params["orderByFields"] = f"{self.match_field(layer, parts[0])} {direction}"
        body = await self._get(f"{layer['layer_url']}/query", params)
        date_fields = {f["name"] for f in layer["fields"] if f["type"] == "Date"}
        hidden = {"GlobalID", "Shape__Area", "Shape__Length"}
        rows = []
        for feat in body.get("features", [])[:limit]:
            attrs = feat.get("attributes", {})
            rows.append(
                {k: (_iso(v) if k in date_fields else v) for k, v in attrs.items() if k not in hidden}
            )
        return rows

    async def group_count(self, layer: dict, field: str, where: str = "1=1", top: int = 15) -> dict:
        field = self.match_field(layer, field)
        top = max(1, min(int(top), 100))
        stats = [{"statisticType": "count", "onStatisticField": "OBJECTID", "outStatisticFieldName": "n"}]
        oid = next((f["name"] for f in layer["fields"] if f["type"] == "OID"), "OBJECTID")
        stats[0]["onStatisticField"] = oid
        body = await self._get(
            f"{layer['layer_url']}/query",
            {
                "where": where or "1=1",
                "groupByFieldsForStatistics": field,
                "outStatistics": json.dumps(stats),
                "orderByFields": "n DESC",
                "f": "json",
            },
        )
        groups = [
            {"value": f["attributes"].get(field), "count": int(f["attributes"].get("n", 0))}
            for f in body.get("features", [])
        ]
        # The service ignores resultRecordCount on statistics queries, so trim here.
        total = sum(g["count"] for g in groups)
        return {
            "field": field,
            "total_features": total,
            "distinct_values": len(groups),
            "top": groups[:top],
            "remaining_count": sum(g["count"] for g in groups[top:]),
        }

    # ----------------------------------------------------------------- wards
    async def wards(self) -> list[dict]:
        if self._wards is None:
            body = await self._get(
                f"{WARDS_LAYER}/query",
                {
                    "where": "1=1",
                    "outFields": "WARD,NAME,POPULATION_2022",
                    "returnGeometry": "true",
                    "geometryPrecision": "2",
                    "orderByFields": "WARD ASC",
                    "f": "json",
                },
            )
            wkid = (body.get("spatialReference") or {}).get("wkid")
            self._wards = [
                {
                    "ward": f["attributes"]["WARD"],
                    "name": f["attributes"].get("NAME"),
                    "population_2022": f["attributes"].get("POPULATION_2022"),
                    "geometry": f["geometry"],
                    "wkid": wkid,
                }
                for f in body.get("features", [])
            ]
            self._wards.sort(key=lambda w: str(w["ward"]))
        return self._wards

    @staticmethod
    def ward_form(where: str, ward: dict) -> dict[str, str]:
        """Form body for counting a layer's features that intersect one ward polygon."""
        return {
            "where": where or "1=1",
            "geometry": json.dumps(ward["geometry"], separators=(",", ":")),
            "geometryType": "esriGeometryPolygon",
            "spatialRel": "esriSpatialRelIntersects",
            "inSR": str(ward["wkid"]),
            "returnCountOnly": "true",
            "f": "json",
        }

    async def count_by_ward(self, layer: dict, where: str = "1=1") -> dict:
        wards = await self.wards()
        rows = []
        for w in wards:
            body = await self._post(f"{layer['layer_url']}/query", self.ward_form(where, w))
            n = int(body.get("count", 0))
            pop = w.get("population_2022")
            rows.append(
                {
                    "ward": w["ward"],
                    "ward_name": w["name"],
                    "count": n,
                    "population_2022": pop,
                    "per_1000_residents": round(n / pop * 1000, 2) if pop else None,
                }
            )
        total = await self.count(layer["layer_url"], where)
        in_wards = sum(r["count"] for r in rows)
        return {
            "wards": rows,
            "total_features": total,
            "sum_across_wards": in_wards,
            "note": (
                "A feature that crosses a ward boundary (a trail, a road) is counted in every ward it "
                "touches, so the ward counts can add up to more than the total. Points outside all "
                "ward boundaries are not counted in any ward."
            ),
        }
