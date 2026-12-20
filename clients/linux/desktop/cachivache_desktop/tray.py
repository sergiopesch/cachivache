"""A top bar (tray) icon over D-Bus: StatusNotifierItem plus DBusMenu.

Ubuntu's GNOME ships the AppIndicator extension, which shows these items.
Written against Gio directly so the app needs no AppIndicator typelib (not
installed on Sergio's machine) and no GTK 3.
"""

from __future__ import annotations

import os
from collections.abc import Callable

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

from .menu import Item  # noqa: E402

WATCHER = "org.kde.StatusNotifierWatcher"
ITEM_PATH = "/StatusNotifierItem"
MENU_PATH = "/MenuBar"

SNI_XML = """
<node>
  <interface name="org.kde.StatusNotifierItem">
    <property name="Category" type="s" access="read"/>
    <property name="Id" type="s" access="read"/>
    <property name="Title" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="WindowId" type="i" access="read"/>
    <property name="IconName" type="s" access="read"/>
    <property name="IconThemePath" type="s" access="read"/>
    <property name="IconPixmap" type="a(iiay)" access="read"/>
    <property name="OverlayIconName" type="s" access="read"/>
    <property name="AttentionIconName" type="s" access="read"/>
    <property name="AttentionIconPixmap" type="a(iiay)" access="read"/>
    <property name="AttentionMovieName" type="s" access="read"/>
    <property name="ToolTip" type="(sa(iiay)ss)" access="read"/>
    <property name="ItemIsMenu" type="b" access="read"/>
    <property name="Menu" type="o" access="read"/>
    <method name="ContextMenu"><arg name="x" type="i" direction="in"/><arg name="y" type="i" direction="in"/></method>
    <method name="Activate"><arg name="x" type="i" direction="in"/><arg name="y" type="i" direction="in"/></method>
    <method name="SecondaryActivate"><arg name="x" type="i" direction="in"/><arg name="y" type="i" direction="in"/></method>
    <method name="Scroll"><arg name="delta" type="i" direction="in"/><arg name="orientation" type="s" direction="in"/></method>
    <signal name="NewTitle"/>
    <signal name="NewIcon"/>
    <signal name="NewAttentionIcon"/>
    <signal name="NewOverlayIcon"/>
    <signal name="NewToolTip"/>
    <signal name="NewStatus"><arg name="status" type="s"/></signal>
  </interface>
</node>
"""

MENU_XML = """
<node>
  <interface name="com.canonical.dbusmenu">
    <property name="Version" type="u" access="read"/>
    <property name="TextDirection" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="IconThemePath" type="as" access="read"/>
    <method name="GetLayout">
      <arg type="i" name="parentId" direction="in"/>
      <arg type="i" name="recursionDepth" direction="in"/>
      <arg type="as" name="propertyNames" direction="in"/>
      <arg type="u" name="revision" direction="out"/>
      <arg type="(ia{sv}av)" name="layout" direction="out"/>
    </method>
    <method name="GetGroupProperties">
      <arg type="ai" name="ids" direction="in"/>
      <arg type="as" name="propertyNames" direction="in"/>
      <arg type="a(ia{sv})" name="properties" direction="out"/>
    </method>
    <method name="GetProperty">
      <arg type="i" name="id" direction="in"/>
      <arg type="s" name="name" direction="in"/>
      <arg type="v" name="value" direction="out"/>
    </method>
    <method name="Event">
      <arg type="i" name="id" direction="in"/>
      <arg type="s" name="eventId" direction="in"/>
      <arg type="v" name="data" direction="in"/>
      <arg type="u" name="timestamp" direction="in"/>
    </method>
    <method name="EventGroup">
      <arg type="a(isvu)" name="events" direction="in"/>
      <arg type="ai" name="idErrors" direction="out"/>
    </method>
    <method name="AboutToShow">
      <arg type="i" name="id" direction="in"/>
      <arg type="b" name="needUpdate" direction="out"/>
    </method>
    <method name="AboutToShowGroup">
      <arg type="ai" name="ids" direction="in"/>
      <arg type="ai" name="updatesNeeded" direction="out"/>
      <arg type="ai" name="idErrors" direction="out"/>
    </method>
    <signal name="ItemsPropertiesUpdated">
      <arg type="a(ia{sv})" name="updatedProps"/>
      <arg type="a(ias)" name="removedProps"/>
    </signal>
    <signal name="LayoutUpdated">
      <arg type="u" name="revision"/>
      <arg type="i" name="parent"/>
    </signal>
    <signal name="ItemActivationRequested">
      <arg type="i" name="id"/>
      <arg type="u" name="timestamp"/>
    </signal>
  </interface>
</node>
"""


def item_props(item: Item) -> dict[str, GLib.Variant]:
    if item.separator:
        return {"type": GLib.Variant("s", "separator")}
    props = {
        "label": GLib.Variant("s", item.label.replace("_", "__")),  # no mnemonics
        "enabled": GLib.Variant("b", item.enabled),
        "visible": GLib.Variant("b", True),
    }
    if item.toggle is not None:
        props["toggle-type"] = GLib.Variant("s", "checkmark")
        props["toggle-state"] = GLib.Variant("i", 1 if item.toggle else 0)
    return props


def layout(items: list[Item], revision: int) -> GLib.Variant:
    children = [GLib.Variant("(ia{sv}av)", (i.id, item_props(i), [])) for i in items]
    root = (0, {"children-display": GLib.Variant("s", "submenu")}, children)
    return GLib.Variant("(u(ia{sv}av))", (revision, root))


class Tray:
    """Owns the bus names and objects; `update` pushes a new look."""

    def __init__(
        self,
        app_id: str,
        title: str,
        on_action: Callable[[str], None],
        on_activate: Callable[[], None],
        icon_theme_path: str = "",
    ):
        self.app_id = app_id
        self.title = title
        self.on_action = on_action
        self.on_activate = on_activate
        self.icon_theme_path = icon_theme_path
        self.icon = ""
        self.status = "Active"
        self.tooltip = ("", "")
        self.items: list[Item] = []
        self.revision = 1
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.name = f"org.kde.StatusNotifierItem-{os.getpid()}-1"
        sni = Gio.DBusNodeInfo.new_for_xml(SNI_XML).interfaces[0]
        menu = Gio.DBusNodeInfo.new_for_xml(MENU_XML).interfaces[0]
        self._ids = [
            self.bus.register_object(ITEM_PATH, sni, self._sni_call, self._sni_prop, None),
            self.bus.register_object(MENU_PATH, menu, self._menu_call, self._menu_prop, None),
        ]
        self._own = Gio.bus_own_name_on_connection(self.bus, self.name, Gio.BusNameOwnerFlags.NONE, None, None)
        self._watch = Gio.bus_watch_name_on_connection(
            self.bus, WATCHER, Gio.BusNameWatcherFlags.NONE, self._watcher_up, None
        )
        self.registered = False

    # -- registration ----------------------------------------------------
    def _watcher_up(self, _conn, _name, _owner) -> None:
        self.bus.call(
            WATCHER,
            "/StatusNotifierWatcher",
            WATCHER,
            "RegisterStatusNotifierItem",
            GLib.Variant("(s)", (self.name,)),
            None,
            Gio.DBusCallFlags.NONE,
            5000,
            None,
            self._registered,
        )

    def _registered(self, bus, result) -> None:
        try:
            bus.call_finish(result)
            self.registered = True
        except GLib.Error as e:
            print(f"tray: the top bar did not take the icon ({e.message})", flush=True)

    def close(self) -> None:
        for i in self._ids:
            self.bus.unregister_object(i)
        Gio.bus_unown_name(self._own)
        Gio.bus_unwatch_name(self._watch)

    # -- updates -------------------------------------------------------
    def update(self, icon: str, attention: bool, tooltip_title: str, tooltip_body: str, items: list[Item]) -> None:
        if icon != self.icon:
            self.icon = icon
            # Panels can cache IconName and AttentionIconName separately.
            self._emit(ITEM_PATH, "org.kde.StatusNotifierItem", "NewIcon", None)
            self._emit(ITEM_PATH, "org.kde.StatusNotifierItem", "NewAttentionIcon", None)
        status = "NeedsAttention" if attention else "Active"
        if status != self.status:
            self.status = status
            self._emit(ITEM_PATH, "org.kde.StatusNotifierItem", "NewStatus", GLib.Variant("(s)", (status,)))
        if (tooltip_title, tooltip_body) != self.tooltip:
            self.tooltip = (tooltip_title, tooltip_body)
            self._emit(ITEM_PATH, "org.kde.StatusNotifierItem", "NewToolTip", None)
        if items != self.items:
            self.items = items
            self.revision += 1
            self._emit(MENU_PATH, "com.canonical.dbusmenu", "LayoutUpdated", GLib.Variant("(ui)", (self.revision, 0)))

    def _emit(self, path: str, iface: str, signal: str, params) -> None:
        try:
            self.bus.emit_signal(None, path, iface, signal, params)
        except GLib.Error:
            pass

    # -- StatusNotifierItem -------------------------------------------------
    def _sni_prop(self, _c, _s, _p, _i, prop):
        empty_pix = GLib.Variant("a(iiay)", [])
        values = {
            "Category": GLib.Variant("s", "ApplicationStatus"),
            "Id": GLib.Variant("s", self.app_id),
            "Title": GLib.Variant("s", self.title),
            "Status": GLib.Variant("s", self.status),
            "WindowId": GLib.Variant("i", 0),
            "IconName": GLib.Variant("s", self.icon),
            "IconThemePath": GLib.Variant("s", self.icon_theme_path),
            "IconPixmap": empty_pix,
            "OverlayIconName": GLib.Variant("s", ""),
            "AttentionIconName": GLib.Variant("s", self.icon),
            "AttentionIconPixmap": empty_pix,
            "AttentionMovieName": GLib.Variant("s", ""),
            "ToolTip": GLib.Variant("(sa(iiay)ss)", ("", [], *self.tooltip)),
            "ItemIsMenu": GLib.Variant("b", True),
            "Menu": GLib.Variant("o", MENU_PATH),
        }
        return values.get(prop)

    def _sni_call(self, _c, _s, _p, _i, method, _params, invocation) -> None:
        if method in ("Activate", "SecondaryActivate"):
            GLib.idle_add(self.on_activate)
        invocation.return_value(None)

    # -- DBusMenu ---------------------------------------------------------
    def _menu_prop(self, _c, _s, _p, _i, prop):
        return {
            "Version": GLib.Variant("u", 3),
            "TextDirection": GLib.Variant("s", "ltr"),
            "Status": GLib.Variant("s", "normal"),
            "IconThemePath": GLib.Variant("as", [self.icon_theme_path] if self.icon_theme_path else []),
        }.get(prop)

    def _by_id(self, item_id: int) -> Item | None:
        return next((i for i in self.items if i.id == item_id), None)

    def _menu_call(self, _c, _s, _p, _i, method, params, invocation) -> None:
        if method == "GetLayout":
            invocation.return_value(layout(self.items, self.revision))
        elif method == "GetGroupProperties":
            ids = params.unpack()[0]
            wanted = [i for i in self.items if not ids or i.id in ids]
            if not ids or 0 in ids:
                root = (0, {"children-display": GLib.Variant("s", "submenu")})
            else:
                root = None
            rows = ([root] if root else []) + [(i.id, item_props(i)) for i in wanted]
            invocation.return_value(GLib.Variant("(a(ia{sv}))", (rows,)))
        elif method == "GetProperty":
            item_id, name = params.unpack()
            item = self._by_id(item_id)
            value = item_props(item).get(name) if item else None
            invocation.return_value(GLib.Variant("(v)", (value or GLib.Variant("s", ""),)))
        elif method == "Event":
            item_id, event, _data, _ts = params.unpack()
            invocation.return_value(None)
            self._event(item_id, event)
        elif method == "EventGroup":
            events = params.unpack()[0]
            errors = [e[0] for e in events if self._by_id(e[0]) is None and e[0] != 0]
            invocation.return_value(GLib.Variant("(ai)", (errors,)))
            for item_id, event, _d, _t in events:
                self._event(item_id, event)
        elif method == "AboutToShow":
            invocation.return_value(GLib.Variant("(b)", (False,)))
        elif method == "AboutToShowGroup":
            invocation.return_value(GLib.Variant("(aiai)", ([], [])))
        else:
            invocation.return_dbus_error("org.freedesktop.DBus.Error.UnknownMethod", method)

    def _event(self, item_id: int, event: str) -> None:
        if event != "clicked":
            return
        item = self._by_id(item_id)
        if item and item.action and item.enabled:
            # The bus reply is already sent. Handle page choices in order,
            # before a mask and replay can redirect an idle click to new cards.
            if item.action in ("show_results", "show_status"):
                self.on_action(item.action)
            else:
                GLib.idle_add(lambda: (self.on_action(item.action), False)[1])
