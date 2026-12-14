"""Flathub: its app catalog (cached, searched in memory), app details, and Flatpak updates.

The catalog is small (about 3,500 apps, 1 MB), so it is kept as JSON in the cache in the same
format the Rust app used, and searched in memory.
"""

import html
import json
import logging
import os
import re
import subprocess
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from . import paths
from .appstream import _description
from .index.query import Index

log = logging.getLogger(__name__)

API = "https://flathub.org/api/v2"
REPO_URL = "https://dl.flathub.org/repo/flathub.flatpakrepo"
USER_AGENT = "nix-software-center"
PAGE_SIZE = 1000
MAX_AGE = 24 * 3600  # refresh the catalog once a day
SCREENSHOT_WIDTH = 1600  # the largest screenshot size wanted


class FlathubError(Exception):
    pass


@dataclass(frozen=True)
class CatalogApp:
    id: str
    name: str
    summary: str | None
    icon: str | None  # URL
    keywords: tuple[str, ...] = ()
    installs: int = 0


@dataclass
class Details:
    id: str
    name: str
    summary: str | None
    description: list = field(default_factory=list)  # blocks, as in the package index
    icon: str | None = None
    screenshots: list = field(default_factory=list)  # [{"url", "caption"}]
    homepage: str | None = None
    license: str | None = None
    developer: str | None = None
    version: str | None = None


def catalog_path() -> Path:
    return paths.cache_dir() / "flathub-catalog.json"


def _request(url: str, body: dict | None = None, timeout: float = 30):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"User-Agent": USER_AGENT}
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.load(response)
    except (OSError, ValueError) as e:
        raise FlathubError(f"{url}: {e}") from e


# ---- the catalog ----

def _from_json(item: dict) -> CatalogApp | None:
    if not isinstance(item, dict) or not item.get("id") or not item.get("name"):
        return None
    return CatalogApp(item["id"], item["name"], item.get("summary"), item.get("icon"),
                      tuple(item.get("keywords") or ()), int(item.get("installs") or 0))


def load_catalog(path: Path | None = None) -> list[CatalogApp] | None:
    """The cached catalog, or None if there isn't one."""
    try:
        data = json.loads((path or catalog_path()).read_text())
    except (OSError, ValueError):
        return None
    apps = [a for a in map(_from_json, data if isinstance(data, list) else []) if a]
    return apps or None


def catalog_is_stale(path: Path | None = None) -> bool:
    try:
        return time.time() - (path or catalog_path()).stat().st_mtime > MAX_AGE
    except OSError:
        return True


def _page(n: int) -> dict:
    return _request(f"{API}/search", {"query": "", "hits_per_page": PAGE_SIZE, "page": n})


def fetch_catalog(path: Path | None = None) -> list[CatalogApp]:
    """Downloads the whole catalog, most installed first, and caches it."""
    first = _page(1)
    pages = int(first.get("totalPages") or 1)
    hits = list(first.get("hits") or [])
    with ThreadPoolExecutor(max_workers=4) as pool:
        for page in pool.map(_page, range(2, pages + 1)):
            hits += page.get("hits") or []
    items, seen = [], set()
    for hit in hits:
        app_id = hit.get("app_id")
        if not app_id or app_id in seen or not hit.get("name"):
            continue
        seen.add(app_id)
        items.append({"id": app_id, "name": hit["name"], "summary": hit.get("summary"), "icon": hit.get("icon"),
                      "keywords": hit.get("keywords") or [], "installs": hit.get("installs_last_month") or 0})
    if not items:
        raise FlathubError("Flathub returned no apps")
    items.sort(key=lambda i: -i["installs"])
    path = path or catalog_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(items))
    os.replace(tmp, path)
    return [a for a in map(_from_json, items) if a]


def search(apps: list[CatalogApp], query: str, limit: int = 50) -> list[CatalogApp]:
    """Apps whose name, summary, keywords or ID contain every word of the query: exact names
    first, then names starting with it, then names containing it, then the rest; more installs
    first within each."""
    q = " ".join(query.lower().split())
    words = q.split()
    if not words:
        return []
    scored = []
    for app in apps:
        name = app.name.lower()
        text = " ".join((name, (app.summary or "").lower(), app.id.lower(), *(k.lower() for k in app.keywords)))
        if not all(w in text for w in words):
            continue
        tier = 0 if name == q else 1 if name.startswith(q) else 2 if q in name else 3
        scored.append((tier, -app.installs, app))
    scored.sort(key=lambda s: s[:2])
    return [a for _, _, a in scored[:limit]]


# ---- matching Flathub apps to nixpkgs ----

def _site_name(url: str | None) -> str | None:
    """The name part of a homepage's domain: www.mozilla.com -> mozilla."""
    if not url:
        return None
    host = (urllib.parse.urlparse(url).hostname or "").lower().split(".")
    return host[-2] if len(host) >= 2 else None


def match(index: Index, apps: list[CatalogApp]) -> dict[str, str]:
    """Flathub app ID -> the nixpkgs attribute of the same app.

    By AppStream ID first. Failing that, a package named like the app ID's last part counts only
    if its homepage is on the app ID's domain (org.mozilla.firefox: firefox, at mozilla.com).
    """
    by_app_id = index.app_ids()
    found = {a.id: by_app_id[a.id] for a in apps if a.id in by_app_id}
    candidates: dict[str, list[str]] = {}
    for a in apps:
        parts = a.id.split(".")
        if a.id in found or len(parts) < 3:
            continue
        last = parts[-1].lower()
        candidates[a.id] = [last, f"{last}-desktop"]
    pages = index.homepages(sorted({c for cs in candidates.values() for c in cs}))
    for app_id, attrs in candidates.items():
        domain = app_id.split(".")[1].lower()
        for attr in attrs:
            if attr in pages and _site_name(pages[attr]) == domain:
                found[app_id] = attr
                break
    return found


# ---- one app ----

def _parse_description(markup: str | None) -> list:
    if not markup:
        return []
    try:
        return _description(ET.fromstring(f"<description>{markup}</description>"))
    except ET.ParseError:  # not well-formed (HTML entities, say): keep the text
        text = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", markup)).split())
        return [{"p": text}] if text else []


def _screenshot(shot: dict) -> dict | None:
    sizes = []
    for size in shot.get("sizes") or []:
        try:
            sizes.append((int(size.get("width") or 0), size["src"]))
        except (KeyError, ValueError):
            continue
    if not sizes:
        return None
    fitting = [s for s in sizes if s[0] <= SCREENSHOT_WIDTH]
    _width, url = max(fitting) if fitting else min(sizes)
    return {"url": url, "caption": shot.get("caption")}


def details(app_id: str) -> Details:
    data = _request(f"{API}/appstream/{app_id}")
    if not isinstance(data, dict) or not data.get("name"):
        raise FlathubError(f"{app_id} isn't on Flathub")
    releases = data.get("releases") or []
    urls = data.get("urls") or {}
    return Details(
        id=app_id,
        name=data["name"],
        summary=data.get("summary"),
        description=_parse_description(data.get("description")),
        icon=data.get("icon"),
        screenshots=[s for s in map(_screenshot, data.get("screenshots") or []) if s],
        homepage=urls.get("homepage"),
        license=data.get("project_license"),
        developer=data.get("developer_name"),
        version=releases[0].get("version") if releases and isinstance(releases[0], dict) else None,
    )


# ---- installed Flatpaks ----

def available() -> bool:
    """Whether the flatpak command is installed."""
    try:
        return subprocess.run(["flatpak", "--version"], capture_output=True).returncode == 0
    except OSError:
        return False


def updates() -> dict[tuple[str, str], str]:
    """Flatpak apps with an update: (app ID, "user" or "system") -> new version. Asks the remotes."""
    found = {}
    for scope in ("user", "system"):
        try:
            result = subprocess.run(
                ["flatpak", "remote-ls", "--updates", "--app", f"--{scope}", "--columns=application,version"],
                capture_output=True, text=True, timeout=120,
            )
        except (OSError, subprocess.TimeoutExpired) as e:
            log.info("flatpak updates (%s): %s", scope, e)
            continue
        if result.returncode != 0:
            continue
        for line in result.stdout.splitlines():
            cols = line.split("\t")
            if cols and cols[0]:
                found[(cols[0], scope)] = cols[1] if len(cols) > 1 else ""
    return found
