"""Real device adapter (T11, after the T02 spike decision)."""

from __future__ import annotations


class RealDevice:
    def __init__(self, *args: object, **kwargs: object) -> None:
        raise NotImplementedError("T11")
