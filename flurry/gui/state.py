"""State shared by every page: what's installed and its updates, and the Flathub catalog.

Loaded in background threads; each object emits "changed" on the main thread when it's different.
"""

import logging
import threading

from gi.repository import GObject

from ..core import flathub, installed, settings
from ..core.configedit import ConfigEditError
from ..core.flathub import CatalogApp
from ..core.index.query import Index, IndexMissing, Summary
from ..core.installed import EnvPackage, Flatpak, ProfilePackage, SystemPackage
from ..core.updates import Update, system_updates, user_updates
from .worker import on_main

log = logging.getLogger(__name__)


def _open_index() -> Index | None:
    try:
        return Index()
    except IndexMissing:
        return None


class InstalledState(GObject.Object):
    __gsignals__ = {"changed": (GObject.SignalFlags.RUN_LAST, None, ())}

    def __init__(self):
        super().__init__()
        self.settings = settings.load()
        self.loaded = False
        self.system_packages: list[SystemPackage] = []
        self.profile: list[ProfilePackage] = []
        self.env_packages: list[EnvPackage] = []
        self.flatpaks: list[Flatpak] = []
        self.summaries: dict[str, Summary] = {}  # for every installed attr in the index
        self.updates: list[Update] = []  # system and user packages
        self.flatpak_updates: dict[tuple[str, str], str] = {}  # (app ID, installation) -> version
        self.flatpak_updates_checked = False
        self.config_error: str | None = None
        self.busy: set[str] = set()  # attrs ("flathub:<id>" for Flatpaks, "update:<kind>") with a job running
        self._loading = False
        self._reload_again = False
        self._checking_flatpaks = False

    # ---- derived ----

    @property
    def system(self) -> set[str]:
        return {p.attr for p in self.system_packages}

    @property
    def user(self) -> dict[str, str]:
        """attr -> profile element name."""
        return {p.attr: p.name for p in self.profile if p.attr}

    @property
    def env(self) -> set[str]:
        return {p.pname for p in self.env_packages}

    def flatpak(self, app_id: str) -> Flatpak | None:
        return next((f for f in self.flatpaks if f.app_id == app_id), None)

    def update_count(self) -> int:
        return len(self.updates) + len(self.flatpak_updates)

    # ---- loading ----

    def reload(self) -> None:
        if self._loading:
            self._reload_again = True
            return
        self._loading = True
        threading.Thread(target=self._load, name="flurry-installed", daemon=True).start()

    def _load(self) -> None:
        conf = settings.load()
        result = dict(system_packages=[], profile=[], env_packages=[], flatpaks=[], summaries={}, updates=[],
                      config_error=None)
        index = _open_index()
        try:
            result["system_packages"] = installed.system_packages(conf, index)
        except (OSError, ConfigEditError) as e:
            result["config_error"] = str(e)
        try:
            result["profile"] = installed.profile_packages(index)
            result["env_packages"] = installed.env_packages()
        except OSError as e:
            log.warning("could not read your profile: %s", e)
        if conf.flatpak:
            result["flatpaks"] = installed.flatpaks()
        if index is not None:
            attrs = [p.attr for p in result["system_packages"]] + [p.attr for p in result["profile"] if p.attr]
            result["summaries"] = index.summaries(attrs)
            result["updates"] = system_updates(result["system_packages"], index) + user_updates(result["profile"], index)
            index.close()
        on_main(self._loaded, conf, result)

    def _loaded(self, conf: settings.Settings, result: dict) -> None:
        flatpak_changed = self.loaded and conf.flatpak != self.settings.flatpak
        self.settings = conf
        if flatpak_changed:
            self.check_flatpak_updates()
        for key, value in result.items():
            setattr(self, key, value)
        self.loaded = True
        self._loading = False
        self.emit("changed")
        if self._reload_again:
            self._reload_again = False
            self.reload()

    def check_flatpak_updates(self) -> None:
        """Asks the Flatpak remotes for updates (needs the network)."""
        if not self.settings.flatpak or self._checking_flatpaks:
            if not self.settings.flatpak and self.flatpak_updates:
                self.flatpak_updates = {}
                self.emit("changed")
            return
        self._checking_flatpaks = True

        def work():
            found = flathub.updates()
            on_main(self._flatpak_updates_loaded, found)

        threading.Thread(target=work, name="flurry-flatpak-updates", daemon=True).start()

    def _flatpak_updates_loaded(self, found: dict) -> None:
        self._checking_flatpaks = False
        self.flatpak_updates = found
        self.flatpak_updates_checked = True
        self.emit("changed")

    def set_busy(self, key: str, busy: bool) -> None:
        (self.busy.add if busy else self.busy.discard)(key)
        self.emit("changed")


class FlathubState(GObject.Object):
    """The Flathub catalog and which apps are also in nixpkgs. Empty while Flathub is off."""

    __gsignals__ = {"changed": (GObject.SignalFlags.RUN_LAST, None, ())}

    def __init__(self):
        super().__init__()
        self.apps: list[CatalogApp] = []
        self.by_id: dict[str, CatalogApp] = {}
        self.attr_for_id: dict[str, str] = {}
        self.id_for_attr: dict[str, str] = {}
        self._loading = False

    @property
    def enabled(self) -> bool:
        return bool(self.apps)

    def load(self, refresh: bool = False) -> None:
        """Loads the cached catalog, downloading it if it's missing or a day old."""
        if self._loading:
            return
        self._loading = True

        def work():
            apps = flathub.load_catalog()
            if apps is None or refresh or flathub.catalog_is_stale():
                try:
                    apps = flathub.fetch_catalog()
                except flathub.FlathubError as e:
                    log.info("Flathub catalog: %s", e)
            index = _open_index()
            matched = flathub.match(index, apps) if (apps and index) else {}
            if index is not None:
                index.close()
            on_main(self._loaded, apps or [], matched)

        threading.Thread(target=work, name="flurry-flathub", daemon=True).start()

    def _loaded(self, apps: list[CatalogApp], matched: dict[str, str]) -> None:
        self._loading = False
        self.apps = apps
        self.by_id = {a.id: a for a in apps}
        self.attr_for_id = matched
        self.id_for_attr = {attr: app_id for app_id, attr in matched.items()}
        self.emit("changed")

    def clear(self) -> None:
        self.apps, self.by_id, self.attr_for_id, self.id_for_attr = [], {}, {}, {}
        self.emit("changed")
