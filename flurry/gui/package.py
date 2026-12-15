"""Pages for one package from nixpkgs or one app from Flathub: what it is, screenshots, details,
and installing, removing or trying it."""

from __future__ import annotations

import os
import subprocess
import threading
import time
from typing import TYPE_CHECKING, Callable

from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from ..core import actions, flathub, paths
from ..core.configedit import ConfigEditError
from ..core.index.query import Package, Summary
from .images import load_screenshot, set_icon
from .worker import on_main

if TYPE_CHECKING:
    from .window import MainWindow


def _label(text: str, *classes: str, **kw) -> Gtk.Label:
    kw.setdefault("xalign", 0)
    return Gtk.Label(label=text, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, css_classes=list(classes), **kw)


def description_widget(blocks: list) -> Gtk.Widget:
    """AppStream description blocks: paragraphs and lists."""
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    for block in blocks:
        if "p" in block:
            box.append(_label(block["p"], selectable=True))
        else:
            items = block.get("ul") or block.get("ol") or []
            ordered = "ol" in block
            lines = [f"{i}. {t}" if ordered else f"•  {t}" for i, t in enumerate(items, 1)]
            box.append(_label("\n".join(lines), selectable=True, margin_start=12))
    return box


def _pill(label: str, style: str | None = None, action: str | None = None) -> Gtk.Button:
    button = Gtk.Button(label=label, css_classes=["pill"] + ([style] if style else []))
    if action:
        button.set_action_name(action)
    return button


class DetailPage(Adw.NavigationPage):
    """What the package and Flathub pages share: loading, the layout, and following installed state."""

    def __init__(self, window: MainWindow, title: str, missing: str):
        super().__init__(title=title)
        self.window = window
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.stack.add_named(Adw.Spinner(), "loading")
        self.missing = Adw.StatusPage(icon_name="dialog-question-symbolic", title="Not Found", description=missing)
        self.stack.add_named(self.missing, "missing")
        toolbar = Adw.ToolbarView(content=self.stack)
        toolbar.add_top_bar(Adw.HeaderBar())
        self.set_child(toolbar)
        self.actions_group = Gio.SimpleActionGroup()
        self.insert_action_group("pkg", self.actions_group)
        self.actions: Gtk.Box | None = None
        self._handlers = [(window.state, window.state.connect("changed", lambda _s: self.update_actions())),
                          (window.flathub, window.flathub.connect("changed", lambda _s: self.update_actions()))]
        self.connect("hidden", self._on_hidden)

    def add_action(self, name: str, callback: Callable[[], None]) -> None:
        action = Gio.SimpleAction(name=name)
        action.connect("activate", lambda _a, _p: callback())
        self.actions_group.add_action(action)

    def _on_hidden(self, _page) -> None:
        if self not in self.window.nav.get_navigation_stack():
            for obj, handler in self._handlers:
                obj.disconnect(handler)
            self._handlers = []

    def show_missing(self, description: str | None = None) -> None:
        if description:
            self.missing.set_description(description)
        self.stack.set_visible_child_name("missing")

    # ---- layout ----

    def show_content(self, header: Gtk.Widget, notes: list[Gtk.Widget], shots: list, description: list,
                     details: Gtk.Widget) -> None:
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=30, margin_top=24, margin_bottom=36,
                          margin_start=18, margin_end=18)
        content.append(header)
        for note in notes:
            content.append(note)
        if shots:
            content.append(self._screenshots(shots))
        if description:
            content.append(description_widget(description))
        content.append(details)
        clamp = Adw.Clamp(maximum_size=900, child=content)
        old = self.stack.get_child_by_name("content")
        if old is not None:  # shown again with more details
            self.stack.remove(old)
        self.stack.add_named(Gtk.ScrolledWindow(child=clamp, hscrollbar_policy=Gtk.PolicyType.NEVER), "content")
        self.stack.set_visible_child_name("content")
        self.update_actions()

    def header(self, icon: Gtk.Image, name: str, developer: str | None, summary: str | None) -> Gtk.Widget:
        header = Gtk.Box(spacing=24)
        icon.set_valign(Gtk.Align.START)
        header.append(icon)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, valign=Gtk.Align.CENTER, hexpand=True)
        text.append(_label(name, "title-1", selectable=True))
        if developer:
            text.append(_label(developer, "dim-label"))
        if summary:
            text.append(_label(summary))
        self.actions = Gtk.Box(spacing=8, margin_top=8)
        self.state_label = _label("", "dim-label", "caption")
        text.append(self.actions)
        text.append(self.state_label)
        header.append(text)
        return header

    @staticmethod
    def note(icon: str, style: str, text: str) -> Gtk.Widget:
        row = Gtk.Box(spacing=10, css_classes=[style])
        row.append(Gtk.Image(icon_name=icon))
        row.append(_label(text, "heading"))
        return row

    def _screenshots(self, shots: list) -> Gtk.Widget:
        carousel = Adw.Carousel(height_request=420, spacing=12, allow_scroll_wheel=False)
        for shot in shots:
            frame = Gtk.Stack(hexpand=True)
            frame.add_named(Adw.Spinner(), "loading")
            picture = Gtk.Picture(content_fit=Gtk.ContentFit.CONTAIN, can_shrink=True,
                                  alternative_text=shot.get("caption") or "Screenshot")
            frame.add_named(picture, "picture")
            frame.add_named(Gtk.Image(icon_name="image-missing-symbolic", pixel_size=64, css_classes=["dim-label"]),
                            "failed")
            carousel.append(frame)
            load_screenshot(shot["url"], lambda tex, f=frame, p=picture: self._screenshot_loaded(f, p, tex))
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        overlay = Gtk.Overlay(child=carousel)
        box.append(overlay)
        if len(shots) > 1:
            for direction, icon, align in ((-1, "go-previous-symbolic", Gtk.Align.START),
                                           (1, "go-next-symbolic", Gtk.Align.END)):
                button = Gtk.Button(icon_name=icon, halign=align, valign=Gtk.Align.CENTER, margin_start=6,
                                    margin_end=6, css_classes=["circular", "osd"],
                                    tooltip_text="Previous" if direction < 0 else "Next")
                button.connect("clicked", lambda _b, d=direction: self._scroll_carousel(carousel, d))
                overlay.add_overlay(button)
            box.append(Adw.CarouselIndicatorDots(carousel=carousel))
        return box

    @staticmethod
    def _scroll_carousel(carousel: Adw.Carousel, direction: int) -> None:
        target = (round(carousel.get_position()) + direction) % carousel.get_n_pages()
        carousel.scroll_to(carousel.get_nth_page(target), True)

    @staticmethod
    def _screenshot_loaded(frame: Gtk.Stack, picture: Gtk.Picture, texture: Gdk.Texture | None) -> None:
        if texture is None:
            frame.set_visible_child_name("failed")
        else:
            picture.set_paintable(texture)
            frame.set_visible_child_name("picture")

    def details_group(self) -> Adw.PreferencesGroup:
        return Adw.PreferencesGroup(title="Details")

    def detail_row(self, group: Adw.PreferencesGroup, title: str, value: str, copy: bool = False,
                   link: str | None = None, page: Callable[[], None] | None = None) -> None:
        row = Adw.ActionRow(title=title, subtitle=value, subtitle_selectable=page is None, css_classes=["property"])
        if copy:
            button = Gtk.Button(icon_name="edit-copy-symbolic", valign=Gtk.Align.CENTER, css_classes=["flat"],
                                tooltip_text="Copy")
            button.connect("clicked", lambda _b: self.copy(value))
            row.add_suffix(button)
        if link:
            button = Gtk.Button(icon_name="adw-external-link-symbolic", valign=Gtk.Align.CENTER,
                                css_classes=["flat"], tooltip_text="Open in Browser")
            button.connect("clicked", lambda _b: Gtk.UriLauncher(uri=link).launch(self.window, None, None))
            row.add_suffix(button)
        if page:
            row.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
            row.set_activatable(True)
            row.connect("activated", lambda _r: page())
        group.add(row)

    def copy(self, text: str) -> None:
        self.get_clipboard().set(text)
        self.window.toast("Copied")

    def clear_actions(self) -> bool:
        """Empties the action area; False if the page isn't shown yet."""
        if self.actions is None:
            return False
        while child := self.actions.get_first_child():
            self.actions.remove(child)
        return True

    def show_busy(self) -> None:
        self.actions.append(Adw.Spinner(width_request=24, height_request=24))
        self.state_label.set_label("Working…")

    def update_actions(self) -> None:
        raise NotImplementedError

    def launch(self, app: Gio.DesktopAppInfo, name: str) -> None:
        try:
            app.launch([], self.get_display().get_app_launch_context())
        except GLib.Error as e:
            self.window.toast(f"Couldn't open {name}: {e.message}")


def desktop_app(desktop_id: str | None) -> Gio.DesktopAppInfo | None:
    """The installed app with this desktop file, if there is one."""
    if not desktop_id:
        return None
    if not desktop_id.endswith(".desktop"):
        desktop_id += ".desktop"
    try:
        return Gio.DesktopAppInfo.new(desktop_id)
    except TypeError:  # PyGObject raises when the constructor returns NULL
        return None


class PackagePage(DetailPage):
    def __init__(self, window: MainWindow, summary: Summary):
        super().__init__(window, summary.name, f"{summary.attr} isn't in the package list any more")
        self.attr = summary.attr
        self.pkg: Package | None = None
        self.borrowed: flathub.Details | None = None
        self.add_action("install-user", self._install_user)
        self.add_action("install-system", self._install_system)
        self.add_action("try", self._try)
        window.worker.submit(lambda index: index.package(self.attr), self._show, lambda _e: self.show_missing())

    def _show(self, pkg: Package | None, borrowed: flathub.Details | None = None) -> None:
        if pkg is None:
            self.show_missing()
            return
        self.pkg = pkg
        self.borrowed = borrowed
        icon = Gtk.Image()
        if borrowed is not None:
            set_icon(icon, None, None, True, 128, borrowed.icon, borrowed.id)
        else:
            set_icon(icon, pkg.icon, pkg.icon_stock, pkg.app_id is not None, 128)
        notes = []
        if pkg.broken:
            notes.append(self.note("dialog-error-symbolic", "error",
                                   "Marked broken: it doesn't build on this release of NixOS"))
        if pkg.insecure:
            notes.append(self.note("dialog-warning-symbolic", "warning", "Marked insecure: it has known security problems"))
        self.details = self.details_group()
        self._fill_details()
        if borrowed is not None:
            self.set_title(borrowed.name)
            self.details.set_description("The description and screenshots are from Flathub; "
                                         "the version and license are this package's")
            header = self.header(icon, borrowed.name, borrowed.developer, borrowed.summary or pkg.summary)
            self.show_content(header, notes, borrowed.screenshots, borrowed.description or pkg.description,
                              self.details)
            return
        self.show_content(self.header(icon, pkg.name, pkg.developer, pkg.summary), notes, pkg.screenshots,
                          pkg.description, self.details)
        # Big apps like Firefox have no AppStream data in nixpkgs: borrow Flathub's for the same app
        app_id = self.window.flathub.id_for_attr.get(pkg.attr) if not pkg.app_id else None
        if app_id:
            def work():
                try:
                    details = flathub.details(app_id)
                except flathub.FlathubError:
                    return
                on_main(self._show, pkg, details)

            threading.Thread(target=work, name="flurry-flathub-borrow", daemon=True).start()

    @property
    def is_app(self) -> bool:
        return bool(self.pkg and (self.pkg.app_id or self.borrowed))

    def _fill_details(self) -> None:
        pkg, group = self.pkg, self.details
        self.detail_row(group, "Version", pkg.version or "unknown")
        self.detail_row(group, "Package", pkg.attr, copy=True)
        if pkg.main_program:
            self.detail_row(group, "Command", pkg.main_program, copy=True)
            if not self.is_app:
                # Command-line programs: try one in a shell without installing it
                self.detail_row(group, "Try It", f"nix shell nixpkgs#{pkg.attr}", copy=True)
        self.detail_row(group, "License", (pkg.license or "unknown") + (" (not free software)" if pkg.unfree else ""))
        if pkg.homepage:
            self.detail_row(group, "Homepage", pkg.homepage, link=pkg.homepage)
        self._flathub_row = None

    def _update_flathub_row(self) -> None:
        app_id = self.window.flathub.id_for_attr.get(self.attr)
        if self._flathub_row is not None or app_id is None:
            return
        app = self.window.flathub.by_id[app_id]
        self.detail_row(self.details, "Also on Flathub", "Open the Flatpak version",
                        page=lambda: self.window.open_flathub(app.id, app.name, app.icon))
        self._flathub_row = app_id

    def update_actions(self) -> None:
        if self.pkg is None or not self.clear_actions():
            return
        self._update_flathub_row()
        state, attr = self.window.state, self.attr
        if attr in state.busy:
            self.show_busy()
            return

        where = None
        if attr in state.system:
            where = "Installed system-wide"
        elif attr in state.user:
            where = "Installed for your user"
        elif self.pkg.pname in state.env:
            where = "Installed for your user (with nix-env)"

        if where is not None:
            app = desktop_app(self.pkg.launchable) or desktop_app(self.pkg.main_program)
            if app is not None:
                open_button = _pill("Open", "suggested-action")
                open_button.connect("clicked", lambda _b: self.launch(app, self.title_name))
                self.actions.append(open_button)
            remove = _pill("Remove", "destructive-action")
            remove.connect("clicked", lambda _b: self._confirm_remove())
            self.actions.append(remove)
            self.state_label.set_label(where)
            return

        can_system = state.settings.system_config is not None and state.config_error is None
        system_default = can_system and state.settings.default_install == "system"
        default = "pkg.install-system" if system_default else "pkg.install-user"
        menu = Gio.Menu()
        if can_system:
            menu.append(*(("Install for Your User Only", "pkg.install-user") if system_default
                          else ("Install System-Wide", "pkg.install-system")))
        if self.is_app and self.pkg.main_program:
            menu.append("Try Without Installing", "pkg.try")
        if menu.get_n_items():
            button = Adw.SplitButton(label="Install", action_name=default, menu_model=menu,
                                     css_classes=["suggested-action"], dropdown_tooltip="More Ways to Install")
        else:
            button = _pill("Install", "suggested-action", default)
        button.set_sensitive(state.loaded and not self.pkg.broken)
        self.actions.append(button)
        if not state.loaded:
            self.state_label.set_label("Checking what's installed…")
        elif self.pkg.broken:
            self.state_label.set_label("Can't be installed: it's marked broken")
        elif state.config_error and state.settings.system_config is not None:
            self.state_label.set_label(f"System installs are off: {state.config_error}")
        else:
            self.state_label.set_label("Installs system-wide" if system_default else "Installs for your user only")

    @property
    def title_name(self) -> str:
        return self.borrowed.name if self.borrowed else self.pkg.name

    def _install_user(self) -> None:
        self.window.run_job(actions.install_user(self.attr, unfree=self.pkg.unfree), self.attr,
                            f"Installed {self.title_name}")

    def _install_system(self) -> None:
        try:
            job = actions.install_system(self.attr, self.window.state.settings)
        except (ConfigEditError, actions.ActionError, OSError) as e:
            self.window.toast(f"Can't install {self.title_name}: {e}")
            return
        self.window.run_job(job, self.attr, f"Installed {self.title_name}")

    def _try(self) -> None:
        """Runs the app with `nix run`, without installing it."""
        argv = ["nix", "run", f"nixpkgs#{self.attr}"]
        env = dict(os.environ)
        if self.pkg.unfree:
            argv.insert(2, "--impure")
            env["NIXPKGS_ALLOW_UNFREE"] = "1"
        name = self.title_name
        log_path = paths.cache_dir() / "try.log"
        self.window.toast(f"Starting {name}… The first time, it's downloaded first")

        def work():
            paths.cache_dir().mkdir(parents=True, exist_ok=True)
            started = time.monotonic()
            with open(log_path, "w") as log:
                # Its own session and a log file instead of a pipe, so it outlives this app
                proc = subprocess.Popen(argv, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                        start_new_session=True)
                code = proc.wait()
            if code != 0 and time.monotonic() - started < 600:
                lines = [l for l in log_path.read_text(errors="replace").splitlines() if l.startswith("error:")]
                reason = lines[0][len("error:"):].strip() if lines else f"nix run exited with status {code}"
                on_main(self.window.toast, f"{name} didn't start: {reason}")

        threading.Thread(target=work, name="flurry-try", daemon=True).start()

    def _confirm_remove(self) -> None:
        system = self.attr in self.window.state.system
        body = ("It will be removed from your configuration and the system rebuilt." if system
                else "It will be removed from your user's profile.")
        self.window.confirm(f"Remove {self.title_name}?", body, "Remove", self._remove)

    def _remove(self) -> None:
        state = self.window.state
        try:
            if self.attr in state.system:
                job = actions.remove_system(self.attr, state.settings)
            elif self.attr in state.user:
                job = actions.remove_user(state.user[self.attr])
            else:
                job = actions.remove_env(self.pkg.pname)
        except (ConfigEditError, actions.ActionError, OSError) as e:
            self.window.toast(f"Can't remove {self.title_name}: {e}")
            return
        self.window.run_job(job, self.attr, f"Removed {self.title_name}")


class FlathubPage(DetailPage):
    def __init__(self, window: MainWindow, app_id: str, name: str, icon_url: str | None):
        super().__init__(window, name, f"{app_id} isn't on Flathub")
        self.app_id = app_id
        self.key = f"flathub:{app_id}"
        self.name = name
        self.icon_url = icon_url
        self.info: flathub.Details | None = None
        self.add_action("install-user", lambda: self._install(user=True))
        self.add_action("install-system", lambda: self._install(user=False))

        def work():
            try:
                info = flathub.details(app_id)
            except flathub.FlathubError as e:
                on_main(self.show_missing, f"Couldn't get the details from Flathub: {e}")
            else:
                on_main(self._show, info)

        threading.Thread(target=work, name="flurry-flathub-details", daemon=True).start()

    def _show(self, info: flathub.Details) -> None:
        self.info = info
        icon = Gtk.Image()
        set_icon(icon, None, None, True, 128, info.icon or self.icon_url, self.app_id)
        group = self.details_group()
        self.detail_row(group, "Version", info.version or "unknown")
        self.detail_row(group, "App ID", info.id, copy=True)
        self.detail_row(group, "License", info.license or "unknown")
        if info.homepage:
            self.detail_row(group, "Homepage", info.homepage, link=info.homepage)
        self.detail_row(group, "Flathub", f"flathub.org/apps/{info.id}", link=f"https://flathub.org/apps/{info.id}")
        attr = self.window.flathub.attr_for_id.get(self.app_id)
        if attr:
            self.detail_row(group, "Also in nixpkgs", attr, page=lambda: self.window.open_attr(attr))
        notes = [self.note("dialog-information-symbolic", "dim-label",
                           "A Flatpak app from Flathub: it runs sandboxed and updates separately from NixOS")]
        self.show_content(self.header(icon, info.name, info.developer, info.summary), notes, info.screenshots,
                          info.description, group)

    def update_actions(self) -> None:
        if self.info is None or not self.clear_actions():
            return
        state = self.window.state
        if self.key in state.busy:
            self.show_busy()
            return
        installed = state.flatpak(self.app_id)
        if installed is not None:
            new_version = state.flatpak_updates.get((self.app_id, installed.installation))
            update_available = (self.app_id, installed.installation) in state.flatpak_updates
            if update_available:
                update = _pill("Update", "suggested-action")
                update.connect("clicked", lambda _b: self.window.run_job(
                    actions.update_flatpak(self.app_id, installed.installation, name=self.info.name),
                    self.key, f"{self.info.name} was updated"))
                self.actions.append(update)
            app = desktop_app(self.app_id)
            if app is not None:
                open_button = _pill("Open", None if update_available else "suggested-action")
                open_button.connect("clicked", lambda _b: self.launch(app, self.info.name))
                self.actions.append(open_button)
            remove = _pill("Remove", "destructive-action")
            remove.connect("clicked", lambda _b: self.window.confirm(
                f"Remove {self.info.name}?", "Its data in your home folder is kept.", "Remove",
                lambda: self._remove(installed.installation)))
            self.actions.append(remove)
            where = "for your user" if installed.installation == "user" else "system-wide"
            label = f"Installed {where} with Flatpak"
            if update_available:
                label += f" · {new_version} available" if new_version else " · an update is available"
            self.state_label.set_label(label)
            return
        menu = Gio.Menu()
        menu.append("Install System-Wide", "pkg.install-system")
        button = Adw.SplitButton(label="Install", action_name="pkg.install-user", menu_model=menu,
                                 css_classes=["suggested-action"], dropdown_tooltip="More Ways to Install")
        self.actions.append(button)
        self.state_label.set_label("Installs for your user with Flatpak")

    def _install(self, user: bool) -> None:
        job = actions.install_flatpak(self.app_id, user=user, name=self.info.name)
        self.window.run_job(job, self.key, f"Installed {self.info.name}")

    def _remove(self, installation: str) -> None:
        job = actions.remove_flatpak(self.app_id, installation, name=self.info.name)
        self.window.run_job(job, self.key, f"Removed {self.info.name}")
