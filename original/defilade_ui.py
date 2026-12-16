"""Desktop controls for the single-player Defilade trainer."""
import ctypes
from ctypes import wintypes
import math
from pathlib import Path
import sys
import tkinter as tk
from tkinter import messagebox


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
    ("ammo_vehicles", "Infinite ammo", "All shells, ATGMs & MG belt", "Infinite vehicle ammo", "ammo"),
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
            self.label(width-106, 20, shortcut, 12, MUTED, MONO, "center")
        self.thumb = self.create_image(width-31, 20, image=frames[0])

    def set(self, enabled):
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
        self.compact = False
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
        self._refresh()
        if sys.platform == "win32":
            root.bind("<Map>", self._dark_title)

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
        if self.compact or event.widget == self.root:
            return
        y = event.widget.winfo_y()
        if y < 0 or y + event.widget.winfo_height() > self.view.winfo_height():
            self.view.yview_moveto((self.view.canvasy(y) - 80) / HEIGHT)

    def _header(self, v, banner, x, y):
        v.create_image(0, 0, anchor="nw", image=banner)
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
            v.label(70, mid, title, 14, color, BOLD)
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
        self._action(v, 448, 609, "collapse", "Compact", self._change_view)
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
        self._action(v, 282, 383, "expand", "Full view", self._change_view)

    def _change_view(self):
        self.root.focus_set()
        current, other = (self.mini, self.view) if self.compact else (self.view, self.mini)
        width, height = other.winfo_reqwidth(), other.winfo_reqheight()
        if self.compact and sys.platform == "win32":
            fit_expanded_window(self.root, width, height)
        current.pack_forget()
        other.pack()
        self.root.geometry(f"{width}x{height}")
        self.compact = not self.compact

    def _pin(self):
        self.root.attributes("-topmost", not self.pin.state)
        self.pin.set(not self.pin.state)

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
        if self.compact:
            self._change_view()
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
        self.view.itemconfigure(self.enabled, text=f"{count} of 6 enabled",
                                fill=ORANGE if count else MUTED)

    def _status(self, status):
        text = status["text"].split("\n")[0].rstrip(".")
        indicator = "waiting"
        if status["battle"]:
            text = f"Battle active   /   Team {status['team']}"
            indicator = "live"
        elif text.startswith("Attached to a mirror"):
            text = "Read only   /   No local match server"
        elif text.startswith("No battle"):
            text = "Connected   /   Waiting for battle"
        elif text.startswith("Match ended"):
            text = "Match ended   /   Waiting for game"
        elif text.startswith("Reading Defilade"):
            text = "Connecting to Defilade"
        elif text.startswith(("Attach failed", "Error", "Couldn't")):
            text = "Trainer error   /   View details"
            indicator = "error"
        elif len(text) > 44:
            text = text[:41] + "…"
        for v, dot, label, details, y in self.headers:
            v.itemconfigure(dot, image=self.icons[indicator])
            v.itemconfigure(label, text=text)
            v.coords(details, v.bbox(label)[2]+17, y)
        for group, label in self.counts.items():
            self.view.itemconfigure(label, text=f"{status[group]} alive" if status["battle"] else "")
        for (res, side), label in self.readouts.items():
            value = status.get(f"{res}_{side}")
            amount = "—" if value is None else f"{value:,.0f}"
            if len(amount) > 10:
                amount = f"{value:.3g}"
            self.view.itemconfigure(label, text=amount)

    def _refresh(self):
        status = self.core.get_status()
        if status != self.last_status:
            self._status(status)
            self.last_status = status
        # Global hotkeys can change a flag while the window is in the background.
        for key, switch in self.switches.items():
            if switch.state != self.core.flags[key]:
                self._set_switch(key, self.core.flags[key])
        self._meter()
        self.root.after(150, self._refresh)

    def close(self):
        self.core.stop.set()
        self.core.join(timeout=3)
        self.root.destroy()
