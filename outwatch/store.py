"""SQLite snapshot store and static data/latest.json reader/writer."""

from __future__ import annotations

import copy
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from outwatch.estimate import (
    MAX_DURATION_MINUTES,
    MIN_DURATION_MINUTES,
    bucket_cause,
    build_summary,
    estimate_for_outage,
)
from outwatch.networks import collected_networks
from outwatch.normalize import (
    Outage,
    compute_freshness,
    ensure_aware,
    parse_iso_offset_time,
    to_iso,
)

MAX_SNAPSHOTS_PER_NETWORK = 30
DEFAULT_DB_PATH = Path("data/outwatch.db")
DEFAULT_LATEST_PATH = Path("data/latest.json")


class OutageStore:
    """SQLite-backed snapshot store with stale-while-error reads and latest.json sync."""

    def __init__(
        self,
        db_path: str | Path = DEFAULT_DB_PATH,
        latest_path: str | Path = DEFAULT_LATEST_PATH,
    ) -> None:
        self.db_path = Path(db_path)
        self.latest_path = Path(latest_path)
        self._initialised = False

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            if not self._initialised:
                self._ensure_schema(conn)
                self._initialised = True
            with conn:
                yield conn
        finally:
            conn.close()

    @staticmethod
    def _ensure_schema(conn: sqlite3.Connection) -> None:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                network_id TEXT NOT NULL,
                fetched_at TEXT NOT NULL,
                ok INTEGER NOT NULL,
                error TEXT,
                raw_sha256 TEXT,
                record_count INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS idx_snapshots_net_id
                ON snapshots(network_id, id DESC);

            CREATE TABLE IF NOT EXISTS outages (
                snapshot_id INTEGER NOT NULL,
                payload TEXT NOT NULL,
                FOREIGN KEY (snapshot_id) REFERENCES snapshots(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_outages_snapshot
                ON outages(snapshot_id);

            CREATE TABLE IF NOT EXISTS postcodes (
                postcode TEXT NOT NULL,
                suburb TEXT NOT NULL,
                network_name TEXT NOT NULL,
                state TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_postcodes_code
                ON postcodes(postcode);

            CREATE TABLE IF NOT EXISTS outage_history (
                network_id TEXT NOT NULL,
                outage_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                cause TEXT NOT NULL DEFAULT '',
                cause_bucket TEXT NOT NULL,
                suburbs TEXT NOT NULL DEFAULT '[]',
                started_at TEXT,
                restored_at TEXT,
                duration_minutes INTEGER NOT NULL,
                customers_affected INTEGER,
                source TEXT NOT NULL,
                recorded_at TEXT NOT NULL,
                PRIMARY KEY (network_id, outage_id)
            );
            CREATE INDEX IF NOT EXISTS idx_history_network
                ON outage_history(network_id, kind);

            CREATE TABLE IF NOT EXISTS outage_episodes (
                network_id TEXT NOT NULL,
                outage_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                cause TEXT NOT NULL DEFAULT '',
                cause_bucket TEXT NOT NULL,
                suburbs TEXT NOT NULL DEFAULT '[]',
                started_at TEXT,
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                seen_count INTEGER NOT NULL DEFAULT 0,
                missing_count INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (network_id, outage_id)
            );

            CREATE TABLE IF NOT EXISTS watches (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                postcode TEXT NOT NULL,
                label TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                last_checked_at TEXT,
                last_event_count INTEGER NOT NULL DEFAULT 0
            );
            CREATE UNIQUE INDEX IF NOT EXISTS idx_watches_postcode_label
                ON watches(postcode, label);
            """
        )

    def init_db(self) -> None:
        """Create database file and tables if they do not exist."""
        with self._connect():
            pass

    def record_snapshot(
        self,
        network_id: str,
        fetched_at: str,
        ok: bool,
        outages: list[Outage],
        error: str | None = None,
        raw_sha256: str | None = None,
    ) -> int:
        """Insert a snapshot and its outages, keeping only the last 30 per network."""
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO snapshots
                    (network_id, fetched_at, ok, error, raw_sha256, record_count)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    network_id,
                    fetched_at,
                    1 if ok else 0,
                    error,
                    raw_sha256,
                    len(outages) if ok else 0,
                ),
            )
            snapshot_id = int(cur.lastrowid)
            if ok and outages:
                conn.executemany(
                    "INSERT INTO outages (snapshot_id, payload) VALUES (?, ?)",
                    [
                        (snapshot_id, json.dumps(item.to_dict(), separators=(",", ":")))
                        for item in outages
                    ],
                )
            self._prune_old_snapshots(conn, network_id)
            return snapshot_id

    @staticmethod
    def _prune_old_snapshots(conn: sqlite3.Connection, network_id: str) -> None:
        old_rows = conn.execute(
            """
            SELECT id FROM snapshots
            WHERE network_id = ?
            ORDER BY id DESC
            LIMIT -1 OFFSET ?
            """,
            (network_id, MAX_SNAPSHOTS_PER_NETWORK),
        ).fetchall()
        if not old_rows:
            return
        ids = [(row["id"],) for row in old_rows]
        conn.executemany("DELETE FROM outages WHERE snapshot_id = ?", ids)
        conn.executemany("DELETE FROM snapshots WHERE id = ?", ids)

    def replace_postcodes(
        self, state: str, rows: list[tuple[str, str, str, str]]
    ) -> int:
        """Replace all stored postcode mappings for a given state."""
        with self._connect() as conn:
            conn.execute("DELETE FROM postcodes WHERE state = ?", (state,))
            conn.executemany(
                """
                INSERT INTO postcodes (postcode, suburb, network_name, state)
                VALUES (?, ?, ?, ?)
                """,
                rows,
            )
            return len(rows)

    def lookup_postcode(self, postcode: str) -> list[tuple[str, str, str]]:
        """Return (suburb, network_name, state) rows from SQLite for a postcode."""
        if not self.db_path.exists():
            return []
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT suburb, network_name, state
                FROM postcodes
                WHERE postcode = ?
                """,
                (postcode,),
            ).fetchall()
            return [(r["suburb"], r["network_name"], r["state"]) for r in rows]

    @staticmethod
    def _watch_from_row(row: sqlite3.Row) -> dict[str, Any]:
        checked_at = row["last_checked_at"]
        return {
            "id": int(row["id"]),
            "postcode": str(row["postcode"]),
            "label": str(row["label"]),
            "created_at": str(row["created_at"]),
            "last_checked_at": (
                str(checked_at) if checked_at is not None else None
            ),
            "last_event_count": int(row["last_event_count"]),
        }

    def add_watch(
        self, postcode: str, label: str = "", *, now: datetime | None = None
    ) -> dict[str, Any]:
        """Insert a watch row; duplicates on (postcode, label) raise."""
        ref_now = ensure_aware(now)
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO watches (postcode, label, created_at)"
                " VALUES (?, ?, ?)",
                (postcode, label, to_iso(ref_now)),
            )
            watch_id = int(cur.lastrowid)
            row = conn.execute(
                "SELECT id, postcode, label, created_at, last_checked_at,"
                " last_event_count FROM watches WHERE id = ?",
                (watch_id,),
            ).fetchone()
            return self._watch_from_row(row)

    def list_watches(self) -> list[dict[str, Any]]:
        """Return every saved watch ordered by id."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, postcode, label, created_at, last_checked_at,"
                " last_event_count FROM watches ORDER BY id"
            ).fetchall()
        return [self._watch_from_row(row) for row in rows]

    def get_watch(self, watch_id: int) -> dict[str, Any] | None:
        """Return one watch by id, or None when it does not exist."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id, postcode, label, created_at, last_checked_at,"
                " last_event_count FROM watches WHERE id = ?",
                (int(watch_id),),
            ).fetchone()
        return None if row is None else self._watch_from_row(row)

    def delete_watch(self, watch_id: int) -> bool:
        """Delete one watch; True when a row was removed."""
        with self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM watches WHERE id = ?", (int(watch_id),)
            )
            return cur.rowcount > 0

    def record_watch_check(
        self, watch_id: int, event_count: int, *, now: datetime | None = None
    ) -> None:
        """Stamp a watch with the time and event count of its latest check."""
        ref_now = ensure_aware(now)
        with self._connect() as conn:
            conn.execute(
                "UPDATE watches SET last_checked_at = ?, last_event_count = ?"
                " WHERE id = ?",
                (to_iso(ref_now), int(event_count), int(watch_id)),
            )

    def list_snapshots(
        self, network_id: str, limit: int = 10
    ) -> list[dict[str, Any]]:
        """Return recent snapshot metadata rows for a network."""
        if not self.db_path.exists():
            return []
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, network_id, fetched_at, ok, error, raw_sha256, record_count
                FROM snapshots
                WHERE network_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (network_id, limit),
            ).fetchall()
            return [
                {
                    "id": r["id"],
                    "network_id": r["network_id"],
                    "fetched_at": r["fetched_at"],
                    "ok": bool(r["ok"]),
                    "error": r["error"],
                    "raw_sha256": r["raw_sha256"],
                    "record_count": r["record_count"],
                }
                for r in rows
            ]

    def get_network_state(
        self, network_id: str, now: datetime | None = None
    ) -> dict[str, Any]:
        """Load current network state with stale-while-error fallback."""
        ref_now = ensure_aware(now)
        if self.db_path.exists():
            state = self._get_network_state_sqlite(network_id, ref_now)
            if state is not None:
                return state
        latest = self.read_latest_json()
        if latest and network_id in latest.get("networks", {}):
            return self._state_from_latest_entry(
                latest["networks"][network_id], ref_now
            )
        return {
            "fetched_at": None,
            "last_attempt_at": None,
            "age_seconds": None,
            "state": "unavailable",
            "ok": False,
            "error": "No data collected yet",
            "record_count": 0,
            "outages": [],
        }

    def _get_network_state_sqlite(
        self, network_id: str, ref_now: datetime
    ) -> dict[str, Any] | None:
        with self._connect() as conn:
            latest = conn.execute(
                """
                SELECT id, fetched_at, ok, error, record_count
                FROM snapshots
                WHERE network_id = ?
                ORDER BY id DESC
                LIMIT 1
                """,
                (network_id,),
            ).fetchone()
            if latest is None:
                return None

            if latest["ok"]:
                outages = self._load_outages(conn, latest["id"])
                fresh = compute_freshness(latest["fetched_at"], True, ref_now, None)
                return {
                    **fresh,
                    "ok": True,
                    "last_attempt_at": latest["fetched_at"],
                    "record_count": len(outages),
                    "outages": outages,
                }

            last_good = conn.execute(
                """
                SELECT id, fetched_at, record_count
                FROM snapshots
                WHERE network_id = ? AND ok = 1
                ORDER BY id DESC
                LIMIT 1
                """,
                (network_id,),
            ).fetchone()
            outages = self._load_outages(conn, last_good["id"]) if last_good else []
            good_fetched_at = last_good["fetched_at"] if last_good else None
            fresh = compute_freshness(
                good_fetched_at,
                False,
                ref_now,
                latest["error"] or "Last fetch failed",
            )
            return {
                **fresh,
                "ok": False,
                "last_attempt_at": latest["fetched_at"],
                "record_count": len(outages),
                "outages": outages,
            }

    @staticmethod
    def _load_outages(
        conn: sqlite3.Connection, snapshot_id: int
    ) -> list[dict[str, Any]]:
        rows = conn.execute(
            "SELECT payload FROM outages WHERE snapshot_id = ? ORDER BY rowid ASC",
            (snapshot_id,),
        ).fetchall()
        return [json.loads(r["payload"]) for r in rows]

    @staticmethod
    def _state_from_latest_entry(
        entry: dict[str, Any], ref_now: datetime
    ) -> dict[str, Any]:
        ok = bool(entry.get("ok", False))
        fetched_at = entry.get("fetched_at")
        error = entry.get("error")
        outages = list(entry.get("outages") or [])
        fresh = compute_freshness(fetched_at, ok, ref_now, error)
        return {
            **fresh,
            "ok": ok,
            "last_attempt_at": entry.get("last_attempt_at") or fetched_at,
            "record_count": len(outages),
            "outages": outages,
        }

    def record_history(self, samples: list[dict[str, Any]]) -> int:
        """Insert completed-outage history samples; return the inserted count.

        Rows are inserted with INSERT OR IGNORE, so repeated collection passes
        never duplicate a row for the same network and outage id.
        """
        inserted = 0
        with self._connect() as conn:
            for sample in samples:
                cause = str(sample.get("cause") or "")
                cause_bucket = str(sample.get("cause_bucket") or "") or bucket_cause(
                    cause
                )
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO outage_history
                        (network_id, outage_id, kind, cause, cause_bucket, suburbs,
                         started_at, restored_at, duration_minutes, customers_affected,
                         source, recorded_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(sample.get("network_id") or ""),
                        str(sample.get("outage_id") or ""),
                        str(sample.get("kind") or "unplanned"),
                        cause,
                        cause_bucket,
                        json.dumps(sample.get("suburbs") or [], ensure_ascii=False),
                        sample.get("started_at"),
                        sample.get("restored_at"),
                        int(sample.get("duration_minutes") or 0),
                        sample.get("customers_affected"),
                        str(sample.get("source") or "feed_actual"),
                        str(sample.get("recorded_at") or ""),
                    ),
                )
                inserted += cur.rowcount
        return inserted

    def history_samples(
        self, network_id: str | None = None, kind: str = "unplanned"
    ) -> list[dict[str, Any]]:
        """Return stored history samples as dicts ordered by started_at ascending.

        Each dict carries the same keys as the input samples, with suburbs
        decoded back from JSON text.
        """
        with self._connect() as conn:
            if network_id is None:
                rows = conn.execute(
                    """
                    SELECT * FROM outage_history
                    WHERE kind = ?
                    ORDER BY started_at ASC
                    """,
                    (kind,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM outage_history
                    WHERE network_id = ? AND kind = ?
                    ORDER BY started_at ASC
                    """,
                    (network_id, kind),
                ).fetchall()
        samples: list[dict[str, Any]] = []
        for row in rows:
            sample = dict(row)
            try:
                sample["suburbs"] = json.loads(sample.get("suburbs") or "[]")
            except json.JSONDecodeError:
                sample["suburbs"] = []
            samples.append(sample)
        return samples

    def track_episodes(
        self, network_id: str, outages: list[dict[str, Any]], fetched_at: str
    ) -> int:
        """Track active unplanned episodes and close ones that vanish twice.

        Called only after a successful snapshot. Every current unplanned outage
        is upserted as an episode; stored episodes missing from the current
        list have their missing_count incremented. An episode closes when its
        missing_count reaches 2: the duration from started_at (or first_seen_at
        when started_at is missing) to last_seen_at is computed and stored as
        an "observed_close" history sample when it falls inside the sane
        duration range, then the episode row is deleted. All timestamps come
        from the arguments; nothing here reads the current time.
        """
        current_ids: set[str] = set()
        closed = 0
        with self._connect() as conn:
            for outage in outages:
                if outage.get("kind") != "unplanned":
                    continue
                outage_id = str(outage.get("id") or "")
                if not outage_id:
                    continue
                current_ids.add(outage_id)
                cause = str(outage.get("cause") or "")
                cause_bucket = str(outage.get("cause_bucket") or "") or bucket_cause(
                    cause
                )
                suburbs = json.dumps(outage.get("suburbs") or [], ensure_ascii=False)
                conn.execute(
                    """
                    INSERT INTO outage_episodes
                        (network_id, outage_id, kind, cause, cause_bucket, suburbs,
                         started_at, first_seen_at, last_seen_at, seen_count, missing_count)
                    VALUES (?, ?, 'unplanned', ?, ?, ?, ?, ?, ?, 1, 0)
                    ON CONFLICT(network_id, outage_id) DO UPDATE SET
                        cause = excluded.cause,
                        cause_bucket = excluded.cause_bucket,
                        suburbs = excluded.suburbs,
                        started_at = excluded.started_at,
                        last_seen_at = excluded.last_seen_at,
                        seen_count = seen_count + 1,
                        missing_count = 0
                    """,
                    (
                        network_id,
                        outage_id,
                        cause,
                        cause_bucket,
                        suburbs,
                        outage.get("started_at"),
                        fetched_at,
                        fetched_at,
                    ),
                )
            if current_ids:
                placeholders = ",".join("?" for _ in current_ids)
                conn.execute(
                    f"""
                    UPDATE outage_episodes
                    SET missing_count = missing_count + 1
                    WHERE network_id = ? AND kind = 'unplanned'
                      AND outage_id NOT IN ({placeholders})
                    """,
                    (network_id, *sorted(current_ids)),
                )
            else:
                conn.execute(
                    """
                    UPDATE outage_episodes
                    SET missing_count = missing_count + 1
                    WHERE network_id = ? AND kind = 'unplanned'
                    """,
                    (network_id,),
                )
            rows = conn.execute(
                """
                SELECT * FROM outage_episodes
                WHERE network_id = ? AND kind = 'unplanned' AND missing_count >= 2
                ORDER BY outage_id ASC
                """,
                (network_id,),
            ).fetchall()
            for row in rows:
                start_at = row["started_at"] or row["first_seen_at"]
                end_at = row["last_seen_at"]
                start_dt = parse_iso_offset_time(start_at)
                end_dt = parse_iso_offset_time(end_at)
                if start_dt is not None and end_dt is not None:
                    duration = int(round((end_dt - start_dt).total_seconds() / 60))
                    if MIN_DURATION_MINUTES <= duration <= MAX_DURATION_MINUTES:
                        conn.execute(
                            """
                            INSERT OR IGNORE INTO outage_history
                                (network_id, outage_id, kind, cause, cause_bucket,
                                 suburbs, started_at, restored_at, duration_minutes,
                                 customers_affected, source, recorded_at)
                            VALUES (?, ?, 'unplanned', ?, ?, ?, ?, ?, ?, NULL,
                                    'observed_close', ?)
                            """,
                            (
                                row["network_id"],
                                row["outage_id"],
                                row["cause"],
                                row["cause_bucket"],
                                row["suburbs"],
                                start_at,
                                end_at,
                                duration,
                                fetched_at,
                            ),
                        )
                conn.execute(
                    "DELETE FROM outage_episodes WHERE network_id = ? AND outage_id = ?",
                    (row["network_id"], row["outage_id"]),
                )
                closed += 1
        return closed

    def write_latest_json(
        self,
        now: datetime | None = None,
        sample_data: bool = False,
        path: str | Path | None = None,
    ) -> Path:
        """Write static latest.json snapshot for every collected network."""
        ref_now = ensure_aware(now)
        target = Path(path) if path is not None else self.latest_path
        target.parent.mkdir(parents=True, exist_ok=True)
        networks_payload: dict[str, Any] = {}
        for net in collected_networks():
            state = self.get_network_state(net.id, ref_now)
            summary = build_summary(self.history_samples(net.id))
            outages_payload: list[dict[str, Any]] = []
            for outage in state["outages"]:
                item = copy.deepcopy(outage)
                item["estimate"] = estimate_for_outage(item, summary)
                outages_payload.append(item)
            networks_payload[net.id] = {
                "network_id": net.id,
                "network_name": net.name,
                "ok": state["ok"],
                "state": state["state"],
                "fetched_at": state["fetched_at"],
                "last_attempt_at": state["last_attempt_at"],
                "error": state["error"],
                "record_count": state["record_count"],
                "source_url": net.source_url,
                "outages": outages_payload,
                "estimates": summary,
            }
        doc = {
            "generated_at": to_iso(ref_now),
            "sample_data": sample_data,
            "networks": networks_payload,
        }
        target.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        return target

    def read_latest_json(
        self, path: str | Path | None = None
    ) -> dict[str, Any] | None:
        """Read latest.json if present and valid, else return None."""
        target = Path(path) if path is not None else self.latest_path
        if not target.exists():
            return None
        try:
            return json.loads(target.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
