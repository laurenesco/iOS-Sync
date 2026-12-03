"""FakeDevice: folder-backed device for tests (T03)."""

from __future__ import annotations


class FakeDevice:
    def __init__(self, *args: object, **kwargs: object) -> None:
        raise NotImplementedError("T03")
