#!/usr/bin/env python3
"""nsc-helper: the only part of Nix Software Center that runs as root, through pkexec.

It does two things and nothing else:
  switch STOREPATH   make an already built NixOS system the current one (as `nixos-rebuild
                     switch` does after building)
  write-config PATH  replace a .nix file under /etc/nixos with stdin

The app builds the system as the user, so root never evaluates the user's configuration.
This file imports nothing from the app, so it can't be made to run the app's code as root.
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PATH = "/run/wrappers/bin:/run/current-system/sw/bin"
ETC_NIXOS = Path("/etc/nixos")
SYSTEM_PROFILE = "/nix/var/nix/profiles/system"
_STORE_PATH = re.compile(r"^/nix/store/[0-9a-df-np-sv-z]{32}-[A-Za-z0-9+._?=-]+$")


def fail(msg: str) -> None:
    print(f"nsc-helper: {msg}", file=sys.stderr)
    sys.exit(2)


def switch(args: list[str]) -> int:
    if len(args) != 1:
        fail("usage: switch STOREPATH")
    system = os.path.realpath(args[0])
    if not _STORE_PATH.match(system):
        fail(f"not a store path: {args[0]}")
    activate = Path(system, "bin", "switch-to-configuration")
    if not activate.is_file() or not Path(system, "nixos-version").is_file():
        fail(f"not a NixOS system: {system}")
    env = {"PATH": PATH, "LANG": os.environ.get("LANG", "C.UTF-8")}
    # Record it as the newest system generation, then activate it and update the boot menu
    code = subprocess.run(["nix-env", "--profile", SYSTEM_PROFILE, "--set", system], env=env).returncode
    if code != 0:
        return code
    argv = [str(activate), "switch"]
    if shutil.which("systemd-run", path=PATH):
        # As nixos-rebuild does: run it as its own unit, so restarting services can't kill it
        argv = [
            "systemd-run", "-E", "LOCALE_ARCHIVE", "-E", "NIXOS_INSTALL_BOOTLOADER", "--collect",
            "--no-ask-password", "--pipe", "--quiet", "--service-type=exec",
            "--unit=nsc-switch-to-configuration", "--wait", *argv,
        ]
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
        fail("usage: nsc-helper switch|write-config ...")
    command, args = sys.argv[1], sys.argv[2:]
    if command == "switch":
        sys.exit(switch(args))
    if command == "write-config":
        sys.exit(write_config(args))
    fail(f"unknown command: {command}")


if __name__ == "__main__":
    main()
