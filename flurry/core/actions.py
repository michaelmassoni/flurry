"""Installs, removals and updates, as jobs made of steps.

A step is a command or a piece of Python (such as editing the configuration). Jobs stream every
line of output to a callback, can be cancelled, and undo their earlier steps when a later one
fails: a failed rebuild puts the configuration (or flake.lock) back as it was.
Only switching to the new system and writing a root-owned configuration run as root, through
flurry-helper. A job that needs it starts it first, so the password is asked for when the job
starts rather than after a long build.
"""

import json
import os
import pwd
import socket
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import configedit, paths
from .settings import Settings

Output = Callable[[str], None]
HELPER = Path(__file__).resolve().parent.parent / "helper" / "flurry_helper.py"


class ActionError(Exception):
    pass


@dataclass
class Step:
    description: str
    # The command, or a function giving it when the step runs (for what earlier steps produce)
    argv: list[str] | Callable[[], list[str]] | None = None
    env: dict[str, str] | None = None
    stdin: str | None = None
    func: Callable[[], None] | None = None
    action: Callable[[Output], bool] | None = None  # Python that reports output and success
    undo: Callable[[], None] | None = None  # run if a later step fails
    shown: str | None = None  # how to describe a computed command before it runs

    def command_line(self) -> str:
        if self.argv is None:
            return self.shown or "(edit)"
        if callable(self.argv):
            return self.shown or "(computed)"
        env = " ".join(f"{k}={v}" for k, v in (self.env or {}).items())
        return (env + " " if env else "") + " ".join(self.argv)


@dataclass
class Job:
    title: str
    steps: list[Step]
    root: "RootSession | None" = None  # the root helper, for jobs that change the system
    _proc: subprocess.Popen | None = field(default=None, repr=False)
    _cancelled: threading.Event = field(default_factory=threading.Event, repr=False)

    def describe(self) -> list[str]:
        return [f"{s.description}: {s.command_line()}" for s in self.steps]

    def cancel(self) -> None:
        self._cancelled.set()
        if self.root is not None:
            self.root.cancel_start()
        proc = self._proc
        if proc and proc.poll() is None:
            proc.terminate()

    def run(self, output: Output) -> bool:
        """Runs every step; on failure undoes the finished ones (newest first) and returns False."""
        try:
            return self._run(output)
        finally:
            if self.root is not None:
                self.root.close()

    def _run(self, output: Output) -> bool:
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
        if step.action is not None:
            return step.action(output)
        argv = step.argv() if callable(step.argv) else step.argv
        env = {**os.environ, **(step.env or {})}
        if argv[0] == "pkexec":
            env = _pkexec_env(env)
        self._proc = subprocess.Popen(
            argv,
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
            output(f"error: {argv[0]} exited with status {code}")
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


def _valid_shells() -> set[str]:
    try:
        lines = Path("/etc/shells").read_text().splitlines()
    except OSError:
        return set()
    return {line.strip() for line in lines if line.strip() and not line.startswith("#")}


def _pkexec_env(env: dict[str, str]) -> dict[str, str]:
    """pkexec refuses to run when $SHELL isn't listed in /etc/shells, which happens inside
    `nix develop` and other wrappers. Use the user's login shell instead, or no $SHELL."""
    env = dict(env)
    shells = _valid_shells()
    if env.get("SHELL") in shells:
        return env
    try:
        login = pwd.getpwuid(os.getuid()).pw_shell
    except KeyError:
        login = ""
    if login in shells:
        env["SHELL"] = login
    else:
        env.pop("SHELL", None)
    return env


def _helper(*args: str) -> list[str]:
    """The root helper through pkexec. The package sets FLURRY_HELPER to its installed copy."""
    helper = os.environ.get("FLURRY_HELPER")
    base = [helper] if helper else [sys.executable, str(HELPER)]
    return ["pkexec", *base, *args]


class RootSession:
    """flurry-helper running as root for one job. Starting it asks for the password, so a job asks
    once, when it starts, however long its build takes. It ends when the job does."""

    MARK = "\x1fflurry-helper:"

    def __init__(self):
        self._proc: subprocess.Popen | None = None
        self._starting = False

    @staticmethod
    def command_line() -> str:
        return " ".join(_helper("session"))

    def _lines(self):
        for raw in self._proc.stdout:
            yield raw.decode(errors="replace").rstrip("\n")

    def start(self, output: Output) -> bool:
        self._starting = True
        try:
            self._proc = subprocess.Popen(_helper("session"), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                          stderr=subprocess.STDOUT, env=_pkexec_env(dict(os.environ)))
            for line in self._lines():
                if line == self.MARK + "ready":
                    return True
                output(line)
        finally:
            self._starting = False
        code = self._proc.wait()
        self._proc = None
        output(f"error: pkexec exited with status {code}")
        return False

    def cancel_start(self) -> None:
        """Stops waiting for the password. Once the helper runs as root it can't be stopped."""
        proc = self._proc
        if self._starting and proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except PermissionError:
                pass

    def request(self, output: Output, command: str, path: str, data: bytes | None = None) -> int:
        """Asks the helper to do something; returns its exit status."""
        proc = self._proc
        if proc is None or proc.poll() is not None:
            raise ActionError("The root helper isn't running")
        message = {"command": command, "path": path}
        if data is not None:
            message["size"] = len(data)
        try:
            proc.stdin.write(json.dumps(message).encode() + b"\n" + (data or b""))
            proc.stdin.flush()
        except OSError:
            raise ActionError("The root helper stopped unexpectedly") from None
        done = self.MARK + "done "
        for line in self._lines():
            before, found, status = line.partition(done)
            if found:
                if before:
                    output(before)
                return int(status)
            output(line)
        raise ActionError("The root helper stopped unexpectedly")

    def close(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            proc.stdin.close()
            proc.wait(timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            pass


def system_link() -> Path:
    """Where the newly built system is linked. The link keeps it from being garbage collected
    between building it and switching to it."""
    return paths.cache_dir() / "new-system"


def _build_argv(settings: Settings) -> list[str]:
    link = str(system_link())
    if settings.flake is not None:
        host = settings.flake_host or socket.gethostname()
        target = f'{settings.flake}#nixosConfigurations."{host}".config.system.build.toplevel'
        return ["nix", "build", "--out-link", link, target]
    return ["nix-build", "<nixpkgs/nixos>", "--attr", "system", "--out-link", link]


def _switch(root: RootSession, output: Output) -> bool:
    target = system_link().resolve()
    if not str(target).startswith("/nix/store/"):
        raise ActionError("The new system wasn't built")
    code = root.request(output, "switch", str(target))
    if code != 0:
        output(f"error: switching exited with status {code}")
    return code == 0


def _authenticate(root: RootSession) -> Step:
    return Step("Ask for your password", action=root.start, shown=root.command_line())


def _rebuild_steps(settings: Settings, root: RootSession) -> list[Step]:
    """Build the new system as the user, then switch to it as root.

    Building as root would mean root evaluating the user's configuration, which Nix refuses for
    a Git repository owned by someone else (and which root shouldn't need to do anyway).
    """
    def build_argv() -> list[str]:
        paths.cache_dir().mkdir(parents=True, exist_ok=True)  # where the new system is linked
        return _build_argv(settings)

    return [
        Step("Build the new system", argv=build_argv, shown=" ".join(_build_argv(settings))),
        Step(
            "Switch to the new system",
            action=lambda output: _switch(root, output),
            shown=f"flurry-helper switch $(readlink {system_link()})",
        ),
        Step("Clean up", func=lambda: system_link().unlink(missing_ok=True)),
    ]


def _write_file(path: Path, text: str, root: RootSession) -> None:
    if os.access(path, os.W_OK) and os.access(path.parent, os.W_OK):
        configedit.write(path, text)
        return
    lines: list[str] = []
    if root.request(lines.append, "write-config", str(path), text.encode()) != 0:
        raise ActionError("\n".join(lines) or f"Could not write {path}")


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
    root = RootSession()
    return Job(
        title,
        [
            _authenticate(root),
            Step(description, func=lambda: _write_file(path, new, root), undo=lambda: _write_file(path, old, root)),
            *_rebuild_steps(settings, root),
        ],
        root=root,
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
    root = RootSession()
    return Job(
        "Update the system",
        [
            _authenticate(root),
            Step(
                "Update flake inputs",
                argv=["nix", "flake", "update", "--flake", str(settings.flake)],
                undo=(lambda: _write_file(lock, old_lock, root)) if old_lock is not None else None,
            ),
            *_rebuild_steps(settings, root),
        ],
        root=root,
    )


def rebuild(settings: Settings) -> Job:
    root = RootSession()
    return Job("Rebuild the system", [_authenticate(root), *_rebuild_steps(settings, root)], root=root)


# ---- Flatpak ----

FLATHUB_REPO = "https://dl.flathub.org/repo/flathub.flatpakrepo"


def install_flatpak(app_id: str, user: bool = True, name: str | None = None) -> Job:
    scope = "--user" if user else "--system"
    name = name or app_id
    return Job(
        f"Install {name}",
        [
            Step("Add Flathub", argv=["flatpak", "remote-add", "--if-not-exists", scope, "flathub", FLATHUB_REPO]),
            Step(f"Install {name} from Flathub",
                 argv=["flatpak", "install", "-y", "--noninteractive", scope, "flathub", app_id]),
        ],
    )


def update_flatpaks(scopes: list[str]) -> Job:
    """Updates every Flatpak app and runtime in the given installations ("user", "system")."""
    if not scopes:
        raise ActionError("There are no Flatpak updates")
    return Job(
        "Update Flatpak apps",
        [Step(f"Update {'your' if s == 'user' else 'system'} Flatpak apps",
              argv=["flatpak", "update", "-y", "--noninteractive", f"--{s}"]) for s in scopes],
    )


def update_flatpak(app_id: str, installation: str = "user", name: str | None = None) -> Job:
    scope = "--system" if installation == "system" else "--user"
    name = name or app_id
    return Job(
        f"Update {name}",
        [Step(f"Update {name}", argv=["flatpak", "update", "-y", "--noninteractive", scope, app_id])],
    )


def remove_flatpak(app_id: str, installation: str = "user", name: str | None = None) -> Job:
    scope = "--system" if installation == "system" else "--user"
    name = name or app_id
    return Job(
        f"Remove {name}",
        [Step(f"Remove {name}", argv=["flatpak", "uninstall", "-y", "--noninteractive", scope, app_id])],
    )
