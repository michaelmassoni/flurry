"""Combining nixpkgs and Flathub search results."""

import dataclasses

from ..core.flathub import CatalogApp
from ..core.index.query import Summary


def flathub_summary(app: CatalogApp) -> Summary:
    return Summary(attr=f"flathub:{app.id}", pname=app.id, version="", name=app.name, summary=app.summary,
                   icon=None, icon_stock=None, is_app=True, icon_url=app.icon, source="flathub")


def _tier(name: str, query: str) -> int:
    name = name.lower()
    return 0 if name == query else 1 if name.startswith(query) else 2 if query in name else 3


def merge(nix: list[Summary], apps: list[CatalogApp], query: str) -> list[Summary]:
    """Adds Flathub apps to nixpkgs results without reordering either: each Flathub app goes before
    the first nixpkgs result whose name matches the query less well than the app's name does."""
    q = " ".join(query.lower().split())
    merged = list(nix)
    position = 0
    for app in apps:
        tier = _tier(app.name, q)
        while position < len(merged) and (merged[position].source == "flathub"
                                          or _tier(merged[position].name, q) <= tier):
            position += 1
        merged.insert(position, flathub_summary(app))
        position += 1
    return merged


def borrow(s: Summary, app: CatalogApp | None) -> Summary:
    """A nixpkgs package without AppStream data, shown with the name and icon of the same app on
    Flathub (firefox shows as Firefox, with its icon)."""
    if app is None or s.is_app or s.source != "nixpkgs":
        return s
    return dataclasses.replace(s, name=app.name, summary=app.summary or s.summary, icon_url=app.icon,
                               is_app=True, icon_key=app.id)
