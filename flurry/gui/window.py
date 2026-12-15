"""The main window: Explore, Installed and Updates, search across nixpkgs and Flathub, and
navigation to package pages."""

import logging
import os
import threading
from typing import Callable

from gi.repository import Adw, Gio, GLib, GObject, Gtk

from ..core import flathub, paths
from ..core.actions import Job
from ..core.index import build
from ..core.index.query import CATEGORIES, DESKTOP_PREFIXES, IndexMissing, Summary
from .installed import InstalledView, UpdatesView
from .jobs import JobDialog
from .package import FlathubPage, PackagePage
from .prefs import PreferencesDialog
from .search import borrow, merge
from .state import FlathubState, InstalledState
from .widgets import AppTile, fill, summary_list
from .worker import Worker, on_main

log = logging.getLogger(__name__)

CATEGORY_LABELS = {
    "audio": ("Audio", "audio-x-generic-symbolic"),
    "development": ("Development", "applications-engineering-symbolic"),
    "games": ("Games", "input-gaming-symbolic"),
    "graphics": ("Graphics", "image-x-generic-symbolic"),
    "web": ("Internet", "web-browser-symbolic"),
    "video": ("Video", "video-x-generic-symbolic"),
    "office": ("Office", "x-office-document-symbolic"),
    "education": ("Science & Education", "applications-science-symbolic"),
    "utilities": ("Utilities", "applications-utilities-symbolic"),
}
assert set(CATEGORY_LABELS) == set(CATEGORIES)

RECOMMENDED = 12
SEARCH_LIMIT = 200
FLATHUB_LIMIT = 40
FLATPAK_CHECK_INTERVAL = 6 * 3600  # seconds between Flatpak and flake input update checks while the app is open


def current_desktop() -> str | None:
    known = set(DESKTOP_PREFIXES.values())
    return next((d for d in os.environ.get("XDG_CURRENT_DESKTOP", "").split(":") if d in known), None)


class CategoryPage(Adw.NavigationPage):
    def __init__(self, window: "MainWindow", category: str):
        title, _icon = CATEGORY_LABELS[category]
        super().__init__(title=title)
        scrolled, self.store, _view = summary_list(window.open_package)
        self.stack = Gtk.Stack()
        self.stack.add_named(Adw.Spinner(), "loading")
        self.stack.add_named(scrolled, "list")
        toolbar = Adw.ToolbarView(content=self.stack)
        toolbar.add_top_bar(Adw.HeaderBar())
        self.set_child(toolbar)
        window.worker.submit(lambda index: index.category(category), self._loaded)

    def _loaded(self, summaries: list[Summary]) -> None:
        fill(self.store, summaries)
        self.stack.set_visible_child_name("list")


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application):
        super().__init__(application=app, title="Flurry", default_width=1040, default_height=760,
                         width_request=360, height_request=300)
        self.worker = Worker()
        self.state = InstalledState()
        self.flathub = FlathubState()
        self.jobs: list[JobDialog] = []
        self._updating_index = False

        self.toasts = Adw.ToastOverlay()
        self.nav = Adw.NavigationView()
        self.toasts.set_child(self.nav)
        self.set_content(self.toasts)
        self.nav.add(self._main_page())
        self.nav.connect("notify::visible-page", self._on_page_changed)

        for name, callback in (("refresh-index", self.check_for_updates),
                               ("search", self._focus_search),
                               ("preferences", lambda: PreferencesDialog(self).present(self))):
            action = Gio.SimpleAction(name=name)
            action.connect("activate", lambda _a, _p, cb=callback: cb())
            self.add_action(action)

        self.state.connect("changed", lambda _s: self._on_state_changed())
        self.connect("close-request", self._on_close_request)
        self._start()

    # ---- layout ----

    def _main_page(self) -> Adw.NavigationPage:
        self.search = Gtk.SearchEntry(placeholder_text="Search packages", search_delay=120, hexpand=True)
        self.search.connect("search-changed", self._on_search_changed)
        self.search.connect("activate", self._on_search_activate)
        self.search_bar = Gtk.SearchBar(child=Adw.Clamp(maximum_size=520, child=self.search, hexpand=True))
        self.search_bar.connect_entry(self.search)
        self.search_bar.connect("notify::search-mode-enabled", self._on_search_mode)

        self.views = Adw.ViewStack()
        self.views.add_titled_with_icon(self._explore_content(), "explore", "Explore", "flurry-home-symbolic")
        self.installed_view = InstalledView(self)
        self.views.add_titled_with_icon(self.installed_view, "installed", "Installed", "flurry-installed-symbolic")
        self.updates_view = UpdatesView(self)
        self.updates_page = self.views.add_titled_with_icon(self.updates_view, "updates", "Updates",
                                                            "flurry-update-symbolic")
        self.updates_view.page = self.updates_page
        self.views.connect("notify::visible-child-name", lambda *_: self.search_bar.set_search_mode(False))

        search_button = Gtk.ToggleButton(icon_name="edit-find-symbolic", tooltip_text="Search")
        search_button.bind_property("active", self.search_bar, "search-mode-enabled",
                                    GObject.BindingFlags.BIDIRECTIONAL | GObject.BindingFlags.SYNC_CREATE)
        menu = Gio.Menu()
        section = Gio.Menu()
        section.append("Check for Updates", "win.refresh-index")
        section.append("Preferences", "win.preferences")
        menu.append_section(None, section)
        about = Gio.Menu()
        about.append("About Flurry", "app.about")
        menu.append_section(None, about)
        self.switcher = Adw.ViewSwitcher(stack=self.views, policy=Adw.ViewSwitcherPolicy.WIDE)
        self.header = Adw.HeaderBar(title_widget=self.switcher)
        self.header.pack_start(search_button)
        self.header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, primary=True,
                                            tooltip_text="Main Menu"))

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=120)
        self.stack.add_named(Adw.Spinner(), "loading")
        self.missing = Adw.StatusPage(icon_name="system-software-install-symbolic", title="Download the Package List",
                                      description="The package list is needed to find software. It's about 11 MB "
                                                  "and is kept up to date in the background.")
        download = Gtk.Button(label="Download", halign=Gtk.Align.CENTER, css_classes=["pill", "suggested-action"])
        download.connect("clicked", lambda _b: self.update_index(manual=True))
        self.missing.set_child(download)
        self.stack.add_named(self.missing, "missing")
        self.building = Adw.StatusPage(title="Getting the Package List", description="Starting…",
                                       paintable=Adw.SpinnerPaintable())
        self.building.get_paintable().set_widget(self.building)
        self.stack.add_named(self.building, "building")
        self.stack.add_named(self.views, "views")
        results, self.results, self.results_view = summary_list(self.open_package)
        self.stack.add_named(results, "results")
        self.stack.add_named(Adw.StatusPage(icon_name="edit-find-symbolic", title="No Results",
                                            description="Try a different search"), "no-results")

        self.switcher_bar = Adw.ViewSwitcherBar(stack=self.views)
        toolbar = Adw.ToolbarView(content=self.stack)
        toolbar.add_top_bar(self.header)
        toolbar.add_top_bar(self.search_bar)
        toolbar.add_bottom_bar(self.switcher_bar)

        # Narrow windows: the view switcher moves to the bottom
        narrow = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 600sp"))
        narrow.add_setter(self.switcher, "visible", False)
        narrow.add_setter(self.switcher_bar, "reveal", True)
        self.add_breakpoint(narrow)
        return Adw.NavigationPage(title="Flurry", child=toolbar, tag="main")

    def _explore_content(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=24, margin_bottom=36,
                      margin_start=18, margin_end=18)
        title = Gtk.Box(spacing=6)
        title.append(Gtk.Label(label="Recommended", xalign=0, hexpand=True, css_classes=["title-2"]))
        shuffle = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Show Other Apps", css_classes=["flat"])
        shuffle.connect("clicked", lambda _b: self._load_recommended())
        title.append(shuffle)
        box.append(title)
        self.recommended = Gtk.FlowBox(homogeneous=True, min_children_per_line=1, max_children_per_line=3,
                                       column_spacing=12, row_spacing=12, selection_mode=Gtk.SelectionMode.NONE)
        box.append(self.recommended)

        box.append(Gtk.Label(label="Categories", xalign=0, margin_top=24, css_classes=["title-2"]))
        categories = Gtk.FlowBox(homogeneous=True, min_children_per_line=1, max_children_per_line=3,
                                 column_spacing=12, row_spacing=12, selection_mode=Gtk.SelectionMode.NONE)
        for key, (label, icon) in CATEGORY_LABELS.items():
            content = Gtk.Box(spacing=12, margin_top=14, margin_bottom=14, margin_start=16, margin_end=16)
            content.append(Gtk.Image(icon_name=icon, pixel_size=24, css_classes=["category-icon", f"category-{key}"]))
            content.append(Gtk.Label(label=label, xalign=0, css_classes=["heading"]))
            button = Gtk.Button(child=content, css_classes=["card", "category"])
            button.connect("clicked", lambda _b, k=key: self.nav.push(CategoryPage(self, k)))
            categories.append(button)
        box.append(categories)

        clamp = Adw.Clamp(maximum_size=1000, child=box)
        return Gtk.ScrolledWindow(child=clamp, hscrollbar_policy=Gtk.PolicyType.NEVER)

    def _load_recommended(self) -> None:
        desktop = current_desktop()
        self.worker.submit(lambda index: index.recommended(RECOMMENDED, desktop), self._show_recommended)

    def _show_recommended(self, summaries: list[Summary]) -> None:
        self.recommended.remove_all()
        for s in summaries:
            self.recommended.append(AppTile(s, self.open_package))

    # ---- search ----

    def _on_search_mode(self, bar, _pspec) -> None:
        if not bar.get_search_mode() and self.search.get_text():
            self.search.set_text("")

    def _on_search_changed(self, entry: Gtk.SearchEntry) -> None:
        query = entry.get_text().strip()
        if not self._ready():
            return
        if not query:
            self.worker.cancel_search()
            self.stack.set_visible_child_name("views")
            return
        apps, matched, by_id, id_for_attr = (self.flathub.apps, self.flathub.attr_for_id, self.flathub.by_id,
                                             self.flathub.id_for_attr)

        def run(index):
            results = index.search(query, SEARCH_LIMIT)
            if apps:
                results = [borrow(s, by_id.get(id_for_attr.get(s.attr, ""))) for s in results]
                # Flathub apps also in nixpkgs show as their nixpkgs package, which links to Flathub
                extra = [a for a in flathub.search(apps, query, FLATHUB_LIMIT) if a.id not in matched]
                results = merge(results, extra, query)
            return results

        self.worker.search(run, self._show_results)

    def _show_results(self, summaries: list[Summary]) -> None:
        if not self.search.get_text().strip():
            return
        fill(self.results, summaries)
        if summaries:
            self.results_view.scroll_to(0, Gtk.ListScrollFlags.NONE, None)
        self.stack.set_visible_child_name("results" if summaries else "no-results")

    def _on_search_activate(self, _entry) -> None:
        if self.stack.get_visible_child_name() == "results" and self.results.get_n_items():
            self.open_package(self.results.get_item(0).summary)

    def _focus_search(self) -> None:
        if not self._ready():
            return
        self.nav.pop_to_tag("main")
        self.search_bar.set_search_mode(True)
        self.search.grab_focus()

    def _on_page_changed(self, nav, _pspec) -> None:
        self._update_key_capture()

    def _update_key_capture(self) -> None:
        # Typing starts a search on the main page, once there's a package list
        on_main_page = self.nav.get_visible_page() is not None and self.nav.get_visible_page().get_tag() == "main"
        self.search_bar.set_key_capture_widget(self if on_main_page and self._ready() else None)

    # ---- pages ----

    def open_package(self, summary: Summary) -> None:
        if summary.source == "flathub":
            self.open_flathub(summary.attr.removeprefix("flathub:"), summary.name, summary.icon_url)
        else:
            self.nav.push(PackagePage(self, summary))

    def open_attr(self, attr: str) -> None:
        summary = self.state.summaries.get(attr) or Summary(attr, attr, "", attr, None, None, None, False)
        self.nav.push(PackagePage(self, self.with_flathub(summary)))

    def with_flathub(self, summary: Summary) -> Summary:
        """The summary with its Flathub app's name and icon, if it has no app data of its own."""
        return borrow(summary, self.flathub.by_id.get(self.flathub.id_for_attr.get(summary.attr, "")))

    def open_flathub(self, app_id: str, name: str, icon_url: str | None) -> None:
        app = self.flathub.by_id.get(app_id)
        self.nav.push(FlathubPage(self, app_id, name, icon_url or (app.icon if app else None)))

    def toast(self, text: str) -> None:
        self.toasts.add_toast(Adw.Toast(title=GLib.markup_escape_text(text), timeout=4))

    def confirm(self, heading: str, body: str | None, action: str, callback: Callable[[], None],
                destructive: bool = True) -> None:
        dialog = Adw.AlertDialog(heading=heading, body=body or "")
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("go", action)
        dialog.set_response_appearance(
            "go", Adw.ResponseAppearance.DESTRUCTIVE if destructive else Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("cancel" if destructive else "go")
        dialog.set_close_response("cancel")
        dialog.connect("response", lambda _d, r: r == "go" and callback())
        dialog.present(self)

    # ---- state ----

    def _ready(self) -> bool:
        return self.stack.get_visible_child_name() in ("views", "results", "no-results")

    def _show_stack(self, name: str) -> None:
        self.stack.set_visible_child_name(name)
        ready = self._ready()
        for widget in (self.search_bar, self.switcher, self.switcher_bar):
            widget.set_sensitive(ready)
        self._update_key_capture()

    def _on_state_changed(self) -> None:
        count = self.state.update_count()
        self.updates_page.set_badge_number(count)
        self.updates_page.set_needs_attention(count > 0)

    def settings_changed(self, flatpak_changed: bool) -> None:
        """After Preferences saved a change."""
        self.state.reload()
        self.state.check_flake_updates()  # the flake may be a different one
        if flatpak_changed:
            if self.flathub.enabled:
                self.flathub.clear()
            else:
                self.flathub.load()

    # ---- the package list ----

    def _start(self, check_for_update: bool = True) -> None:
        self._show_stack("loading")

        def opened(info):
            self._show_stack("views")
            self.updates_view.set_release(info)
            self._load_recommended()
            self.state.reload()
            if self.state.settings.flatpak:
                self.flathub.load()
                self.state.check_flatpak_updates()
            self.state.check_flake_updates()
            GLib.timeout_add_seconds(FLATPAK_CHECK_INTERVAL, self._periodic_flatpak_check)
            if check_for_update:
                self.update_index(manual=False)

        def failed(e: Exception):
            if not isinstance(e, IndexMissing):
                log.error("can't open the package list: %s", e)
                self.missing.set_description(f"The package list couldn't be opened ({e}). Download it again?")
            self._show_stack("missing")

        self.worker.submit(lambda index: index.info(), opened, failed)

    def _periodic_flatpak_check(self) -> bool:
        self.state.check_flatpak_updates()
        self.state.check_flake_updates()
        return GLib.SOURCE_CONTINUE

    def check_for_updates(self) -> None:
        """A newer package list, newer flake inputs, Flatpak updates and the Flathub catalog."""
        self.update_index(manual=True)
        self.state.check_flake_updates()
        if self.state.settings.flatpak:
            self.state.check_flatpak_updates()
            self.flathub.load(refresh=True)

    def update_index(self, manual: bool) -> None:
        """Rebuilds the package list if there's a newer one. In the background unless there's none yet."""
        if self._updating_index:
            return
        self._updating_index = True
        first = not paths.index_path().exists() or self.stack.get_visible_child_name() == "missing"
        if first:
            self.building.set_description("Starting…")
            self._show_stack("building")
        elif manual:
            self.toast("Checking for updates…")

        def progress(message: str):
            on_main(self.building.set_description, message)

        def work():
            try:
                result = build.update_index(progress=progress, force=first)
            except Exception as e:  # reported below; the old list stays usable
                on_main(self._index_failed, e, first, manual)
            else:
                on_main(self._index_updated, result, first, manual)

        threading.Thread(target=work, name="flurry-update-index", daemon=True).start()

    def _index_updated(self, result: build.UpdateResult, first: bool, manual: bool) -> None:
        self._updating_index = False
        if result.rebuilt:
            self.worker.reopen()
            if first:
                self._start(check_for_update=False)
            else:
                self.toast("The package list was updated")
                self.worker.submit(lambda index: index.info(), self.updates_view.set_release)
                self.state.reload()
                if self.flathub.enabled:
                    self.flathub.load()  # matches Flathub apps against the new list
        elif manual:
            self.toast("The package list is up to date")

    def _index_failed(self, e: Exception, first: bool, manual: bool) -> None:
        self._updating_index = False
        log.warning("updating the package list failed: %s", e)
        offline = isinstance(e, build.OfflineError)
        if first:
            self.missing.set_title("Couldn't Get the Package List")
            self.missing.set_description("You seem to be offline. Connect to the internet and try again."
                                         if offline else str(e))
            self.missing.get_child().set_label("Try Again")
            self._show_stack("missing")
        elif manual:
            self.toast("You're offline; using the saved package list" if offline
                       else f"Couldn't update the package list: {e}")

    # ---- jobs ----

    def run_job(self, job: Job, key: str, success: str) -> None:
        self.state.set_busy(key, True)

        def finished(ok: bool, _message: str):
            self.jobs.remove(dialog)
            self.state.set_busy(key, False)
            self.state.reload()
            if key.startswith("flathub:") or key == "update:flatpak":
                self.state.check_flatpak_updates()
            if key == "update:system":
                self.state.check_flake_updates()
            if ok:
                self.toast(success)

        dialog = JobDialog(job, finished)
        self.jobs.append(dialog)
        dialog.present(self)

    def _on_close_request(self, _window) -> bool:
        running = [d for d in self.jobs if not d.get_can_close()]
        if running:
            self.toast(f"Wait for “{running[0].job.title}” to finish first")
            return True
        return False
