"""Logic in the GUI that doesn't need a display."""

import sys
import time

import pytest

pytest.importorskip("gi")
from gi.repository import GLib  # noqa: E402

from nsc.core import actions  # noqa: E402
from nsc.gui.jobs import explain_failure  # noqa: E402
from nsc.gui.worker import Worker  # noqa: E402


def _output(*steps: actions.Step) -> list[str]:
    lines: list[str] = []
    actions.Job("t", list(steps)).run(lines.append)
    return lines


def _fail(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def test_failure_names_step_and_first_error():
    lines = _output(
        actions.Step("Add hello to configuration.nix", func=lambda: None, undo=lambda: None),
        actions.Step("Build the new system", argv=_fail(
            "print('building'); print(\"error: builder for 'hello.drv' failed with exit code 1;\");"
            "print('error: 1 dependency failed'); raise SystemExit(1)")),
    )
    assert lines[-1] == "==> Undoing: Add hello to configuration.nix"
    assert explain_failure(lines) == "Build the new system failed: builder for 'hello.drv' failed with exit code 1;"


def test_failure_without_error_lines_uses_exit_status():
    lines = _output(actions.Step("Install hello for your user", argv=_fail("raise SystemExit(3)")))
    assert explain_failure(lines).startswith("Install hello for your user failed: ")
    assert explain_failure(lines).endswith("exited with status 3")


def test_password_failures():
    switch = "==> Switch to the new system (asks for your password)"
    assert explain_failure([switch, "error: pkexec exited with status 126"]) == "Cancelled: the password prompt was dismissed"
    assert explain_failure([switch, "error: pkexec exited with status 127"]) == "Not allowed: the password wasn't accepted"
    agent = [switch, "Error executing command as another user: No authentication agent found.",
             "error: pkexec exited with status 127"]
    assert "no polkit authentication agent" in explain_failure(agent)


def _wait(condition, timeout=5.0):
    context = GLib.MainContext.default()
    end = time.monotonic() + timeout
    while not condition() and time.monotonic() < end:
        context.iteration(False)
        time.sleep(0.005)
    assert condition()


def test_worker_searches_are_latest_wins(index):
    worker = Worker(index.path)
    seen = []
    for q in ("te", "tex", "text", "text editor"):
        worker.search(lambda i, q=q: i.search(q), lambda r, q=q: seen.append((q, [s.attr for s in r])))
    done = []
    worker.submit(lambda i: i.info()["packages"], done.append)
    _wait(lambda: done)
    assert seen == [("text editor", ["gnome-text-editor", "gedit"])]


def test_worker_reports_errors(tmp_path):
    worker = Worker(tmp_path / "missing.db")
    errors = []
    worker.submit(lambda i: i.info(), lambda _r: None, errors.append)
    _wait(lambda: errors)
    assert type(errors[0]).__name__ == "IndexMissing"


def test_merge_flathub_results(index):
    from nsc.core.flathub import CatalogApp
    from nsc.gui.search import merge

    nix = index.search("text editor")  # Text Editor (exact), gedit
    apps = [CatalogApp("org.example.TextEditorPro", "Text Editor Pro", None, None),
            CatalogApp("org.example.Notes", "Notes", "A text editor", None)]
    merged = [(s.source, s.name) for s in merge(nix, apps, "Text Editor")]
    assert merged == [("nixpkgs", "Text Editor"), ("flathub", "Text Editor Pro"), ("nixpkgs", "gedit"),
                      ("flathub", "Notes")]
    assert merge([], apps[:1], "x")[0].attr == "flathub:org.example.TextEditorPro"
