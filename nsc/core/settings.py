"""The user's settings. Read from the old app's file (~/.config/nix-data/config.json) so they carry over."""

import json
import os
from dataclasses import dataclass
from pathlib import Path


def _config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"))


def settings_path() -> Path:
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


def load(path: Path | None = None) -> Settings:
    path = path or settings_path()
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
