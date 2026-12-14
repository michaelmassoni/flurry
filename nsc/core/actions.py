"""Installs, removals and updates, as jobs made of steps.

A step is a command or a piece of Python (such as editing the configuration). Jobs stream every
line of output to a callback, can be cancelled, and undo their earlier steps when a later one
fails: a failed rebuild puts the configuration (or flake.lock) back as it was.
Only the rebuild and writing a root-owned configuration run as root, through nsc-helper.
"""

import os
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import configedit
from .settings import Settings

Output = Callable[[str], None]
HELPER = Path(__file__).resolve().parent.parent / "helper" / "nsc_helper.py"


class ActionError(Exception):
    pass


@dataclass
class Step:
    description: str
    argv: list[str] | None = None
    env: dict[str, str] | None = None
    stdin: str | None = None
    func: Callable[[], None] | None = None
    undo: Callable[[], None] | None = None  # run if a later step fails

    def command_line(self) -> str:
        if self.argv is None:
            return "(edit)"
        env = " ".join(f"{k}={v}" for k, v in (self.env or {}).items())
        return (env + " " if env else "") + " ".join(self.argv)


@dataclass
class Job:
    title: str
    steps: list[Step]
    _proc: subprocess.Popen | None = field(default=None, repr=False)
    _cancelled: threading.Event = field(default_factory=threading.Event, repr=False)

    def describe(self) -> list[str]:
        return [f"{s.description}: {s.command_line()}" for s in self.steps]

    def cancel(self) -> None:
        self._cancelled.set()
        proc = self._proc
        if proc and proc.poll() is None:
            proc.terminate()

    def run(self, output: Output) -> bool:
        """Runs every step; on failure undoes the finished ones (newest first) and returns False."""
        done: list[Step] = []
        for step in self.steps:
            if self._cancelled.is_set():
                output("Cancelled")
                self._undo(done, output)
                return False
            output(f"==> {step.description}")
            try:
                ok = self._run_step(step, output)
            except (OSError, configedit.ConfigEditError, ActionError) as e:
                output(f"error: {e}")
                ok = False
            if not ok:
                self._undo(done, output)
                return False
            done.append(step)
        return True

    def _run_step(self, step: Step, output: Output) -> bool:
        if step.func is not None:
            step.func()
            return True
        env = {**os.environ, **(step.env or {})}
        self._proc = subprocess.Popen(
            step.argv,
            stdin=subprocess.PIPE if step.stdin is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            env=env,
        )
        if step.stdin is not None:
            self._proc.stdin.write(step.stdin)
            self._proc.stdin.close()
        for line in self._proc.stdout:
            output(line.rstrip("\n"))
        code = self._proc.wait()
        self._proc = None
        if code != 0:
            output(f"error: {step.argv[0]} exited with status {code}")
        return code == 0

    def _undo(self, done: list[Step], output: Output) -> None:
        for step in reversed(done):
            if step.undo is None:
                continue
            output(f"==> Undoing: {step.description}")
            try:
                step.undo()
            except Exception as e:  # report and carry on undoing the rest
                output(f"error: could not undo: {e}")


def _helper(*args: str) -> list[str]:
    """The root helper through pkexec. The package sets NSC_HELPER to its wrapped copy."""
    helper = os.environ.get("NSC_HELPER")
    base = [helper] if helper else [sys.executable, str(HELPER)]
    return ["pkexec", *base, *args]


def _rebuild_step(settings: Settings) -> Step:
    args = ["rebuild"] + (["--flake", settings.flake_ref] if settings.flake_ref else [])
    return Step("Rebuild the system (asks for your password)", argv=_helper(*args))


def _write_file(path: Path, text: str) -> None:
    if os.access(path, os.W_OK) and os.access(path.parent, os.W_OK):
        configedit.write(path, text)
        return
    result = subprocess.run(_helper("write-config", str(path)), input=text, text=True, capture_output=True)
    if result.returncode != 0:
        raise ActionError(result.stderr.strip() or f"Could not write {path}")


def _config(settings: Settings) -> Path:
    if settings.system_config is None:
        raise ActionError("No system configuration file is set")
    return settings.system_config


# ---- user packages ----

def install_user(attr: str, unfree: bool = False) -> Job:
    argv = ["nix", "profile", "install", f"nixpkgs#{attr}"]
    env = None
    if unfree:
        argv.insert(3, "--impure")
        env = {"NIXPKGS_ALLOW_UNFREE": "1"}
    return Job(f"Install {attr}", [Step(f"Install {attr} for your user", argv=argv, env=env)])


def remove_user(name: str) -> Job:
    return Job(f"Remove {name}", [Step(f"Remove {name} from your profile", argv=["nix", "profile", "remove", name])])


def upgrade_user(names: list[str]) -> Job:
    if not names:
        raise ActionError("Nothing to update")
    return Job(
        "Update user packages",
        [Step(f"Update {', '.join(names)}", argv=["nix", "profile", "upgrade", "--impure", *names],
              env={"NIXPKGS_ALLOW_UNFREE": "1"})],
    )


def remove_env(pname: str) -> Job:
    return Job(f"Remove {pname}", [Step(f"Remove {pname} (nix-env)", argv=["nix-env", "--uninstall", pname])])


# ---- system packages ----

def _edit_config_job(title: str, description: str, settings: Settings, edit: Callable[[str], str]) -> Job:
    path = _config(settings)
    old = path.read_text()
    new = edit(old)  # raises ConfigEditError before anything changes
    return Job(
        title,
        [
            Step(description, func=lambda: _write_file(path, new), undo=lambda: _write_file(path, old)),
            _rebuild_step(settings),
        ],
    )


def install_system(attr: str, settings: Settings) -> Job:
    path = _config(settings)
    return _edit_config_job(
        f"Install {attr}", f"Add {attr} to {path.name}", settings, lambda t: configedit.add_package(t, attr)
    )


def remove_system(attr: str, settings: Settings) -> Job:
    path = _config(settings)
    return _edit_config_job(
        f"Remove {attr}", f"Remove {attr} from {path.name}", settings, lambda t: configedit.remove_package(t, attr)
    )


def update_system(settings: Settings) -> Job:
    """Updates the flake's inputs and rebuilds. Puts flake.lock back if the rebuild fails."""
    if settings.flake is None:
        raise ActionError("Updating channel-based systems isn't supported yet")
    lock = settings.flake / "flake.lock"
    old_lock = lock.read_text() if lock.exists() else None
    return Job(
        "Update the system",
        [
            Step(
                "Update flake inputs",
                argv=["nix", "flake", "update", "--flake", str(settings.flake)],
                undo=(lambda: _write_file(lock, old_lock)) if old_lock is not None else None,
            ),
            _rebuild_step(settings),
        ],
    )


def rebuild(settings: Settings) -> Job:
    return Job("Rebuild the system", [_rebuild_step(settings)])


# ---- Flatpak ----

def install_flatpak(app_id: str, user: bool = True) -> Job:
    scope = "--user" if user else "--system"
    return Job(
        f"Install {app_id}",
        [Step(f"Install {app_id} from Flathub", argv=["flatpak", "install", "-y", "--noninteractive", scope, "flathub", app_id])],
    )


def remove_flatpak(app_id: str, installation: str = "user") -> Job:
    scope = "--system" if installation == "system" else "--user"
    return Job(
        f"Remove {app_id}",
        [Step(f"Remove {app_id}", argv=["flatpak", "uninstall", "-y", "--noninteractive", scope, app_id])],
    )
