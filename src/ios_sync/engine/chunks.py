"""Chunk planner (T08).

Units are grouped by the capture month of the unit's CaptureDate. A month that
fits within the caps keeps the plain ``YYYY-MM`` id; otherwise it is packed
greedily, in (capture date, unit_id) order, into ``YYYY-MM-a``, ``-b``, ...
A unit is never split; a unit larger than the caps gets a chunk of its own.
"""

from __future__ import annotations

from ios_sync.types import CaptureDate, Chunk, Unit


def _suffix(index: int) -> str:
    """0 -> a ... 25 -> z, 26 -> aa, 27 -> ab, ... (bijective base 26)."""
    n = index + 1
    out = ""
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out = chr(ord("a") + rem) + out
    return out


def _unit_size(unit: Unit) -> int:
    return sum(f.size for f in unit.files)


def plan_chunks(
    units: list[tuple[Unit, CaptureDate]],
    max_files: int = 1000,
    max_bytes: int = 10 * 1024**3,
) -> list[Chunk]:
    """Group units by capture month and split months exceeding the caps."""
    months: dict[str, list[tuple[Unit, CaptureDate]]] = {}
    for unit, date in units:
        months.setdefault(date.value.strftime("%Y-%m"), []).append((unit, date))

    chunks: list[Chunk] = []
    for month in sorted(months):
        ordered = sorted(months[month], key=lambda p: (p[1].value, p[0].unit_id))
        groups: list[list[Unit]] = []
        current: list[Unit] = []
        cur_files = 0
        cur_bytes = 0
        for unit, _date in ordered:
            n_files = len(unit.files)
            size = _unit_size(unit)
            if current and (cur_files + n_files > max_files or cur_bytes + size > max_bytes):
                groups.append(current)
                current, cur_files, cur_bytes = [], 0, 0
            current.append(unit)
            cur_files += n_files
            cur_bytes += size
        if current:
            groups.append(current)

        if len(groups) == 1:
            chunks.append(Chunk(chunk_id=month, units=groups[0]))
        else:
            for i, group in enumerate(groups):
                chunks.append(Chunk(chunk_id=f"{month}-{_suffix(i)}", units=group))
    return chunks
