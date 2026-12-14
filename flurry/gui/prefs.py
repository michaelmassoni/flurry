"""Preferences: where the system configuration is, how to install by default, and Flathub."""

from __future__ import annotations

import dataclasses
import socket
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from gi.repository import Adw, Gio, GLib, Gtk

from ..core import flathub, settings
from ..core.settings import Settings

if TYPE_CHECKING:
    from .window import MainWindow


class PreferencesDialog(Adw.PreferencesDialog):
    """Saves every change straight away."""

    def __init__(self, window: MainWindow):
        super().__init__(title="Preferences", search_enabled=False)
        self.window = window
        self.current: Settings = window.state.settings
        page = Adw.PreferencesPage()
        self.add(page)

        system = Adw.PreferencesGroup(
            title="System Configuration",
            description="System-wide installs add packages to environment.systemPackages in this file, "
                        "then rebuild the system")
        self.config_row = Adw.ActionRow(title="Configuration File")
        self.config_row.add_suffix(self._file_button("Choose File", self._choose_config))
        system.add(self.config_row)

        self.flake_switch = Adw.SwitchRow(title="Uses a Flake", subtitle="The system is built from a flake.nix")
        self.flake_switch.connect("notify::active", self._on_flake_toggled)
        system.add(self.flake_switch)
        self.flake_row = Adw.ActionRow(title="Flake Folder")
        self.flake_row.add_suffix(self._file_button("Choose Folder", self._choose_flake))
        system.add(self.flake_row)
        self.host_row = Adw.EntryRow(title="Configuration Name (nixosConfigurations.<name>)", show_apply_button=True,
                                     use_markup=False)
        self.host_row.connect("apply", lambda r: self._save(flake_host=r.get_text().strip() or None))
        system.add(self.host_row)
        page.add(system)

        installing = Adw.PreferencesGroup(title="Installing")
        self.default_row = Adw.ComboRow(title="Install New Software",
                                        model=Gtk.StringList.new(["For Your User Only", "System-Wide"]))
        self.default_row.set_subtitle("What the Install button does; the other way is in its menu")
        self.default_row.connect("notify::selected", lambda r, _p: self._save(
            default_install="system" if r.get_selected() == 1 else "user"))
        installing.add(self.default_row)
        page.add(installing)

        apps = Adw.PreferencesGroup(title="Flathub")
        self.flatpak_switch = Adw.SwitchRow(title="Show Flathub Apps",
                                            subtitle="Find, install and update Flatpak apps from Flathub")
        if not flathub.available():
            self.flatpak_switch.set_sensitive(False)
            self.flatpak_switch.set_subtitle("Needs Flatpak: set services.flatpak.enable = true in your configuration")
        self.flatpak_switch.connect("notify::active", lambda r, _p: self._save(flatpak=r.get_active()))
        apps.add(self.flatpak_switch)
        page.add(apps)

        self._loading = True
        self._show(self.current)
        self._loading = False

    @staticmethod
    def _file_button(tooltip: str, callback: Callable[[], None]) -> Gtk.Button:
        button = Gtk.Button(icon_name="document-open-symbolic", valign=Gtk.Align.CENTER, tooltip_text=tooltip,
                            css_classes=["flat"])
        button.connect("clicked", lambda _b: callback())
        return button

    def _show(self, s: Settings) -> None:
        self.config_row.set_subtitle(GLib.markup_escape_text(str(s.system_config)) if s.system_config else "Not set")
        self.flake_switch.set_active(s.flake is not None)
        self.flake_row.set_subtitle(GLib.markup_escape_text(str(s.flake)) if s.flake else "Not set")
        self.flake_row.set_visible(s.flake is not None)
        self.host_row.set_visible(s.flake is not None)
        self.host_row.set_text(s.flake_host or "")
        self.default_row.set_selected(1 if s.default_install == "system" else 0)
        self.flatpak_switch.set_active(s.flatpak)

    def _save(self, **changes) -> None:
        if self._loading:
            return
        new = dataclasses.replace(self.current, **changes)
        if new == self.current:
            return
        try:
            settings.save(new)
        except OSError as e:
            self.add_toast(Adw.Toast(title=GLib.markup_escape_text(f"Couldn't save: {e}")))
            return
        flatpak_changed = new.flatpak != self.current.flatpak
        self.current = new
        self._loading = True
        self._show(new)
        self._loading = False
        self.window.settings_changed(flatpak_changed)

    def _on_flake_toggled(self, row: Adw.SwitchRow, _pspec) -> None:
        if self._loading:
            return
        if not row.get_active():
            self._save(flake=None, flake_host=None)
            return
        # Guess the flake from the configuration file's folder
        config = self.current.system_config
        guess = config.parent if config and (config.parent / "flake.nix").is_file() else None
        if guess is not None:
            self._save(flake=guess, flake_host=self.current.flake_host or socket.gethostname())
        else:
            self.flake_row.set_visible(True)
            self.host_row.set_visible(True)
            self._choose_flake()

    def _choose_config(self) -> None:
        dialog = Gtk.FileDialog(title="Choose Your System Configuration")
        nix = Gtk.FileFilter(name="Nix files")
        nix.add_pattern("*.nix")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(nix)
        dialog.set_filters(filters)
        if self.current.system_config:
            dialog.set_initial_file(Gio.File.new_for_path(str(self.current.system_config)))

        def done(d, result):
            try:
                file = d.open_finish(result)
            except GLib.Error:  # cancelled
                return
            if file and file.get_path():
                self._save(system_config=Path(file.get_path()))

        dialog.open(self.window, None, done)

    def _choose_flake(self) -> None:
        dialog = Gtk.FileDialog(title="Choose the Folder With flake.nix")
        start = self.current.flake or (self.current.system_config.parent if self.current.system_config else None)
        if start:
            dialog.set_initial_folder(Gio.File.new_for_path(str(start)))

        def done(d, result):
            try:
                folder = d.select_folder_finish(result)
            except GLib.Error:
                self._show(self.current)
                return
            path = Path(folder.get_path()) if folder and folder.get_path() else None
            if path is None or not (path / "flake.nix").is_file():
                self.add_toast(Adw.Toast(title="That folder has no flake.nix"))
                self._show(self.current)
                return
            self._save(flake=path, flake_host=self.current.flake_host or socket.gethostname())

        dialog.select_folder(self.window, None, done)
