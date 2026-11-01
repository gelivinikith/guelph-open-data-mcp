"""Guelph Police Service calls for service, 2014-2025, from the combined CSV.

The police publish one file per year (CSV for 2014-2020, Excel for 2021-2025) with differing
layouts. This module reads the standardized, combined file (one row per call, 21 columns,
SourceYear/SourceFile kept on every row), as CSV or Parquet. Set GUELPH_POLICE_DATA (or the
older GUELPH_POLICE_CSV) to its path. Parquet is queried in place, without loading it into memory.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any

import duckdb

GROUPS: dict[str, tuple[str, str]] = {
    # name: (SQL expression, sort order)
    "year": ("CAST(SourceYear AS INTEGER)", "1"),
    "month": ("substr(ReportedDate, 1, 7)", "1"),
    "month_of_year": ("strftime(CAST(ReportedDate AS DATE), '%m %B')", "1"),
    "weekday": ("strftime(CAST(ReportedDate AS DATE), '%w %A')", "1"),
    "hour": ("substr(ReportedTime, 1, 2)", "1"),
    "call_type": ("DispatchTypeNormalized", "2 DESC"),
    "street": ("Address", "2 DESC"),
    "disposition": ("Disposition", "2 DESC"),
}

NOTES = [
    "Source: Guelph Police Service open data (https://www.guelphpolice.ca/about-gps/open-data/), "
    "12 yearly files combined into one table. These are calls for service, not confirmed crimes; "
    "the police note that major crimes under investigation or before the courts are not included.",
    "Addresses are published at street level only (no house numbers).",
    "2014 has no occurrence number, city, division, disposition or time-received fields.",
    "call_type uses DispatchTypeNormalized: 2017-2021 files prefix about 12,000-13,000 calls a year "
    "with '0-' (meaning not documented); the prefix is removed so categories line up across years.",
    "Data use falls under the City of Guelph Open Government Licence.",
]


class PoliceData:
    def __init__(self, csv_path: str | os.PathLike | None = None) -> None:
        env = os.environ.get("GUELPH_POLICE_DATA") or os.environ.get("GUELPH_POLICE_CSV", "")
        self.path = Path(csv_path or env).expanduser()
        self._con: duckdb.DuckDBPyConnection | None = None
        self._lock = threading.Lock()

    @property
    def available(self) -> bool:
        return bool(str(self.path)) and self.path.is_file()

    def _connect(self) -> duckdb.DuckDBPyConnection:
        if self._con is None:
            if not self.available:
                raise FileNotFoundError(
                    "Police data is not configured. Set GUELPH_POLICE_DATA (or GUELPH_POLICE_CSV) "
                    "to the combined police file (.parquet or .csv)."
                )
            con = duckdb.connect(":memory:")
            if self.path.suffix.lower() == ".parquet":
                quoted = str(self.path).replace("'", "''")
                con.execute(f"CREATE VIEW calls AS SELECT * FROM read_parquet('{quoted}')")
            else:
                con.execute(
                    "CREATE TABLE calls AS SELECT * FROM read_csv(?, header = true, all_varchar = true)",
                    [str(self.path)],
                )
            self._con = con
        return self._con

    def summarize(
        self,
        group_by: str = "year",
        year_from: int = 2014,
        year_to: int = 2025,
        call_type_contains: str = "",
        street_contains: str = "",
        metric: str = "calls",
        top: int = 15,
    ) -> dict[str, Any]:
        if group_by not in GROUPS:
            raise ValueError(f"group_by must be one of: {', '.join(GROUPS)}")
        if metric not in ("calls", "median_response_minutes"):
            raise ValueError("metric must be 'calls' or 'median_response_minutes'")
        top = max(1, min(int(top), 200))
        expr, order = GROUPS[group_by]
        where = ["CAST(SourceYear AS INTEGER) BETWEEN ? AND ?"]
        params: list[Any] = [int(year_from), int(year_to)]
        if call_type_contains.strip():
            where.append("(DispatchTypeNormalized ILIKE ? OR OccurrenceType ILIKE ?)")
            like = f"%{call_type_contains.strip()}%"
            params += [like, like]
        if street_contains.strip():
            where.append("Address ILIKE ?")
            params.append(f"%{street_contains.strip()}%")
        if metric == "calls":
            value = "COUNT(*)"
        else:
            where.append("ResponseTimeSec <> ''")
            value = "ROUND(MEDIAN(CAST(ResponseTimeSec AS DOUBLE)) / 60, 1)"
        sql = (
            f"SELECT {expr} AS grp, {value} AS v, COUNT(*) AS n FROM calls "
            f"WHERE {' AND '.join(where)} GROUP BY 1 ORDER BY {order}"
        )
        with self._lock:
            con = self._connect()
            rows = con.execute(sql, params).fetchall()
            total = con.execute(f"SELECT COUNT(*) FROM calls WHERE {' AND '.join(where)}", params).fetchone()[0]
        groups = []
        for grp, v, n in rows:
            label = grp if grp not in ("", None) else "(blank)"
            if group_by in ("weekday", "month_of_year") and isinstance(label, str) and " " in label:
                label = label.split(" ", 1)[1]
            row = {"value": label, "calls": int(n)}
            if metric == "median_response_minutes":
                row["median_response_minutes"] = v
            else:
                row["share_pct"] = round(100 * n / total, 1) if total else 0.0
            groups.append(row)
        limited = groups if order == "1" else groups[:top]
        notes = list(NOTES)
        if metric == "median_response_minutes":
            notes.append(
                "Response time is the ResponseTime field as published by the police (converted to "
                "minutes). Its exact start and end points are not documented, so compare years "
                "with care; only calls with a recorded response time are included."
            )
        return {
            "group_by": group_by,
            "metric": metric,
            "filters": {
                "years": [int(year_from), int(year_to)],
                "call_type_contains": call_type_contains or None,
                "street_contains": street_contains or None,
            },
            "total_calls_matching": int(total),
            "groups": limited,
            "groups_not_shown": max(0, len(groups) - len(limited)),
            "notes": notes,
        }

    def call_types(self, contains: str = "") -> list[dict]:
        sql = (
            "SELECT DispatchTypeNormalized, COUNT(*) FROM calls "
            + ("WHERE DispatchTypeNormalized ILIKE ? " if contains.strip() else "")
            + "GROUP BY 1 ORDER BY 2 DESC"
        )
        params = [f"%{contains.strip()}%"] if contains.strip() else []
        with self._lock:
            rows = self._connect().execute(sql, params).fetchall()
        return [{"call_type": t, "calls": int(n)} for t, n in rows]
