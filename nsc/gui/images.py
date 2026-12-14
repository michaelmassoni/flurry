"""App icons from the AppStream data, and screenshots downloaded into the cache."""

import hashlib
import logging
import os
import threading
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable

from gi.repository import Gdk, GLib, Gtk

from ..core import paths
from .worker import on_main

log = logging.getLogger(__name__)

_icons: dict[str, Gdk.Texture | None] = {}
_downloads = ThreadPoolExecutor(max_workers=4, thread_name_prefix="nsc-download")
USER_AGENT = "nix-software-center"


def _icon_texture(relative: str) -> Gdk.Texture | None:
    if relative not in _icons:
        base = paths.appstream_dir()
        texture = None
        if base is not None:
            try:
                texture = Gdk.Texture.new_from_filename(str(base / relative))
            except GLib.Error as e:
                log.debug("icon %s: %s", relative, e.message)
        _icons[relative] = texture
    return _icons[relative]


_remote: dict[str, Gdk.Texture | None] = {}
_remote_waiting: dict[str, list[Gtk.Image]] = {}


def _generic(image: Gtk.Image, is_app: bool) -> None:
    image.set_from_icon_name("application-x-executable-symbolic" if is_app else "package-x-generic-symbolic")
    image.add_css_class("dim-label")


def set_icon(image: Gtk.Image, icon: str | None, icon_stock: str | None, is_app: bool, size: int,
             icon_url: str | None = None, key: str | None = None) -> None:
    """Shows an app's icon: from the AppStream data, the icon theme, or (for Flathub apps) a URL,
    downloaded once into the cache under `key`. Falls back to a generic icon."""
    image.set_pixel_size(size)
    image.remove_css_class("dim-label")
    image.nsc_icon = key or icon or icon_stock  # what this image should show, as rows are reused
    texture = _icon_texture(icon) if icon else None
    if texture is not None:
        image.set_from_paintable(texture)
        return
    theme = Gtk.IconTheme.get_for_display(image.get_display())
    if icon_stock and theme.has_icon(icon_stock):
        image.set_from_icon_name(icon_stock)
        return
    if icon_url and key:
        if _remote.get(key) is not None:
            image.set_from_paintable(_remote[key])
            return
        _generic(image, is_app)
        if key not in _remote:
            _fetch_icon(icon_url, key)
        _remote_waiting.setdefault(key, []).append(image)
        return
    _generic(image, is_app)


def _fetch_icon(url: str, key: str) -> None:
    _remote[key] = None

    def work():
        path = paths.cache_dir() / "flathub-icons" / f"{key}.png"
        texture = None
        try:
            if not path.exists():
                _download(url, path)
            texture = Gdk.Texture.new_from_filename(str(path))
        except (OSError, GLib.Error) as e:
            log.info("icon %s: %s", url, e)
        on_main(_icon_fetched, key, texture)

    _downloads.submit(work)


def _icon_fetched(key: str, texture: Gdk.Texture | None) -> None:
    _remote[key] = texture
    for image in _remote_waiting.pop(key, []):
        if texture is not None and getattr(image, "nsc_icon", None) == key:
            image.remove_css_class("dim-label")
            image.set_from_paintable(texture)


def set_summary_icon(image: Gtk.Image, s, size: int) -> None:
    """set_icon for a Summary."""
    key = s.attr.removeprefix("flathub:") if s.source == "flathub" else s.icon_key
    set_icon(image, s.icon, s.icon_stock, s.is_app, size, s.icon_url, key)


def _download(url: str, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    tmp = path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.part")
    try:
        with urllib.request.urlopen(request, timeout=30) as response, open(tmp, "wb") as out:
            while chunk := response.read(1 << 16):
                out.write(chunk)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def screenshot_path(url: str) -> Path:
    return paths.cache_dir() / "screenshots" / (hashlib.sha256(url.encode()).hexdigest() + ".png")


def load_screenshot(url: str, done: Callable[[Gdk.Texture | None], None]) -> None:
    """Downloads a screenshot once, then calls done(texture) on the main thread (None on failure)."""

    def work():
        path = screenshot_path(url)
        try:
            if not path.exists():
                _download(url, path)
            texture = Gdk.Texture.new_from_filename(str(path))
        except (OSError, GLib.Error) as e:
            log.info("screenshot %s: %s", url, e)
            texture = None
        on_main(done, texture)

    _downloads.submit(work)
