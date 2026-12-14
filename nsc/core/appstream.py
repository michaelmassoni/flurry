"""Reads the AppStream catalog from nixos-appstream-data (swcatalog/xml/*.xml[.gz]).

Only the default-language text is kept. Each component names its package in <pkgname>.
"""

import gzip
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

LANG = "{http://www.w3.org/XML/1998/namespace}lang"
ICON_SIZES = ("128x128", "64x64", "48x48")


@dataclass
class App:
    attr: str
    app_id: str
    name: str | None = None
    summary: str | None = None
    # [{"p": "text"} | {"ul": ["item", ...]} | {"ol": [...]}]
    description: list = field(default_factory=list)
    icon: str | None = None  # path relative to the swcatalog directory
    icon_stock: str | None = None
    screenshots: list = field(default_factory=list)  # [{"url": ..., "caption": ...}]
    categories: list = field(default_factory=list)
    launchable: str | None = None
    developer: str | None = None
    license: str | None = None
    homepage: str | None = None

    @property
    def recommendable(self) -> bool:
        """Complete enough to show on the front page (the old app's rule)."""
        return bool(self.icon and self.description and self.name and self.launchable and self.screenshots)

    def quality(self) -> int:
        return sum(map(bool, (self.icon, self.description, self.screenshots, self.launchable, self.summary)))


def _text(el) -> str:
    return " ".join("".join(el.itertext()).split())


def _default(parent, tag):
    """The child <tag> without xml:lang, if any."""
    for el in parent.findall(tag):
        if el.get(LANG) is None:
            return el
    return None


def _description(el) -> list:
    blocks = []
    if el is None:
        return blocks
    for child in el:
        # Older catalogs translate paragraph by paragraph instead of whole descriptions
        if child.get(LANG) is not None:
            continue
        if child.tag == "p":
            text = _text(child)
            if text:
                blocks.append({"p": text})
        elif child.tag in ("ul", "ol"):
            items = [_text(li) for li in child.findall("li") if li.get(LANG) is None]
            items = [i for i in items if i]
            if items:
                blocks.append({child.tag: items})
    return blocks


def _screenshots(el) -> list:
    shots = []
    if el is None:
        return shots
    for shot in el.findall("screenshot"):
        images = [i for i in shot.findall("image") if i.get(LANG) is None and (i.text or "").strip()]
        if not images:
            continue
        source = [i for i in images if i.get("type") == "source"]
        best = source[0] if source else max(images, key=lambda i: int(i.get("width") or 0))
        caption = _default(shot, "caption")
        shots.append({"url": best.text.strip(), "caption": _text(caption) if caption is not None else None})
    return shots


def _icon(comp, origin: str, base: Path) -> tuple[str | None, str | None]:
    cached = stock = None
    for icon in comp.findall("icon"):
        kind, value = icon.get("type"), (icon.text or "").strip()
        if not value:
            continue
        if kind == "cached" and cached is None:
            for size in ICON_SIZES:
                rel = f"icons/{origin}/{size}/{value}"
                if (base / rel).is_file():
                    cached = rel
                    break
        elif kind == "stock" and stock is None:
            stock = value
    return cached, stock


def _parse_component(comp, origin: str, base: Path) -> App | None:
    attr = (comp.findtext("pkgname") or "").strip()
    app_id = (comp.findtext("id") or "").strip()
    if not attr or not app_id:
        return None
    name = _default(comp, "name")
    summary = _default(comp, "summary")
    holder = comp.find("developer")
    developer = _default(holder, "name") if holder is not None else _default(comp, "developer_name")
    homepage = next((u.text.strip() for u in comp.findall("url") if u.get("type") == "homepage" and u.text), None)
    launchable = next(
        (l.text.strip() for l in comp.findall("launchable") if l.get("type") == "desktop-id" and l.text), None
    )
    icon, stock = _icon(comp, origin, base)
    return App(
        attr=attr,
        app_id=app_id,
        name=_text(name) if name is not None else None,
        summary=_text(summary) if summary is not None else None,
        description=_description(_default(comp, "description")),
        icon=icon,
        icon_stock=stock,
        screenshots=_screenshots(comp.find("screenshots")),
        categories=[c.text.strip() for c in comp.findall("categories/category") if c.text],
        launchable=launchable,
        developer=_text(developer) if developer is not None else None,
        license=(comp.findtext("project_license") or "").strip() or None,
        homepage=homepage,
    )


def _catalog_files(base: Path) -> list[Path]:
    xml = base / "xml"
    if not xml.is_dir():
        return []
    return sorted(p for p in xml.iterdir() if p.name.endswith((".xml", ".xml.gz")))


def load(base: Path | None) -> dict[str, App]:
    """All apps by package attribute. Where several components name one package, the most complete wins."""
    apps: dict[str, App] = {}
    if base is None:
        return apps
    for path in _catalog_files(base):
        opener = gzip.open if path.name.endswith(".gz") else open
        with opener(path, "rb") as f:
            origin = None
            for event, el in ET.iterparse(f, events=("start", "end")):
                if event == "start":
                    if el.tag == "components" and origin is None:
                        origin = el.get("origin") or path.name.split(".")[0]
                    continue
                if el.tag != "component":
                    continue
                app = _parse_component(el, origin or "", base)
                el.clear()
                if app and (app.attr not in apps or app.quality() > apps[app.attr].quality()):
                    apps[app.attr] = app
    return apps
