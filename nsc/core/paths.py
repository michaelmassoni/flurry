"""Where the app keeps its files."""

import os
from pathlib import Path


def cache_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return Path(base) / "nix-software-center"


def index_path() -> Path:
    return cache_dir() / "index.db"


def appstream_dir() -> Path | None:
    """The swcatalog directory of nixos-appstream-data (holds xml/ and icons/).

    The package sets NSC_APPSTREAM_DIR; so does the development shell.
    """
    value = os.environ.get("NSC_APPSTREAM_DIR")
    if not value:
        return None
    path = Path(value)
    return path if path.is_dir() else None
