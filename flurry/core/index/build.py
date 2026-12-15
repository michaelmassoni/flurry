"""Builds the package index.

The channel's packages.json (~400 MB uncompressed) is streamed straight into SQLite in one
transaction, so it is never held in memory. The index is written beside the old one and swapped
in at the end: a failed build never replaces a working index, and readers of the old file keep
working until they reopen.
"""

import io
import json
import logging
import os
import sqlite3
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Callable, Iterator

import brotli
import ijson

from .. import appdata, appstream, paths, system
from . import SCHEMA_VERSION

log = logging.getLogger(__name__)

CHANNELS_URL = "https://channels.nixos.org"
USER_AGENT = "flurry"
TIMEOUT = 30

SCHEMA = """
CREATE TABLE packages (
    attr TEXT PRIMARY KEY,
    pname TEXT NOT NULL,
    version TEXT NOT NULL,
    description TEXT,
    long_description TEXT,
    homepage TEXT,
    license TEXT,
    main_program TEXT,
    unfree INTEGER NOT NULL DEFAULT 0,
    broken INTEGER NOT NULL DEFAULT 0,
    insecure INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE apps (
    attr TEXT PRIMARY KEY REFERENCES packages(attr),
    app_id TEXT NOT NULL,
    name TEXT,
    summary TEXT,
    description TEXT,   -- JSON: [{"p": ...} | {"ul": [...]} | {"ol": [...]}]
    icon TEXT,          -- relative to the AppStream swcatalog directory
    icon_stock TEXT,
    screenshots TEXT,   -- JSON: [{"url": ..., "caption": ...}]
    categories TEXT,    -- ";Audio;Player;" so one category can be matched with LIKE
    launchable TEXT,
    developer TEXT,
    license TEXT,
    homepage TEXT,
    recommendable INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE info (key TEXT PRIMARY KEY, value TEXT);
-- Contentless: it stores only the search terms, and results are joined back to packages by rowid
CREATE VIRTUAL TABLE search USING fts5(attr, pname, name, summary, description, content='', tokenize='trigram');
"""


class OfflineError(Exception):
    """channels.nixos.org could not be reached."""


@dataclass(frozen=True)
class Release:
    channel: str  # e.g. "nixos-unstable"
    name: str  # e.g. "nixos-27.05pre1139489.a349d4b3ce42"
    url: str  # the release's directory on releases.nixos.org


def _open(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    return urllib.request.urlopen(req, timeout=TIMEOUT)


def resolve_release(channels: list[str]) -> Release:
    """The current release of the first of `channels` that exists.

    channels.nixos.org/<channel> redirects to the release's directory, whose last path segment
    is the release name.
    """
    for channel in channels:
        try:
            with _open(f"{CHANNELS_URL}/{channel}") as resp:
                final = resp.geturl().rstrip("/")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                continue
            raise OfflineError(str(e)) from e
        except (urllib.error.URLError, OSError) as e:
            raise OfflineError(str(e)) from e
        return Release(channel, final.rsplit("/", 1)[-1], final)
    raise LookupError(f"None of these channels exist: {', '.join(channels)}")


class BrotliReader(io.RawIOBase):
    """Decompresses a brotli stream as it is read."""

    def __init__(self, raw: BinaryIO, chunk: int = 1 << 16):
        self._raw = raw
        self._chunk = chunk
        self._dec = brotli.Decompressor()
        self._buf = bytearray()
        self._eof = False

    def readable(self) -> bool:
        return True

    def readinto(self, b) -> int:
        while not self._buf and not self._eof:
            data = self._raw.read(self._chunk)
            if not data:
                self._eof = True
                if not self._dec.is_finished():
                    raise EOFError("Truncated brotli stream")
                break
            self._buf += self._dec.process(data)
        n = min(len(b), len(self._buf))
        b[:n] = self._buf[:n]
        del self._buf[:n]
        return n


def open_packages_json(release: Release) -> BinaryIO:
    """The release's packages.json, decompressed while it downloads."""
    return io.BufferedReader(BrotliReader(_open(f"{release.url}/packages.json.br")), 1 << 16)


def open_packages_file(path: Path) -> BinaryIO:
    """A local packages.json or packages.json.br."""
    f = open(path, "rb")
    if path.name.endswith(".br"):
        return io.BufferedReader(BrotliReader(f), 1 << 16)
    return f


def _license(value) -> str | None:
    if isinstance(value, str):
        return value or None
    if isinstance(value, dict):
        if "licenses" in value:  # compound: {"licenses": [...], "operator": "OR"}
            names = [n for n in map(_license, value["licenses"]) if n]
            return f" {value.get('operator') or 'AND'} ".join(dict.fromkeys(names)) or None
        return value.get("spdxId") or value.get("shortName") or value.get("fullName")
    if isinstance(value, list):
        names = [n for n in map(_license, value) if n]
        return ", ".join(dict.fromkeys(names)) or None
    return None


def _homepage(value) -> str | None:
    if isinstance(value, list):
        value = next((v for v in value if isinstance(v, str)), None)
    return value if isinstance(value, str) and value else None


def _str(value) -> str | None:
    return value if isinstance(value, str) and value else None


def _package_rows(src: BinaryIO, counter: list[int]) -> Iterator[tuple]:
    for attr, pkg in ijson.kvitems(src, "packages", use_float=True):
        meta = pkg.get("meta") or {}
        counter[0] += 1
        yield (
            attr,
            _str(pkg.get("pname")) or attr,
            _str(pkg.get("version")) or "",
            _str(meta.get("description")),
            _str(meta.get("longDescription")),
            _homepage(meta.get("homepage")),
            _license(meta.get("license")),
            _str(meta.get("mainProgram")),
            int(bool(meta.get("unfree"))),
            int(bool(meta.get("broken"))),
            int(bool(meta.get("insecure")) or bool(meta.get("knownVulnerabilities"))),
        )


@dataclass
class BuildStats:
    packages: int
    apps: int
    seconds: float


def build_index(
    src: BinaryIO,
    dest: Path,
    info: dict[str, str],
    appstream_dir: Path | None,
    progress: Callable[[str], None] | None = None,
) -> BuildStats:
    """Writes a complete index for `src` (a decompressed packages.json) to `dest`."""
    say = progress or (lambda _msg: None)
    start = time.monotonic()
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".tmp")
    tmp.unlink(missing_ok=True)

    con = sqlite3.connect(tmp)
    try:
        # A throwaway file until it is swapped in, so durability doesn't matter while building
        con.execute("PRAGMA journal_mode = OFF")
        con.execute("PRAGMA synchronous = OFF")
        con.execute("PRAGMA cache_size = -65536")
        con.executescript(SCHEMA)

        say("Reading packages")
        counter = [0]
        with con:
            con.executemany("INSERT OR IGNORE INTO packages VALUES (?,?,?,?,?,?,?,?,?,?,?)", _package_rows(src, counter))

        say("Reading app details")
        apps = appstream.load(appstream_dir)
        known = {
            row[0]
            for row in con.execute(
                "SELECT attr FROM packages WHERE attr IN (SELECT value FROM json_each(?))", (json.dumps(list(apps)),)
            )
        }
        with con:
            con.executemany(
                "INSERT INTO apps VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    (
                        a.attr,
                        a.app_id,
                        a.name,
                        a.summary,
                        json.dumps(a.description) if a.description else None,
                        a.icon,
                        a.icon_stock,
                        json.dumps(a.screenshots) if a.screenshots else None,
                        ";" + ";".join(a.categories) + ";" if a.categories else None,
                        a.launchable,
                        a.developer,
                        a.license,
                        a.homepage,
                        int(a.recommendable),
                    )
                    for a in apps.values()
                    if a.attr in known
                ),
            )

        say("Building the search index")
        with con:
            con.execute(
                """INSERT INTO search (rowid, attr, pname, name, summary, description)
                   SELECT p.rowid, p.attr, p.pname, a.name, a.summary, p.description
                   FROM packages p LEFT JOIN apps a ON a.attr = p.attr"""
            )
            con.execute("INSERT INTO search (search) VALUES ('optimize')")

        app_count = con.execute("SELECT count(*) FROM apps").fetchone()[0]
        with con:
            rows = {
                **info,
                "schema_version": str(SCHEMA_VERSION),
                "built_at": str(int(time.time())),
                "packages": str(counter[0]),
                "apps": str(app_count),
            }
            con.executemany("INSERT INTO info VALUES (?, ?)", rows.items())
    except BaseException:
        con.close()
        tmp.unlink(missing_ok=True)
        raise
    con.close()
    os.replace(tmp, dest)
    return BuildStats(counter[0], app_count, time.monotonic() - start)


def index_info(dest: Path) -> dict[str, str] | None:
    """The info table of the index at `dest`, if it is usable."""
    if not dest.exists():
        return None
    try:
        con = sqlite3.connect(f"file:{dest}?mode=ro", uri=True)
        try:
            rows = dict(con.execute("SELECT key, value FROM info"))
        finally:
            con.close()
    except sqlite3.Error:
        return None
    if rows.get("schema_version") != str(SCHEMA_VERSION):
        return None
    return rows


def current_release(dest: Path) -> str | None:
    """The release the index at `dest` was built from, if it is usable."""
    return (index_info(dest) or {}).get("release")


@dataclass
class UpdateResult:
    release: Release
    rebuilt: bool
    stats: BuildStats | None = None


def update_index(
    dest: Path | None = None,
    channels: list[str] | None = None,
    force: bool = False,
    progress: Callable[[str], None] | None = None,
) -> UpdateResult:
    """Rebuilds the index if its channel has a newer release or there are newer app details
    (or if forced). Raises OfflineError if the channel can't be reached; app details that
    can't be downloaded only leave the current ones in use."""
    say = progress or (lambda _msg: None)
    dest = dest or paths.index_path()
    channels = channels or system.candidate_channels(system.detect())
    say("Checking for a new package list")
    release = resolve_release(channels)

    # App details: the newest downloaded catalog, unless FLURRY_APPSTREAM_DIR points elsewhere
    fetched = catalog = None
    if os.environ.get("FLURRY_APPSTREAM_DIR"):
        swcatalog = paths.appstream_override()
        data_id = f"dir:{swcatalog}" if swcatalog else ""
    else:
        try:
            fetched = appdata.fetch(say)
        except appdata.AppDataError as e:
            log.warning("%s", e)
        catalog = fetched or appdata.current()
        swcatalog = catalog.swcatalog if catalog else None
        data_id = catalog.id if catalog else ""

    info = index_info(dest) or {}
    if not force and info.get("release") == release.name and info.get("appstream", "") == data_id:
        return UpdateResult(release, False)
    say(f"Downloading the package list for {release.name}")
    try:
        with open_packages_json(release) as src:
            stats = build_index(
                src,
                dest,
                {"channel": release.channel, "release": release.name, "appstream": data_id},
                swcatalog,
                progress,
            )
    except BaseException:
        if fetched is not None:
            appdata.discard(fetched)
        raise
    if fetched is not None:
        appdata.activate(fetched)
    return UpdateResult(release, True, stats)
