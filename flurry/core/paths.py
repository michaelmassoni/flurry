"""Where the app keeps its files."""

import os
from pathlib import Path


def cache_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return Path(base) / "flurry"


def index_path() -> Path:
    return cache_dir() / "index.db"


def appstream_override() -> Path | None:
    """FLURRY_APPSTREAM_DIR: a swcatalog directory to use instead of the downloaded one
    (for development and tests)."""
    value = os.environ.get("FLURRY_APPSTREAM_DIR")
    if not value:
        return None
    path = Path(value)
    return path if path.is_dir() else None


def appstream_dir() -> Path | None:
    """The swcatalog directory of the AppStream data (holds xml/ and icons/): the override,
    or else the catalog downloaded into the cache that the index was built from."""
    if os.environ.get("FLURRY_APPSTREAM_DIR"):
        return appstream_override()
    path = cache_dir() / "appstream" / "current" / "swcatalog"
    return path if path.is_dir() else None
