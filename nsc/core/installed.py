"""What is installed: system packages (from the configuration), the user's nix profile, old
nix-env installs and Flatpaks. Versions come from the store paths actually installed, so reading
them needs no network and no Nix evaluation."""

import json
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from . import configedit
from .index.query import Index
from .settings import Settings
from .versions import split_name, store_name, version_for

CURRENT_SYSTEM = Path("/run/current-system/sw")
TIMEOUT = 30


def _run(argv: list[str]) -> str | None:
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout if result.returncode == 0 else None


@dataclass
class SystemPackage:
    attr: str
    version: str | None  # installed now; None if not found in the running system (not rebuilt yet)
    in_index: bool


@dataclass
class ProfilePackage:
    name: str  # the profile element's name, used to remove or upgrade it
    attr: str | None  # the nixpkgs attribute, if it came from nixpkgs
    source: str  # the flake it came from, e.g. "flake:nixpkgs"
    version: str | None
    store_paths: list[str] = field(default_factory=list)

    @property
    def from_nixpkgs(self) -> bool:
        return self.attr is not None


@dataclass
class EnvPackage:
    pname: str
    version: str


@dataclass
class Flatpak:
    app_id: str
    name: str
    version: str
    installation: str  # "user" or "system"


def system_store_names(root: Path = CURRENT_SYSTEM) -> list[str] | None:
    out = _run(["nix-store", "--query", "--references", str(root)])
    if out is None:
        return None
    return [store_name(p) for p in out.split()]


def system_packages(settings: Settings, index: Index | None, store_names: list[str] | None = None) -> list[SystemPackage]:
    """The packages in the configuration's environment.systemPackages, with installed versions."""
    if settings.system_config is None:
        return []
    attrs = configedit.list_packages(settings.system_config.read_text())
    names = system_store_names() if store_names is None else store_names
    packages = []
    for attr in attrs:
        pkg = index.package(attr) if index else None
        pname = pkg.pname if pkg else attr.rsplit(".", 1)[-1]
        version = version_for(pname, names) if names else None
        packages.append(SystemPackage(attr, version, pkg is not None))
    return packages


_NIXPKGS_SOURCES = ("flake:nixpkgs", "github:NixOS/nixpkgs", "github:nixos/nixpkgs")


def _nixpkgs_attr(element: dict) -> str | None:
    url = element.get("originalUrl") or ""
    attr_path = element.get("attrPath") or ""
    if not url.startswith(_NIXPKGS_SOURCES):
        return None
    # legacyPackages.x86_64-linux.firefox → firefox
    parts = attr_path.split(".")
    if len(parts) >= 3 and parts[0] in ("legacyPackages", "packages"):
        return ".".join(parts[2:])
    return None


def profile_packages(index: Index | None = None) -> list[ProfilePackage]:
    out = _run(["nix", "profile", "list", "--json"])
    if not out:
        return []
    try:
        elements = json.loads(out).get("elements") or {}
    except (ValueError, AttributeError):
        return []
    if isinstance(elements, list):  # Nix before 2.20 used a list without names
        elements = {str(i): e for i, e in enumerate(elements)}
    packages = []
    for name, element in elements.items():
        if not isinstance(element, dict) or element.get("active") is False:
            continue
        paths = [p for p in element.get("storePaths") or [] if isinstance(p, str)]
        names = [store_name(p) for p in paths]
        attr = _nixpkgs_attr(element)
        pkg = index.package(attr) if index and attr else None
        if pkg:
            version = version_for(pkg.pname, names)
        else:
            version = split_name(names[0])[1] or None if names else None
        packages.append(ProfilePackage(name, attr, element.get("originalUrl") or "", version, paths))
    return packages


def env_packages() -> list[EnvPackage]:
    """Packages installed with nix-env. Empty when the profile is a `nix profile` one."""
    out = _run(["nix-env", "--query", "--json"])
    if not out:
        return []
    try:
        data = json.loads(out)
    except ValueError:
        return []
    return [
        EnvPackage(v.get("pname") or split_name(v.get("name", ""))[0], v.get("version") or "")
        for v in data.values()
        if isinstance(v, dict)
    ]


def flatpaks() -> list[Flatpak]:
    out = _run(["flatpak", "list", "--app", "--columns=application,name,version,installation"])
    if not out:
        return []
    apps = []
    for line in out.splitlines():
        cols = line.split("\t")
        if len(cols) >= 4 and cols[0]:
            apps.append(Flatpak(cols[0], cols[1], cols[2], cols[3]))
    return apps
