"""Config loading. Contract: docs/INTERFACES.md. Never hard-code roots elsewhere."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, fields
from pathlib import Path


def _default_data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    return Path(base) / "ios-sync" if base else Path.home() / ".ios-sync"


@dataclass
class Config:
    archive_root: Path = Path(r"C:\Users\laesc\Pictures\iPhone")
    adopt_root: Path = Path(r"C:\Users\laesc\Pictures\from_iphone")
    data_dir: Path = _default_data_dir()
    chunk_max_files: int = 1000
    chunk_max_bytes: int = 10 * 1024**3
    second_device_read: bool = True
    web_host: str = "127.0.0.1"
    web_port: int = 8765

    @property
    def manifest_path(self) -> Path:
        return self.data_dir / "manifest.db"


def _coerce(name: str, current: object, raw: object) -> object:
    if isinstance(current, bool):
        if isinstance(raw, str):
            return raw.strip().lower() in {"1", "true", "yes", "on"}
        return bool(raw)
    if isinstance(current, Path):
        return Path(str(raw))
    if isinstance(current, int):
        return int(raw)  # type: ignore[arg-type]
    return str(raw)


def load_config(overrides: dict[str, object] | None = None) -> Config:
    """Defaults < ios-sync.toml in data_dir < IOS_SYNC_<KEY> env vars < overrides."""
    cfg = Config()
    env_dir = os.environ.get("IOS_SYNC_DATA_DIR")
    if overrides and "data_dir" in overrides:
        cfg.data_dir = Path(str(overrides["data_dir"]))
    elif env_dir:
        cfg.data_dir = Path(env_dir)

    values: dict[str, object] = {}
    toml_path = cfg.data_dir / "ios-sync.toml"
    if toml_path.is_file():
        with toml_path.open("rb") as fh:
            values.update(tomllib.load(fh))
    for f in fields(Config):
        env = os.environ.get(f"IOS_SYNC_{f.name.upper()}")
        if env is not None:
            values[f.name] = env
    if overrides:
        values.update(overrides)

    valid = {f.name for f in fields(Config)}
    for key, raw in values.items():
        if key in valid:
            setattr(cfg, key, _coerce(key, getattr(cfg, key), raw))
    return cfg
