"""The GTK interface. Everything slow (index queries, Nix, downloads) runs off the main thread."""

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
