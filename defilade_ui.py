"""Desktop controls for the single-player Defilade trainer.

Three views share one window: the full view, the compact view and, for wide screens, the command
center in defilade_command.py."""
import ctypes
from ctypes import wintypes
import math
from pathlib import Path
import sys
import tkinter as tk
from tkinter import messagebox

from defilade_intel import STATES


ART = Path(__file__).with_name("trainer_art")
WIDTH, HEIGHT = 800, 640
BACKGROUND = "#10151e"
PANEL, EDGE, HOVER = "#19212e", "#2d394a", "#222e3e"
FIELD = "#101722"
TEXT, MUTED, DIM = "#f1f4fa", "#afbdd0", "#91a1b8"
ORANGE, GREEN, ERROR = "#ff994d", "#53deb0", "#ff8585"
UI, BOLD, MONO = "Segoe UI", "Segoe UI Semibold", "Consolas"

# Key, card label, description, compact label, compact icon. Order follows Ctrl+F1..F6.
CONTROLS = (
    ("god_soldiers", "God mode", "Revives downed soldiers", "Soldier god mode", "soldiers"),
    ("ammo_soldiers", "Infinite ammo", "Grenades, rockets & smoke", "Infinite soldier ammo", "ammo"),
    ("god_vehicles", "God mode", "Restores HP when off", "Vehicle god mode", "vehicles"),
    ("ammo_vehicles", "Infinite ammo", "Shells, artillery, rockets & MG", "Infinite vehicle ammo", "ammo"),
    ("lock_supply", "", "", "Lock supply", "supply"),
    ("lock_manpower", "", "", "Lock manpower", "manpower"),
)


def sprites(root, filename, names, width, height):
    """Slice a horizontal icon strip or vertical animation into Tk images."""
    sheet = tk.PhotoImage(master=root, file=ART / filename)
    images = {}
    for i, name in enumerate(names):
        x = i * width % sheet.width()
        y = i * width // sheet.width() * height
        image = tk.PhotoImage(master=root, width=width, height=height)
        root.tk.call(image, "copy", sheet, "-from", x, y, x + width, y + height)
        images[name] = image
    return images


def fit_expanded_window(root, width, height):
    """When expanding a compact window in a corner, stay on its current monitor."""
    class MonitorInfo(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("screen", wintypes.RECT),
                    ("work", wintypes.RECT), ("flags", wintypes.DWORD)]

    user = ctypes.windll.user32
    hwnd = user.GetParent(root.winfo_id())
    user.MonitorFromWindow.restype = wintypes.HANDLE
    monitor = user.MonitorFromWindow(hwnd, 2)  # MONITOR_DEFAULTTONEAREST
    info = MonitorInfo(ctypes.sizeof(MonitorInfo))
    rect = wintypes.RECT()
    if not (user.GetMonitorInfoW(wintypes.HANDLE(monitor), ctypes.byref(info))
            and user.GetWindowRect(hwnd, ctypes.byref(rect))):
        return
    right = rect.right + width - root.winfo_width()
    bottom = rect.bottom + height - root.winfo_height()
    x = max(info.work.left, rect.left + min(0, info.work.right - right))
    y = max(info.work.top, rect.top + min(0, info.work.bottom - bottom))
    if (x, y) != (rect.left, rect.top):
        user.SetWindowPos(hwnd, 0, x, y, 0, 0, 0x15)  # keep size, stacking order and focus


def work_area(root):
    """(left, top, right, bottom) of the monitor the window is on, without the taskbar."""
    if sys.platform != "win32":
        return 0, 0, root.winfo_screenwidth(), root.winfo_screenheight()

    class MonitorInfo(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("screen", wintypes.RECT),
                    ("work", wintypes.RECT), ("flags", wintypes.DWORD)]

    user = ctypes.windll.user32
    user.MonitorFromWindow.restype = wintypes.HANDLE
    monitor = user.MonitorFromWindow(user.GetParent(root.winfo_id()), 2)
    info = MonitorInfo(ctypes.sizeof(MonitorInfo))
    if not user.GetMonitorInfoW(wintypes.HANDLE(monitor), ctypes.byref(info)):
        return 0, 0, root.winfo_screenwidth(), root.winfo_screenheight()
    w = info.work
    return w.left, w.top, w.right, w.bottom


def window_frame(root):
    """(side border, title bar height) that Windows adds around the window's content."""
    if sys.platform != "win32":
        return 0, 30
    metric = ctypes.windll.user32.GetSystemMetrics
    edge = metric(7) + metric(92)            # fixed frame + padding: the window isn't resizable
    return edge, metric(4) + edge


class Surface(tk.Canvas):
    def __init__(self, parent, width, height, bg, **options):
        super().__init__(parent, width=width, height=height, bg=bg,
                         borderwidth=0, highlightthickness=0, **options)

    def label(self, x, y, text, size=14, color=TEXT, font=UI, anchor="w", **options):
        return self.create_text(x, y, text=text, font=(font, -size), anchor=anchor,
                                fill=color, **options)

    def box(self, x, y, right, bottom, fill, edge="", radius=6):
        r = radius
        return self.create_polygon(
            x+r, y, right-r, y, right, y, right, y+r, right, bottom-r,
            right, bottom, right-r, bottom, x+r, bottom, x, bottom,
            x, bottom-r, x, y+r, x, y, smooth=True, fill=fill, outline=edge)


class Button(Surface):
    """A focusable, whole-row hit area, also used by the small action buttons."""
    def __init__(self, parent, x, y, width, height, command, bg=PANEL,
                 fill=None, hover=HOVER, edge=""):
        super().__init__(parent, width, height, bg, takefocus=True, cursor="hand2")
        parent.create_window(x, y, window=self, anchor="w")
        self.command = command
        self.back = self.box(1, 1, width-1, height-1, fill or bg, edge)
        self.bind("<Enter>", lambda e: self.itemconfigure(self.back, fill=hover))
        self.bind("<Leave>", lambda e: self.itemconfigure(self.back, fill=fill or bg))
        self.bind("<FocusIn>", lambda e: self.itemconfigure(self.back, outline=ORANGE))
        self.bind("<FocusOut>", lambda e: self.itemconfigure(self.back, outline=edge))
        self.bind("<ButtonRelease-1>", self._release)
        for key in ("<space>", "<Return>", "<KP_Enter>"):
            self.bind(key, lambda e: self.command())

    def _release(self, event):
        if 0 <= event.x < self.winfo_width() and 0 <= event.y < self.winfo_height():
            self.winfo_toplevel().focus_set()
            self.command()


class Switch(Button):
    def __init__(self, parent, x, y, width, command, frames, *, icon=None,
                 title="", detail="", shortcut=None, bg=PANEL):
        super().__init__(parent, x, y, width, 40, command, bg)
        self.frames = frames
        self.state = False
        self.frame = 0
        self.timer = None
        if icon:
            self.create_image(19, 20, image=icon)
            self.label(40, 11 if detail else 20, title, 15 if shortcut else 14, font=BOLD)
            if detail:
                self.label(40, 29, detail, 12, MUTED)
        if shortcut:
            self.box(width-145, 8, width-68, 32, "#151d28", "#354254", 5)
            self.shortcut = self.label(width-106, 20, shortcut, 12, MUTED, MONO, "center")
        self.thumb = self.create_image(width-31, 20, image=frames[0])

    def set(self, enabled):
        """Slide to the new state."""
        if self.state != enabled:
            self.state = enabled
            if self.timer is None:
                self._step()

    def _step(self):
        target = len(self.frames) - 1 if self.state else 0
        self.timer = None
        if self.frame != target:
            self.frame += 1 if self.state else -1
            self.itemconfigure(self.thumb, image=self.frames[self.frame])
            self.timer = self.after(12, self._step)


class TrainerWindow:
    def __init__(self, root, core):
        self.root, self.core = root, core
        self.default_hotkeys = dict(core.hotkeys)
        root.title("Defilade Trainer")
        root.resizable(False, False)
        root.attributes("-topmost", True)
        root.configure(bg=BACKGROUND)
        self.icon = tk.PhotoImage(master=root, file=ART / "icon.png")
        root.iconphoto(True, self.icon)
        self.banner = tk.PhotoImage(master=root, file=ART / "banner.png")
        self.mini_banner = tk.PhotoImage(master=root, file=ART / "mini.png")
        self.icons = sprites(root, "symbols.png",
                             ("soldiers", "vehicles", "resources", "shield", "ammo", "supply",
                              "manpower", "own", "foe", "pin", "info", "power", "waiting",
                              "live", "error", "collapse", "expand"), 24, 24)
        self.frames = sprites(root, "switch.png", range(9), 44, 24)

        height = min(HEIGHT, root.winfo_screenheight() - 96)
        self.view = Surface(root, WIDTH, height, BACKGROUND, scrollregion=(0, 0, WIDTH, HEIGHT))
        self.view.pack()
        self.mini = Surface(root, 400, 408, BACKGROUND)
        self.mode = "full"
        self.desk = None
        self.pinned = True
        self.ready = False
        if height < HEIGHT:
            root.bind("<MouseWheel>", lambda e: self.view.yview_scroll(-e.delta // 120, "units"))
            root.bind("<FocusIn>", self._reveal)

        self.switches = {}
        self.mini_switches = {}
        self.headers = []
        self.counts = {}
        self.entries = {}
        self.readouts = {}
        self.last_status = None
        self.last_count = None
        self.notice_timer = None
        self._header(self.view, self.banner, 35, 91)
        self._unit_panel(20, "soldiers", "Soldiers", 1)
        self._unit_panel(408, "vehicles", "Vehicles", 3)
        self._resources()
        self._footer()
        self._compact_view()
        self.root.bind("<F1>", self._details)
        self.root.bind("<Control-F1>", lambda e: "break")
        if sys.platform == "win32":
            root.bind("<Map>", self._dark_title)
        self._restore()
        self._refresh()

    def _dark_title(self, event):
        # Let Windows keep the native title bar, snapping and minimize controls.
        if event.widget != self.root:
            return
        try:
            hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id())
            # Immersive dark mode and caption color (COLORREF) where supported.
            for attribute, value in ((20, 1), (35, 0x1E1510)):
                ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    hwnd, attribute, ctypes.byref(ctypes.c_int(value)), ctypes.sizeof(ctypes.c_int))
        except (AttributeError, OSError):
            pass

    def _reveal(self, event):
        if self.mode != "full" or event.widget == self.root:
            return
        y = event.widget.winfo_y()
        if y < 0 or y + event.widget.winfo_height() > self.view.winfo_height():
            self.view.yview_moveto((self.view.canvasy(y) - 80) / HEIGHT)

    def _header(self, v, banner, x, y):
        v.create_image(0, 0, anchor="nw", image=banner)
        self._header_status(v, x, y)

    def _header_status(self, v, x, y):
        dot = v.create_image(x, y, image=self.icons["waiting"], tags="status")
        status = v.label(x+16, y, "", 14, TEXT, BOLD, tags="status")
        details = v.create_image(0, y, image=self.icons["info"], tags="status")
        self.headers.append((v, dot, status, details, y))
        v.tag_bind("status", "<Enter>", lambda e: v.configure(cursor="hand2"))
        v.tag_bind("status", "<Leave>", lambda e: v.configure(cursor=""))
        v.tag_bind("status", "<Button-1>", self._details)

    def _details(self, event):
        messagebox.showinfo("Trainer status", self.core.get_status()["text"], parent=self.root)

    def _panel(self, x, y, width, height, name, title):
        v = self.view
        v.box(x, y, x + width, y + height, PANEL, EDGE, 12)
        v.create_image(x+31, y+27, image=self.icons[name])
        v.label(x+54, y+26, title, 18, font=BOLD)

    def _unit_panel(self, x, group, title, first_key):
        v = self.view
        self._panel(x, 132, 372, 160, group, title)
        self.counts[group] = v.label(x+352, 159, "", 13, MUTED, BOLD, "e")
        v.create_line(x+20, 184, x+352, 184, fill=EDGE)
        for i, icon in enumerate(("shield", "ammo")):
            key, name, detail, _, _ = CONTROLS[first_key+i-1]
            self.switches[key] = Switch(
                v, x+11, 211+i*49, 350, lambda k=key: self._toggle(k), self.frames,
                icon=self.icons[icon], title=name, detail=detail, shortcut=f"Ctrl + F{first_key+i}")

    def _resources(self):
        v = self.view
        self._panel(20, 308, 760, 270, "resources", "Resources")
        self.notice = v.label(759, 335, "", 13, GREEN, BOLD, "e")
        for x, title, anchor in ((40, "TEAM", "w"), (184, "RESOURCE", "w"),
                                 (408, "CURRENT", "e"), (440, "NEW VALUE", "w"),
                                 (739, "LOCK", "center")):
            v.label(x, 372, title, 11, DIM, BOLD, anchor)
        v.create_line(40, 388, 760, 388, fill=EDGE)
        v.create_line(40, 479, 760, 479, fill=EDGE)
        for j, (side, title, color) in enumerate((("own", "Your team", "#77cfff"),
                                                ("foe", "Enemy", "#ff858b"))):
            mid = 434 + 91*j
            v.create_image(50, mid, image=self.icons[side])
            self.foe_title = v.label(70, mid, title, 14, color, BOLD)      # the enemy's row comes last
            for i, res in enumerate(("supply", "manpower")):
                y = mid - 21 + i*42
                self._resource_row(y, res, side)
                if side == "own":
                    key = "lock_" + res
                    self.switches[key] = Switch(
                        v, 614, y, 155, lambda k=key: self._toggle(k), self.frames,
                        shortcut=f"Ctrl + F{5+i}")

    def _resource_row(self, y, res, side):
        v = self.view
        pair = res, side
        v.create_image(194, y, image=self.icons[res])
        v.label(214, y, res.title(), 14)
        self.readouts[pair] = v.label(408, y, "—", 15, TEXT, MONO, "e")
        border = v.box(440, y-16, 540, y+16, FIELD, "#39475b")
        entry = tk.Entry(v, bg=FIELD, fg=TEXT, font=(MONO, -15), justify="right",
                         relief="flat", bd=0, highlightthickness=0, insertbackground=TEXT,
                         selectbackground="#79462c", selectforeground="white")
        entry.insert(0, f"{self.core.lock_val[res]:g}" if side == "own" else "0")
        v.create_window(490, y, window=entry, width=80, height=24)
        self.entries[pair] = entry
        entry.bind("<FocusIn>", lambda e: v.itemconfigure(border, outline=ORANGE))
        entry.bind("<FocusOut>", lambda e: v.itemconfigure(border, outline="#39475b"))
        entry.bind("<Return>", lambda e: self._apply(pair))
        entry.bind("<KP_Enter>", lambda e: self._apply(pair))
        v.tag_bind(border, "<Button-1>", lambda e: entry.focus_set())
        button = Button(v, 548, y, 58, 34, lambda: self._apply(pair),
                        fill="#3e3029", hover="#5b3e29", edge="#795035")
        button.label(29, 17, "Set", 14, "#ffab68", BOLD, "center")

    def _footer(self):
        v = self.view
        self.meter = [v.create_polygon(x, 616, x+5, 602, x+10, 602, x+5, 616, fill=EDGE, outline="")
                      for x in range(24, 78, 9)]
        self.enabled = v.label(94, 609, "", 14, MUTED, BOLD)
        v.create_line(210, 600, 210, 618, fill=EDGE)
        self._action(v, 222, 609, "power", "Disable all", self._disable_all)
        self._action(v, 336, 609, "expand", "Command", lambda: self.show("command"))
        self._action(v, 452, 609, "collapse", "Compact", lambda: self.show("compact"))
        v.create_line(568, 600, 568, 618, fill=EDGE)
        self.pin = Switch(v, 574, 609, 195, self._pin, self.frames, bg=BACKGROUND,
                          icon=self.icons["pin"], title="Always on top")
        self.pin.set(True)

    def _action(self, v, x, y, icon, title, command):
        button = Button(v, x, y, 116, 36, command, bg=BACKGROUND)
        button.create_image(17, 18, image=self.icons[icon])
        button.label(35, 18, title, 14, MUTED, BOLD)

    def _compact_view(self):
        v = self.mini
        self._header(v, self.mini_banner, 22, 78)
        v.box(10, 102, 390, 358, PANEL, EDGE, 12)
        for i, (key, _, _, name, icon) in enumerate(CONTROLS):
            self.mini_switches[key] = Switch(
                v, 16, 125+42*i, 368, lambda k=key: self._toggle(k), self.frames,
                icon=self.icons[icon], title=name, shortcut=f"Ctrl + F{i+1}")
        self._action(v, 6, 383, "power", "Disable all", self._disable_all)
        self._action(v, 282, 383, "expand", "Full view", lambda: self.show("full"))

    # ---- views
    def show(self, mode):
        """Switch between "full", "compact" and "command"."""
        if mode == self.mode:
            return
        self.root.focus_set()
        before, self.mode = self.mode, mode
        if before == "command":
            self.desk.disarm()               # nothing may stay armed out of sight
        {"full": self.view, "compact": self.mini, "command": self.desk}[before].pack_forget()
        if mode == "command":
            self._dock()
        else:
            self.root.attributes("-alpha", 1.0)
            other = self.view if mode == "full" else self.mini
            width, height = other.winfo_reqwidth(), other.winfo_reqheight()
            if before == "command":          # leave the side of the screen without jumping across it
                area = work_area(self.root)
                x = area[0] + 8 if self.side == "left" else area[2] - width - 24
                self.root.geometry(f"{width}x{height}+{x}+{area[1] + 40}")
            else:
                if mode == "full" and sys.platform == "win32":
                    fit_expanded_window(self.root, width, height)
                self.root.geometry(f"{width}x{height}")
            other.pack()
        self.last_status = None
        self.save()

    def _dock(self):
        """Fill one side of the screen with the command center."""
        from defilade_command import CommandCenter
        left, top, right, bottom = work_area(self.root)
        edge, title = window_frame(self.root)
        room = right - left - 2 * edge
        self.columns = max(3, min(self.columns, (room - 22) // 386)) if room > 3 * 386 else max(2, room // 386)
        width = min(CommandCenter.width_for(self.columns), room)
        height = bottom - top - title - edge
        if self.desk is None:
            self.desk = CommandCenter(self, width, height, self.columns)
            self._apply_settings(self.desk)
        else:
            self.desk.arrange(width, height, self.columns)
        # Windows 11 windows have an invisible border; let it hang over the screen edge
        x = left - edge if self.side == "left" else right - width - edge
        self.root.geometry(f"{width}x{height}+{x}+{top}")
        self.desk.pack()
        self.root.attributes("-alpha", self.opacity / 100)
        self.desk.refresh()

    def set_columns(self, n):
        self.columns = n
        self._dock()
        self.save()

    def set_opacity(self, percent):
        """How solid the window is. Only the command view covers enough of the game to need it."""
        self.opacity = percent
        self.root.attributes("-alpha", percent / 100 if self.mode == "command" else 1.0)
        self.save()

    def set_side(self, side):
        self.side = side
        self._dock()
        self.save()

    def set_lock_value(self, res, value):
        """The command center's lock value; the full view's box shows the same number."""
        self.core.lock_val[res] = value
        entry = self.entries[res, "own"]
        entry.delete(0, "end")
        entry.insert(0, f"{value:g}")

    def toggle(self, key):
        """Flip any switch, from any view."""
        if key in self.switches:
            self._toggle(key)
        else:
            self.core.flags[key] = not self.core.flags[key]

    def hotkeys_changed(self):
        """Show new key combinations on the switches of all views."""
        from defilade_command import key_text
        desk = [s for c in self.desk.cards for s in getattr(c, "switches", {}).items()] if self.desk else []
        for key, switch in [*self.switches.items(), *self.mini_switches.items(), *desk]:
            if hasattr(switch, "shortcut"):
                text = key_text(self.core.hotkeys.get(key))
                switch.itemconfigure(switch.shortcut, text=text if len(text) < 11 else text.replace(" ", ""))

    # ---- remembered between runs
    def _restore(self):
        from defilade_command import load_settings
        data = self.settings = load_settings()
        area = work_area(self.root)
        wide = area[2] - area[0]
        self.side = data.get("side") if data.get("side") in ("left", "right") else "right"
        columns = data.get("columns")
        self.columns = columns if isinstance(columns, int) and 3 <= columns <= 7 else 6 if wide >= 5000 else \
            4 if wide >= 3400 else 3
        for key, combo in (data.get("hotkeys") or {}).items():
            try:
                if combo is None:
                    self.core.hotkeys.pop(key, None)
                else:
                    self.core.hotkeys[key] = (tuple(bool(x) for x in combo[0]), int(combo[1]))
            except (TypeError, ValueError, IndexError):
                pass
        self.opacity = data.get("opacity") if data.get("opacity") in (100, 85, 70, 50) else 100
        self.core.alert_sound = data.get("alert_sound") is not False
        self.core.alert_pause = data.get("alert_pause") is True
        if data.get("pinned") is False:
            self._pin()
        mode = data.get("view", "command" if wide >= 3400 else "full")
        self.ready = True
        if mode in ("compact", "command"):
            self.show(mode)
        self.hotkeys_changed()

    def _apply_settings(self, desk):
        data = self.settings
        for i, p in enumerate((data.get("presets") or [])[:3]):
            if isinstance(p, dict) and "flags" in p and "tune" in p:
                desk.presets[i] = p
        for key, on in (data.get("layers") or {}).items():
            if key in desk.map.layers:
                desk.map.layers[key] = bool(on)
        desk.cards[0].sync()
        self.core.want_heat = desk.map.layers["heat"]

    def save(self):
        if not self.ready:
            return
        from defilade_command import save_settings
        data = self.settings
        data.update(view=self.mode, side=self.side, columns=self.columns, pinned=self.pinned,
                    opacity=self.opacity, alert_sound=self.core.alert_sound, alert_pause=self.core.alert_pause)
        defaults = self.default_hotkeys
        data["hotkeys"] = {k: self.core.hotkeys.get(k) for k in {*defaults, *self.core.hotkeys}
                           if self.core.hotkeys.get(k) != defaults.get(k)}
        if self.desk:
            data["presets"], data["layers"] = self.desk.presets, self.desk.map.layers
        save_settings(data)

    def _pin(self):
        self.pinned = not self.pinned
        self.root.attributes("-topmost", self.pinned)
        self.pin.set(self.pinned)
        self.save()

    def _notify(self, text, color=GREEN):
        if self.notice_timer is not None:
            self.root.after_cancel(self.notice_timer)
        self.view.itemconfigure(self.notice, text=text, fill=color)
        self.notice_timer = self.root.after(3000, lambda: self.view.itemconfigure(self.notice, text=""))

    def _value(self, pair):
        entry = self.entries[pair]
        try:
            value = float(entry.get())
            if math.isfinite(value):
                return value
        except ValueError:
            pass
        self.core.toast(f"Enter a valid number for {pair[0]}.", "error")
        if self.mode != "command":
            self.show("full")
        self._notify("Enter a valid number for " + pair[0] + ".", ERROR)
        entry.focus_set()
        entry.selection_range(0, "end")
        return None

    def _apply(self, pair):
        value = self._value(pair)
        if value is None:
            return
        res, side = pair
        if side == "own":
            self.core.lock_val[res] = value
        if not self.core.get_status()["battle"]:
            if side == "own" and self.core.flags["lock_" + res]:
                self._notify(f"{res.title()} lock updated for the next battle.")
            else:
                self._notify("Start a battle to set resources.", ORANGE)
            return
        self.core.pending.put((res, side, value))
        team = "Your" if side == "own" else "Enemy"
        self._notify(f"{team} {res} update queued.")

    def _toggle(self, key):
        enabled = not self.core.flags[key]
        self._set_switch(key, enabled)
        self._meter()

    def _set_switch(self, key, enabled):
        if enabled and key.startswith("lock_"):
            res = key[5:]
            value = self._value((res, "own"))
            if value is None:
                enabled = False
            else:
                self.core.lock_val[res] = value
        self.core.flags[key] = enabled
        self.switches[key].set(enabled)
        self.mini_switches[key].set(enabled)

    def _disable_all(self):
        for key in self.core.flags:
            self.core.flags[key] = False
        for key in self.core.tune:
            self.core.tune[key] = 1.0
        for key in self.switches:
            self._set_switch(key, False)
        self._meter()

    def _meter(self):
        count = sum(self.core.flags.values())
        if count == self.last_count:
            return
        self.last_count = count
        for i, bar in enumerate(self.meter):
            self.view.itemconfigure(bar, fill=ORANGE if i < count else "#3b495e")
        self.view.itemconfigure(self.enabled, text=f"{count} of {len(self.core.flags)} on",
                                fill=ORANGE if count else MUTED)

    def _status(self, status):
        text = status["text"].split("\n")[0].rstrip(".")
        indicator = "waiting"
        state = status["state"]
        if state in STATES:
            text, indicator = STATES[state]
        if state in ("live", "paused"):
            text += f"   /   Team {status['team']}" if "team" in status else ""
        elif state == "error":
            text += "   /   View details"
        for v, dot, label, details, y in self.headers:
            v.itemconfigure(dot, image=self.icons[indicator])
            v.itemconfigure(label, text=text)
            v.coords(details, v.bbox(label)[2]+17, y)
        for group, label in self.counts.items():
            self.view.itemconfigure(label, text=f"{status[group]} alive" if status["battle"] else "")
        for (res, side), label in self.readouts.items():
            value = status.get(f"{res}_{side}")
            values = [v for v in (value if isinstance(value, list) else [value]) if v is not None]
            amount = " / ".join(f"{v:,.0f}" for v in values) or "—"
            if len(amount) > 14:
                amount = "/".join(f"{v:,.0f}" if v < 1e5 else f"{v:.2g}" for v in values)
            self.view.itemconfigure(label, text=amount)
        self.view.itemconfigure(self.foe_title, text="Enemies" if len(self.core.rivals()) > 1 else "Enemy")

    def _refresh(self):
        self.root.after(150, self._refresh)      # first, so one bad frame can't end the updates
        status = self.core.get_status()
        if status != self.last_status:
            self._status(status)
            self.last_status = status
        # Global hotkeys can change a flag while the window is in the background.
        for key, switch in self.switches.items():
            if switch.state != self.core.flags[key]:
                self._set_switch(key, self.core.flags[key])
        self._meter()
        if self.mode == "command":
            self.desk.refresh()

    def close(self):
        self.save()
        self.core.stop.set()
        self.core.join(timeout=3)
        self.root.destroy()
