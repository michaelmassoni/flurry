"""Widgets used on several pages."""

from typing import Callable

from gi.repository import Adw, Gio, GObject, Gtk, Pango

from ..core.index.query import Summary
from .images import set_summary_icon


class SummaryItem(GObject.Object):
    def __init__(self, summary: Summary):
        super().__init__()
        self.summary = summary


class SummaryRow(Gtk.Box):
    """A search result or category entry: icon, name, summary and attribute."""

    def __init__(self):
        super().__init__(spacing=14, margin_top=8, margin_bottom=8, margin_start=6, margin_end=6)
        self.icon = Gtk.Image(valign=Gtk.Align.CENTER)
        self.append(self.icon)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, valign=Gtk.Align.CENTER, hexpand=True)
        self.name = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END, css_classes=["heading"])
        self.summary = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END, css_classes=["dim-label"])
        self.attr = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.MIDDLE, css_classes=["caption", "dim-label", "monospace"])
        for label in (self.name, self.summary, self.attr):
            text.append(label)
        self.append(text)

    def bind(self, s: Summary) -> None:
        set_summary_icon(self.icon, s, 48)
        self.name.set_label(s.name)
        self.summary.set_label(s.summary or "")
        self.summary.set_visible(bool(s.summary))
        if s.source == "flathub":
            self.attr.set_label("Flathub")
            self.attr.remove_css_class("monospace")
            self.attr.set_visible(True)
        else:
            self.attr.set_label(s.attr)
            self.attr.add_css_class("monospace")
            self.attr.set_visible(s.attr != s.name)


def summary_list(on_activate: Callable[[Summary], None]) -> tuple[Gtk.ScrolledWindow, Gio.ListStore, Gtk.ListView]:
    """A scrolling, clamped list of packages. Rows are created only for what's on screen."""
    store = Gio.ListStore(item_type=SummaryItem)
    factory = Gtk.SignalListItemFactory()
    factory.connect("setup", lambda _f, item: item.set_child(SummaryRow()))
    factory.connect("bind", lambda _f, item: item.get_child().bind(item.get_item().summary))
    view = Gtk.ListView(model=Gtk.NoSelection(model=store), factory=factory, single_click_activate=True,
                        css_classes=["navigation-sidebar", "summary-list"])
    view.connect("activate", lambda _v, pos: on_activate(store.get_item(pos).summary))
    clamp = Adw.ClampScrollable(maximum_size=900, child=view)
    scrolled = Gtk.ScrolledWindow(child=clamp, vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
    return scrolled, store, view


def fill(store: Gio.ListStore, summaries: list[Summary]) -> None:
    store.splice(0, store.get_n_items(), [SummaryItem(s) for s in summaries])


class AppTile(Gtk.Button):
    """A recommended app on the Explore page."""

    def __init__(self, s: Summary, on_activate: Callable[[Summary], None]):
        super().__init__(css_classes=["card", "app-tile"])
        box = Gtk.Box(spacing=14, margin_top=14, margin_bottom=14, margin_start=14, margin_end=14)
        icon = Gtk.Image(valign=Gtk.Align.CENTER)
        set_summary_icon(icon, s, 64)
        box.append(icon)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, valign=Gtk.Align.CENTER, hexpand=True)
        text.append(Gtk.Label(label=s.name, xalign=0, ellipsize=Pango.EllipsizeMode.END, css_classes=["heading"]))
        summary = Gtk.Label(label=s.summary or "", xalign=0, wrap=True, lines=2, ellipsize=Pango.EllipsizeMode.END,
                            wrap_mode=Pango.WrapMode.WORD_CHAR, css_classes=["dim-label", "caption"])
        summary.set_max_width_chars(1)  # take the tile's width instead of asking for the summary's
        text.append(summary)
        box.append(text)
        self.set_child(box)
        self.set_tooltip_text(s.summary)
        self.connect("clicked", lambda _b: on_activate(s))
