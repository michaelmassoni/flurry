"""What kind of system this is: NixOS or not, and which release."""

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class SystemInfo:
    is_nixos: bool
    nixos_version: str | None  # e.g. "27.05.20261209.a349d4b"
    nixpkgs_revision: str | None

    @property
    def release(self) -> str | None:
        """The release number, e.g. "27.05"."""
        if not self.nixos_version:
            return None
        parts = self.nixos_version.split(".")
        return ".".join(parts[:2]) if len(parts) >= 2 else None


def detect() -> SystemInfo:
    if not Path("/etc/NIXOS").exists():
        return SystemInfo(False, None, None)
    try:
        out = subprocess.run(
            ["nixos-version", "--json"], capture_output=True, text=True, timeout=10, check=True
        ).stdout
        data = json.loads(out)
    except (OSError, subprocess.SubprocessError, ValueError):
        return SystemInfo(True, None, None)
    version = data.get("nixosVersion")
    revision = data.get("nixpkgsRevision")
    return SystemInfo(
        True,
        version if isinstance(version, str) else None,
        revision if isinstance(revision, str) else None,
    )


def candidate_channels(info: SystemInfo) -> list[str]:
    """Channels to take the package list from, best first.

    Unstable systems report the upcoming release (e.g. 27.05), which has no channel yet,
    so nixos-unstable is the fallback.
    """
    if not info.is_nixos:
        return ["nixpkgs-unstable"]
    channels = []
    if info.release:
        channels.append(f"nixos-{info.release}")
    channels.append("nixos-unstable")
    return channels
