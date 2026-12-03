"""Manifest (SQLite): the single source of truth for every item's state.

Notes for callers
-----------------
* ``transition()`` is the ONLY code path that writes ``items.state`` (CLAUDE.md rule 6).
  The schema also carries a trigger so a raw UPDATE cannot reach ``safe_to_delete`` from
  anywhere but ``verified``.
* Live Photo unit rule: ``transition(path, SAFE_TO_DELETE)`` succeeds only if EVERY member
  of the item's unit is ``verified`` (or already ``safe_to_delete``), and then moves ALL
  members in one transaction. Symmetrically, ``SAFE_TO_DELETE -> VERIFIED`` on one member
  demotes every safe member of the unit, so a unit is never half safe. Callers therefore
  never need (and cannot get) a partially safe unit.
* ``events`` is append-only, enforced by triggers.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from ios_sync.types import ItemRow, ItemState, Unit, VerifyResult

S = ItemState

ALLOWED_TRANSITIONS: dict[ItemState, frozenset[ItemState]] = {
    S.DISCOVERED: frozenset({S.COPYING}),
    S.COPYING: frozenset({S.COPIED, S.FAILED}),
    S.COPIED: frozenset({S.VERIFIED, S.FAILED}),
    S.FAILED: frozenset({S.COPYING}),
    S.ADOPTED: frozenset({S.VERIFIED}),
    S.VERIFIED: frozenset({S.SAFE_TO_DELETE}),
    S.SAFE_TO_DELETE: frozenset({S.VERIFIED, S.DELETED_CONFIRMED}),
    S.DELETED_CONFIRMED: frozenset(),
}

# Columns transition() may set alongside the state change. "state" is deliberately absent.
_SETTABLE_FIELDS = frozenset(
    {
        "sha256",
        "dest_path",
        "chunk_id",
        "flags",
        "capture_date",
        "utc_offset_minutes",
        "date_source",
        "last_error",
    }
)

_SCHEMA_PATH = Path(__file__).with_name("schema.sql")


class IllegalTransition(ValueError):
    """Raised when a state change is not allowed by the transition table or unit rule."""


def _now() -> str:
    return datetime.now(UTC).isoformat()


class Manifest:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        # isolation_level=None: we manage transactions explicitly.
        self._db = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.execute("PRAGMA synchronous=FULL")
        self._db.executescript(_SCHEMA_PATH.read_text(encoding="utf-8"))

    def close(self) -> None:
        with self._lock:
            self._db.close()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self._db
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            else:
                self._db.execute("COMMIT")

    # ---- rows -----------------------------------------------------------------------

    @staticmethod
    def _row_to_item(r: sqlite3.Row) -> ItemRow:
        return ItemRow(
            device_path=r["device_path"],
            unit_id=r["unit_id"],
            state=ItemState(r["state"]),
            size=r["size"],
            sha256=r["sha256"],
            dest_path=r["dest_path"],
            chunk_id=r["chunk_id"],
            flags=json.loads(r["flags"]),
        )

    # ---- contract methods -----------------------------------------------------------

    def upsert_discovered(self, units: Iterable[Unit]) -> None:
        """Insert unknown units/files as DISCOVERED. Known files are left untouched
        (state, hash and chunk are never reset by a rescan)."""
        now = _now()
        with self._tx() as db:
            for unit in units:
                db.execute(
                    "INSERT OR IGNORE INTO units (unit_id, kind, created_at) VALUES (?, ?, ?)",
                    (unit.unit_id, unit.kind, now),
                )
                for f in unit.files:
                    db.execute(
                        "INSERT OR IGNORE INTO items"
                        " (device_path, unit_id, state, size, updated_at) VALUES (?, ?, ?, ?, ?)",
                        (f.path, unit.unit_id, S.DISCOVERED.value, f.size, now),
                    )

    def get_item(self, device_path: str) -> ItemRow | None:
        with self._lock:
            r = self._db.execute(
                "SELECT * FROM items WHERE device_path = ?", (device_path,)
            ).fetchone()
        return self._row_to_item(r) if r else None

    def items_in_state(self, state: ItemState, chunk_id: str | None = None) -> list[ItemRow]:
        sql = "SELECT * FROM items WHERE state = ?"
        args: list[object] = [ItemState(state).value]
        if chunk_id is not None:
            sql += " AND chunk_id = ?"
            args.append(chunk_id)
        with self._lock:
            rows = self._db.execute(sql + " ORDER BY device_path", args).fetchall()
        return [self._row_to_item(r) for r in rows]

    def transition(self, device_path: str, new: ItemState, **fields: object) -> None:
        """Move one item to ``new``, enforcing the table in docs/INTERFACES.md.

        ``fields`` may set sha256, dest_path, chunk_id, flags (list[str]), capture_date
        (datetime or ISO str), utc_offset_minutes, date_source, last_error. Anything else
        (including ``state``) raises TypeError. Raises IllegalTransition on illegal moves,
        KeyError for unknown items. All-or-nothing, and logged to ``events``.
        """
        new = ItemState(new)
        unknown = set(fields) - _SETTABLE_FIELDS
        if unknown:
            raise TypeError(f"transition() cannot set: {sorted(unknown)}")
        values = self._encode_fields(fields)

        with self._tx() as db:
            row = db.execute("SELECT * FROM items WHERE device_path = ?", (device_path,)).fetchone()
            if row is None:
                raise KeyError(device_path)
            old = ItemState(row["state"])
            if new not in ALLOWED_TRANSITIONS[old]:
                raise IllegalTransition(f"{device_path}: {old.value} -> {new.value} is not allowed")

            members = db.execute(
                "SELECT device_path, state FROM items WHERE unit_id = ?", (row["unit_id"],)
            ).fetchall()
            cascade: list[str] = []  # other unit members moved together with this one

            if new is S.SAFE_TO_DELETE:
                effective_sha = values.get("sha256", row["sha256"])
                if not effective_sha:
                    raise IllegalTransition(f"{device_path}: no sha256 recorded; cannot be safe")
                for m in members:
                    if m["device_path"] == device_path:
                        continue
                    if m["state"] == S.VERIFIED.value:
                        if not db.execute(
                            "SELECT sha256 FROM items WHERE device_path = ?", (m["device_path"],)
                        ).fetchone()["sha256"]:
                            raise IllegalTransition(
                                f"{m['device_path']}: no sha256 recorded; cannot be safe"
                            )
                        cascade.append(m["device_path"])
                    elif m["state"] != S.SAFE_TO_DELETE.value:
                        raise IllegalTransition(
                            f"{device_path}: unit member {m['device_path']} is {m['state']}; "
                            "all members must be verified"
                        )
                    # members already safe are fine; they stay safe
            elif old is S.SAFE_TO_DELETE and new is S.VERIFIED:
                cascade = [
                    m["device_path"]
                    for m in members
                    if m["device_path"] != device_path and m["state"] == S.SAFE_TO_DELETE.value
                ]

            now = _now()
            assignments = ", ".join(f"{k} = ?" for k in values)
            sql = "UPDATE items SET state = ?, updated_at = ?"
            if assignments:
                sql += ", " + assignments
            db.execute(
                sql + " WHERE device_path = ?", [new.value, now, *values.values(), device_path]
            )
            for other_path in cascade:
                db.execute(
                    "UPDATE items SET state = ?, updated_at = ? WHERE device_path = ?",
                    (new.value, now, other_path),
                )
            cascade_old = S.VERIFIED if new is S.SAFE_TO_DELETE else S.SAFE_TO_DELETE
            self._event(
                db,
                "transition",
                {"device_path": device_path, "from": old.value, "to": new.value},
            )
            for other_path in cascade:
                self._event(
                    db,
                    "transition",
                    {
                        "device_path": other_path,
                        "from": cascade_old.value,
                        "to": new.value,
                        "cascade_from": device_path,
                    },
                )

    @staticmethod
    def _encode_fields(fields: dict[str, object]) -> dict[str, object]:
        out: dict[str, object] = {}
        for k, v in fields.items():
            if k == "flags":
                v = json.dumps(list(v))  # type: ignore[call-overload]
            elif k == "capture_date" and isinstance(v, datetime):
                v = v.isoformat()
            elif k == "dest_path" and v is not None:
                v = str(v)
            elif k == "sha256" and v is not None:
                v = str(v).lower()
            out[k] = v
        return out

    def record_verify(self, device_path: str, result: VerifyResult) -> None:
        """Store the outcome of a verification (hash, dest path, per-check results, error).

        Does NOT change state; the caller then calls transition(). A failed result never
        overwrites a previously recorded sha256/dest_path.
        """
        with self._tx() as db:
            row = db.execute(
                "SELECT device_path FROM items WHERE device_path = ?", (device_path,)
            ).fetchone()
            if row is None:
                raise KeyError(device_path)
            checks = json.dumps(result.checks)
            if result.ok:
                db.execute(
                    "UPDATE items SET sha256 = COALESCE(?, sha256),"
                    " dest_path = COALESCE(?, dest_path), verify_checks = ?, last_error = NULL,"
                    " updated_at = ? WHERE device_path = ?",
                    (
                        result.sha256.lower() if result.sha256 else None,
                        str(result.dest_path) if result.dest_path else None,
                        checks,
                        _now(),
                        device_path,
                    ),
                )
            else:
                db.execute(
                    "UPDATE items SET verify_checks = ?, last_error = ?, updated_at = ?"
                    " WHERE device_path = ?",
                    (checks, result.error or "verification failed", _now(), device_path),
                )
            self._event(
                db,
                "verify",
                {
                    "device_path": device_path,
                    "ok": result.ok,
                    "checks": result.checks,
                    "error": result.error,
                },
            )

    def assign_chunk(self, unit_id: str, chunk_id: str) -> None:
        """Assign a unit and all its member items to a chunk (created if new)."""
        now = _now()
        with self._tx() as db:
            if db.execute("SELECT 1 FROM units WHERE unit_id = ?", (unit_id,)).fetchone() is None:
                raise KeyError(unit_id)
            db.execute(
                "INSERT OR IGNORE INTO chunks (chunk_id, created_at) VALUES (?, ?)", (chunk_id, now)
            )
            db.execute("UPDATE units SET chunk_id = ? WHERE unit_id = ?", (chunk_id, unit_id))
            db.execute(
                "UPDATE items SET chunk_id = ?, updated_at = ? WHERE unit_id = ?",
                (chunk_id, now, unit_id),
            )

    def log_event(self, kind: str, detail: dict) -> None:
        with self._tx() as db:
            self._event(db, kind, detail)

    @staticmethod
    def _event(db: sqlite3.Connection, kind: str, detail: dict) -> None:
        db.execute(
            "INSERT INTO events (ts, kind, detail) VALUES (?, ?, ?)",
            (_now(), kind, json.dumps(detail, default=str)),
        )

    def backup(self, dest_dir: Path) -> Path:
        """Write a timestamped, consistent copy of the db (sqlite backup API); return its path."""
        dest_dir = Path(dest_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S_%fZ")
        dest = dest_dir / f"manifest-{stamp}.db"
        target = sqlite3.connect(dest)
        try:
            with self._lock:
                self._db.backup(target)
        finally:
            target.close()
        return dest

    # ---- additions (documented in the T04 report) ------------------------------------

    def list_items(self) -> list[ItemRow]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM items ORDER BY device_path").fetchall()
        return [self._row_to_item(r) for r in rows]

    def unit_members(self, unit_id: str) -> list[ItemRow]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM items WHERE unit_id = ? ORDER BY device_path", (unit_id,)
            ).fetchall()
        return [self._row_to_item(r) for r in rows]

    def chunk_items(self, chunk_id: str) -> list[ItemRow]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM items WHERE chunk_id = ? ORDER BY device_path", (chunk_id,)
            ).fetchall()
        return [self._row_to_item(r) for r in rows]

    def add_adopted(self, path: str, sha256: str, size: int) -> None:
        """Record a laptop file from the adopted archive (upsert by path)."""
        with self._tx() as db:
            db.execute(
                "INSERT INTO adopted (path, sha256, size) VALUES (?, ?, ?)"
                " ON CONFLICT(path) DO UPDATE SET sha256 = excluded.sha256, size = excluded.size",
                (str(path), sha256.lower(), size),
            )

    def adopted_by_sha(self, sha256: str) -> list[tuple[str, int]]:
        """Return (path, size) of adopted files with this hash."""
        with self._lock:
            rows = self._db.execute(
                "SELECT path, size FROM adopted WHERE sha256 = ? ORDER BY path", (sha256.lower(),)
            ).fetchall()
        return [(r["path"], r["size"]) for r in rows]

    def list_adopted(self) -> list[tuple[str, str, int]]:
        """Return (path, sha256, size) for every adopted file."""
        with self._lock:
            rows = self._db.execute(
                "SELECT path, sha256, size FROM adopted ORDER BY path"
            ).fetchall()
        return [(r["path"], r["sha256"], r["size"]) for r in rows]

    def events(self, kind: str | None = None) -> list[dict]:
        """Read the audit log (oldest first)."""
        sql, args = "SELECT id, ts, kind, detail FROM events", []
        if kind is not None:
            sql, args = sql + " WHERE kind = ?", [kind]
        with self._lock:
            rows = self._db.execute(sql + " ORDER BY id", args).fetchall()
        return [
            {"id": r["id"], "ts": r["ts"], "kind": r["kind"], "detail": json.loads(r["detail"])}
            for r in rows
        ]
