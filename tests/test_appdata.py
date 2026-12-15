"""The downloaded AppStream catalog: fetching, checking, switching, and index rebuilds."""

import hashlib
import io
import json
import tarfile
from pathlib import Path

import pytest
from conftest import APPSTREAM

from flurry.core import appdata, paths
from flurry.core.index import build


def publish(server: Path, xml: str = APPSTREAM, damage: bool = False) -> dict:
    """Writes a release (tarball and manifest) like flurry-appstream's into server/."""
    server.mkdir(exist_ok=True)
    tarball = server / "swcatalog-nixos-unstable.tar.zst"
    with tarfile.open(tarball, "w:zst") as tar:
        for name, data in [("swcatalog/xml/nixos-unstable.xml", xml.encode()),
                           ("swcatalog/icons/nixos-unstable/64x64/gte.png", b"png")]:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    blob = tarball.read_bytes()
    manifest = {"channel": "nixos-unstable", "revision": "abc", "file": tarball.name,
                "sha256": hashlib.sha256(blob).hexdigest(), "size": len(blob)}
    if damage:
        tarball.write_bytes(blob[:-1] + bytes([blob[-1] ^ 1]))
    (server / "manifest.json").write_text(json.dumps(manifest))
    return manifest


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.delenv("FLURRY_APPSTREAM_DIR", raising=False)
    monkeypatch.setattr(appdata, "RELEASES", (tmp_path / "server").as_uri())
    return tmp_path


def test_fetch_activate_and_skip_when_current(cache):
    manifest = publish(cache / "server")
    assert paths.appstream_dir() is None
    catalog = appdata.fetch()
    assert catalog.id == manifest["sha256"]
    assert appdata.current() is None  # not until activated
    appdata.activate(catalog)
    assert appdata.current().id == manifest["sha256"]
    assert (paths.appstream_dir() / "icons/nixos-unstable/64x64/gte.png").read_bytes() == b"png"
    assert appdata.fetch() is None


def test_damaged_download_is_refused(cache):
    publish(cache / "server", damage=True)
    with pytest.raises(appdata.AppDataError):
        appdata.fetch()
    assert [p.name for p in appdata.root().iterdir()] == []


def test_activate_keeps_the_previous_catalog_only(cache):
    ids = []
    for n in range(3):
        publish(cache / "server", xml=APPSTREAM.replace("Text Editor", f"Text Editor {n}"))
        catalog = appdata.fetch()
        appdata.activate(catalog)
        ids.append(catalog.path.name)
    assert sorted(p.name for p in appdata.root().iterdir()) == sorted(["current", ids[1], ids[2]])


def test_update_index_rebuilds_for_new_app_details(cache, monkeypatch, packages_json):
    release = build.Release("nixos-unstable", "nixos-27.05pre1.abc", "https://example.org")
    monkeypatch.setattr(build, "resolve_release", lambda channels: release)
    monkeypatch.setattr(build, "open_packages_json", lambda r: io.BytesIO(packages_json))
    dest = cache / "index.db"

    # No catalog published yet: the index is built without app details
    first = build.update_index(dest, ["nixos-unstable"])
    assert first.rebuilt and first.stats.apps == 0

    publish(cache / "server")
    second = build.update_index(dest, ["nixos-unstable"])
    assert second.rebuilt and second.stats.apps == 2
    assert build.index_info(dest)["appstream"] == appdata.current().id
    assert not build.update_index(dest, ["nixos-unstable"]).rebuilt

    # Offline for app details: the current catalog stays in use
    monkeypatch.setattr(appdata, "RELEASES", (cache / "nowhere").as_uri())
    assert not build.update_index(dest, ["nixos-unstable"]).rebuilt
    assert build.update_index(dest, ["nixos-unstable"], force=True).stats.apps == 2


def test_override_skips_the_download(cache, monkeypatch, appstream_dir):
    monkeypatch.setenv("FLURRY_APPSTREAM_DIR", str(appstream_dir))
    publish(cache / "server")
    assert paths.appstream_dir() == appstream_dir
    release = build.Release("nixos-unstable", "r", "https://example.org")
    monkeypatch.setattr(build, "resolve_release", lambda channels: release)
    monkeypatch.setattr(build, "open_packages_json", lambda r: io.BytesIO(b'{"packages": {}}'))
    build.update_index(cache / "index.db", ["nixos-unstable"])
    assert not appdata.root().exists()
