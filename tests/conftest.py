from __future__ import annotations

from pathlib import Path

import pytest

from ios_sync.config import Config


@pytest.fixture
def cfg(tmp_path: Path) -> Config:
    """Config with every root under tmp_path. Tests never touch real folders."""
    return Config(
        archive_root=tmp_path / "iPhone",
        adopt_root=tmp_path / "from_iphone",
        data_dir=tmp_path / "data",
    )
