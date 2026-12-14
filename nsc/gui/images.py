"""App icons from the AppStream data, and screenshots downloaded into the cache."""

import hashlib
import logging
import os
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


def set_icon(image: Gtk.Image, icon: str | None, icon_stock: str | None, is_app: bool, size: int) -> None:
    """Shows an app's icon, its themed icon, or a generic one."""
    image.set_pixel_size(size)
    image.remove_css_class("dim-label")
    texture = _icon_texture(icon) if icon else None
    if texture is not None:
        image.set_from_paintable(texture)
        return
    theme = Gtk.IconTheme.get_for_display(image.get_display())
    if icon_stock and theme.has_icon(icon_stock):
        image.set_from_icon_name(icon_stock)
    else:
        image.set_from_icon_name("application-x-executable-symbolic" if is_app else "package-x-generic-symbolic")
        image.add_css_class("dim-label")


def screenshot_path(url: str) -> Path:
    return paths.cache_dir() / "screenshots" / (hashlib.sha256(url.encode()).hexdigest() + ".png")


def load_screenshot(url: str, done: Callable[[Gdk.Texture | None], None]) -> None:
    """Downloads a screenshot once, then calls done(texture) on the main thread (None on failure)."""

    def work():
        path = screenshot_path(url)
        try:
            if not path.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
                tmp = path.with_suffix(f".{os.getpid()}.part")
                with urllib.request.urlopen(request, timeout=30) as response, open(tmp, "wb") as out:
                    while chunk := response.read(1 << 16):
                        out.write(chunk)
                os.replace(tmp, path)
            texture = Gdk.Texture.new_from_filename(str(path))
        except (OSError, GLib.Error) as e:
            log.info("screenshot %s: %s", url, e)
            texture = None
        on_main(done, texture)

    _downloads.submit(work)
