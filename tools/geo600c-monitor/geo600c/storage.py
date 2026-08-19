"""SQLite persistence for readings, settings snapshots and validation runs."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Sequence

SCHEMA = """
CREATE TABLE IF NOT EXISTS reading (
    ts      INTEGER NOT NULL,          -- unix seconds, UTC
    metric  TEXT    NOT NULL,
    value   REAL    NOT NULL,
    unit    TEXT    NOT NULL DEFAULT '',
    PRIMARY KEY (ts, metric)
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS reading_metric_ts ON reading (metric, ts);

CREATE TABLE IF NOT EXISTS snapshot (
    ts      INTEGER PRIMARY KEY,       -- unix seconds, UTC
    payload TEXT    NOT NULL           -- JSON: full flattened resource list
);

CREATE TABLE IF NOT EXISTS validation (
    ts       INTEGER NOT NULL,
    rule_id  TEXT    NOT NULL,
    status   TEXT    NOT NULL,
    message  TEXT    NOT NULL,
    observed TEXT,
    PRIMARY KEY (ts, rule_id)
) WITHOUT ROWID;
"""


@dataclass(frozen=True)
class Point:
    ts: datetime
    value: float


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _to_epoch(moment: datetime) -> int:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return int(moment.timestamp())


class Store:
    """Thin SQLite wrapper. Safe to open repeatedly; the schema is idempotent."""

    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._conn:
            yield self._conn

    # -- writes ------------------------------------------------------------

    def record_readings(
        self,
        readings: Mapping[str, float],
        units: Mapping[str, str] | None = None,
        moment: datetime | None = None,
    ) -> int:
        """Store one poll. Re-running within the same second overwrites it."""
        ts = _to_epoch(moment or _utc_now())
        units = units or {}
        rows = [(ts, metric, float(value), units.get(metric, "")) for metric, value in readings.items()]
        with self._tx() as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO reading (ts, metric, value, unit) VALUES (?, ?, ?, ?)",
                rows,
            )
        return len(rows)

    def save_snapshot(self, resources: Sequence[Mapping[str, Any]], moment: datetime | None = None) -> int:
        ts = _to_epoch(moment or _utc_now())
        with self._tx() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO snapshot (ts, payload) VALUES (?, ?)",
                (ts, json.dumps(list(resources), ensure_ascii=False)),
            )
        return ts

    def save_validation(self, findings: Iterable[Any], moment: datetime | None = None) -> int:
        ts = _to_epoch(moment or _utc_now())
        rows = [
            (ts, f.rule_id, f.status.value, f.message, json.dumps(f.observed, ensure_ascii=False))
            for f in findings
        ]
        with self._tx() as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO validation (ts, rule_id, status, message, observed) "
                "VALUES (?, ?, ?, ?, ?)",
                rows,
            )
        return len(rows)

    # -- reads -------------------------------------------------------------

    def series(self, metric: str, since: datetime | None = None, until: datetime | None = None) -> list[Point]:
        sql = "SELECT ts, value FROM reading WHERE metric = ?"
        params: list[Any] = [metric]
        if since is not None:
            sql += " AND ts >= ?"
            params.append(_to_epoch(since))
        if until is not None:
            sql += " AND ts <= ?"
            params.append(_to_epoch(until))
        sql += " ORDER BY ts"
        rows = self._conn.execute(sql, params).fetchall()
        return [Point(datetime.fromtimestamp(r["ts"], tz=timezone.utc), r["value"]) for r in rows]

    def available_metrics(self) -> list[str]:
        rows = self._conn.execute("SELECT DISTINCT metric FROM reading ORDER BY metric").fetchall()
        return [r["metric"] for r in rows]

    def latest_readings(self) -> dict[str, float]:
        """Most recent value per metric, regardless of poll alignment."""
        rows = self._conn.execute(
            "SELECT metric, value FROM reading "
            "WHERE (metric, ts) IN (SELECT metric, MAX(ts) FROM reading GROUP BY metric)"
        ).fetchall()
        return {r["metric"]: r["value"] for r in rows}

    def latest_snapshot(self) -> tuple[datetime, list[dict[str, Any]]] | None:
        row = self._conn.execute("SELECT ts, payload FROM snapshot ORDER BY ts DESC LIMIT 1").fetchone()
        if row is None:
            return None
        return datetime.fromtimestamp(row["ts"], tz=timezone.utc), json.loads(row["payload"])
