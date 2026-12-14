"""The main window: Explore (recommended apps and categories), search, and navigation to package pages."""

import logging
import os
import threading

from gi.repository import Adw, Gio, GLib, Gtk

from ..core import paths
from ..core.actions import Job
from ..core.index import build
from ..core.index.query import CATEGORIES, DESKTOP_PREFIXES, IndexMissing, Summary
from .jobs import JobDialog
from .package import PackagePage
from .state import InstalledState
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
        super().__init__(application=app, title="Nix Software Center", default_width=1040, default_height=760,
                         width_request=360, height_request=300)
        self.worker = Worker()
        self.state = InstalledState()
        self.jobs: list[JobDialog] = []
        self._updating_index = False

        self.toasts = Adw.ToastOverlay()
        self.nav = Adw.NavigationView()
        self.toasts.set_child(self.nav)
        self.set_content(self.toasts)
        self.nav.add(self._explore_page())
        self.nav.connect("notify::visible-page", self._on_page_changed)

        for name, callback in (("refresh-index", lambda: self.update_index(manual=True)),
                               ("search", self._focus_search)):
            action = Gio.SimpleAction(name=name)
            action.connect("activate", lambda _a, _p, cb=callback: cb())
            self.add_action(action)

        self.connect("close-request", self._on_close_request)
        self._start()

    # ---- the Explore page ----

    def _explore_page(self) -> Adw.NavigationPage:
        self.search = Gtk.SearchEntry(placeholder_text="Search packages", search_delay=120, hexpand=True)
        self.search.connect("search-changed", self._on_search_changed)
        self.search.connect("activate", self._on_search_activate)
        self.search.connect("stop-search", lambda _e: self.search.set_text(""))
        self.search.set_key_capture_widget(self)
        self.search.set_sensitive(False)  # until the package list is open

        menu = Gio.Menu()
        menu.append("Refresh Package List", "win.refresh-index")
        menu.append("About Nix Software Center", "app.about")
        header = Adw.HeaderBar(title_widget=Adw.Clamp(maximum_size=480, child=self.search, hexpand=True))
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, primary=True,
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
                                       paintable=Adw.SpinnerPaintable(widget=None))
        self.building.get_paintable().set_widget(self.building)
        self.stack.add_named(self.building, "building")

        self.stack.add_named(self._explore_content(), "explore")

        results, self.results, self.results_view = summary_list(self.open_package)
        self.stack.add_named(results, "results")
        self.stack.add_named(Adw.StatusPage(icon_name="edit-find-symbolic", title="No Results",
                                            description="Try a different search"), "no-results")

        toolbar = Adw.ToolbarView(content=self.stack)
        toolbar.add_top_bar(header)
        return Adw.NavigationPage(title="Explore", child=toolbar, tag="explore")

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

    def _on_search_changed(self, entry: Gtk.SearchEntry) -> None:
        query = entry.get_text().strip()
        if self.stack.get_visible_child_name() not in ("explore", "results", "no-results"):
            return
        if not query:
            self.worker.cancel_search()
            self.stack.set_visible_child_name("explore")
            return
        self.worker.search(query, self._show_results)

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
        self.nav.pop_to_tag("explore")
        self.search.grab_focus()

    def _on_page_changed(self, nav, _pspec) -> None:
        # Typing starts a search only on the Explore page
        on_explore = nav.get_visible_page().get_tag() == "explore"
        self.search.set_key_capture_widget(self if on_explore else None)

    # ---- pages ----

    def open_package(self, summary: Summary) -> None:
        self.nav.push(PackagePage(self, summary))

    def toast(self, text: str) -> None:
        self.toasts.add_toast(Adw.Toast(title=GLib.markup_escape_text(text), timeout=4))

    # ---- the package list ----

    def _show_stack(self, name: str) -> None:
        self.stack.set_visible_child_name(name)
        self.search.set_sensitive(name in ("explore", "results", "no-results"))

    def _start(self, check_for_update: bool = True) -> None:
        def opened(_info):
            self._show_stack("explore")
            self._load_recommended()
            self.state.reload()
            if check_for_update:
                self.update_index(manual=False)

        def failed(e: Exception):
            if not isinstance(e, IndexMissing):
                log.error("can't open the package list: %s", e)
                self.missing.set_description(f"The package list couldn't be opened ({e}). Download it again?")
            self._show_stack("missing")

        self.worker.submit(lambda index: index.info(), opened, failed)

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
            self.toast("Checking for a new package list…")

        def progress(message: str):
            on_main(self.building.set_description, message)

        def work():
            try:
                result = build.update_index(progress=progress, force=first)
            except Exception as e:  # reported below; the old list stays usable
                on_main(self._index_failed, e, first, manual)
            else:
                on_main(self._index_updated, result, first, manual)

        threading.Thread(target=work, name="nsc-update-index", daemon=True).start()

    def _index_updated(self, result: build.UpdateResult, first: bool, manual: bool) -> None:
        self._updating_index = False
        if result.rebuilt:
            self.worker.reopen()
            if first:
                self._start(check_for_update=False)
            else:
                self.toast("The package list was updated")
                self.state.reload()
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
            self.toast("You're offline; using the saved package list" if offline else f"Couldn't update the package list: {e}")

    # ---- jobs ----

    def run_job(self, job: Job, attr: str, success: str) -> None:
        self.state.set_busy(attr, True)

        def finished(ok: bool, message: str):
            self.jobs.remove(dialog)
            self.state.set_busy(attr, False)
            self.state.reload()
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
