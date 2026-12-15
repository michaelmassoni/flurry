"""The Installed and Updates views."""

from __future__ import annotations

from typing import TYPE_CHECKING, Callable

from gi.repository import Adw, GLib, Gtk

from ..core import actions, flakeinputs
from ..core.configedit import ConfigEditError
from .images import set_summary_icon

if TYPE_CHECKING:
    from .window import MainWindow


def _icon_for(window: MainWindow, attr: str | None, size: int = 32) -> Gtk.Image:
    image = Gtk.Image(pixel_size=size)
    summary = window.state.summaries.get(attr) if attr else None
    if summary is not None:
        summary = window.with_flathub(summary)
        set_summary_icon(image, summary, size)
    else:
        image.set_from_icon_name("package-x-generic-symbolic")
        image.add_css_class("dim-label")
    return image


def _input_subtitle(u: flakeinputs.InputUpdate) -> str:
    since = f" since {u.locked_date:%-d %b %Y}" if u.locked_date else ""
    return f"Flake input: new commits{since} ({u.locked[:7]} → {u.latest[:7]})"


def _flatpak_icon(app_id: str, size: int = 32) -> Gtk.Image:
    image = Gtk.Image(pixel_size=size)
    theme = Gtk.IconTheme.get_for_display(image.get_display())
    if theme.has_icon(app_id):  # Flatpak exports its apps' icons
        image.set_from_icon_name(app_id)
    else:
        image.set_from_icon_name("application-x-executable-symbolic")
        image.add_css_class("dim-label")
    return image


class _ListView(Gtk.Stack):
    """A scrolling, clamped column of groups, rebuilt whenever the installed state changes."""

    def __init__(self, window: MainWindow):
        super().__init__(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.window = window
        self.add_named(Adw.Spinner(), "loading")
        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24, margin_top=24, margin_bottom=36,
                           margin_start=18, margin_end=18)
        self.top = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.groups = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)
        self.box.append(self.top)
        self.box.append(self.groups)
        scrolled = Gtk.ScrolledWindow(child=Adw.Clamp(maximum_size=900, child=self.box),
                                      hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.add_named(scrolled, "list")
        window.state.connect("changed", lambda _s: self.refresh())
        window.flathub.connect("changed", lambda _s: self.refresh())

    def clear(self) -> None:
        while child := self.groups.get_first_child():
            self.groups.remove(child)

    def row(self, title: str, subtitle: str, icon: Gtk.Widget, busy: bool,
            open_page: Callable[[], None] | None, suffix: Gtk.Widget | None = None) -> Adw.ActionRow:
        row = Adw.ActionRow(title=GLib.markup_escape_text(title), subtitle=GLib.markup_escape_text(subtitle), subtitle_lines=2)
        row.add_prefix(icon)
        if busy:
            row.add_suffix(Adw.Spinner(width_request=20, height_request=20))
        elif suffix is not None:
            row.add_suffix(suffix)
        if open_page is not None:
            row.set_activatable(True)
            row.connect("activated", lambda _r: open_page())
            row.add_suffix(Gtk.Image(icon_name="go-next-symbolic", css_classes=["dim-label"]))
        return row

    def refresh(self) -> None:
        raise NotImplementedError


def _remove_button(tooltip: str, callback: Callable[[], None]) -> Gtk.Button:
    button = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER, tooltip_text=tooltip,
                        css_classes=["flat"])
    button.connect("clicked", lambda _b: callback())
    return button


class InstalledView(_ListView):
    def __init__(self, window: MainWindow):
        super().__init__(window)
        self.banner = Adw.Banner(button_label="Rebuild")
        self.banner.connect("button-clicked", lambda _b: self._rebuild())
        self.top.append(self.banner)

    def refresh(self) -> None:
        state, window = self.window.state, self.window
        if not state.loaded:
            return
        self.clear()
        names = {attr: window.with_flathub(s).name for attr, s in state.summaries.items()}

        # Packages in the configuration that the running system doesn't have yet
        pending = [p for p in state.system_packages if p.version is None and p.in_index]
        self.banner.set_title(
            f"{len(pending)} package{'s' if len(pending) != 1 else ''} in your configuration "
            f"{'aren' if len(pending) != 1 else 'isn'}'t installed yet: rebuild to install "
            f"{'them' if len(pending) != 1 else 'it'}")
        self.banner.set_revealed(bool(pending) and "rebuild" not in state.busy)

        system = Adw.PreferencesGroup(title="System")
        if state.settings.system_config is None:
            system.set_description("Choose your configuration file in Preferences to see and change system packages")
        elif state.config_error:
            system.set_description(f"Your configuration can't be read: {state.config_error}")
        else:
            system.set_description(f"In {state.settings.system_config}")
        for p in sorted(state.system_packages, key=lambda p: names.get(p.attr, p.attr).lower()):
            name = names.get(p.attr, p.attr)
            if not p.in_index:
                subtitle = f"{p.attr} · not in the package list"
            elif p.version is None:
                subtitle = f"{p.attr} · not installed yet"
            else:
                subtitle = f"{p.attr} · {p.version}" if name != p.attr else p.version
            system.add(self.row(
                name, subtitle, _icon_for(window, p.attr), p.attr in state.busy,
                (lambda a=p.attr: window.open_attr(a)) if p.in_index else None,
                _remove_button("Remove From Your Configuration", lambda a=p.attr, n=name: self._remove_system(a, n))))
        self.groups.append(system)

        user_rows = []
        for p in state.profile:
            name = names.get(p.attr, p.name) if p.attr else p.name
            source = p.attr if p.attr else p.source
            subtitle = f"{source} · {p.version}" if p.version else source
            user_rows.append((name, self.row(
                name, subtitle, _icon_for(window, p.attr), (p.attr or p.name) in state.busy,
                (lambda a=p.attr: window.open_attr(a)) if p.attr in state.summaries else None,
                _remove_button("Remove From Your Profile",
                               lambda p=p, n=name: self._run(actions.remove_user(p.name), p.attr or p.name, n)))))
        for p in state.env_packages:
            user_rows.append((p.pname, self.row(
                p.pname, f"{p.version} · installed with nix-env", _icon_for(window, None), p.pname in state.busy, None,
                _remove_button("Remove", lambda p=p: self._run(actions.remove_env(p.pname), p.pname, p.pname)))))
        if user_rows:
            user = Adw.PreferencesGroup(title="Your User", description="In your Nix profile, for your user only")
            for _, row in sorted(user_rows, key=lambda r: r[0].lower()):
                user.add(row)
            self.groups.append(user)

        if state.settings.flatpak and state.flatpaks:
            flatpak = Adw.PreferencesGroup(title="Flatpak", description="From Flathub, updated separately from NixOS")
            for f in sorted(state.flatpaks, key=lambda f: f.name.lower()):
                key = f"flathub:{f.app_id}"
                where = "your user" if f.installation == "user" else "system-wide"
                flatpak.add(self.row(
                    f.name, f"{f.version or f.app_id} · {where}", _flatpak_icon(f.app_id), key in state.busy,
                    lambda f=f: window.open_flathub(f.app_id, f.name, None),
                    _remove_button("Remove", lambda f=f, key=key: self._run(
                        actions.remove_flatpak(f.app_id, f.installation, name=f.name), key, f.name))))
            self.groups.append(flatpak)
        self.set_visible_child_name("list")

    def _remove_system(self, attr: str, name: str) -> None:
        def go():
            try:
                job = actions.remove_system(attr, self.window.state.settings)
            except (ConfigEditError, actions.ActionError, OSError) as e:
                self.window.toast(f"Can't remove {name}: {e}")
                return
            self.window.run_job(job, attr, f"Removed {name}")

        self.window.confirm(f"Remove {name}?", "It will be removed from your configuration and the system rebuilt.",
                            "Remove", go)

    def _run(self, job: actions.Job, key: str, name: str) -> None:
        self.window.confirm(f"Remove {name}?", None, "Remove", lambda: self.window.run_job(job, key, f"Removed {name}"))

    def _rebuild(self) -> None:
        try:
            job = actions.rebuild(self.window.state.settings)
        except actions.ActionError as e:
            self.window.toast(str(e))
            return
        self.window.run_job(job, "rebuild", "The system was rebuilt")


class UpdatesView(_ListView):
    def __init__(self, window: MainWindow, page: Adw.ViewStackPage | None = None):
        super().__init__(window)
        self.page = page
        self.status = Adw.ActionRow(title="Package List", subtitle="…")
        self.check = Gtk.Button(label="Check Now", valign=Gtk.Align.CENTER)
        self.check.connect("clicked", lambda _b: window.check_for_updates())
        self.status.add_suffix(self.check)
        status_group = Adw.PreferencesGroup()
        status_group.add(self.status)
        self.top.append(status_group)
        self.release: dict[str, str] = {}

    def set_release(self, info: dict[str, str]) -> None:
        self.release = info
        self.refresh()

    def refresh(self) -> None:
        state, window = self.window.state, self.window
        if self.page is not None:
            count = state.update_count()
            self.page.set_badge_number(count)
            self.page.set_needs_attention(count > 0)
        if not state.loaded:
            return
        self.clear()
        release = self.release.get("release")
        self.status.set_subtitle(GLib.markup_escape_text(
            f"{release} ({self.release.get('channel', '')})" if release else "Not downloaded yet"))
        names = {attr: window.with_flathub(s).name for attr, s in state.summaries.items()}
        system_updates = [u for u in state.updates if u.kind == "system"]
        user_updates = [u for u in state.updates if u.kind == "user"]

        system = Adw.PreferencesGroup(title="System")
        settings = state.settings
        if settings.flake is not None:
            system.set_description("Updating gets the newest packages for every input of your flake, then "
                                   "rebuilds. You can go back to the previous version from the boot menu.")
            update = Gtk.Button(label="Update System", valign=Gtk.Align.CENTER,
                                css_classes=["suggested-action"] if system_updates or state.flake_updates else [])
            update.set_sensitive("update:system" not in state.busy)
            update.connect("clicked", lambda _b: self._update_system())
            system.set_header_suffix(update)
        else:
            system.set_description("This system uses channels: update it with "
                                   "“sudo nixos-rebuild switch --upgrade” in a terminal")
        for u in sorted(system_updates, key=lambda u: names.get(u.attr, u.attr).lower()):
            system.add(self.row(names.get(u.attr, u.attr), f"{u.installed} → {u.available}",
                                _icon_for(window, u.attr), False, lambda a=u.attr: window.open_attr(a)))
        flake_updates = state.flake_updates if settings.flake is not None else []
        for u in sorted(flake_updates, key=lambda u: u.name.lower()):
            system.add(self.row(u.name, _input_subtitle(u), _icon_for(window, None), False, None))
        if not system_updates and not flake_updates:
            system.add(Adw.ActionRow(title="No package updates in the package list", css_classes=["dim-label"]))
        self.groups.append(system)

        if user_updates:
            user = Adw.PreferencesGroup(title="Your User")
            button = Gtk.Button(label="Update All", valign=Gtk.Align.CENTER, css_classes=["suggested-action"])
            button.set_sensitive("update:user" not in state.busy)
            button.connect("clicked", lambda _b: window.run_job(
                actions.upgrade_user([u.name for u in user_updates]), "update:user", "Your packages were updated"))
            user.set_header_suffix(button)
            for u in sorted(user_updates, key=lambda u: names.get(u.attr, u.attr).lower()):
                user.add(self.row(names.get(u.attr, u.name), f"{u.installed} → {u.available}",
                                  _icon_for(window, u.attr), False, lambda a=u.attr: window.open_attr(a)))
            self.groups.append(user)

        if settings.flatpak:
            flatpak = Adw.PreferencesGroup(title="Flatpak")
            if state.flatpak_updates:
                button = Gtk.Button(label="Update All", valign=Gtk.Align.CENTER, css_classes=["suggested-action"])
                button.set_sensitive("update:flatpak" not in state.busy)
                scopes = sorted({scope for _, scope in state.flatpak_updates})
                button.connect("clicked", lambda _b: window.run_job(
                    actions.update_flatpaks(scopes), "update:flatpak", "Flatpak apps were updated"))
                flatpak.set_header_suffix(button)
                installed = {f.app_id: f for f in state.flatpaks}
                for (app_id, scope), version in sorted(state.flatpak_updates.items()):
                    f = installed.get(app_id)
                    name = f.name if f else app_id
                    old = f.version if f and f.version else "installed"
                    key = f"flathub:{app_id}"
                    update = Gtk.Button(label="Update", valign=Gtk.Align.CENTER)
                    update.connect("clicked", lambda _b, a=app_id, s=scope, n=name, k=key: window.run_job(
                        actions.update_flatpak(a, s, name=n), k, f"{n} was updated"))
                    flatpak.add(self.row(name, f"{old} → {version or 'new version'}", _flatpak_icon(app_id),
                                         key in state.busy or "update:flatpak" in state.busy,
                                         lambda a=app_id, n=name: window.open_flathub(a, n, None), update))
            else:
                text = "Checking…" if not state.flatpak_updates_checked else "No Flatpak updates"
                flatpak.add(Adw.ActionRow(title=text, css_classes=["dim-label"]))
            self.groups.append(flatpak)
        self.set_visible_child_name("list")

    def _update_system(self) -> None:
        try:
            job = actions.update_system(self.window.state.settings)
        except actions.ActionError as e:
            self.window.toast(str(e))
            return
        self.window.confirm("Update the System?",
                            "This gets the newest version of everything in your flake and rebuilds. It can take a "
                            "while; your password is asked for first.", "Update",
                            lambda: self.window.run_job(job, "update:system", "The system was updated"),
                            destructive=False)
