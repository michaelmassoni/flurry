"""Flurry's AppStream catalog, downloaded from flurry-appstream's releases into the cache.

The catalog is generated weekly from the binary cache (github.com/michaelmassoni/flurry-appstream).
Each download is unpacked into its own directory, named after its checksum, and becomes
current only once an index has been built from it. The directory before that one is kept too,
so a window still showing the old index finds its icons.

    ~/.cache/flurry/appstream/
        current -> 3f2a…          the catalog the index was built from
        3f2a…/manifest.json
        3f2a…/swcatalog/{xml,icons}
"""

import hashlib
import json
import logging
import os
import shutil
import tarfile
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import paths

log = logging.getLogger(__name__)

RELEASES = "https://github.com/michaelmassoni/flurry-appstream/releases/latest/download"
CHANNEL = "nixos-unstable"  # app metadata rarely depends on the release; one catalog serves all
USER_AGENT = "flurry"
TIMEOUT = 30
MAX_SIZE = 512 << 20


class AppDataError(Exception):
    """The catalog couldn't be downloaded or was damaged."""


@dataclass(frozen=True)
class Catalog:
    manifest: dict
    path: Path  # its directory: manifest.json and swcatalog/

    @property
    def id(self) -> str:
        return self.manifest["sha256"]

    @property
    def swcatalog(self) -> Path:
        return self.path / "swcatalog"


def root() -> Path:
    return paths.cache_dir() / "appstream"


def current() -> Catalog | None:
    """The catalog the index was last built from, if it's still on disk."""
    link = root() / "current"
    try:
        path = link.resolve(strict=True)
        manifest = json.loads((path / "manifest.json").read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(manifest, dict) or "sha256" not in manifest:
        return None
    return Catalog(manifest, path)


def _open(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    return urllib.request.urlopen(req, timeout=TIMEOUT)


def _manifest(base: str) -> dict:
    with _open(f"{base}/manifest.json") as resp:
        manifest = json.loads(resp.read(1 << 20))
    file, sha, size = manifest.get("file"), manifest.get("sha256"), manifest.get("size")
    if not (isinstance(file, str) and "/" not in file and file.endswith(".tar.zst")
            and isinstance(sha, str) and len(sha) == 64 and isinstance(size, int) and 0 < size <= MAX_SIZE):
        raise AppDataError("the catalog's manifest is malformed")
    return manifest


def fetch(progress: Callable[[str], None] | None = None, base: str | None = None) -> Catalog | None:
    """Downloads and unpacks the newest catalog, unless it's the current one (then None).

    The result isn't current until activate() is called with it. Raises AppDataError."""
    say = progress or (lambda _msg: None)
    base = base or RELEASES
    try:
        manifest = _manifest(base)
    except (OSError, ValueError) as e:
        raise AppDataError(f"couldn't check for new app details: {e}") from e
    have = current()
    if have is not None and have.id == manifest["sha256"]:
        return None

    say("Downloading app details")
    dest_root = root()
    dest_root.mkdir(parents=True, exist_ok=True)
    name = manifest["sha256"][:16]
    final = dest_root / name
    if (final / "manifest.json").is_file() and (final / "swcatalog" / "xml").is_dir():
        return Catalog(manifest, final)  # downloaded before, but the index build didn't finish
    part = dest_root / f"{name}.tar.zst.part"
    tmp = dest_root / f"{name}.tmp"
    try:
        digest = hashlib.sha256()
        size = 0
        with _open(f"{base}/{manifest['file']}") as resp, open(part, "wb") as out:
            while chunk := resp.read(1 << 16):
                size += len(chunk)
                if size > manifest["size"]:
                    raise AppDataError("the app details download is larger than expected")
                digest.update(chunk)
                out.write(chunk)
        if size != manifest["size"] or digest.hexdigest() != manifest["sha256"]:
            raise AppDataError("the app details download is damaged")

        say("Unpacking app details")
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir()
        with tarfile.open(part, "r:zst") as tar:
            tar.extractall(tmp, filter="data")
        if not (tmp / "swcatalog" / "xml").is_dir():
            raise AppDataError("the app details download has no catalog")
        (tmp / "manifest.json").write_text(json.dumps(manifest, indent=2))
        shutil.rmtree(final, ignore_errors=True)
        os.replace(tmp, final)
    except (OSError, tarfile.TarError, EOFError) as e:
        raise AppDataError(f"couldn't download app details: {e}") from e
    finally:
        part.unlink(missing_ok=True)
        shutil.rmtree(tmp, ignore_errors=True)
    return Catalog(manifest, final)


def activate(catalog: Catalog) -> None:
    """Makes catalog the current one, and removes all others but the one it replaces."""
    base = root()
    previous = current()
    link = base / "current"
    new = base / "current.new"
    new.unlink(missing_ok=True)
    new.symlink_to(catalog.path.name)
    os.replace(new, link)
    keep = {catalog.path.name, "current"} | ({previous.path.name} if previous else set())
    for entry in base.iterdir():
        if entry.name not in keep:
            try:
                if entry.is_dir() and not entry.is_symlink():
                    shutil.rmtree(entry)
                else:
                    entry.unlink()
            except OSError as e:
                log.debug("couldn't remove %s: %s", entry, e)


def discard(catalog: Catalog) -> None:
    """Removes a fetched catalog that won't be used."""
    have = current()
    if have is None or have.path != catalog.path:
        shutil.rmtree(catalog.path, ignore_errors=True)
