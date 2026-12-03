from __future__ import annotations

import itertools
import sqlite3
from pathlib import Path

import pytest

from ios_sync.manifest.db import ALLOWED_TRANSITIONS, IllegalTransition, Manifest
from ios_sync.types import DeviceFile, ItemState, Unit, VerifyResult

S = ItemState
SHA_A = "a" * 64
SHA_B = "b" * 64


def mk_unit(uid: str, *paths: str, kind: str = "photo") -> Unit:
    return Unit(uid, tuple(DeviceFile(p, 100, None) for p in paths), kind)  # type: ignore[arg-type]


@pytest.fixture
def m(tmp_path: Path) -> Manifest:
    mf = Manifest(tmp_path / "data" / "manifest.db")
    mf.upsert_discovered(
        [
            mk_unit("u1", "DCIM/100APPLE/IMG_0001.HEIC"),
            mk_unit(
                "u2",
                "DCIM/100APPLE/IMG_0002.HEIC",
                "DCIM/100APPLE/IMG_0002.MOV",
                kind="live_photo",
            ),
        ]
    )
    return mf


P1 = "DCIM/100APPLE/IMG_0001.HEIC"
P2H = "DCIM/100APPLE/IMG_0002.HEIC"
P2M = "DCIM/100APPLE/IMG_0002.MOV"

# Shortest legal route from DISCOVERED to each state.
ROUTES: dict[ItemState, list[ItemState]] = {
    S.DISCOVERED: [],
    S.COPYING: [S.COPYING],
    S.COPIED: [S.COPYING, S.COPIED],
    S.FAILED: [S.COPYING, S.FAILED],
    S.VERIFIED: [S.COPYING, S.COPIED, S.VERIFIED],
    S.SAFE_TO_DELETE: [S.COPYING, S.COPIED, S.VERIFIED, S.SAFE_TO_DELETE],
    S.DELETED_CONFIRMED: [S.COPYING, S.COPIED, S.VERIFIED, S.SAFE_TO_DELETE, S.DELETED_CONFIRMED],
}


def drive(m: Manifest, path: str, route: list[ItemState]) -> None:
    for st in route:
        extra = {"sha256": SHA_A} if st is S.COPIED else {}
        m.transition(path, st, **extra)


def test_wal_and_schema(m: Manifest) -> None:
    assert m._db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    for table in ("items", "units", "chunks", "events", "adopted"):
        m._db.execute(f"SELECT 1 FROM {table}")


def test_upsert_discovered_idempotent_and_preserves_state(m: Manifest) -> None:
    drive(m, P1, ROUTES[S.COPIED])
    m.upsert_discovered([mk_unit("u1", P1)])
    item = m.get_item(P1)
    assert item is not None and item.state is S.COPIED and item.sha256 == SHA_A
    assert len(m.list_items()) == 3
    assert m.get_item("nope") is None
    assert {i.device_path for i in m.unit_members("u2")} == {P2H, P2M}


@pytest.mark.parametrize(
    ("old", "new"),
    [(o, n) for o, ns in ALLOWED_TRANSITIONS.items() for n in ns],
)
def test_every_legal_transition(m: Manifest, old: ItemState, new: ItemState) -> None:
    if old is S.ADOPTED:
        m._db.execute("UPDATE items SET state='adopted' WHERE device_path=?", (P1,))
    else:
        drive(m, P1, ROUTES[old])
    m.transition(P1, new)
    item = m.get_item(P1)
    assert item is not None and item.state is new


def test_table_matches_spec() -> None:
    legal = {(o, n) for o, ns in ALLOWED_TRANSITIONS.items() for n in ns}
    assert legal == {
        (S.DISCOVERED, S.COPYING),
        (S.COPYING, S.COPIED),
        (S.COPYING, S.FAILED),
        (S.COPIED, S.VERIFIED),
        (S.COPIED, S.FAILED),
        (S.FAILED, S.COPYING),
        (S.ADOPTED, S.VERIFIED),
        (S.VERIFIED, S.SAFE_TO_DELETE),
        (S.SAFE_TO_DELETE, S.VERIFIED),
        (S.SAFE_TO_DELETE, S.DELETED_CONFIRMED),
    }


@pytest.mark.parametrize(
    ("old", "new"),
    [(o, n) for o, n in itertools.product(S, S) if n not in ALLOWED_TRANSITIONS[o]],
)
def test_every_illegal_transition(m: Manifest, old: ItemState, new: ItemState) -> None:
    if old is S.ADOPTED:
        m._db.execute("UPDATE items SET state='adopted' WHERE device_path=?", (P1,))
    else:
        drive(m, P1, ROUTES[old])
    with pytest.raises(IllegalTransition):
        m.transition(P1, new, sha256=SHA_B)
    item = m.get_item(P1)
    assert item is not None and item.state is old
    assert item.sha256 != SHA_B  # failed transition left no partial write


def test_transition_unknown_item_and_fields(m: Manifest) -> None:
    with pytest.raises(KeyError):
        m.transition("missing", S.COPYING)
    with pytest.raises(TypeError):
        m.transition(P1, S.COPYING, state="safe_to_delete")
    with pytest.raises(TypeError):
        m.transition(P1, S.COPYING, bogus=1)
    item = m.get_item(P1)
    assert item is not None and item.state is S.DISCOVERED


def test_transition_sets_fields_and_logs(m: Manifest) -> None:
    m.transition(P1, S.COPYING)
    m.transition(
        P1, S.COPIED, sha256=SHA_A.upper(), dest_path=r"C:\a\b.heic", flags=["date_fallback"]
    )
    item = m.get_item(P1)
    assert item is not None
    assert (item.sha256, item.dest_path, item.flags) == (SHA_A, r"C:\a\b.heic", ["date_fallback"])
    evs = [e for e in m.events("transition") if e["detail"]["device_path"] == P1]
    assert [(e["detail"]["from"], e["detail"]["to"]) for e in evs] == [
        ("discovered", "copying"),
        ("copying", "copied"),
    ]


def test_safe_requires_sha(m: Manifest) -> None:
    for st in (S.COPYING, S.COPIED, S.VERIFIED):
        m.transition(P1, st)
    with pytest.raises(IllegalTransition):
        m.transition(P1, S.SAFE_TO_DELETE)
    m.transition(P1, S.SAFE_TO_DELETE, sha256=SHA_A)


def test_raw_sql_cannot_reach_safe(m: Manifest) -> None:
    with pytest.raises(sqlite3.DatabaseError):
        m._db.execute("UPDATE items SET state='safe_to_delete' WHERE device_path=?", (P1,))
    with pytest.raises(sqlite3.DatabaseError):
        m._db.execute(
            "INSERT INTO items (device_path, unit_id, state, size, updated_at)"
            " VALUES ('x', 'u1', 'safe_to_delete', 1, 'now')"
        )


# ---- Live Photo unit rule ----------------------------------------------------------


def test_unit_not_safe_until_all_members_verified(m: Manifest) -> None:
    drive(m, P2H, ROUTES[S.VERIFIED])
    m.transition(P2M, S.COPYING)
    m.transition(P2M, S.COPIED, sha256=SHA_B)
    with pytest.raises(IllegalTransition):
        m.transition(P2H, S.SAFE_TO_DELETE)
    assert m.get_item(P2H).state is S.VERIFIED  # type: ignore[union-attr]
    assert m.items_in_state(S.SAFE_TO_DELETE) == []


def test_unit_becomes_safe_together(m: Manifest) -> None:
    drive(m, P2H, ROUTES[S.VERIFIED])
    drive(m, P2M, ROUTES[S.VERIFIED])
    m.transition(P2H, S.SAFE_TO_DELETE)
    assert {i.device_path for i in m.items_in_state(S.SAFE_TO_DELETE)} == {P2H, P2M}
    # members never half safe: demoting one demotes both
    m.transition(P2M, S.VERIFIED)
    assert m.items_in_state(S.SAFE_TO_DELETE) == []
    assert {i.device_path for i in m.items_in_state(S.VERIFIED)} == {P2H, P2M}


def test_unit_member_without_sha_blocks_safe(m: Manifest) -> None:
    drive(m, P2H, ROUTES[S.VERIFIED])
    for st in (S.COPYING, S.COPIED, S.VERIFIED):
        m.transition(P2M, st)  # no sha recorded
    with pytest.raises(IllegalTransition):
        m.transition(P2H, S.SAFE_TO_DELETE)
    assert m.items_in_state(S.SAFE_TO_DELETE) == []


def test_unit_deleted_confirmed_per_item(m: Manifest) -> None:
    drive(m, P2H, ROUTES[S.VERIFIED])
    drive(m, P2M, ROUTES[S.VERIFIED])
    m.transition(P2H, S.SAFE_TO_DELETE)
    m.transition(P2H, S.DELETED_CONFIRMED)
    assert m.get_item(P2M).state is S.SAFE_TO_DELETE  # type: ignore[union-attr]
    m.transition(P2M, S.DELETED_CONFIRMED)


# ---- chunks, verify, events, adopted -------------------------------------------------


def test_assign_chunk_covers_whole_unit(m: Manifest) -> None:
    m.assign_chunk("u2", "2024-12")
    assert {i.device_path for i in m.chunk_items("2024-12")} == {P2H, P2M}
    drive(m, P2H, ROUTES[S.COPYING])
    assert [i.device_path for i in m.items_in_state(S.COPYING, "2024-12")] == [P2H]
    assert m.items_in_state(S.COPYING, "other") == []
    with pytest.raises(KeyError):
        m.assign_chunk("nope", "2024-12")


def test_record_verify(m: Manifest) -> None:
    drive(m, P1, ROUTES[S.COPIED])
    dest = Path("C:/arch/2024/12/a.heic")
    m.record_verify(P1, VerifyResult(True, SHA_B.upper(), dest, {"size": True}, None))
    item = m.get_item(P1)
    assert item is not None and item.sha256 == SHA_B and item.dest_path == str(dest)
    assert item.state is S.COPIED  # record_verify never changes state
    m.record_verify(P1, VerifyResult(False, SHA_A, None, {"size": False}, "short read"))
    item = m.get_item(P1)
    assert item is not None and item.sha256 == SHA_B  # failure keeps the good hash
    assert any(e["detail"]["ok"] is False for e in m.events("verify"))
    with pytest.raises(KeyError):
        m.record_verify("nope", VerifyResult(True, None, None, {}, None))


def test_events_append_only(m: Manifest) -> None:
    m.log_event("note", {"a": 1})
    assert m.events("note")[0]["detail"] == {"a": 1}
    with pytest.raises(sqlite3.DatabaseError):
        m._db.execute("UPDATE events SET kind='x'")
    with pytest.raises(sqlite3.DatabaseError):
        m._db.execute("DELETE FROM events")
    assert len(m.events("note")) == 1


def test_adopted(m: Manifest) -> None:
    m.add_adopted(r"C:\from_iphone\a.jpg", SHA_A.upper(), 5)
    m.add_adopted(r"C:\from_iphone\b.jpg", SHA_A, 5)
    m.add_adopted(r"C:\from_iphone\a.jpg", SHA_A, 6)  # upsert
    assert m.adopted_by_sha(SHA_A) == [(r"C:\from_iphone\a.jpg", 6), (r"C:\from_iphone\b.jpg", 5)]
    assert m.adopted_by_sha(SHA_B) == []
    assert len(m.list_adopted()) == 2


# ---- backup / restore --------------------------------------------------------------


def test_backup_and_restore(m: Manifest, tmp_path: Path) -> None:
    drive(m, P1, ROUTES[S.VERIFIED])
    m.add_adopted("C:/x.jpg", SHA_A, 1)
    m.log_event("note", {})
    b1 = m.backup(tmp_path / "backups")
    b2 = m.backup(tmp_path / "backups")
    assert b1 != b2 and b1.parent == tmp_path / "backups" and b1.name.startswith("manifest-")
    m.transition(P1, S.SAFE_TO_DELETE)  # change after backup

    restored = Manifest(b1)
    item = restored.get_item(P1)
    assert item is not None and item.state is S.VERIFIED
    assert restored.adopted_by_sha(SHA_A)
    assert len(restored.list_items()) == 3
    assert len(restored.events("note")) == 1
    # source untouched, restore usable
    assert m.get_item(P1).state is S.SAFE_TO_DELETE  # type: ignore[union-attr]
    restored.transition(P1, S.SAFE_TO_DELETE)
