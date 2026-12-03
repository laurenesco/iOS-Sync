from __future__ import annotations

import random
from datetime import datetime

from ios_sync.engine.chunks import _suffix, plan_chunks
from ios_sync.engine.pairing import group_units
from ios_sync.types import CaptureDate, DateSource, DeviceFile, Unit


def cd(y: int, m: int, d: int = 1, h: int = 0) -> CaptureDate:
    return CaptureDate(datetime(y, m, d, h), None, DateSource.EXIF)


def mk(name: str, size: int = 10) -> Unit:
    return group_units([DeviceFile(f"DCIM/100APPLE/{name}.JPG", size, None)])[0]


def ids(chunks) -> list[str]:
    return [c.chunk_id for c in chunks]


def test_groups_by_month_with_plain_ids() -> None:
    items = [(mk("A"), cd(2024, 12, 5)), (mk("B"), cd(2024, 11, 30)), (mk("C"), cd(2024, 12, 1))]
    chunks = plan_chunks(items)
    assert ids(chunks) == ["2024-11", "2024-12"]
    assert [len(c.units) for c in chunks] == [1, 2]


def test_exactly_at_file_cap_is_not_split() -> None:
    items = [(mk(f"I{i}"), cd(2024, 1, 1, 0)) for i in range(4)]
    assert ids(plan_chunks(items, max_files=4)) == ["2024-01"]


def test_split_by_files() -> None:
    items = [(mk(f"I{i}"), cd(2024, 1, 1 + i)) for i in range(5)]
    chunks = plan_chunks(items, max_files=2)
    assert ids(chunks) == ["2024-01-a", "2024-01-b", "2024-01-c"]
    assert [len(c.units) for c in chunks] == [2, 2, 1]


def test_split_by_bytes() -> None:
    items = [(mk(f"I{i}", 40), cd(2024, 3, 1 + i)) for i in range(5)]
    chunks = plan_chunks(items, max_bytes=100)
    assert [len(c.units) for c in chunks] == [2, 2, 1]
    assert ids(chunks) == ["2024-03-a", "2024-03-b", "2024-03-c"]
    for c in chunks:
        assert sum(f.size for u in c.units for f in u.files) <= 100


def test_bytes_exactly_at_cap_fits() -> None:
    items = [(mk("A", 50), cd(2024, 3, 1)), (mk("B", 50), cd(2024, 3, 2))]
    assert ids(plan_chunks(items, max_bytes=100)) == ["2024-03"]


def test_unit_size_is_sum_of_members_and_counts_all_files() -> None:
    live = group_units(
        [
            DeviceFile("DCIM/100APPLE/IMG_1.HEIC", 30, None),
            DeviceFile("DCIM/100APPLE/IMG_1.MOV", 30, None),
        ]
    )[0]
    other = mk("B", 30)
    # Live Photo (60 bytes, 2 files) + 30 bytes exceeds 80 bytes.
    chunks = plan_chunks([(live, cd(2024, 5, 1)), (other, cd(2024, 5, 2))], max_bytes=80)
    assert ids(chunks) == ["2024-05-a", "2024-05-b"]
    # Same by file count: 2 + 1 > 2.
    chunks = plan_chunks([(live, cd(2024, 5, 1)), (other, cd(2024, 5, 2))], max_files=2)
    assert ids(chunks) == ["2024-05-a", "2024-05-b"]


def test_live_photo_halves_is_one_unit_placed_by_unit_date() -> None:
    live = group_units(
        [
            DeviceFile("DCIM/100APPLE/IMG_9.HEIC", 10, None),
            DeviceFile("DCIM/100APPLE/IMG_9.MOV", 10, None),
        ]
    )[0]
    # The unit's capture date is 31 Jan 23:59; a half could have been Feb 1 UTC.
    items = [(live, cd(2024, 1, 31, 23)), (mk("X"), cd(2024, 2, 1, 0))]
    chunks = plan_chunks(items)
    assert ids(chunks) == ["2024-01", "2024-02"]
    assert chunks[0].units == [live]
    assert sum(len(c.units) for c in chunks) == 2


def test_oversize_single_unit_gets_own_chunk() -> None:
    big = mk("BIG", 500)
    items = [
        (mk("A", 10), cd(2024, 6, 1)),
        (big, cd(2024, 6, 2)),
        (mk("C", 10), cd(2024, 6, 3)),
    ]
    chunks = plan_chunks(items, max_bytes=100)
    assert ids(chunks) == ["2024-06-a", "2024-06-b", "2024-06-c"]
    assert chunks[1].units == [big]


def test_oversize_only_unit_in_month_keeps_plain_id() -> None:
    chunks = plan_chunks([(mk("BIG", 500), cd(2024, 6, 2))], max_bytes=100)
    assert ids(chunks) == ["2024-06"]


def test_oversize_by_file_count_never_split() -> None:
    live = group_units(
        [
            DeviceFile("DCIM/100APPLE/IMG_1.HEIC", 1, None),
            DeviceFile("DCIM/100APPLE/IMG_1.MOV", 1, None),
        ]
    )[0]
    chunks = plan_chunks([(live, cd(2024, 6, 2))], max_files=1)
    assert len(chunks) == 1
    assert len(chunks[0].units[0].files) == 2


def test_suffix_sequence() -> None:
    assert [_suffix(i) for i in (0, 1, 25, 26, 27, 51, 52, 701, 702)] == [
        "a",
        "b",
        "z",
        "aa",
        "ab",
        "az",
        "ba",
        "zz",
        "aaa",
    ]


def test_more_than_26_chunks_uses_two_letters() -> None:
    items = [(mk(f"I{i:03d}"), cd(2024, 7, 1, 0)) for i in range(28)]
    chunks = plan_chunks(items, max_files=1)
    assert ids(chunks)[:2] == ["2024-07-a", "2024-07-b"]
    assert ids(chunks)[25:] == ["2024-07-z", "2024-07-aa", "2024-07-ab"]
    assert len(set(ids(chunks))) == 28


def test_stable_under_shuffle() -> None:
    items = [(mk(f"I{i:02d}", 7 + i), cd(2024, 1 + i % 3, 1 + i % 5, i % 4)) for i in range(40)]
    baseline = plan_chunks(items, max_files=4, max_bytes=60)
    rng = random.Random(1)
    for _ in range(5):
        shuffled = items[:]
        rng.shuffle(shuffled)
        again = plan_chunks(shuffled, max_files=4, max_bytes=60)
        assert [(c.chunk_id, [u.unit_id for u in c.units]) for c in again] == [
            (c.chunk_id, [u.unit_id for u in c.units]) for c in baseline
        ]


def test_ties_on_date_broken_by_unit_id() -> None:
    a, b = mk("A"), mk("B")
    same = cd(2024, 1, 1)
    first = plan_chunks([(a, same), (b, same)], max_files=1)
    second = plan_chunks([(b, same), (a, same)], max_files=1)
    assert [c.units[0].unit_id for c in first] == [c.units[0].unit_id for c in second]
    assert [c.units[0].unit_id for c in first] == sorted([a.unit_id, b.unit_id])


def test_rescan_appending_newer_units_keeps_earlier_chunks() -> None:
    items = [(mk(f"I{i}"), cd(2024, 8, 1 + i)) for i in range(4)]
    before = plan_chunks(items, max_files=2)
    items.append((mk("NEW"), cd(2024, 8, 20)))
    after = plan_chunks(items, max_files=2)
    assert ids(before) == ["2024-08-a", "2024-08-b"]
    assert [c.units for c in after[:2]] == [c.units for c in before]
    assert ids(after) == ["2024-08-a", "2024-08-b", "2024-08-c"]


def test_empty_input() -> None:
    assert plan_chunks([]) == []
