#!/usr/bin/env python3
"""nsc-helper: the only part of Nix Software Center that runs as root, through pkexec.

It does two things and nothing else:
  rebuild [--flake PATH#NAME]   run `nixos-rebuild switch`
  write-config PATH             replace a .nix file under /etc/nixos with stdin

It imports nothing from the app, so it can't be made to run the app's code as root.
"""

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

PATH = "/run/wrappers/bin:/run/current-system/sw/bin"
ETC_NIXOS = Path("/etc/nixos")
_HOST = re.compile(r"^[A-Za-z0-9_.\-]+$")


def fail(msg: str) -> None:
    print(f"nsc-helper: {msg}", file=sys.stderr)
    sys.exit(2)


def rebuild(args: list[str]) -> int:
    argv = ["nixos-rebuild", "switch"]
    if args:
        if len(args) != 2 or args[0] != "--flake":
            fail("usage: rebuild [--flake PATH#NAME]")
        path, _, host = args[1].partition("#")
        flake = Path(path)
        if not flake.is_absolute() or not (flake / "flake.nix").is_file():
            fail(f"not a flake directory: {path}")
        if host and not _HOST.match(host):
            fail(f"bad configuration name: {host}")
        argv += ["--flake", f"{flake.resolve()}#{host}" if host else str(flake.resolve())]
    env = {"PATH": PATH, "LANG": os.environ.get("LANG", "C.UTF-8")}
    return subprocess.run(argv, env=env).returncode


def write_config(args: list[str]) -> int:
    if len(args) != 1:
        fail("usage: write-config PATH")
    target = Path(args[0])
    try:
        real = target.resolve(strict=True)
    except OSError:
        fail(f"no such file: {target}")
    if real.suffix != ".nix" or ETC_NIXOS.resolve() not in real.parents:
        fail("only .nix files under /etc/nixos can be written")
    text = sys.stdin.read()
    mode = real.stat().st_mode & 0o7777
    fd, tmp = tempfile.mkstemp(prefix=f".{real.name}.", dir=real.parent)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, real)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return 0


def main() -> None:
    if os.geteuid() != 0:
        fail("must be run as root (through pkexec)")
    if len(sys.argv) < 2:
        fail("usage: nsc-helper rebuild|write-config ...")
    command, args = sys.argv[1], sys.argv[2:]
    if command == "rebuild":
        sys.exit(rebuild(args))
    if command == "write-config":
        sys.exit(write_config(args))
    fail(f"unknown command: {command}")


if __name__ == "__main__":
    main()
