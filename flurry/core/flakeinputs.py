"""Which inputs of the system flake have newer commits than flake.lock has.

Packages from nixpkgs are compared with the package list, but other inputs (a browser's own flake, a
local checkout) aren't in it: for those we ask each input's git remote for the commit its branch is on
now, with `git ls-remote`, and compare it with the locked one. Only the flake's direct inputs are
checked, since those are what you chose; `nix flake update` updates the rest along with them.
"""

import json
import logging
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger(__name__)

LS_REMOTE_TIMEOUT = 30  # seconds per input

_FORGES = {"github": "github.com", "gitlab": "gitlab.com", "sourcehut": "git.sr.ht"}


@dataclass(frozen=True)
class Input:
    name: str  # as in the flake's inputs, e.g. "zen-browser"
    remote: str  # what `git ls-remote` takes
    ref: str | None  # branch or tag; None for the remote's default branch
    locked: str  # the commit in flake.lock
    locked_date: datetime | None


@dataclass(frozen=True)
class InputUpdate:
    name: str
    locked: str
    latest: str
    locked_date: datetime | None


def _remote(original: dict) -> str | None:
    kind = original.get("type")
    if kind in _FORGES:
        host = original.get("host") or _FORGES[kind]
        owner = original.get("owner")
        repo = original.get("repo")
        if not owner or not repo:
            return None
        if kind == "sourcehut" and not owner.startswith("~"):
            owner = "~" + owner
        return f"https://{host}/{owner}/{repo}" + (".git" if kind != "sourcehut" else "")
    if kind == "git":
        url = original.get("url")
        if isinstance(url, str) and url:
            return url.removeprefix("file://") if url.startswith("file:///") else url
    return None  # tarballs, paths and registry names have no branch to follow


def inputs(lock: dict) -> list[Input]:
    """The direct inputs of a flake.lock that follow a git branch or tag."""
    nodes = lock.get("nodes", {})
    root = nodes.get(lock.get("root", "root"), {})
    found = []
    for name, node_name in sorted(root.get("inputs", {}).items()):
        if not isinstance(node_name, str):
            continue  # a `follows` to another input's input
        node = nodes.get(node_name, {})
        original, locked = node.get("original") or {}, node.get("locked") or {}
        if "rev" in original or not locked.get("rev"):
            continue  # pinned to a commit: nothing to update
        remote = _remote(original)
        if remote is None:
            continue
        modified = locked.get("lastModified")
        found.append(Input(
            name=name, remote=remote, ref=original.get("ref"), locked=locked["rev"],
            locked_date=datetime.fromtimestamp(modified, timezone.utc) if isinstance(modified, int) else None))
    return found


def read_inputs(flake: Path) -> list[Input]:
    try:
        return inputs(json.loads((flake / "flake.lock").read_text()))
    except (OSError, ValueError) as e:
        log.warning("can't read %s: %s", flake / "flake.lock", e)
        return []


def _parse_ls_remote(output: str, ref: str | None) -> str | None:
    refs = {}
    for line in output.splitlines():
        rev, _, name = line.partition("\t")
        if rev and name:
            refs[name] = rev
    if ref is None:
        return refs.get("HEAD")
    if ref.startswith("refs/"):
        return refs.get(ref)
    # A branch first, as Nix does; for an annotated tag, the commit it points to
    return (refs.get(f"refs/heads/{ref}") or refs.get(f"refs/tags/{ref}^{{}}") or refs.get(f"refs/tags/{ref}"))


def latest_rev(item: Input) -> str | None:
    """The commit the input's branch is on now, or None if the remote couldn't be asked."""
    patterns = ["HEAD"] if item.ref is None else (
        [item.ref] if item.ref.startswith("refs/") else [f"refs/heads/{item.ref}", f"refs/tags/{item.ref}*"])
    try:
        result = subprocess.run(
            ["git", "ls-remote", "--", item.remote, *patterns], capture_output=True, text=True,
            timeout=LS_REMOTE_TIMEOUT, stdin=subprocess.DEVNULL,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "", "SSH_ASKPASS": ""})
    except (OSError, subprocess.TimeoutExpired) as e:
        log.warning("can't check flake input %s: %s", item.name, e)
        return None
    if result.returncode != 0:
        log.warning("can't check flake input %s: %s", item.name, result.stderr.strip())
        return None
    return _parse_ls_remote(result.stdout, item.ref)


def latest_revs(items: list[Input], jobs: int = 8) -> dict[str, tuple[str, str]]:
    """remote+ref -> (the locked commit then, the newest commit), for the inputs whose remote answered.

    Needs the network. The locked commit is kept so that an answer is ignored once flake.lock moves on.
    """
    if not items:
        return {}
    with ThreadPoolExecutor(max_workers=min(jobs, len(items))) as pool:
        revs = pool.map(latest_rev, items)
    return {key(i): (i.locked, rev) for i, rev in zip(items, revs) if rev}


def key(item: Input) -> str:
    return f"{item.remote}#{item.ref or ''}"


def updates(items: list[Input], latest: dict[str, tuple[str, str]]) -> list[InputUpdate]:
    """The inputs whose locked commit isn't the newest one seen, for answers about the same locked commit."""
    found = []
    for i in items:
        locked_then, rev = latest.get(key(i), (None, None))
        if locked_then == i.locked and rev != i.locked:
            found.append(InputUpdate(i.name, i.locked, rev, i.locked_date))
    return found
