import io
import json
from pathlib import Path

import pytest

from flurry.core.index import build
from flurry.core.index.query import Index

PACKAGES = {
    "packages": {
        "gnome-text-editor": {
            "pname": "gnome-text-editor", "version": "51.0", "system": "x86_64-linux",
            "meta": {"description": "Text editor for GNOME", "homepage": "https://apps.gnome.org/TextEditor",
                     "license": {"spdxId": "GPL-3.0-or-later", "fullName": "GNU GPL v3+"},
                     "unfree": False, "broken": False, "insecure": False},
        },
        "gedit": {
            "pname": "gedit", "version": "51.1",
            "meta": {"description": "Text editor", "license": [{"spdxId": "GPL-2.0-or-later"}, {"shortName": "lgpl21"}],
                     "homepage": ["https://gedit-text-editor.org", "https://example.org"],
                     "longDescription": "First paragraph\nwrapped.\n\nSecond paragraph."},
        },
        "python3": {"pname": "python3", "version": "3.14.10", "meta": {"description": "High-level programming language"}},
        "emacsPackages.python": {"pname": "python", "version": "0.30", "meta": {}},
        "python3Packages.requests": {"pname": "requests", "version": "2.34.2", "meta": {"description": "HTTP library for Python"}},
        "ripgrep": {"pname": "ripgrep", "version": "16.0.0", "meta": {"description": "Search tool", "license": {
            "licenseType": "compound", "operator": "OR",
            "licenses": [{"licenseType": "simple", "spdxId": "Unlicense"}, {"licenseType": "simple", "spdxId": "MIT"}]}}},
        "steam": {"pname": "steam", "version": "1.0", "meta": {"description": "Game launcher", "unfree": True, "license": "unfree"}},
        "oldthing": {"pname": "oldthing", "version": "1", "meta": {"broken": True, "knownVulnerabilities": ["CVE-1"]}},
        'quo"te': {"pname": "quote", "version": "1", "meta": {"description": "100% weird_name"}},
    },
    "version": 2,
}

APPSTREAM = """<?xml version="1.0" encoding="utf-8"?>
<components version="1.0" origin="nixos-unstable">
  <component type="desktop-application">
    <id>org.gnome.TextEditor</id>
    <name>Text Editor</name>
    <name xml:lang="de">Texteditor</name>
    <summary>Edit text files</summary>
    <description>
      <p>A simple   text editor.</p>
      <p xml:lang="de">Ein Editor.</p>
      <ul><li>Tabs</li><li>Search</li><li xml:lang="de">Suche</li></ul>
    </description>
    <pkgname>gnome-text-editor</pkgname>
    <launchable type="desktop-id">org.gnome.TextEditor.desktop</launchable>
    <icon type="cached" width="64" height="64">gte.png</icon>
    <icon type="stock">org.gnome.TextEditor</icon>
    <url type="homepage">https://example.org/gte</url>
    <developer id="org.gnome"><name xml:lang="ru">Проект GNOME</name><name>The GNOME Project</name></developer>
    <categories><category>Utility</category><category>TextEditor</category></categories>
    <screenshots>
      <screenshot type="default">
        <caption>Main window</caption>
        <image type="thumbnail" width="200">https://example.org/thumb.png</image>
        <image type="source" width="1200">https://example.org/full.png</image>
      </screenshot>
    </screenshots>
  </component>
  <component type="desktop-application">
    <id>com.valvesoftware.Steam</id>
    <name>Steam</name>
    <pkgname>steam</pkgname>
    <categories><category>Game</category></categories>
  </component>
  <component type="desktop-application">
    <id>org.example.Gone</id>
    <name>Removed app</name>
    <pkgname>not-in-nixpkgs</pkgname>
  </component>
</components>
"""


@pytest.fixture
def appstream_dir(tmp_path: Path) -> Path:
    base = tmp_path / "swcatalog"
    (base / "xml").mkdir(parents=True)
    (base / "xml" / "nixos-unstable.xml").write_text(APPSTREAM)
    icons = base / "icons" / "nixos-unstable" / "64x64"
    icons.mkdir(parents=True)
    (icons / "gte.png").write_bytes(b"png")
    return base


@pytest.fixture
def packages_json() -> bytes:
    return json.dumps(PACKAGES).encode()


@pytest.fixture
def index(tmp_path: Path, appstream_dir: Path, packages_json: bytes) -> Index:
    dest = tmp_path / "index.db"
    build.build_index(io.BytesIO(packages_json), dest, {"channel": "test", "release": "test-1"}, appstream_dir)
    idx = Index(dest)
    yield idx
    idx.close()
