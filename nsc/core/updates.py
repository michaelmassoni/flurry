"""Which installed packages have a newer version in the index."""

from dataclasses import dataclass

from .index.query import Index
from .installed import ProfilePackage, SystemPackage
from .versions import compare


@dataclass
class Update:
    kind: str  # "system" or "user"
    attr: str
    name: str  # profile element name for user updates; the attribute for system ones
    installed: str
    available: str


def _newer(installed: str | None, available: str | None) -> bool:
    return bool(installed and available and compare(available, installed) > 0)


def system_updates(packages: list[SystemPackage], index: Index) -> list[Update]:
    updates = []
    for p in packages:
        pkg = index.package(p.attr)
        if pkg and _newer(p.version, pkg.version):
            updates.append(Update("system", p.attr, p.attr, p.version, pkg.version))
    return updates


def user_updates(packages: list[ProfilePackage], index: Index) -> list[Update]:
    updates = []
    for p in packages:
        if not p.attr:
            continue
        pkg = index.package(p.attr)
        if pkg and _newer(p.version, pkg.version):
            updates.append(Update("user", p.attr, p.name, p.version, pkg.version))
    return updates
