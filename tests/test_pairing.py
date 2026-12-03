from __future__ import annotations

import hashlib

from ios_sync.engine.pairing import group_units
from ios_sync.types import DeviceFile


def f(path: str, size: int = 10) -> DeviceFile:
    return DeviceFile(path, size, None)


def test_single_photo_and_video() -> None:
    units = group_units([f("DCIM/100APPLE/IMG_0001.JPG"), f("DCIM/100APPLE/IMG_0002.MOV")])
    assert [(u.kind, len(u.files)) for u in units] == [("photo", 1), ("video", 1)]


def test_live_photo_pair() -> None:
    units = group_units([f("DCIM/100APPLE/IMG_0001.MOV"), f("DCIM/100APPLE/IMG_0001.HEIC")])
    assert len(units) == 1
    assert units[0].kind == "live_photo"
    assert [x.path for x in units[0].files] == [
        "DCIM/100APPLE/IMG_0001.HEIC",
        "DCIM/100APPLE/IMG_0001.MOV",
    ]


def test_unit_id_is_sha1_of_sorted_paths_and_order_independent() -> None:
    a, b = f("DCIM/100APPLE/IMG_0001.HEIC"), f("DCIM/100APPLE/IMG_0001.MOV")
    u1 = group_units([a, b])[0]
    u2 = group_units([b, a])[0]
    expected = hashlib.sha1("\n".join([a.path, b.path]).encode()).hexdigest()
    assert u1.unit_id == u2.unit_id == expected


def test_names_repeating_across_folders_stay_separate() -> None:
    units = group_units(
        [
            f("DCIM/100APPLE/IMG_0001.HEIC"),
            f("DCIM/101APPLE/IMG_0001.MOV"),  # NOT the live partner of the 100APPLE photo
            f("DCIM/101APPLE/IMG_0001.HEIC"),
        ]
    )
    kinds = {u.files[0].path: (u.kind, len(u.files)) for u in units}
    assert kinds == {
        "DCIM/100APPLE/IMG_0001.HEIC": ("photo", 1),
        "DCIM/101APPLE/IMG_0001.HEIC": ("live_photo", 2),
    }
    assert len({u.unit_id for u in units}) == 2


def test_edit_and_aae_join_the_original() -> None:
    units = group_units(
        [
            f("DCIM/100APPLE/IMG_1234.HEIC"),
            f("DCIM/100APPLE/IMG_1234.MOV"),
            f("DCIM/100APPLE/IMG_E1234.HEIC"),
            f("DCIM/100APPLE/IMG_E1234.MOV"),
            f("DCIM/100APPLE/IMG_O1234.AAE"),
            f("DCIM/100APPLE/IMG_1234.AAE"),
        ]
    )
    live = [u for u in units if u.kind == "live_photo"]
    assert len(live) == 1
    paths = {x.path for x in live[0].files}
    assert "DCIM/100APPLE/IMG_E1234.HEIC" in paths
    assert "DCIM/100APPLE/IMG_1234.AAE" in paths
    assert len(paths) == 5


def test_aae_on_plain_photo() -> None:
    units = group_units([f("DCIM/100APPLE/IMG_5.JPG"), f("DCIM/100APPLE/IMG_5.AAE")])
    assert len(units) == 1 and units[0].kind == "photo" and len(units[0].files) == 2


def test_edit_of_other_number_not_merged() -> None:
    units = group_units([f("DCIM/100APPLE/IMG_1234.JPG"), f("DCIM/100APPLE/IMG_E1235.JPG")])
    assert len(units) == 2


def test_orphan_aae_is_other() -> None:
    units = group_units([f("DCIM/100APPLE/IMG_9.AAE")])
    assert units[0].kind == "other"


def test_case_insensitive_matching() -> None:
    units = group_units([f("DCIM/100APPLE/img_1.heic"), f("DCIM/100APPLE/IMG_1.MOV")])
    assert len(units) == 1 and units[0].kind == "live_photo"


def test_empty() -> None:
    assert group_units([]) == []
