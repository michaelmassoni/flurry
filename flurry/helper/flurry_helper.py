#!/usr/bin/env python3
"""flurry-helper: the only part of Flurry that runs as root, through pkexec.

Flurry starts it as `flurry-helper session` when a job that changes the system begins, so the
password is asked for then and not after a long build. It prints a ready line, then carries out
requests from Flurry, one JSON object per line, until its input closes. It can do two things:

  {"command": "switch", "path": STOREPATH}
      make an already built NixOS system the current one (as `nixos-rebuild switch` does after
      building)
  {"command": "write-config", "path": PATH, "size": N}, followed by N bytes
      replace a .nix file under /etc/nixos with those bytes

After each request it prints a done line with the exit status. The app builds the system as the
user, so root never evaluates the user's configuration. This file imports nothing from the app,
so it can't be made to run the app's code as root.
"""

import json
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


MARK = "\x1fflurry-helper:"  # starts the lines Flurry reads; can't appear in command output by accident


class HelperError(Exception):
    pass


def say(line: str) -> None:
    os.write(1, (line + "\n").encode())


def switch(path: str) -> int:
    system = os.path.realpath(path)
    if not _STORE_PATH.match(system):
        raise HelperError(f"not a store path: {path}")
    activate = Path(system, "bin", "switch-to-configuration")
    if not activate.is_file() or not Path(system, "nixos-version").is_file():
        raise HelperError(f"not a NixOS system: {system}")
    env = {"PATH": PATH, "LANG": os.environ.get("LANG", "C.UTF-8")}
    # Record it as the newest system generation, then activate it and update the boot menu
    # stdin is Flurry's request channel: keep it away from the commands
    code = subprocess.run(["nix-env", "--profile", SYSTEM_PROFILE, "--set", system], env=env,
                          stdin=subprocess.DEVNULL).returncode
    if code != 0:
        return code
    argv = [str(activate), "switch"]
    if shutil.which("systemd-run", path=PATH):
        # As nixos-rebuild does: run it as its own unit, so restarting services can't kill it
        argv = [
            "systemd-run", "-E", "LOCALE_ARCHIVE", "-E", "NIXOS_INSTALL_BOOTLOADER", "--collect",
            "--no-ask-password", "--pipe", "--quiet", "--service-type=exec",
            "--unit=flurry-switch-to-configuration", "--wait", *argv,
        ]
    return subprocess.run(argv, env=env, stdin=subprocess.DEVNULL).returncode


def write_config(path: str, data: bytes) -> int:
    target = Path(path)
    try:
        real = target.resolve(strict=True)
    except OSError:
        raise HelperError(f"no such file: {target}") from None
    if real.suffix != ".nix" or ETC_NIXOS.resolve() not in real.parents:
        raise HelperError("only .nix files under /etc/nixos can be written")
    mode = real.stat().st_mode & 0o7777
    fd, tmp = tempfile.mkstemp(prefix=f".{real.name}.", dir=real.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, mode)
        os.replace(tmp, real)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return 0


def handle(request: dict, stdin) -> int:
    command, path = request.get("command"), request.get("path")
    if not isinstance(path, str):
        raise HelperError("no path given")
    if command == "switch":
        return switch(path)
    if command == "write-config":
        size = request.get("size")
        if not isinstance(size, int) or not 0 <= size <= 16 * 1024 * 1024:
            raise HelperError("bad size")
        data = stdin.read(size)
        if len(data) != size:
            raise HelperError("the file was cut short")
        return write_config(path, data)
    raise HelperError(f"unknown command: {command}")


def session() -> None:
    stdin = sys.stdin.buffer
    say(MARK + "ready")
    for line in stdin:
        try:
            request = json.loads(line)
            if not isinstance(request, dict):
                raise HelperError("bad request")
            code = handle(request, stdin)
        except (HelperError, ValueError) as e:
            say(f"flurry-helper: {e}")
            code = 2
        except OSError as e:
            say(f"flurry-helper: {e}")
            code = 1
        say(f"{MARK}done {code}")


def main() -> None:
    if os.geteuid() != 0:
        print("flurry-helper: must be run as root (through pkexec)", file=sys.stderr)
        sys.exit(2)
    if sys.argv[1:] != ["session"]:
        print("flurry-helper: usage: flurry-helper session", file=sys.stderr)
        sys.exit(2)
    session()


if __name__ == "__main__":
    main()
