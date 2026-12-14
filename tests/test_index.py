import io
from pathlib import Path

import brotli
import pytest

from flurry.core import system
from flurry.core.index import build
from flurry.core.index.query import Index, IndexMissing


def test_info_and_counts(index):
    info = index.info()
    assert info["release"] == "test-1"
    assert info["packages"] == "9"
    # The app whose package isn't in nixpkgs is left out
    assert info["apps"] == "2"


def test_package_fields_are_normalised(index):
    gedit = index.package("gedit")
    assert gedit.license == "GPL-2.0-or-later, lgpl21"
    assert gedit.homepage == "https://gedit-text-editor.org"
    assert gedit.description == [{"p": "First paragraph wrapped."}, {"p": "Second paragraph."}]
    assert gedit.app_id is None

    old = index.package("oldthing")
    assert old.broken and old.insecure and not old.unfree
    assert index.package("steam").unfree
    assert index.package("missing") is None


def test_app_details(index):
    gte = index.package("gnome-text-editor")
    assert gte.name == "Text Editor"
    assert gte.summary == "Edit text files"
    assert gte.description == [{"p": "A simple text editor."}, {"ul": ["Tabs", "Search"]}]
    assert gte.icon == "icons/nixos-unstable/64x64/gte.png"
    assert gte.icon_stock == "org.gnome.TextEditor"
    assert gte.screenshots == [{"url": "https://example.org/full.png", "caption": "Main window"}]
    assert gte.categories == ["Utility", "TextEditor"]
    assert gte.license == "GPL-3.0-or-later"  # nixpkgs' license wins over AppStream's
    assert gte.developer == "The GNOME Project"  # not a translation
    assert index.package("ripgrep").license == "Unlicense OR MIT"
    assert index.package("gedit").license == "GPL-2.0-or-later, lgpl21"


def test_search_ranks_exact_and_top_level_first(index):
    assert index.search("python")[0].attr == "python3"
    assert [r.attr for r in index.search("requests")] == ["python3Packages.requests"]
    assert index.search("Text Editor")[0].attr == "gnome-text-editor"


def test_search_multiword_prefers_apps(index):
    attrs = [r.attr for r in index.search("text editor")]
    assert attrs[:2] == ["gnome-text-editor", "gedit"]


def test_search_short_terms(index):
    assert [r.attr for r in index.search("ge")] == ["gedit"]
    # A short word beside a long one must appear in the name
    assert [r.attr for r in index.search("py requests")] == ["python3Packages.requests"]


def test_search_odd_input(index):
    assert index.search("") == []
    assert index.search("   ") == []
    assert [r.attr for r in index.search('quo"te')] == ['quo"te']
    assert [r.attr for r in index.search("100%")] == ['quo"te']
    assert index.search("weird_name")[0].attr == 'quo"te'
    assert index.search("AND OR NOT") == []


def test_recommended_needs_complete_apps(index):
    # Only the text editor has an icon, description, launcher and screenshots
    assert [r.attr for r in index.recommended(5)] == ["gnome-text-editor"]


def test_category(index):
    assert [r.attr for r in index.category("games")] == ["steam"]
    assert [r.attr for r in index.category("utilities")] == ["gnome-text-editor"]
    with pytest.raises(KeyError):
        index.category("nope")


def test_brotli_file(tmp_path: Path, packages_json: bytes, appstream_dir: Path):
    src = tmp_path / "packages.json.br"
    src.write_bytes(brotli.compress(packages_json))
    dest = tmp_path / "out.db"
    with build.open_packages_file(src) as f:
        stats = build.build_index(f, dest, {"release": "r"}, appstream_dir)
    assert stats.packages == 9
    assert build.current_release(dest) == "r"


def test_truncated_brotli_fails_and_keeps_old_index(tmp_path: Path, packages_json: bytes):
    dest = tmp_path / "index.db"
    build.build_index(io.BytesIO(packages_json), dest, {"release": "good"}, None)
    broken = brotli.compress(packages_json)[:-20]
    with pytest.raises(Exception):
        build.build_index(io.BufferedReader(build.BrotliReader(io.BytesIO(broken))), dest, {"release": "bad"}, None)
    assert build.current_release(dest) == "good"
    assert not dest.with_name("index.db.tmp").exists()


def test_missing_index(tmp_path: Path):
    with pytest.raises(IndexMissing):
        Index(tmp_path / "nope.db")


def test_candidate_channels():
    unstable = system.SystemInfo(True, "27.05.20261209.a349d4b", "a349d4b")
    assert unstable.release == "27.05"
    assert system.candidate_channels(unstable) == ["nixos-27.05", "nixos-unstable"]
    assert system.candidate_channels(system.SystemInfo(False, None, None)) == ["nixpkgs-unstable"]
