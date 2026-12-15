import os
import shutil
import subprocess
from pathlib import Path

import pytest

from flurry.core import flakeinputs

LOCK = {
    "root": "root",
    "version": 7,
    "nodes": {
        "root": {"inputs": {
            "nixpkgs": "nixpkgs_2", "zen": "zen", "local": "local", "pinned": "pinned",
            "tarball": "tarball", "followed": ["zen", "nixpkgs"], "lab": "lab", "hut": "hut",
        }},
        "nixpkgs_2": {
            "locked": {"type": "github", "owner": "NixOS", "repo": "nixpkgs", "rev": "a" * 40, "lastModified": 1796840808},
            "original": {"type": "github", "owner": "NixOS", "repo": "nixpkgs", "ref": "nixos-unstable"},
        },
        "zen": {
            "locked": {"type": "github", "owner": "z", "repo": "zen-flake", "rev": "b" * 40},
            "original": {"type": "github", "owner": "z", "repo": "zen-flake"},
        },
        "local": {
            "locked": {"type": "git", "url": "file:///home/me/app", "ref": "main", "rev": "c" * 40},
            "original": {"type": "git", "url": "file:///home/me/app", "ref": "main"},
        },
        "pinned": {
            "locked": {"type": "github", "owner": "p", "repo": "p", "rev": "d" * 40},
            "original": {"type": "github", "owner": "p", "repo": "p", "rev": "d" * 40},
        },
        "tarball": {
            "locked": {"type": "tarball", "url": "https://example.org/x.tar.gz", "rev": "e" * 40},
            "original": {"type": "tarball", "url": "https://example.org/x.tar.gz"},
        },
        "lab": {
            "locked": {"type": "gitlab", "owner": "g", "repo": "r", "rev": "f" * 40},
            "original": {"type": "gitlab", "owner": "g", "repo": "r", "host": "gitlab.gnome.org"},
        },
        "hut": {
            "locked": {"type": "sourcehut", "owner": "~u", "repo": "r", "rev": "1" * 40},
            "original": {"type": "sourcehut", "owner": "~u", "repo": "r"},
        },
    },
}


def test_inputs_follow_branches_only():
    items = {i.name: i for i in flakeinputs.inputs(LOCK)}
    assert sorted(items) == ["hut", "lab", "local", "nixpkgs", "zen"]
    assert items["nixpkgs"].remote == "https://github.com/NixOS/nixpkgs.git"
    assert items["nixpkgs"].ref == "nixos-unstable"
    assert items["nixpkgs"].locked_date.year == 2026
    assert items["zen"].ref is None and items["zen"].locked_date is None
    assert items["local"].remote == "/home/me/app"
    assert items["lab"].remote == "https://gitlab.gnome.org/g/r.git"
    assert items["hut"].remote == "https://git.sr.ht/~u/r"


def test_parse_ls_remote():
    out = "1111\tHEAD\n2222\trefs/heads/main\n3333\trefs/tags/v1\n4444\trefs/tags/v1^{}\n"
    assert flakeinputs._parse_ls_remote(out, None) == "1111"
    assert flakeinputs._parse_ls_remote(out, "main") == "2222"
    assert flakeinputs._parse_ls_remote(out, "v1") == "4444"  # the commit, not the tag object
    assert flakeinputs._parse_ls_remote(out, "refs/heads/main") == "2222"
    assert flakeinputs._parse_ls_remote(out, "gone") is None


def test_updates_ignore_answers_about_an_older_lock():
    zen = next(i for i in flakeinputs.inputs(LOCK) if i.name == "zen")
    key = flakeinputs.key(zen)
    assert [u.latest for u in flakeinputs.updates([zen], {key: ("b" * 40, "9" * 40)})] == ["9" * 40]
    assert flakeinputs.updates([zen], {key: ("b" * 40, "b" * 40)}) == []  # up to date
    # flake.lock changed since the remote was asked: the answer says nothing about it
    assert flakeinputs.updates([zen], {key: ("0" * 40, "9" * 40)}) == []
    assert flakeinputs.updates([zen], {}) == []


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_latest_rev_of_a_local_repo(tmp_path: Path):
    def git(*args):
        return subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True,
                              text=True, env={"PATH": os.environ["PATH"], "GIT_CONFIG_GLOBAL": "/dev/null", "HOME": str(tmp_path),
                                              "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.org",
                                              "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.org"}
                              ).stdout.strip()

    git("init", "-q", "-b", "main")
    git("commit", "-q", "--allow-empty", "-m", "one")
    first = git("rev-parse", "HEAD")
    git("commit", "-q", "--allow-empty", "-m", "two")
    second = git("rev-parse", "HEAD")
    item = flakeinputs.Input("app", str(tmp_path), "main", first, None)
    assert flakeinputs.latest_rev(item) == second
    latest = flakeinputs.latest_revs([item])
    assert [u.latest for u in flakeinputs.updates([item], latest)] == [second]
    assert flakeinputs.latest_rev(flakeinputs.Input("gone", str(tmp_path / "missing"), None, first, None)) is None
