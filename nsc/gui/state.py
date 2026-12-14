"""What is installed, shared by every page. Loaded in the background; reloaded after changes."""

import logging
import threading

from gi.repository import GObject

from ..core import installed, settings
from ..core.configedit import ConfigEditError
from ..core.index.query import Index, IndexMissing
from .worker import on_main

log = logging.getLogger(__name__)


class InstalledState(GObject.Object):
    """Emits "changed" whenever what's installed, or what's being changed, is different."""

    __gsignals__ = {"changed": (GObject.SignalFlags.RUN_LAST, None, ())}

    def __init__(self):
        super().__init__()
        self.settings = settings.Settings()
        self.loaded = False
        self.system: set[str] = set()  # attrs in environment.systemPackages
        self.user: dict[str, str] = {}  # attr -> profile element name
        self.env: dict[str, str] = {}  # pname -> pname, for nix-env installs
        self.busy: set[str] = set()  # attrs with a job running
        self.config_error: str | None = None
        self._loading = False

    def reload(self) -> None:
        if self._loading:
            return
        self._loading = True
        threading.Thread(target=self._load, name="nsc-installed", daemon=True).start()

    def _load(self) -> None:
        conf = settings.load()
        system, user, env, error = set(), {}, {}, None
        try:
            index = Index()
        except IndexMissing:
            index = None
        try:
            system = {p.attr for p in installed.system_packages(conf, index)}
        except (OSError, ConfigEditError) as e:
            error = str(e)
        try:
            user = {p.attr: p.name for p in installed.profile_packages(index) if p.attr}
            env = {p.pname: p.pname for p in installed.env_packages()}
        except OSError as e:
            log.warning("could not read your profile: %s", e)
        if index is not None:
            index.close()
        on_main(self._loaded, conf, system, user, env, error)

    def _loaded(self, conf, system, user, env, error) -> None:
        self.settings, self.system, self.user, self.env, self.config_error = conf, system, user, env, error
        self.loaded = True
        self._loading = False
        self.emit("changed")

    def set_busy(self, attr: str, busy: bool) -> None:
        (self.busy.add if busy else self.busy.discard)(attr)
        self.emit("changed")
