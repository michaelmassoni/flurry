import json

from flurry.core import flathub
from flurry.core.flathub import CatalogApp

APPS = [
    CatalogApp("org.gnome.TextEditor", "Text Editor", "Edit text files", None, ("notepad",), 500),
    CatalogApp("com.valvesoftware.Steam", "Steam", "Play games", None, (), 9000),
    CatalogApp("org.example.TextTool", "Text Tool Pro", "Tools for text", None, (), 10),
    CatalogApp("org.example.Editor", "Editor", "Another text editor", None, (), 20000),
    CatalogApp("io.github.someone.gedit", "Gedit Fork", "Not gedit", None, (), 1),
]


def test_search_order():
    assert [a.id for a in flathub.search(APPS, "text editor")] == ["org.gnome.TextEditor", "org.example.Editor"]
    assert [a.id for a in flathub.search(APPS, "text")][:2] == ["org.gnome.TextEditor", "org.example.TextTool"]
    assert [a.id for a in flathub.search(APPS, "NOTEPAD")] == ["org.gnome.TextEditor"]
    assert flathub.search(APPS, "  ") == []


def test_match_by_app_id_and_homepage(index):
    matched = flathub.match(index, APPS)
    assert matched["org.gnome.TextEditor"] == "gnome-text-editor"  # AppStream ID
    assert matched["com.valvesoftware.Steam"] == "steam"  # AppStream ID with .desktop dropped
    # Named like a package, but not on its homepage's domain (gedit-text-editor.org)
    assert "io.github.someone.gedit" not in matched


def test_catalog_cache(tmp_path):
    path = tmp_path / "flathub-catalog.json"
    assert flathub.load_catalog(path) is None and flathub.catalog_is_stale(path)
    path.write_text(json.dumps([{"id": "a.b.C", "name": "C", "summary": None, "icon": None, "keywords": [], "installs": 3},
                                {"name": "no id"}]))
    assert flathub.load_catalog(path) == [CatalogApp("a.b.C", "C", None, None, (), 3)]
    assert not flathub.catalog_is_stale(path)


def test_details_parsing(monkeypatch):
    data = {
        "name": "Image Viewer", "summary": "View images", "developer_name": "GNOME", "project_license": "GPL-3.0",
        "description": "<p>Explore   images.</p>\n<ul><li>Fast</li><li>Small</li></ul>",
        "urls": {"homepage": "https://apps.gnome.org/Loupe/"}, "releases": [{"version": "51.2"}],
        "screenshots": [{"caption": "Main", "sizes": [
            {"width": "3000", "src": "huge.png"}, {"width": "1200", "src": "big.png"}, {"width": "200", "src": "thumb.png"}]}],
    }
    monkeypatch.setattr(flathub, "_request", lambda url, body=None: data)
    d = flathub.details("org.gnome.Loupe")
    assert d.description == [{"p": "Explore images."}, {"ul": ["Fast", "Small"]}]
    assert d.screenshots == [{"url": "big.png", "caption": "Main"}]
    assert (d.version, d.license, d.homepage) == ("51.2", "GPL-3.0", "https://apps.gnome.org/Loupe/")
    data["description"] = "<p>Broken &nbsp; markup</p>"
    assert flathub.details("x").description == [{"p": "Broken markup"}]
