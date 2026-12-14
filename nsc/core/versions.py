"""Nix's version comparison (builtins.compareVersions) and store path names."""

import re

_COMPONENT = re.compile(r"\d+|[^\d.\-]+")


def _components(version: str) -> list[str]:
    return _COMPONENT.findall(version)


def _compare_component(a: str, b: str) -> int:
    if a == b:
        return 0
    a_num, b_num = a.isdigit(), b.isdigit()
    if a_num and b_num:
        return (int(a) > int(b)) - (int(a) < int(b))
    if a == "" and b_num:
        return -1
    if b == "" and a_num:
        return 1
    if a == "pre":
        return -1
    if b == "pre":
        return 1
    if a_num:
        return 1
    if b_num:
        return -1
    return (a > b) - (a < b)


def compare(a: str, b: str) -> int:
    """-1, 0 or 1, as builtins.compareVersions. "1.0pre1" < "1.0" < "1.0.1" < "1.0a"."""
    ca, cb = _components(a), _components(b)
    for i in range(max(len(ca), len(cb))):
        c = _compare_component(ca[i] if i < len(ca) else "", cb[i] if i < len(cb) else "")
        if c:
            return c
    return 0


def store_name(path: str) -> str:
    """The name part of a store path: /nix/store/<hash>-firefox-162.0 → firefox-162.0."""
    base = path.rstrip("/").rsplit("/", 1)[-1]
    return base[33:] if len(base) > 33 and base[32] == "-" else base


def split_name(name: str) -> tuple[str, str]:
    """Name and version as builtins.parseDrvName: the version starts after the first "-" that is
    followed by something other than a letter."""
    for i, ch in enumerate(name):
        if ch == "-" and i + 1 < len(name) and not name[i + 1].isalpha():
            return name[:i], name[i + 1:]
    return name, ""


# Outputs other than "out" get their name appended: firefox-162.0-man
_OUTPUT_SUFFIX = re.compile(r"-(bin|dev|lib|man|doc|info|data|devdoc|debug|out|static)$")


def version_for(pname: str, names: list[str]) -> str | None:
    """The version of `pname` among store path names. Python applications' names start with the
    interpreter (python3.14-yubikey-manager-5.9.2). Other outputs append their name
    (vim-9.2.1252-xxd), so the shortest match is the main output."""
    pattern = re.compile(r"^(?:python\d+\.\d+-)?" + re.escape(pname) + r"-(?![A-Za-z])(.+)$")
    found = [m.group(1) for m in map(pattern.match, names) if m]
    if not found:
        return None
    return _OUTPUT_SUFFIX.sub("", min(found, key=lambda v: (len(_OUTPUT_SUFFIX.sub("", v)), len(v))))
