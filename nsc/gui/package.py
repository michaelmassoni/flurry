"""A package's page: what it is, screenshots, details, and installing or removing it."""

from __future__ import annotations

from typing import TYPE_CHECKING

from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from ..core import actions
from ..core.configedit import ConfigEditError
from ..core.index.query import Package, Summary
from .images import load_screenshot, set_icon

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


class PackagePage(Adw.NavigationPage):
    def __init__(self, window: MainWindow, summary: Summary):
        super().__init__(title=summary.name)
        self.window = window
        self.attr = summary.attr
        self.pkg: Package | None = None

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.stack.add_named(Adw.Spinner(), "loading")
        self.stack.add_named(Adw.StatusPage(icon_name="dialog-question-symbolic", title="Package not found",
                                            description=f"{summary.attr} isn't in the package list any more"),
                             "missing")
        toolbar = Adw.ToolbarView(content=self.stack)
        toolbar.add_top_bar(Adw.HeaderBar())
        self.set_child(toolbar)

        group = Gio.SimpleActionGroup()
        for name, callback in (("install-user", self._install_user), ("install-system", self._install_system)):
            action = Gio.SimpleAction(name=name)
            action.connect("activate", lambda _a, _p, cb=callback: cb())
            group.add_action(action)
        self.insert_action_group("pkg", group)

        self._state_handler = window.state.connect("changed", lambda _s: self._update_actions())
        self.connect("hidden", self._on_hidden)
        window.worker.submit(lambda index: index.package(self.attr), self._show, lambda _e: self.stack.set_visible_child_name("missing"))

    def _on_hidden(self, _page) -> None:
        if self not in self.window.nav.get_navigation_stack():
            self.window.state.disconnect(self._state_handler)

    # ---- layout ----

    def _show(self, pkg: Package | None) -> None:
        if pkg is None:
            self.stack.set_visible_child_name("missing")
            return
        self.pkg = pkg
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=30, margin_top=24, margin_bottom=36,
                          margin_start=18, margin_end=18)
        content.append(self._header(pkg))
        for warning in self._warnings(pkg):
            content.append(warning)
        if pkg.screenshots:
            content.append(self._screenshots(pkg.screenshots))
        if pkg.description:
            content.append(description_widget(pkg.description))
        content.append(self._details(pkg))
        clamp = Adw.Clamp(maximum_size=900, child=content)
        self.stack.add_named(Gtk.ScrolledWindow(child=clamp, hscrollbar_policy=Gtk.PolicyType.NEVER), "package")
        self.stack.set_visible_child_name("package")
        self._update_actions()

    def _header(self, pkg: Package) -> Gtk.Widget:
        header = Gtk.Box(spacing=24)
        icon = Gtk.Image(valign=Gtk.Align.START)
        set_icon(icon, pkg.icon, pkg.icon_stock, pkg.app_id is not None, 128)
        header.append(icon)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, valign=Gtk.Align.CENTER, hexpand=True)
        text.append(_label(pkg.name, "title-1", selectable=True))
        if pkg.developer:
            text.append(_label(pkg.developer, "dim-label"))
        if pkg.summary:
            text.append(_label(pkg.summary))
        self.actions = Gtk.Box(spacing=8, margin_top=8)
        self.state_label = _label("", "dim-label", "caption")
        text.append(self.actions)
        text.append(self.state_label)
        header.append(text)
        return header

    @staticmethod
    def _warnings(pkg: Package) -> list[Gtk.Widget]:
        notes = []
        if pkg.broken:
            notes.append(("dialog-error-symbolic", "error", "Marked broken: it doesn't build on this release of NixOS"))
        if pkg.insecure:
            notes.append(("dialog-warning-symbolic", "warning", "Marked insecure: it has known security problems"))
        widgets = []
        for icon, style, text in notes:
            row = Gtk.Box(spacing=10, css_classes=[style])
            row.append(Gtk.Image(icon_name=icon))
            row.append(_label(text, "heading"))
            widgets.append(row)
        return widgets

    def _screenshots(self, shots: list) -> Gtk.Widget:
        carousel = Adw.Carousel(height_request=420, spacing=12, allow_scroll_wheel=False)
        for shot in shots:
            frame = Gtk.Stack(hexpand=True)
            frame.add_named(Adw.Spinner(), "loading")
            picture = Gtk.Picture(content_fit=Gtk.ContentFit.CONTAIN, can_shrink=True,
                                  alternative_text=shot.get("caption") or "Screenshot")
            frame.add_named(picture, "picture")
            frame.add_named(Gtk.Image(icon_name="image-missing-symbolic", pixel_size=64, css_classes=["dim-label"]), "failed")
            carousel.append(frame)
            load_screenshot(shot["url"], lambda tex, f=frame, p=picture: self._screenshot_loaded(f, p, tex))
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        overlay = Gtk.Overlay(child=carousel)
        if len(shots) > 1:
            for direction, icon, align in ((-1, "go-previous-symbolic", Gtk.Align.START), (1, "go-next-symbolic", Gtk.Align.END)):
                button = Gtk.Button(icon_name=icon, halign=align, valign=Gtk.Align.CENTER, margin_start=6, margin_end=6,
                                    css_classes=["circular", "osd"], tooltip_text="Previous" if direction < 0 else "Next")
                button.connect("clicked", lambda _b, d=direction: self._scroll_carousel(carousel, d))
                overlay.add_overlay(button)
            box.append(overlay)
            box.append(Adw.CarouselIndicatorDots(carousel=carousel))
        else:
            box.append(overlay)
        return box

    @staticmethod
    def _scroll_carousel(carousel: Adw.Carousel, direction: int) -> None:
        n = carousel.get_n_pages()
        target = (round(carousel.get_position()) + direction) % n
        carousel.scroll_to(carousel.get_nth_page(target), True)

    @staticmethod
    def _screenshot_loaded(frame: Gtk.Stack, picture: Gtk.Picture, texture: Gdk.Texture | None) -> None:
        if texture is None:
            frame.set_visible_child_name("failed")
        else:
            picture.set_paintable(texture)
            frame.set_visible_child_name("picture")

    def _details(self, pkg: Package) -> Gtk.Widget:
        group = Adw.PreferencesGroup(title="Details")

        def row(title: str, value: str, copy: bool = False, link: str | None = None):
            r = Adw.ActionRow(title=title, subtitle=value, subtitle_selectable=True, css_classes=["property"])
            if copy:
                button = Gtk.Button(icon_name="edit-copy-symbolic", valign=Gtk.Align.CENTER, css_classes=["flat"],
                                    tooltip_text="Copy")
                button.connect("clicked", lambda _b: self._copy(value))
                r.add_suffix(button)
            if link:
                button = Gtk.Button(icon_name="adw-external-link-symbolic", valign=Gtk.Align.CENTER,
                                    css_classes=["flat"], tooltip_text="Open in browser")
                button.connect("clicked", lambda _b: Gtk.UriLauncher(uri=link).launch(self.window, None, None))
                r.add_suffix(button)
            group.add(r)

        row("Version", pkg.version or "unknown")
        row("Package", pkg.attr, copy=True)
        if pkg.main_program:
            row("Command", pkg.main_program, copy=True)
        license = pkg.license or "unknown"
        row("License", license + (" (not free software)" if pkg.unfree else ""))
        if pkg.homepage:
            row("Homepage", pkg.homepage, link=pkg.homepage)
        return group

    def _copy(self, text: str) -> None:
        self.get_clipboard().set(text)
        self.window.toast("Copied")

    # ---- installing and removing ----

    def _update_actions(self) -> None:
        if self.pkg is None:
            return
        state = self.window.state
        while child := self.actions.get_first_child():
            self.actions.remove(child)
        attr = self.attr
        if attr in state.busy:
            self.actions.append(Adw.Spinner(width_request=24, height_request=24))
            self.state_label.set_label("Working…")
            return

        where = None
        if attr in state.system:
            where = "Installed system-wide"
        elif attr in state.user:
            where = "Installed for your user"
        elif self.pkg.pname in state.env:
            where = "Installed for your user (with nix-env)"

        if where is not None:
            app = self._desktop_app()
            if app is not None:
                button = Gtk.Button(label="Open", css_classes=["pill", "suggested-action"])
                button.connect("clicked", lambda _b: self._launch(app))
                self.actions.append(button)
            remove = Gtk.Button(label="Remove", css_classes=["pill", "destructive-action"])
            remove.connect("clicked", lambda _b: self._confirm_remove())
            self.actions.append(remove)
            self.state_label.set_label(where)
            return

        can_system = state.settings.system_config is not None and state.config_error is None
        if can_system and state.settings.default_install == "system":
            label, default, other = "Install", "pkg.install-system", ("Install for your user only", "pkg.install-user")
        else:
            label, default, other = "Install", "pkg.install-user", ("Install system-wide", "pkg.install-system")
        if can_system:
            menu = Gio.Menu()
            menu.append(*other)
            button = Adw.SplitButton(label=label, action_name=default, menu_model=menu,
                                     css_classes=["suggested-action"], dropdown_tooltip="More ways to install")
        else:
            button = Gtk.Button(label=label, action_name=default, css_classes=["pill", "suggested-action"])
        button.set_sensitive(state.loaded and not self.pkg.broken)
        self.actions.append(button)
        if not state.loaded:
            self.state_label.set_label("Checking what's installed…")
        elif self.pkg.broken:
            self.state_label.set_label("Can't be installed: it's marked broken")
        elif state.config_error and state.settings.system_config is not None:
            self.state_label.set_label(f"System installs are off: {state.config_error}")
        else:
            self.state_label.set_label("Installs system-wide" if default == "pkg.install-system" else "Installs for your user only")

    def _desktop_app(self) -> Gio.DesktopAppInfo | None:
        if not self.pkg.launchable:
            return None
        try:
            return Gio.DesktopAppInfo.new(self.pkg.launchable)
        except TypeError:  # not installed
            return None

    def _launch(self, app: Gio.DesktopAppInfo) -> None:
        try:
            app.launch([], self.get_display().get_app_launch_context())
        except GLib.Error as e:
            self.window.toast(f"Couldn't open {self.pkg.name}: {e.message}")

    def _install_user(self) -> None:
        self.window.run_job(actions.install_user(self.attr, unfree=self.pkg.unfree), self.attr,
                            f"Installed {self.pkg.name}")

    def _install_system(self) -> None:
        try:
            job = actions.install_system(self.attr, self.window.state.settings)
        except (ConfigEditError, actions.ActionError, OSError) as e:
            self.window.toast(f"Can't install {self.pkg.name}: {e}")
            return
        self.window.run_job(job, self.attr, f"Installed {self.pkg.name}")

    def _confirm_remove(self) -> None:
        state = self.window.state
        system = self.attr in state.system
        body = ("It will be removed from your configuration and the system rebuilt." if system
                else "It will be removed from your user's profile.")
        dialog = Adw.AlertDialog(heading=f"Remove {self.pkg.name}?", body=body)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("remove", "Remove")
        dialog.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_close_response("cancel")
        dialog.connect("response", lambda _d, r: r == "remove" and self._remove())
        dialog.present(self.window)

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
            self.window.toast(f"Can't remove {self.pkg.name}: {e}")
            return
        self.window.run_job(job, self.attr, f"Removed {self.pkg.name}")
