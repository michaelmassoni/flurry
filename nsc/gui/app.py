"""The application: one window, its actions and shortcuts."""

import logging
import os
import sys
from pathlib import Path

from gi.repository import Adw, Gdk, Gio, Gtk

from .. import __version__
from .window import MainWindow

# The package sets NSC_APP_ID to the release ID; running from a checkout uses the Devel ID, so it
# doesn't clash with an installed copy
APP_ID = os.environ.get("NSC_APP_ID", "dev.vlinkz.NixSoftwareCenter.Devel")


class Application(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.window: MainWindow | None = None

    def do_startup(self):
        Adw.Application.do_startup(self)
        css = Gtk.CssProvider()
        css.load_from_path(str(Path(__file__).with_name("style.css")))
        display = Gdk.Display.get_default()
        Gtk.StyleContext.add_provider_for_display(display, css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        Gtk.IconTheme.get_for_display(display).add_search_path(str(Path(__file__).with_name("icons")))
        for name, callback in (("quit", self._quit), ("about", self._about)):
            action = Gio.SimpleAction(name=name)
            action.connect("activate", lambda _a, _p, cb=callback: cb())
            self.add_action(action)
        self.set_accels_for_action("app.quit", ["<Control>q"])
        self.set_accels_for_action("win.search", ["<Control>f"])
        self.set_accels_for_action("win.refresh-index", ["<Control>r"])
        self.set_accels_for_action("window.close", ["<Control>w"])
        self.set_accels_for_action("win.preferences", ["<Control>comma"])

    def do_activate(self):
        if self.window is None:
            self.window = MainWindow(self)
        self.window.present()

    def _quit(self) -> None:
        if self.window is None or not self.window.emit("close-request"):
            self.quit()

    def _about(self) -> None:
        about = Adw.AboutDialog(
            application_name="Nix Software Center",
            application_icon="dev.vlinkz.NixSoftwareCenter",
            version=__version__,
            developer_name="Michael Massoni",
            developers=["Michael Massoni https://github.com/michaelmassoni"],
            issue_url="https://github.com/michaelmassoni/nix-software-center/issues",
            license_type=Gtk.License.GPL_3_0,
            website="https://github.com/michaelmassoni/nix-software-center",
        )
        # This is a fork: credit the original project and the app data it relies on
        about.add_credit_section("Original Author", ["Victor Fuentes https://github.com/vlinkz"])
        about.add_acknowledgement_section("App Data", ["Snowfall https://github.com/snowfallorg/nixos-appstream-data"])
        about.present(self.window)


def main() -> None:
    logging.basicConfig(level=logging.DEBUG if os.environ.get("NSC_DEBUG") else logging.WARNING,
                        format="%(levelname)s %(name)s: %(message)s")
    sys.exit(Application().run(sys.argv))
