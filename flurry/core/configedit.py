"""Lists, adds and removes packages in a NixOS configuration's environment.systemPackages.

Edits are made to the text in place, so comments and formatting are kept. Every edit is checked
before it is returned: the result must parse (tree-sitter, and `nix-instantiate --parse` where
available), and reading the list again must give exactly the old list plus or minus the one
package. Otherwise ConfigEditError is raised and nothing changes.
"""

from __future__ import annotations

import ctypes
import functools
import os
import re
import subprocess
import tempfile
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from tree_sitter import Node

TARGET = "environment.systemPackages"
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_'\-]*$")


class ConfigEditError(Exception):
    pass


@functools.cache
def _language():
    """The Nix grammar, loaded when first needed. The package points FLURRY_NIX_GRAMMAR at the
    compiled grammar; otherwise it comes from the tree-sitter-nix Python package (whose
    dependencies are much larger and slower to import)."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)  # Language(int) is deprecated, not removed
        from tree_sitter import Language

        grammar = os.environ.get("FLURRY_NIX_GRAMMAR")
        if grammar:
            function = ctypes.CDLL(grammar).tree_sitter_nix
            function.restype = ctypes.c_void_p
            return Language(function())
        import tree_sitter_nix

        return Language(tree_sitter_nix.language())


def _parse(text: str):
    from tree_sitter import Parser

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        return Parser(_language()).parse(text.encode())


def _named(node: Node) -> list[Node]:
    return [c for c in node.named_children if c.type != "comment"]


def _attrpath_parts(node: Node) -> list[str]:
    parts = []
    for c in node.named_children:
        if c.type == "identifier":
            parts.append(c.text.decode())
        elif c.type == "string_expression":
            frags = [f for f in c.named_children]
            if len(frags) == 1 and frags[0].type == "string_fragment":
                parts.append(frags[0].text.decode())
            elif not frags:
                parts.append("")
            else:
                return []  # interpolated: can't know the name
        else:
            return []
    return parts


def _binding_path(binding: Node) -> list[str]:
    """The full attribute path of a binding, including the bindings it is nested in."""
    path: list[str] = []
    node = binding
    while node is not None:
        if node.type == "binding":
            attrpath = next((c for c in node.named_children if c.type == "attrpath"), None)
            if attrpath is None:
                return []
            path = _attrpath_parts(attrpath) + path
        node = node.parent
    return path


def _binding_value(binding: Node) -> Node | None:
    named = _named(binding)
    return named[1] if len(named) >= 2 and named[0].type == "attrpath" else None


@dataclass
class _ListSite:
    node: Node  # the list_expression
    with_pkgs: bool  # inside `with pkgs;`, so items are bare names


def _find_lists(value: Node, with_pkgs: bool = False) -> list[_ListSite]:
    """The package lists in a systemPackages value, in source order: a list, `with pkgs; [...]`,
    parentheses, and lists joined with `++`."""
    if value.type == "list_expression":
        return [_ListSite(value, with_pkgs)]
    if value.type == "parenthesized_expression":
        return [s for c in _named(value) for s in _find_lists(c, with_pkgs)]
    if value.type == "with_expression":
        named = _named(value)
        if len(named) == 2:
            return _find_lists(named[1], with_pkgs or named[0].text.decode() == "pkgs")
    if value.type == "binary_expression":
        op = next((c.text.decode() for c in value.children if not c.is_named), None)
        if op == "++":
            return [s for c in _named(value) for s in _find_lists(c, with_pkgs)]
    return []


def _item_name(item: Node, with_pkgs: bool) -> str | None:
    """The package attribute an item refers to, or None for anything else (overrides, calls)."""
    if item.type == "variable_expression":
        name = item.text.decode()
        return name if with_pkgs and name != "pkgs" else None
    if item.type == "select_expression":
        named = _named(item)
        if len(named) != 2 or named[0].type != "variable_expression" or named[1].type != "attrpath":
            return None
        head = named[0].text.decode()
        parts = _attrpath_parts(named[1])
        if not parts:
            return None
        if head == "pkgs":
            return ".".join(parts)
        return ".".join([head, *parts]) if with_pkgs else None
    return None


@dataclass
class _Site:
    lists: list[_ListSite]
    items: list[tuple[Node, str | None]]  # every item of every list, in order

    @property
    def target(self) -> _ListSite:
        """Where new packages go: the first `with pkgs;` list, else the first list."""
        return next((s for s in self.lists if s.with_pkgs), self.lists[0])


def _locate(text: str) -> _Site:
    tree = _parse(text)
    if tree.root_node.has_error:
        raise ConfigEditError("The configuration has a syntax error")
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        if node.type == "binding" and ".".join(_binding_path(node)) == TARGET:
            value = _binding_value(node)
            lists = _find_lists(value) if value is not None else []
            if not lists:
                raise ConfigEditError(f"{TARGET} is not a list this app can edit")
            items = [(c, _item_name(c, s.with_pkgs)) for s in lists for c in _named(s.node)]
            return _Site(lists, items)
        stack.extend(reversed(node.children))
    raise ConfigEditError(f"There is no {TARGET} in this file")


def list_packages(text: str) -> list[str]:
    """The package attributes in environment.systemPackages, in order. Items that aren't a plain
    package (overrides, function calls) are left out."""
    return [name for _, name in _locate(text).items if name]


def _quote_path(attr: str) -> str:
    return ".".join(p if _IDENT.match(p) else '"' + p.replace("\\", "\\\\").replace('"', '\\"') + '"'
                    for p in attr.split("."))


def _line_start(text: str, pos: int) -> int:
    return text.rfind("\n", 0, pos) + 1


def _indent_of(text: str, pos: int) -> str:
    start = _line_start(text, pos)
    line = text[start:pos]
    return line[: len(line) - len(line.lstrip())]


def _byte_to_char(text: str, offset: int) -> int:
    return len(text.encode()[:offset].decode())


def add_package(text: str, attr: str) -> str:
    """`text` with `attr` added at the end of environment.systemPackages."""
    site = _locate(text)
    names = [n for _, n in site.items if n]
    if attr in names:
        raise ConfigEditError(f"{attr} is already in {TARGET}")
    target = site.target
    entry = _quote_path(attr) if target.with_pkgs else "pkgs." + _quote_path(attr)
    lst = target.node
    in_target = [(node, n) for node, n in site.items if node.parent == lst]
    # The new package is listed after the target list's items and before later lists' items
    last_index = max((i for i, (node, _) in enumerate(site.items) if node.parent == lst), default=None)
    if last_index is None:
        position = sum(1 for node, n in site.items if n and node.start_byte < lst.start_byte)
    else:
        position = sum(1 for _, n in site.items[: last_index + 1] if n)
    expected = names[:position] + [attr] + names[position:]
    close = _byte_to_char(text, lst.end_byte) - 1  # the "]"
    if in_target:
        last = in_target[-1][0]
        last_end = _byte_to_char(text, last.end_byte)
        # After the last item, or after a comment that follows it on the same line
        line_end = text.find("\n", last_end)
        if line_end == -1 or line_end > close:
            new = text[:last_end] + " " + entry + text[last_end:]
        else:
            indent = _indent_of(text, _byte_to_char(text, last.start_byte))
            new = text[: line_end + 1] + indent + entry + "\n" + text[line_end + 1:]
    else:
        open_ = _byte_to_char(text, lst.start_byte)
        close_line = _line_start(text, close)
        if close_line > open_ and not text[close_line:close].strip():
            # "]" on its own line: put the package on a line above it
            indent = text[close_line:close] + "  "
            new = text[:close_line] + indent + entry + "\n" + text[close_line:]
        else:
            new = text[: open_ + 1] + " " + entry + " " + text[close:].lstrip(" ")
    return _checked(text, new, names, expected)


def remove_package(text: str, attr: str) -> str:
    """`text` without `attr` in environment.systemPackages. A comment on the same line as the
    package goes too when the package is alone on that line."""
    site = _locate(text)
    names = [n for _, n in site.items if n]
    matches = [node for node, n in site.items if n == attr]
    if not matches:
        raise ConfigEditError(f"{attr} is not in {TARGET}")
    node = matches[0]
    start, end = _byte_to_char(text, node.start_byte), _byte_to_char(text, node.end_byte)
    line_start = _line_start(text, start)
    line_end = text.find("\n", end)
    line_end = len(text) if line_end == -1 else line_end
    before, after = text[line_start:start], text[end:line_end]
    after_code = after.split("#", 1)[0]
    if not before.strip() and not after_code.strip():
        # Alone on its line (perhaps with a trailing comment): drop the whole line
        new = text[:line_start] + text[min(line_end + 1, len(text)):]
    elif not before.strip():
        # First on a line with others: take the spaces after it
        gap = len(after) - len(after.lstrip(" \t"))
        new = text[:start] + text[end + gap:]
    else:
        # After something on the line: take the spaces before it
        gap = len(before) - len(before.rstrip(" \t"))
        new = text[: start - gap] + text[end:]
    expected = list(names)
    expected.remove(attr)
    return _checked(text, new, names, expected)


def _nix_parses(text: str) -> bool | None:
    """True or False from `nix-instantiate --parse`; None if it can't be run."""
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".nix", delete=True) as f:
            f.write(text)
            f.flush()
            result = subprocess.run(
                ["nix-instantiate", "--parse", f.name], capture_output=True, timeout=30
            )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.returncode == 0


def _checked(old: str, new: str, before: list[str], expected: list[str]) -> str:
    try:
        after = list_packages(new)
    except ConfigEditError as e:
        raise ConfigEditError(f"The edit would break the configuration ({e}); nothing was changed") from e
    if after != expected:
        raise ConfigEditError("The edit didn't give the expected package list; nothing was changed")
    if _nix_parses(new) is False:
        raise ConfigEditError("Nix can't parse the edited configuration; nothing was changed")
    return new


def write(path: Path, text: str) -> None:
    """Replaces `path` with `text` atomically, keeping its permissions."""
    mode = path.stat().st_mode & 0o7777
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
