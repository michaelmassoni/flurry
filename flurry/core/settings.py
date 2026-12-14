"""The user's settings, in ~/.config/flurry/settings.json.

The format is Nix Software Center's (~/.config/nix-data/config.json), which is read when Flurry has
no settings of its own yet, so they carry over.
"""

import json
import os
import socket
from dataclasses import dataclass
from pathlib import Path


def _config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"))


def settings_path() -> Path:
    return _config_home() / "flurry" / "settings.json"


def legacy_settings_path() -> Path:
    """Nix Software Center's settings."""
    return _config_home() / "nix-data" / "config.json"


@dataclass
class Settings:
    system_config: Path | None = None  # the file whose environment.systemPackages lists system packages
    flake: Path | None = None  # the system flake's directory; None on channel-based systems
    flake_host: str | None = None  # the nixosConfigurations name, e.g. "t480s"
    default_install: str = "user"  # "user" or "system"
    flatpak: bool = False

    @property
    def flake_ref(self) -> str | None:
        """What `nixos-rebuild --flake` takes, e.g. /home/me/nixos-config#t480s."""
        if self.flake is None:
            return None
        return f"{self.flake}#{self.flake_host}" if self.flake_host else str(self.flake)


ETC_NIXOS = Path("/etc/nixos")


def detect(etc: Path = ETC_NIXOS) -> Settings:
    """Settings for a system that has none saved: the standard /etc/nixos layout."""
    config = etc / "configuration.nix"
    flake = etc if (etc / "flake.nix").is_file() else None
    return Settings(
        system_config=config if config.is_file() else None,
        flake=flake,
        flake_host=socket.gethostname() if flake else None,
    )


def load(path: Path | None = None) -> Settings:
    """The saved settings, or Nix Software Center's, or ones detected from /etc/nixos."""
    if path is None:
        path = settings_path()
        if not path.exists() and legacy_settings_path().exists():
            path = legacy_settings_path()
    if not path.exists():
        return detect(ETC_NIXOS)
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}

    def as_path(value) -> Path | None:
        return Path(value).expanduser() if isinstance(value, str) and value else None

    flake = as_path(data.get("flake"))
    # The old app stored the path to flake.nix; the flake is its directory
    if flake is not None and flake.name == "flake.nix":
        flake = flake.parent
    host = data.get("flakearg")
    return Settings(
        system_config=as_path(data.get("systemconfig")),
        flake=flake,
        flake_host=host if isinstance(host, str) and host else None,
        default_install="system" if data.get("defaultinstall") == "system" else "user",
        flatpak=data.get("flatpak") is True,
    )


def save(settings: Settings, path: Path | None = None) -> None:
    """Writes the settings, keeping any keys Flurry doesn't use."""
    path = path or settings_path()
    try:
        data = json.loads(path.read_text())
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError):
        data = {}
    data.update(
        systemconfig=str(settings.system_config) if settings.system_config else None,
        # The old app stored the path to flake.nix
        flake=str(settings.flake / "flake.nix") if settings.flake else None,
        flakearg=settings.flake_host,
        defaultinstall=settings.default_install,
        flatpak=settings.flatpak,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    os.replace(tmp, path)
