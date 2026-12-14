"""Runs an install, removal or update and shows its progress."""

import re
import threading
from typing import Callable

from gi.repository import Adw, GLib, Gtk

from ..core.actions import Job
from .worker import on_main

_EXIT_STATUS = re.compile(r"^error: (.+) exited with status (\d+)$")


def explain_failure(lines: list[str]) -> str:
    """A sentence for why a job failed, from its output: the step that failed and the first error
    its command printed (the job's own "exited with status" line is only a fallback)."""
    step, errors, exit_line = None, [], None
    for line in lines:
        if line.startswith("==> ") and not line.startswith("==> Undoing"):
            step, errors, exit_line = line[4:], [], None
        elif _EXIT_STATUS.match(line):
            exit_line = line
        elif line.startswith(("error:", "flurry-helper:", "Error ")):
            errors.append(line.split(":", 1)[1].strip() if ":" in line else line)
    log = "\n".join(lines)
    if "No authentication agent" in log:
        return "Couldn't ask for your password: no polkit authentication agent is running"
    exit = _EXIT_STATUS.match(exit_line) if exit_line else None
    if exit and exit.group(1) == "pkexec" and exit.group(2) == "126":
        return "Cancelled: the password prompt was dismissed"
    if exit and exit.group(1) == "pkexec" and exit.group(2) == "127" and not errors:
        return "Not allowed: the password wasn't accepted"
    if errors:
        reason = errors[0]
    elif exit_line:
        reason = f"{exit_line[len('error: '):]}"
    else:
        reason = None
    if step and reason:
        return f"{step} failed: {reason}"
    return reason or (f"{step} failed" if step else "Something went wrong")


class JobDialog(Adw.Dialog):
    """Shows a job's current step, with its full output under Details. Can't be dismissed while the
    job runs; closes by itself when the job succeeds."""

    def __init__(self, job: Job, finished: Callable[[bool, str], None]):
        super().__init__(title=job.title, content_width=600, can_close=False)
        self.job = job
        self._finished_cb = finished
        self._pending: list[str] = []
        self._lock = threading.Lock()
        self._running = True
        self._lines: list[str] = []

        self.spinner = Adw.Spinner(width_request=24, height_request=24)
        self.status = Gtk.Label(label="Starting…", xalign=0, wrap=True, hexpand=True)
        top = Gtk.Box(spacing=12)
        top.append(self.spinner)
        top.append(self.status)

        self.buffer = Gtk.TextBuffer()
        self.end_mark = self.buffer.create_mark(None, self.buffer.get_end_iter(), False)
        self.view = Gtk.TextView(buffer=self.buffer, editable=False, cursor_visible=False, monospace=True,
                                 wrap_mode=Gtk.WrapMode.WORD_CHAR, top_margin=8, bottom_margin=8,
                                 left_margin=8, right_margin=8, css_classes=["job-log"])
        log = Gtk.ScrolledWindow(child=self.view, min_content_height=260, vexpand=True, css_classes=["card"])
        self.details = Gtk.Expander(label="Details", child=log)

        self.button = Gtk.Button(label="Cancel", halign=Gtk.Align.END, css_classes=["pill"])
        self.button.connect("clicked", self._on_button)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, margin_top=12, margin_bottom=24,
                      margin_start=24, margin_end=24)
        for w in (top, self.details, self.button):
            box.append(w)
        toolbar = Adw.ToolbarView(content=box)
        toolbar.add_top_bar(Adw.HeaderBar(show_end_title_buttons=False, show_start_title_buttons=False))
        self.set_child(toolbar)

        GLib.timeout_add(100, self._flush)
        threading.Thread(target=self._run, name="flurry-job", daemon=True).start()

    # ---- background thread ----

    def _run(self) -> None:
        ok = self.job.run(self._output)
        on_main(self._done, ok)

    def _output(self, line: str) -> None:
        with self._lock:
            self._pending.append(line)

    # ---- main thread ----

    def _flush(self) -> bool:
        with self._lock:
            lines, self._pending = self._pending, []
        if lines:
            self._lines += lines
            for line in lines:
                if line.startswith("==> "):
                    self.status.set_label(line[4:])
            self.buffer.insert(self.buffer.get_end_iter(), "\n".join(lines) + "\n")
            self.view.scroll_to_mark(self.end_mark, 0, False, 0, 1)
        return self._running

    def _done(self, ok: bool) -> None:
        self._flush()
        self._running = False
        self.spinner.set_visible(False)
        self.set_can_close(True)
        if ok:
            self.close()
        else:
            message = explain_failure(self._lines)
            self.status.set_label(message)
            self.status.add_css_class("error")
            self.details.set_expanded(True)
            self.button.set_label("Close")
        self._finished_cb(ok, "" if ok else message)

    def _on_button(self, _button) -> None:
        if not self._running:
            self.close()
            return
        try:
            self.job.cancel()
        except PermissionError:  # the step runs as root
            self.status.set_label("This step can't be cancelled; it will finish shortly")
            return
        self.button.set_sensitive(False)
        self.status.set_label("Cancelling…")
