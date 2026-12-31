"""The command center: a wide view for the side of an ultrawide screen.

One header, one scrolling body of cards in columns, one footer. Each card is a small class with a
`build` that draws it once and a `refresh` that runs a few times a second and touches only what
changed."""
import csv
import json
import os
import queue
import sys
import time
import tkinter as tk
from pathlib import Path

import defilade_intel as intel
from defilade_actions import BOTS, GRAPHICS, LANES, LAYOUTS, MAX_SPAWN, SPAWN_TABS, TEMPLATES
from defilade_map import ALLY, INKS, LAYERS, MARKS, NEUTRAL, MapView, describe, side_colour, unit_colour
from defilade_plans import SIZE
from defilade_ui import (BACKGROUND, BOLD, DIM, EDGE, ERROR, FIELD, GREEN, HOVER, MONO, MUTED, ORANGE,
                         PANEL, TEXT, UI, Surface, Switch)

# Beside the program. In the exe, __file__ is in a folder that Windows throws away on exit.
HOME = Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parent
SETTINGS = HOME / "trainer_settings.json"
REPORTS = HOME / "battle_reports"
CARD, GAP, HEADER, FOOTER = 372, 14, 116, 52
MOST_SIDES = 3                    # columns in a card; in a six-way battle they follow the aim
MOST_PLAYERS = 6
ON = ("#3e3029", "#795035", "#ffab68")          # fill, edge, text of a chosen or warm button
OFF = ("#151d28", "#354254", MUTED)
RED = ("#3a2329", "#7a3d45", "#ff9d9d")
TONES = {"ok": GREEN, "warn": ORANGE, "error": ERROR, "own": INKS[0], "foe": INKS[1], "foe2": INKS[2], "foe3": INKS[3], "foe4": INKS[4],
         "foe5": INKS[5],
         "info": TEXT,
         "ai": "#c9b3ff", "alert": ERROR}

SWITCHES = {
    "god_soldiers": ("God mode", "Revives downed soldiers", "shield"),
    "ammo_soldiers": ("Infinite ammo", "Grenades, rockets & smoke", "ammo"),
    "steady": ("Steady nerves", "No suppression, no limping", "soldiers"),
    "no_jam": ("No weapon jams", "Clears stoppages at once", "ammo"),
    "god_vehicles": ("God mode", "Restores HP when off", "shield"),
    "ammo_vehicles": ("Infinite ammo", "Shells, artillery, rockets & MG", "ammo"),
    "no_breakdown": ("No breakdowns", "Mends tracks, never out of fuel", "vehicles"),
    "fast_guns": ("Instant reload", "Main guns and machine guns", "ammo"),
    "auto_service": ("Field workshop", "Heal, repair, rearm every 10 s", "shield"),
    "lock_supply": ("Lock supply", "Holds the value set below", "supply"),
    "lock_manpower": ("Lock manpower", "Holds the value set below", "manpower"),
    "god_bases": ("Invincible bases", "Full HP and ammo, no capture", "shield"),
    "fast_build": ("Instant building", "Whatever you place is built at once", "resources"),
    "fast_train": ("Instant training", "Units leave at once", "manpower"),
    "free_strikes": ("Endless air support", "One of each strike, always", "ammo"),
    "hold_flags": ("Hold every flag", "Captured flags turn back", "own"),
    "lock_tickets": ("Tickets never drop", "Held at the starting count", "own"),
    "free_drones": ("Unlimited drones", "Fly it yourself: stock and battery last", "ammo"),
    "drone_view": ("Drone range and clear view", "No range limit, jamming, noise or haze", "live"),
    "drain_supply": ("No enemy supply", "Held at zero", "supply"),
    "drain_manpower": ("No enemy manpower", "Held at zero", "manpower"),
    "foe_dry": ("Enemy out of ammo", "Rifles, rockets and shells", "ammo"),
    "foe_pinned": ("Enemy pinned down", "Fully suppressed", "foe"),
    "foe_fragile": ("One-hit kills", "Enemies stay at 1 HP", "foe"),
    "no_fog": ("Reveal the map", "Shows every unit in the game", "live"),
}
TUNE_NAMES = {"run": "Soldier speed", "drive": "Vehicle speed", "damage": "Weapon damage", "rate": "Rate of fire",
              "reload": "Reload speed", "aim": "Accuracy", "sight": "Sight range"}
TUNE_STEPS = (0.1, 0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 2.0, 3.0, 5.0, 10.0)
COMMAND_NAMES = {"service": "Heal, repair, rearm", "pause": "Pause / resume", "slower": "Slow the game down",
                 "faster": "Speed the game up", "kill_men": "Kill enemy soldiers",
                 "kill_hulls": "Wreck enemy vehicles", "win": "Win the battle",
                 "spawn_here": "Spawn last item at the camera"}
KEY_NAMES = {0x20: "Space", 0x21: "PgUp", 0x22: "PgDn", 0x23: "End", 0x24: "Home", 0x2D: "Ins", 0x2E: "Del",
             0x25: "Left", 0x26: "Up", 0x27: "Right", 0x28: "Down", 0xBD: "-", 0xBB: "=", 0xBC: ",", 0xBE: "."}


def key_text(hotkey):
    if not hotkey:
        return "none"
    mods, vk = hotkey
    key = KEY_NAMES.get(vk) or (f"F{vk - 0x6F}" if 0x70 <= vk <= 0x87 else
                                f"Num {vk - 0x60}" if 0x60 <= vk <= 0x69 else chr(vk) if 0x30 <= vk <= 0x5A
                                else f"#{vk}")
    return " + ".join([n for n, on in zip(("Ctrl", "Alt", "Shift"), mods) if on] + [key])


def clock(seconds):
    s = int(max(0, seconds or 0))
    return f"{s // 3600}:{s // 60 % 60:02}:{s % 60:02}" if s >= 3600 else f"{s // 60}:{s % 60:02}"


def short(value):
    if value is None:
        return "—"
    return f"{value:,.0f}" if abs(value) < 1e6 else f"{value:.3g}"


def clip(text, n):
    return text if len(text) <= n else text[:n - 1].rstrip() + "…"


# ============================================================================ building blocks
class Chip:
    """A small text button drawn inside a card. `confirm` makes it ask for a second click."""
    serial = 0

    def __init__(self, card, x, y, width, text, command, height=28, confirm=False, style=OFF):
        Chip.serial += 1
        self.card, self.text, self.command, self.confirm, self.style = card, text, command, confirm, style
        self.tag, self.armed, self.on, self.over = f"chip{Chip.serial}", 0.0, False, False
        self.visible = True
        self.back = card.box(x, y, x + width, y + height, style[0], style[1], 5)
        self.words = card.label(x + width / 2, y + height / 2, text, 13, style[2], BOLD, "center")
        for item in (self.back, self.words):
            card.addtag_withtag(self.tag, item)
        card.tag_bind(self.tag, "<Enter>", lambda e: self._hover(True))
        card.tag_bind(self.tag, "<Leave>", lambda e: self._hover(False))
        card.tag_bind(self.tag, "<ButtonRelease-1>", self._click)

    def _hover(self, over):
        self.over = over
        self.card.configure(cursor="hand2" if over else "")
        self.paint()

    def _click(self, event):
        if self.confirm and time.monotonic() > self.armed:
            self.armed = time.monotonic() + 3.0
            self.paint()
            self.card.after(3100, self.paint)
            return
        self.armed = 0.0
        self.command()
        self.paint()

    def set(self, on=None, text=None):
        if on is not None and on != self.on or text is not None and text != self.text:
            self.on = self.on if on is None else on
            self.text = self.text if text is None else text
            self.paint()

    def show(self, visible):
        if visible != self.visible:
            self.visible = visible
            for item in (self.back, self.words):
                self.card.itemconfigure(item, state="normal" if visible else "hidden")

    def paint(self):
        asking = time.monotonic() < self.armed
        fill, edge, ink = RED if asking else ON if self.on else self.style
        if self.over and not asking and not self.on:
            fill = HOVER if self.style is OFF else "#5b3e29"
        self.card.itemconfigure(self.back, fill=fill, outline=edge)
        self.card.itemconfigure(self.words, fill=ink, text="Click to confirm" if asking else self.text)


class Card(Surface):
    ICON, TITLE, HEIGHT, SPAN = "info", "", 200, 1

    def __init__(self, desk):
        self.desk, self.core = desk, desk.core
        self.width = CARD * self.SPAN + GAP * (self.SPAN - 1)
        super().__init__(desk.body, self.width, self.HEIGHT, BACKGROUND)
        self.shown = {}
        self.box(0, 0, self.width - 1, self.HEIGHT - 1, PANEL, EDGE, 12)
        self.create_image(27, 26, image=desk.icons[self.ICON])
        self.label(48, 25, self.TITLE, 17, font=BOLD)
        self.note = self.label(self.width - 18, 26, "", 13, MUTED, BOLD, "e")
        self.create_line(18, 48, self.width - 18, 48, fill=EDGE)
        self.build()

    def build(self):
        pass

    def refresh(self, snap):
        pass

    def put(self, item, **options):
        """itemconfigure, but only when something differs from last time."""
        if self.shown.get(item) != options:
            self.shown[item] = options
            self.itemconfigure(item, **options)

    def chip(self, x, y, width, text, command, **options):
        return Chip(self, x, y, width, text, command, **options)

    def row(self, y, height, texts, commands, **options):
        """Chips of equal width across the card."""
        width = (self.width - 36 - 8 * (len(texts) - 1)) / len(texts)
        return [self.chip(18 + i * (width + 8), y, width, t, c, height=height, **options)
                for i, (t, c) in enumerate(zip(texts, commands))]

    def lines(self, y, count, step, size=13, width=None):
        return [self.label(18, y + i * step, "", size, MUTED, width=0) for i in range(count)]


class ListCard(Card):
    """A card with a scrolling list. Subclasses return rows of ((x, text, colour, anchor), ...)."""
    TOP, ROWS, STEP = 92, 12, 22

    def build_list(self):
        self.offset, self.rows, self.cells = 0, [], []
        for i in range(self.ROWS):
            y = self.TOP + i * self.STEP
            back = self.create_rectangle(10, y - self.STEP / 2, self.width - 12, y + self.STEP / 2, fill=PANEL,
                                         outline="", tags=("list", f"row{i}"))
            cells = [self.label(0, y, "", 13, TEXT, tags=("list", f"row{i}")) for _ in range(5)]
            self.cells.append((back, cells))
            self.tag_bind(f"row{i}", "<Enter>", lambda e, i=i: self.hover(i, True))
            self.tag_bind(f"row{i}", "<Leave>", lambda e, i=i: self.hover(i, False))
            self.tag_bind(f"row{i}", "<ButtonRelease-1>", lambda e, i=i: self.click(i))
        self.thumb = self.create_rectangle(0, 0, 0, 0, fill="#3b495e", outline="")
        self.over = None

    def scroll(self, e):
        """Move the list. False when the pointer isn't on it or it can't go any further that way."""
        offset = max(0, min(len(self.rows) - self.ROWS, self.offset + (-3 if e.delta > 0 else 3)))
        if e.y < self.TOP - self.STEP / 2 or offset == self.offset:
            return False
        self.offset = offset
        self.paint()
        return True

    def hover(self, i, on):
        self.over = i if on else None
        self.paint()

    def click(self, i):
        if self.offset + i < len(self.rows):
            self.chosen(self.rows[self.offset + i][0])

    def chosen(self, key):
        pass

    @staticmethod
    def by_owner(snap, items, sample=lambda m: m):
        """[(heading row, items)] for each player who owns some of `items`; no headings if it is one."""
        groups = {}
        for m in items:
            groups.setdefault(intel.owner_name(sample(m), snap), []).append(m)
        if len(groups) < 2:
            return [((), items)]
        order = {p["who"]: (i, p) for i, p in enumerate(snap["players"])}
        out = []
        for who in sorted(groups, key=lambda w: order.get(w, (99,))[0]):
            p = order.get(who, (0, {}))[1]
            title = who.upper() + (f"  {p['general']}" if p.get("general") else "")
            ink = unit_colour(sample(groups[who][0]), snap, True)
            out.append((((None, ((18, title, ink, "w"), (350, str(len(groups[who])), ink, "e")), False),), groups[who]))
        return out

    def fill(self, rows):
        self.rows = rows
        self.offset = max(0, min(self.offset, len(rows) - self.ROWS))
        self.paint()

    def paint(self):
        for i, (back, cells) in enumerate(self.cells):
            k = self.offset + i
            row = self.rows[k] if k < len(self.rows) else None
            lit = row and (self.over == i or row[2])
            self.put(back, fill=(HOVER if self.over == i else "#2b2a30") if lit else PANEL)
            for j, item in enumerate(cells):
                cell = row[1][j] if row and j < len(row[1]) else None
                if cell:
                    x, text, colour, anchor = cell
                    if self.shown.get((item, "x")) != x:
                        self.shown[item, "x"] = x
                        self.coords(item, x, self.TOP + i * self.STEP)
                    self.put(item, text=text, fill=colour, anchor=anchor)
                else:
                    self.put(item, text="", fill=TEXT, anchor="w")
        total = len(self.rows)
        if total > self.ROWS:
            span = self.ROWS * self.STEP
            y = self.TOP - self.STEP / 2 + span * self.offset / total
            self.coords(self.thumb, self.width - 9, y, self.width - 6, y + span * self.ROWS / total)
        else:
            self.coords(self.thumb, 0, 0, 0, 0)


# ============================================================================ cards
class MapCard(Card):
    ICON, TITLE, SPAN = "pin", "Battlefield", 2
    HEIGHT = 48 + 44 + (CARD * 2 + GAP - 24) + 46

    def build(self):
        self.create_rectangle(1, 47, 1, 47)
        width = 62
        self.layer = {}
        for i, (key, text) in enumerate(LAYERS):
            self.layer[key] = self.chip(18 + i * (width + 6), 56, width, text, lambda k=key: self.toggle(k), height=26)
        x = 18 + len(LAYERS) * (width + 6)
        self.chip(x, 56, self.width - 18 - x, "Fit", lambda: self.map.fit(), height=26)
        self.map = MapView(self, self.width - 24, self.desk)
        self.create_window(12, 92, window=self.map, anchor="nw")
        self.hint = self.label(18, self.HEIGHT - 22, "", 13, MUTED)
        self.sync()

    def toggle(self, key):
        self.map.layers[key] = not self.map.layers[key]
        self.core.want_heat = self.map.layers["heat"]
        self.core.next_slow = 0.0 if key == "heat" else self.core.next_slow
        self.sync()
        self.map.refresh(True)

    def sync(self):
        for key, chip in self.layer.items():
            chip.set(self.map.layers[key])

    def refresh(self, snap):
        self.map.refresh()
        armed = self.desk.armed
        if armed:
            text, colour = f"{armed[0]}: click the map{armed[3]}. Right click to stop.", ORANGE
        else:
            text, colour = ("Click or drag to select.  Wheel zooms, right drag moves.  Double click sends the "
                            "game camera there."), MUTED
        self.put(self.hint, text=text, fill=colour)
        self.put(self.note, text=f"{len(snap['men']) + len(snap['hulls'])} units on the map" if snap else "")


class BattleCard(Card):
    ICON, TITLE, HEIGHT = "live", "Battle", 366

    def build(self):
        self.time = self.label(18, 78, "—", 30, TEXT, MONO)
        self.state = self.label(354, 78, "", 15, MUTED, BOLD, "e")
        self.info = self.lines(108, 2, 19)
        self.label(18, 152, "TICKETS", 11, DIM, BOLD)
        self.tick = []
        for i in range(MOST_SIDES):
            y = 170 + i * 19
            back = self.create_rectangle(84, y - 3, 296, y + 3, fill=FIELD, outline="")
            self.tick.append((y, self.label(18, y, "", 13, INKS[i], BOLD), back,
                              self.create_rectangle(0, 0, 0, 0, fill=MARKS[i], outline=""),
                              self.label(354, y, "", 14, TEXT, MONO, "e")))
        self.label(18, 238, "FLAGS", 11, DIM, BOLD)
        self.flags = []
        for i in range(9):
            x = 92 + i * 30
            ring = self.create_oval(x - 11, 227, x + 11, 249, outline=EDGE, width=2, state="hidden")
            self.flags.append((ring, self.label(x, 238, "", 12, TEXT, BOLD, "center")))
        self.label(18, 274, "GAME SPEED", 11, DIM, BOLD)
        self.rate = self.label(354, 274, "", 13, MUTED, MONO, "e")
        values = (0.25, 0.5, 1.0, 2.0, 4.0, 8.0)
        self.speeds = dict(zip(values, self.row(286, 28, [f"{v:g}x" for v in values],
                                                [lambda v=v: self.core.do("speed", value=v) for v in values])))
        self.stop, = self.row(322, 30, ["Pause the battle"], [lambda: self.core.do("pause")])

    def refresh(self, snap):
        core = self.core
        state = core.state
        title, tone = intel.STATES.get(state, (state, "waiting"))
        self.put(self.state, text=title, fill={"live": GREEN, "error": ERROR}.get(tone, ORANGE)
                 if state != "paused" else ORANGE)
        self.put(self.time, text=clock(snap["clock"]) if snap else "—")
        cfg = core.config or {}
        self.put(self.info[0], text="   ".join(str(cfg[k]) for k in ("mode", "layout", "style") if cfg.get(k))
                 or "Waiting for a battle", fill=TEXT)
        detail = f"Seed {cfg['seed']}   Fog of war {'on' if cfg.get('fog') else 'off'}" if cfg else ""
        if snap and snap["over"]:
            detail = ("Victory" if snap["winner"] == snap["team"] else "Defeat") + f": {snap['reason']}"
        self.put(self.info[1], text=clip(detail, 52), fill=ORANGE if snap and snap["over"] else MUTED)
        t = (snap.get("tickets") or []) if snap else []
        sides, shown = self.core.sides, self.desk.shown()
        for i, (y, who, back, bar, number) in enumerate(self.tick):
            here = i < len(shown)
            j = shown[i] if here else 0
            self.put(who, text=intel.side_name(sides[j], sides) if here else "", fill=INKS[j])
            self.put(back, state="normal" if here else "hidden")
            self.put(number, text=(f"{t[j]:.0f}" if j < len(t) else "—") if here else "")
            share = min(1.0, max(0.0, t[j] / snap["ticket_start"])) if here and j < len(t) else 0
            self.put(bar, state="normal" if share else "hidden", fill=MARKS[j])
            self.coords(bar, 84, y - 3, 84 + 212 * share, y + 3)
        flags = snap["flags"] if snap else []
        for i, (ring, letter) in enumerate(self.flags):
            f = flags[i] if i < len(flags) else None
            self.put(ring, state="normal" if f else "hidden",
                     outline=side_colour(f["team"], sides) if f else EDGE)
            self.put(letter, text=f["letter"] if f else "",
                     fill=side_colour(f["team"], sides, True) if f else TEXT)
        self.put(self.rate, text=f"measured {core.rate:.2f}x" if core.rate is not None and snap else "")
        for v, chip in self.speeds.items():
            chip.set(bool(snap) and core.time_scale == v)
        self.stop.set(state == "paused", "Resume the battle" if state == "paused" else "Pause the battle")


class ForcesCard(Card):
    """Units of every side in columns, each number over a bar that compares it within its row."""
    ICON, TITLE, HEIGHT = "soldiers", "Forces", 362
    ROWS = ("Soldiers", "Downed", "Vehicles", "Tanks", "Artillery", "Aircraft", "Bases", "Buildings",
            "Soldiers lost", "Vehicles lost")

    def build(self):
        self.heads = [self.label(0, 66, "", 12, INKS[i], BOLD, "e") for i in range(MOST_SIDES)]
        self.parts = []
        for r, title in enumerate(self.ROWS):
            y = 88 + r * 27
            self.label(18, y, title, 13, MUTED)
            self.parts.append((y, [(self.label(0, y - 2, "", 14, TEXT, MONO, "e"),
                                    self.create_rectangle(0, 0, 0, 0, fill=MARKS[i], outline=""))
                                   for i in range(MOST_SIDES)]))

    def refresh(self, snap):
        shown = self.desk.shown()
        sides = [self.core.sides[j] for j in shown]
        step = 76 if len(sides) > 2 else 110
        right = lambda i: 354 - (len(sides) - 1 - i) * step
        for i, head in enumerate(self.heads):
            self.put(head, text=intel.side_name(sides[i], self.core.sides) if i < len(sides) else "",
                     fill=INKS[shown[i] if i < len(sides) else 0])
            self.coords(head, right(i), 66)
        counts = self.count(snap, sides) if snap else [[None] * len(sides)] * len(self.ROWS)
        for (y, cells), row in zip(self.parts, counts):
            top = max([1] + [v for v in row if v])
            for i, (number, bar) in enumerate(cells):
                v = row[i] if i < len(row) else None
                self.put(number, text="" if i >= len(sides) else "—" if v is None else str(v))
                self.coords(number, right(i), y - 2)
                self.put(bar, state="normal" if v else "hidden", fill=MARKS[shown[i] if i < len(sides) else 0])
                self.coords(bar, right(i) - 52 * (v or 0) / top, y + 8, right(i), y + 11)

    def count(self, snap, sides):
        tally = lambda seq, ok: [sum(1 for m in seq if m["team"] == t and ok(m)) for t in sides]
        up = lambda m: not m["dead"] and not m["surrendered"]
        hist = self.core.history
        return [tally(snap["men"], lambda m: up(m) and not m["downed"]),
                tally(snap["men"], lambda m: up(m) and m["downed"]), tally(snap["hulls"], up),
                tally(snap["hulls"], lambda m: up(m) and m["kind"] in intel.TANKS),
                tally(snap["hulls"], lambda m: up(m) and m["kind"] in intel.GUNS),
                tally(snap["hulls"], lambda m: up(m) and m["kind"] in intel.AIRCRAFT),
                tally(snap["bases"], lambda m: True), tally(snap["sheds"], lambda m: True),
                [hist.lost.get(t, 0) for t in sides], [hist.hulls_lost.get(t, 0) for t in sides]]


class PlayersCard(Card):
    """Who is in the battle: one line for every player, yours first."""
    ICON, TITLE, HEIGHT = "own", "Players", 62 + 47 * MOST_PLAYERS

    def build(self):
        self.lines_ = []
        for i in range(MOST_PLAYERS):
            y = 68 + i * 47
            self.lines_.append((
                self.label(18, y, "", 14, TEXT, BOLD), self.label(354, y, "", 13, MUTED, anchor="e"),
                [(self.create_image(27 + j * 84, y + 21, image=self.desk.icons[res], state="hidden"),
                  self.label(40 + j * 84, y + 21, "", 14, TEXT, MONO)) for j, res in enumerate(("supply", "manpower"))],
                [self.chip(x, y + 10, w, t, lambda i=i, r=r, n=n: self.give(i, r, n), height=22)
                 for x, w, t, r, n in ((190, 42, "+5k", "supply", 5000), (236, 34, "0", "supply", None),
                                       (278, 38, "+50", "manpower", 50), (320, 34, "0", "manpower", None))]))

    def give(self, i, res, amount):
        crew = self.core.snap["players"] if self.core.snap else []
        if i >= len(crew):
            return
        p = crew[i]
        if amount is None:
            self.core.pending.put((res, (p["team"], p["force"]), 0.0))
        else:
            self.core.do("credit", res=res, team=p["team"], force=p["force"], amount=amount)

    def refresh(self, snap):
        crew = snap["players"][:MOST_PLAYERS] if snap else []
        for i, (who, army, money, chips) in enumerate(self.lines_):
            p = crew[i] if i < len(crew) else None
            for c in chips:
                c.show(p is not None)
            for (icon, value), res in zip(money, ("supply", "manpower")):
                self.put(icon, state="normal" if p else "hidden")
                self.put(value, text=short(p[res]) if p else "")
            if not p:
                self.put(who, text="", fill=TEXT)
                self.put(army, text="")
                continue
            mine = lambda m: intel.owner(m, snap) is p and not m["dead"] and not m["surrendered"]
            men, cars = sum(map(mine, snap["men"])), sum(map(mine, snap["hulls"]))
            self.put(who, text=p["who"] + (f"  {p['general']}" if p["general"] else ""),
                     fill=ALLY[1] if p["team"] == snap["team"] and not p["me"] else side_colour(p["team"], snap["sides"], True))
            self.put(army, text=f"{men} men, {cars} vehicles")
        self.put(self.note, text=f"{len(snap['players'])} in the battle" if crew else "")


class EconomyCard(Card):
    ICON, TITLE, HEIGHT = "resources", "Economy", 420
    STOCK = (("strikes", "Air strike"), ("jets", "Su-35"), ("jdams", "Guided bomb"), ("mines", "Mine drop"),
             ("napalms", "Napalm"), ("nukes", "Nuke"))

    def build(self):
        for x, title in ((176, "CURRENT"), (250, "EARNS / MIN")):
            self.label(x, 64, title, 11, DIM, BOLD, "e")
        self.lines_ = []
        for i in range(MOST_SIDES):
            for j, res in enumerate(("supply", "manpower")):
                y = 86 + (i * 2 + j) * 29
                big = 5000 if res == "supply" else 50
                self.lines_.append((i, res, self.create_image(27, y, image=self.desk.icons[res]),
                                    self.label(43, y, "", 13, INKS[i], BOLD), self.label(176, y, "—", 14, TEXT, MONO, "e"),
                                    self.label(250, y, "", 13, MUTED, MONO, "e"),
                                    self.chip(262, y - 12, 48, f"+{'5k' if big == 5000 else big}", height=24,
                                              command=lambda i=i, r=res, b=big: self.give(i, r, b)),
                                    self.chip(316, y - 12, 38, "0", height=24,
                                              command=lambda i=i, r=res: self.give(i, r, None))))
        self.create_line(18, 256, 354, 256, fill=EDGE)
        self.label(18, 273, "YOUR AIR SUPPORT  (call it from the game's own menu)", 11, DIM, BOLD)
        self.stock = {}
        for i, (key, text) in enumerate(self.STOCK):
            x, y = 18 + i % 2 * 172, 286 + i // 2 * 31
            self.stock[key] = self.chip(x, y, 164, text, height=26, command=lambda k=key: self.core.do(
                "stock", what=k, team=self.core.team))
        self.row(381, 28, ["Order a lorry", "Order an ammo truck"],
                 [lambda: self.core.do("lorry", team=self.core.team),
                  lambda: self.core.do("lorry", team=self.core.team, ammo=True)])

    def give(self, i, res, amount):
        shown = self.desk.shown()
        team = self.core.sides[shown[i]] if i < len(shown) else None
        if team is None:
            return
        if amount is None:
            self.core.pending.put((res, "own" if i == 0 else team, 0.0))
        else:
            self.core.do("credit", res=res, team=team, amount=amount)

    def refresh(self, snap):
        sides, shown = self.core.sides, self.desk.shown()
        for slot, res, icon, who, now, rate, more, none in self.lines_:
            here = slot < len(shown)
            i = shown[slot] if here else 0
            self.put(icon, state="normal" if here else "hidden")
            more.show(here)
            none.show(here)
            self.put(who, text=("You" if i == 0 else intel.side_name(sides[i], sides)) if here else "", fill=INKS[i])
            values = snap.get(res) if snap else None
            self.put(now, text="" if not here else short(values[i]) if values else "—")
            r = self.core.history.income(res, i) if snap and here else None
            self.put(rate, text="" if r is None else f"{r:+,.0f}")
        stock = snap.get("stock", {}) if snap else {}
        for key, text in self.STOCK:
            self.stock[key].set(text=f"{text}  ({stock[key][0] if key in stock else 0})  +1")


class SwitchCard(Card):
    KEYS = ()

    def build(self):
        self.switches = {}
        for i, key in enumerate(self.KEYS):
            title, detail, icon = SWITCHES[key]
            hot = self.core.hotkeys.get(key)
            s = self.switches[key] = Switch(
                self, 9, 72 + i * 42, 354, lambda k=key: self.desk.toggle(k), self.desk.frames,
                icon=self.desk.icons[icon], title=title, detail=detail,
                shortcut=key_text(hot) if hot and len(key_text(hot)) < 10 else None)

    def refresh(self, snap):
        for key, switch in self.switches.items():
            switch.set(self.core.flags[key])


class TroopSwitches(SwitchCard):
    ICON, TITLE = "soldiers", "Your soldiers"
    KEYS = ("god_soldiers", "ammo_soldiers", "steady", "no_jam", "auto_service", "free_drones", "drone_view")
    HEIGHT = 56 + 42 * 7 + 4


class HullSwitches(SwitchCard):
    ICON, TITLE = "vehicles", "Your vehicles"
    KEYS = ("god_vehicles", "ammo_vehicles", "fast_guns", "no_breakdown")
    HEIGHT = 56 + 42 * 4 + 4


class WarSwitches(SwitchCard):
    ICON, TITLE = "own", "Your war effort"
    KEYS = ("lock_supply", "lock_manpower", "god_bases", "fast_build", "fast_train", "free_strikes",
            "hold_flags", "lock_tickets")
    HEIGHT = 56 + 42 * 8 + 44

    def build(self):
        super().build()
        y = self.HEIGHT - 26
        self.entries = {}
        for x, res in ((18, "supply"), (192, "manpower")):
            self.label(x, y, f"{res.title()} lock", 12, MUTED)
            border = self.box(x + 92, y - 13, x + 162, y + 13, FIELD, "#39475b", 5)
            e = tk.Entry(self, bg=FIELD, fg=TEXT, font=(MONO, -13), justify="right", relief="flat", bd=0,
                         highlightthickness=0, insertbackground=TEXT)
            e.insert(0, f"{self.core.lock_val[res]:g}")
            self.create_window(x + 127, y, window=e, width=58, height=18)
            e.bind("<FocusIn>", lambda ev, b=border: self.itemconfigure(b, outline=ORANGE))
            for seq in ("<Return>", "<KP_Enter>", "<FocusOut>"):
                e.bind(seq, lambda ev, r=res, b=border: self.read(r, b, ev))
            self.entries[res] = e

    def read(self, res, border, event):
        self.itemconfigure(border, outline="#39475b")
        try:
            value = float(self.entries[res].get().replace(",", ""))
            if not 0 <= value < 1e12:
                raise ValueError
        except ValueError:
            self.itemconfigure(border, outline=ERROR)
            return self.core.toast(f"Enter a valid number for {res}.", "error")
        self.desk.window.set_lock_value(res, value)

    def refresh(self, snap):
        super().refresh(snap)
        for res, e in self.entries.items():
            text = f"{self.core.lock_val[res]:g}"
            if self.focus_get() is not e and e.get() != text:
                e.delete(0, "end")
                e.insert(0, text)


class TargetChips:
    """All enemies / Red / Rebels. Shown only when there is more than one enemy."""

    def __init__(self, card, y):
        self.card, self.core = card, card.core
        self.title = card.label(18, y + 13, "AIM AT", 11, DIM, BOLD)
        self.chips = [card.chip(78 + i * 94, y, 88, "", lambda i=i: self.pick(i), height=26)
                      for i in range(MOST_SIDES)]

    def pick(self, i):
        self.core.target = None if i == 0 else self.core.sides[self.card.desk.shown()[i]]
        self.card.desk.refresh()

    def refresh(self):
        sides, many, shown = self.core.sides, len(self.core.sides) > 2, self.card.desk.shown()
        aim = self.core.target if self.core.target in sides[1:] else None
        self.card.put(self.title, text="AIM AT" if many else "")
        for i, chip in enumerate(self.chips):
            chip.show(many and i < len(shown))
            if i < len(shown):
                chip.set(aim is None if i == 0 else aim == sides[shown[i]],
                         ("Both" if len(sides) == 3 else "All") if i == 0 else intel.side_name(sides[shown[i]], sides))


class FoeSwitches(SwitchCard):
    ICON, TITLE = "foe", "Against the enemy"
    KEYS = ("drain_supply", "drain_manpower", "foe_dry", "foe_pinned", "foe_fragile", "no_fog")
    HEIGHT = 56 + 42 * 6 + 42

    def build(self):
        super().build()
        self.aim = TargetChips(self, self.HEIGHT - 38)

    def refresh(self, snap):
        super().refresh(snap)
        self.aim.refresh()


class TuningCard(Card):
    ICON, TITLE, HEIGHT = "resources", "Fine tuning", 66 + 31 * 7 + 52

    def build(self):
        self.label(210, 64, "YOU", 11, DIM, BOLD, "center")
        self.foe_head = self.label(310, 64, "ENEMY", 11, DIM, BOLD, "center")
        self.vals = {}
        for i, (stat, title) in enumerate(TUNE_NAMES.items()):
            y = 88 + i * 31
            self.label(18, y, title, 14)
            for side, x in (("own", 166), ("foe", 266)):
                self.chip(x, y - 12, 24, "−", lambda k=(side, stat): self.step(k, -1), height=24)
                self.vals[side, stat] = self.label(x + 44, y, "1x", 13, TEXT, MONO, "center")
                self.chip(x + 64, y - 12, 24, "+", lambda k=(side, stat): self.step(k, 1), height=24)
        self.row(self.HEIGHT - 40, 28, ["Heroes", "Freeze", "Blind", "Reset"],
                 [self.hero, self.freeze, self.blind, self.reset])

    def step(self, key, by):
        now = self.core.tune[key]
        i = min(range(len(TUNE_STEPS)), key=lambda n: abs(TUNE_STEPS[n] - now)) + by
        self.core.tune[key] = TUNE_STEPS[max(0, min(len(TUNE_STEPS) - 1, i))]
        self.refresh(None)

    def hero(self):
        for stat, x in (("run", 1.5), ("drive", 1.5), ("damage", 3.0), ("rate", 2.0), ("reload", 3.0),
                        ("aim", 3.0), ("sight", 2.0)):
            self.core.tune["own", stat] = x

    def freeze(self):
        for stat in ("run", "drive"):
            self.core.tune["foe", stat] = 0.0

    def blind(self):
        for stat in ("sight", "aim"):
            self.core.tune["foe", stat] = 0.1

    def reset(self):
        for key in self.core.tune:
            self.core.tune[key] = 1.0

    def refresh(self, snap):
        for key, item in self.vals.items():
            x = self.core.tune[key]
            self.put(item, text="stop" if x == 0 else f"{x:g}x", fill=TEXT if x == 1.0 else ORANGE)
        self.put(self.foe_head, text=self.desk.aim_text().upper())
        n = sum(x != 1.0 for x in self.core.tune.values())
        self.put(self.note, text=f"{n} changed" if n else "")


class SpawnCard(Card):
    ICON, TITLE, HEIGHT = "expand", "Spawn menu", 488

    def build(self):
        self.tabs = []
        width = (self.width - 36 - 18) / 4
        for i, (name, _) in enumerate(SPAWN_TABS):
            self.tabs.append(self.chip(18 + i % 4 * (width + 6), 58 + i // 4 * 31, width,
                                       name.replace("Guns & support", "Support"), lambda i=i: self.open(i), height=26))
        self.items = []
        self.label(18, 398, "FOR", 11, DIM, BOLD)
        self.sides = [self.chip(48 + i * 66, 384, 62, "", lambda i=i: self.side(i), height=28)
                      for i in range(MOST_SIDES)]
        self.chip(264, 384, 24, "−", lambda: self.more(-1))
        self.n = self.label(309, 398, "x1", 15, TEXT, MONO, "center")
        self.chip(330, 384, 24, "+", lambda: self.more(1))
        self.label(18, 434, "REPEAT", 11, DIM, BOLD)
        self.every = {t: self.chip(72 + i * 48, 421, 44, f"{t} s" if t else "Once", lambda t=t: self.repeat(t), height=26)
                      for i, t in enumerate((0, 30, 60, 120))}
        self.end = self.chip(268, 421, 86, "Stop waves", lambda: self.core.do("stop_waves"), height=26)
        self.hint = self.label(18, 468, "", 13, MUTED)
        self.open(0)
        self.side(0)
        self.repeat(0)

    def repeat(self, seconds):
        self.desk.spawn_every = seconds
        for t, c in self.every.items():
            c.set(t == seconds)

    def open(self, tab):
        self.tab = tab
        for c in self.items:
            self.delete(c.tag)
        width = (self.width - 36 - 8) / 2
        self.items = [self.chip(18 + i % 2 * (width + 8), 126 + i // 2 * 31, width, item[0],
                                lambda it=item: self.desk.arm_spawn(it), height=27)
                      for i, item in enumerate(SPAWN_TABS[tab][1])]
        for i, c in enumerate(self.tabs):
            c.set(i == tab)
        self.refresh(None)

    def side(self, i):
        shown = self.desk.shown(self.desk.spawn_side)
        self.desk.spawn_side = shown[i] if i < len(shown) else 0
        self.refresh(None)

    def more(self, by):
        n = self.desk.spawn_n
        steps = (1, 2, 3, 4, 5, 6, 8, 10, 15, 20, 30, MAX_SPAWN)
        self.desk.spawn_n = steps[max(0, min(len(steps) - 1, steps.index(n) + by))]
        self.put(self.n, text=f"x{self.desk.spawn_n}")

    def refresh(self, snap):
        armed, sides = self.desk.armed, self.core.sides
        if self.desk.spawn_side >= len(sides):
            self.desk.spawn_side = 0
        shown = self.desk.shown(self.desk.spawn_side)
        for i, c in enumerate(self.sides):
            c.show(i < len(shown))
            if i < len(shown):
                c.set(shown[i] == self.desk.spawn_side, "You" if shown[i] == 0 else intel.side_name(sides[shown[i]], sides))
        for c, item in zip(self.items, SPAWN_TABS[self.tab][1]):
            c.set(bool(armed and armed[1] == "spawn" and armed[2] is item))
        n = len(self.core.waves)
        self.put(self.note, text=f"{n} repeating" if n else "")
        here = key_text(self.core.hotkeys.get("spawn_here"))
        placing = armed and armed[1] == "spawn" and armed[2][1] != "plan"
        self.put(self.hint, text="Click in the game or on the map. Right click stops." if placing
                 else f"Pick, then click in the game, or {here} at the camera.", fill=ORANGE if placing else MUTED)


class TemplateCard(Card):
    """Whole positions, laid out by one click."""
    ICON, TITLE, HEIGHT = "shield", "Templates", 264
    ABOUT = {"Fortress base": "A base with all its buildings behind walls, trenches, guns, wire and mines.",
             "Defences around a base": "Rings of trenches, guns, wire and mines. Click a base you already have.",
             "Bridge defence": "Trenches, bunkers and tanks covering a bridge. Click the bridge.",
             "Flag strongpoint": "All-round defence of a flag, or of any open ground.",
             "Defence line": "A trench line with guns, tanks, wire and mines. Drag it out.",
             "Artillery park": "Howitzers, rockets and air defence behind blast walls."}

    def build(self):
        width = (self.width - 36 - 8) / 2
        self.items = [self.chip(18 + i % 2 * (width + 8), 58 + i // 2 * 33, width, item[0],
                                lambda it=item: self.desk.arm_spawn(it), height=29) for i, item in enumerate(TEMPLATES)]
        self.label(18, 178, "FOR", 11, DIM, BOLD)
        self.sides = [self.chip(48 + i * 66, 164, 62, "", lambda i=i: self.side(i), height=28) for i in range(MOST_SIDES)]
        self.troops = self.chip(264, 164, 90, "Garrison", self.man, height=28)
        self.hint = self.label(18, 204, "", 13, MUTED, anchor="nw", width=336)

    def side(self, i):
        shown = self.desk.shown(self.desk.spawn_side)
        self.desk.spawn_side = shown[i] if i < len(shown) else 0
        self.refresh(None)

    def man(self):
        self.core.plan_troops = not self.core.plan_troops
        self.refresh(None)

    def refresh(self, snap):
        armed, sides = self.desk.armed, self.core.sides
        shown = self.desk.shown(self.desk.spawn_side if self.desk.spawn_side < len(sides) else 0)
        for i, c in enumerate(self.sides):
            c.show(i < len(shown))
            if i < len(shown):
                c.set(shown[i] == self.desk.spawn_side, "You" if shown[i] == 0 else intel.side_name(sides[shown[i]], sides))
        self.troops.set(self.core.plan_troops)
        mine = armed[2] if armed and armed[1] == "spawn" and armed[2][1] == "plan" else None
        for c, item in zip(self.items, TEMPLATES):
            c.set(item is mine)
        self.put(self.note, text=f"building {self.core.plans[0].name.lower()}" if self.core.plans else "")
        self.put(self.hint, text=self.ABOUT[mine[0]] + " Drag to choose which way it faces." * (mine[0] != "Defence line") if mine
                 else "Pick one, then click in the game or on the map. It faces the enemy unless you drag.",
                 fill=ORANGE if mine else MUTED)


class SelectionCard(Card):
    ICON, TITLE, HEIGHT = "info", "Selection", 490

    def build(self):
        self.head = self.label(18, 70, "", 16, TEXT, BOLD)
        self.sub = self.label(18, 91, "", 13, MUTED)
        self.create_rectangle(18, 104, 354, 110, fill=FIELD, outline="")
        self.hp = self.create_rectangle(0, 0, 0, 0, fill=GREEN, outline="")
        self.text = [self.label(18 + i % 2 * 172, 128 + i // 2 * 20, "", 13, MUTED) for i in range(10)]
        ids = lambda: {"ids": set(self.desk.selected)}
        send = lambda command, **kw: lambda: self.go(command, **ids(), **kw)
        y = 236
        self.row(y, 28, ["Move", "Teleport", "Halt"],
                 [lambda: self.desk.arm("Move the selection", "order"),
                  lambda: self.desk.arm("Teleport the selection", "teleport"), send("stop")])
        self.row(y + 34, 28, ["Heal", "Repair", "Rearm"], [send("heal"), send("repair"), send("rearm")])
        self.row(y + 68, 28, ["Disarm", "Stop tracks", "Surrender"],
                 [send("disarm"), send("immobilise"), send("surrender")])
        self.row(y + 102, 28, ["1 HP", "9,999 HP", "Kill"],
                 [send("set_hp", value=1), send("set_hp", value=9999), send("kill")])
        self.row(y + 136, 28, ["Promote", "Recruit", "Clear"],
                 [send("promote"), send("recruit"), lambda: self.desk.select(set())])
        self.label(18, y + 188, "GROUPS", 11, DIM, BOLD)
        self.groups = [self.chip(74 + i * 40, y + 174, 36, str(i + 1), lambda i=i: self.group(i), height=28)
                       for i in range(5)]
        self.keep = self.chip(278, y + 174, 76, "Save as", self.saving)
        self.store = False
        self.follow, = self.row(y + 210, 28, ["Keep the game camera on it"], [self.track])

    def saving(self):
        if not self.desk.selected:
            return self.core.toast("Select units on the map first.", "warn")
        self.store = not self.store
        self.keep.set(self.store, "Pick 1-5" if self.store else "Save as")

    def group(self, i):
        groups = self.desk.groups
        if self.store:
            groups[i] = set(self.desk.selected)
            self.store = False
            self.keep.set(False, "Save as")
            self.core.toast(f"Group {i + 1}: {len(groups[i])} units")
        elif groups[i]:
            self.desk.select(set(groups[i]))
        else:
            self.core.toast(f"Group {i + 1} is empty. Select units, press Save as, then {i + 1}.", "warn")

    def go(self, command, **args):
        if self.desk.site_info():
            return self.site(command)
        if not args["ids"]:
            return self.core.toast("Select units on the map first.", "warn")
        self.core.do(command, **args)

    def site(self, command):
        """The same buttons, applied to a chosen building."""
        what, b = self.desk.site_info()
        if what == "site" and command == "repair":
            self.core.do("base_fill", ident=b["id"])
        elif what == "site" and command == "kill":
            self.core.do("base_destroy", ident=b["id"])
        else:
            self.core.toast("That works on units, not on buildings.", "warn")

    def track(self):
        one = next(iter(self.desk.selected), None)
        self.core.follow = None if self.core.follow else one

    def refresh(self, snap):
        units = [m for m in snap["men"] + snap["hulls"] if m["id"] in self.desk.selected] if snap else []
        site = self.desk.site_info()
        rows, share = [], 0.0
        if units and len(units) == 1:
            m = units[0]
            lines = describe(("unit", m), snap)
            head, sub = lines[0], lines[1]
            full = 100.0 if m["man"] else m["max"]
            share = m["hp"] / full
            rows = self.man(m, snap) if m["man"] else self.hull(m)
        elif units:
            men = sum(m["man"] for m in units)
            head, sub = f"{len(units)} units", f"{men} soldiers   {len(units) - men} vehicles"
            share = sum(m["hp"] / (100.0 if m["man"] else m["max"]) for m in units) / len(units)
            rows = [f"Downed {sum(m['downed'] for m in units)}", f"Dead {sum(m['dead'] for m in units)}"]
        elif site:
            lines = describe(site, snap)
            head, sub, rows = lines[0], lines[1], lines[2:]
            share = site[1]["hp"] / site[1]["max"] if site[0] == "site" else 0
        else:
            head, sub = "Nothing selected", "Click a unit, or drag a box on the map"
        self.put(self.head, text=clip(head, 38))
        self.put(self.sub, text=sub)
        self.put(self.hp, state="normal" if share > 0 else "hidden")
        self.coords(self.hp, 18, 104, 18 + 336 * max(0.0, min(1.0, share)), 110)
        for i, item in enumerate(self.text):
            self.put(item, text=clip(rows[i], 26) if i < len(rows) else "")
        for chip, members in zip(self.groups, self.desk.groups):
            chip.set(bool(members) and members == self.desk.selected)
        self.follow.set(self.core.follow is not None,
                        "Stop following" if self.core.follow else "Keep the game camera on it")

    @staticmethod
    def man(m, snap):
        sq = snap["squads"].get(m.get("squad")) or {}
        return [f"Rounds {m['ammo']}", f"Magazines {m['mags']}", f"Grenades {m['nades']}",
                f"Rockets {m['rockets']}", f"Suppression {m['suppression'] * 100:.0f}%", m.get("mind") or "",
                f"Order: {sq.get('order', 'none')}", f"Plan: {sq.get('plan', 'none')}",
                f"Rank {intel.name(intel.RANKS, m.get('rank'), '-')}",
                f"Kills {m.get('kills', 0)}, vehicles {m.get('wrecks', 0)}"]

    @staticmethod
    def hull(m):
        rows = [f"Speed {m['speed'] * 3.6:.0f} km/h", f"MG belt {m['belt']}"]
        for key, text in (("shells", "Shells"), ("stow", "Stowed"), ("tows", "Missiles")):
            if m.get(key + "_max"):
                rows.append(f"{text} {m[key]} / {m[key + '_max']}")
        return rows + [t for t, on in (("Track off", m["tracks"]), ("Out of fuel", m["fuel_dry"]),
                                       ("Abandoned", m["abandoned"])) if on]


class OrdersCard(Card):
    ICON, TITLE, HEIGHT = "power", "One-off commands", 448

    def build(self):
        def go(command, side=None, **args):
            def run():
                if side:
                    args["team"] = self.core.team if side == "own" else self.core.rivals()
                self.core.do(command, **args)
            return run
        y = 66
        for title, rows in (
                ("YOUR SIDE", ((("Heal, repair and rearm everyone", go("service", "own"), 0),),
                               (("Stock bases", go("bases_fill", "own"), 0), ("Promote all", go("promote", "own"), 0),
                                ("Take all flags", go("flag", "own"), 0)))),
                ("AIM", ()),
                ("ENEMY", ((("Kill soldiers", go("kill_men", "foe"), 1), ("Wreck vehicles", go("kill_hulls", "foe"), 1)),
                           (("All surrender", go("surrender", "foe"), 1), ("Recruit all", go("recruit", "foe"), 1),
                            ("Empty guns", go("disarm", "foe"), 0)),
                           (("Stop vehicles", go("immobilise", "foe"), 0), ("Raze buildings", go("bases_destroy", "foe"), 1)))),
                ("CHOSEN BUILDING OR FLAG", ((("Give to you", self.site_take("own"), 0), ("Give to the enemy", self.site_take("foe"), 0)),
                                             (("Finish building", self.site_finish, 0), ("Destroy", self.site_destroy, 1)))),
                ("BATTLE", ((("Win now", go("win", "own"), 1), ("Knock out", go("knock_out", "foe"), 1),
                             ("Lose now", go("knock_out", "own"), 1)),))):
            if title == "AIM":
                self.aim = TargetChips(self, y - 12)
                y += 26
                continue
            label = self.label(18, y, title, 11, DIM, BOLD)
            if title == "ENEMY":
                self.foe_head = label
            y += 12
            for chips in rows:
                width = (self.width - 36 - 8 * (len(chips) - 1)) / len(chips)
                for i, (text, command, sure) in enumerate(chips):
                    self.chip(18 + i * (width + 8), y, width, text, command, height=27, confirm=bool(sure))
                y += 33
            y += 9

    def refresh(self, snap):
        self.aim.refresh()
        self.put(self.foe_head, text=self.desk.aim_text().upper())

    def chosen(self, wanted):
        info = self.desk.site_info()
        if not info or wanted and info[0] != wanted:
            self.core.toast("Click a building on the map first." if wanted else
                            "Click a base or flag on the map first.", "warn")
            return None
        return info

    def site_take(self, side):
        def run():
            info = self.chosen(None)
            if info:
                team = self.core.team if side == "own" else self.core.rivals()[0]
                self.core.do("flag" if info[0] == "flag" else "base_take", team=team, ident=info[1]["id"])
        return run

    def site_finish(self):
        info = self.chosen("site")
        if info and info[1]["built"]:
            self.core.toast("That building is already finished.", "warn")
        elif info:
            self.core.do("base_finish", ident=info[1]["id"])

    def site_destroy(self):
        info = self.chosen("site")
        if info:
            self.core.do("base_destroy", ident=info[1]["id"])


class ChartCard(Card):
    ICON, TITLE, HEIGHT = "live", "Trends", 430
    PLOTS = (("supply", "Supply"), ("manpower", "Manpower"), ("men", "Soldiers"), ("hulls", "Vehicles"),
             ("tickets", "Tickets"))

    def build(self):
        self.keys = [(self.create_line(0, 0, 0, 0, fill=MARKS[i], width=2), self.label(0, 26, "", 12, MUTED))
                     for i in range(MOST_SIDES)]
        self.plots = []
        for i, (key, title) in enumerate(self.PLOTS):
            y = 62 + i * 73
            self.label(18, y + 2, title, 13, TEXT, BOLD)
            self.create_line(18, y + 58, 354, y + 58, fill=EDGE)
            top = self.label(354, y + 2, "", 12, MUTED, MONO, "e")
            lines = [self.create_line(0, 0, 0, 0, fill=c, width=2, state="hidden") for c in MARKS[:MOST_SIDES]]
            self.plots.append((key, y + 14, top, lines))
        self.hair = self.create_line(0, 0, 0, 0, fill="#5a6a82", state="hidden")
        self.when = self.label(186, self.HEIGHT - 12, "", 12, DIM, anchor="center")
        self.at = None
        self.bind("<Motion>", lambda e: self.point(e.x))
        self.bind("<Leave>", lambda e: self.point(None))

    def point(self, x):
        self.at = x if x is not None and 18 <= x <= 354 else None
        self.refresh(self.core.snap)

    def refresh(self, snap):
        sides, shown = self.core.sides, self.desk.shown()
        for i, (line, text) in enumerate(self.keys):
            x = 354 - (len(shown) - i) * 68 + 10
            j = shown[i] if i < len(shown) else 0
            self.coords(line, *((x, 26, x + 14, 26) if i < len(shown) else (-9, 0, -8, 0)))
            self.coords(text, x + 19, 26)
            self.put(line, fill=MARKS[j])
            self.put(text, text=intel.side_name(sides[j], sides) if i < len(shown) else "")
        data = list(self.core.history.samples)
        t0, t1 = (data[0]["sim"], data[-1]["sim"]) if data else (0, 0)
        span = max(1.0, t1 - t0)
        pick = None
        if self.at is not None and len(data) > 1:
            want = t0 + (self.at - 18) / 336 * span
            pick = min(data, key=lambda s: abs(s["sim"] - want))
            x = 18 + (pick["sim"] - t0) / span * 336
            self.coords(self.hair, x, 60, x, self.HEIGHT - 26)
        self.itemconfigure(self.hair, state="normal" if pick else "hidden")
        self.put(self.when, text=f"{clock(t1 - pick['sim'])} ago" if pick else
                 f"Last {clock(t1 - t0)} of battle" if len(data) > 1 else "Fills in as the battle runs")
        thin = data[::max(1, len(data) // 160)] + data[-1:]
        for key, y, top, lines in self.plots:
            series = [s for s in thin if s.get(key) and None not in s[key]]
            high = max([1.0] + [s[key][j] for s in series for j in shown if j < len(s[key])])
            for slot, item in enumerate(lines):
                i = shown[slot] if slot < len(shown) else 99
                self.put(item, fill=MARKS[min(i, len(MARKS) - 1)])
                pts = [c for s in series if i < len(s[key]) for c in (18 + (s["sim"] - t0) / span * 336, y + 42 - 40 * s[key][i] / high)]
                if len(pts) >= 4:
                    self.coords(item, *pts)
                self.itemconfigure(item, state="normal" if len(pts) >= 4 else "hidden")
            read = pick or (data[-1] if data else None)
            pair = read.get(key) if read else None
            self.put(top, text="  /  ".join(short(pair[j]) for j in shown if j < len(pair)) if pair else "—", fill=TEXT if pick else MUTED)


class FeedCard(ListCard):
    ICON, TITLE, TOP, ROWS = "info", "Event feed", 100, 15
    HEIGHT = TOP + ROWS * 22 + 2
    KINDS = (("all", "All"), ("own", "You"), ("foe", "Enemy"), ("ai", "General"))

    def build(self):
        self.kind = "all"
        self.chips = dict(zip((k for k, _ in self.KINDS), self.row(56, 26, [t for _, t in self.KINDS], [
            lambda k=k: self.only(k) for k, _ in self.KINDS])))
        self.build_list()
        self.only("all")

    def only(self, kind):
        self.kind = kind
        for k, c in self.chips.items():
            c.set(k == kind)
        self.offset = 0
        self.refresh(None)

    def chosen(self, key):
        if key:
            self.desk.map.look(*key, scale=2.0)

    def refresh(self, snap):
        events = [e for e in list(self.core.history.events) if self.kind == "all" or e["tone"].startswith(self.kind)
                  or self.kind == "own" and e["tone"] == "alert"]
        self.fill([(e["at"], ((18, clock(e["clock"]) if e["clock"] is not None else "", DIM, "w"),
                              (62, clip(e["text"], 45), TONES[e["tone"]], "w")), False) for e in reversed(events)])


class RosterCard(ListCard):
    ICON, TITLE, TOP, ROWS = "soldiers", "Roster", 100, 16
    HEIGHT = TOP + ROWS * 22 + 2

    def build(self):
        self.side, self.what = 0, "men"
        self.chips = [self.chip(18 + i * 62, 56, 58, "", lambda i=i: self.pick(side=i), height=26)
                      for i in range(MOST_SIDES)]
        self.kinds = [self.chip(210 + i * 74, 56, 70, t, lambda k=k: self.pick(what=k), height=26)
                      for i, (t, k) in enumerate((("Soldiers", "men"), ("Vehicles", "hulls")))]
        self.build_list()
        self.by = 0
        self.order = self.chip(112, 12, 130, "", self.reorder, height=26)
        self.pick()

    ORDERS = (("As in the game", lambda m: 0), ("Weakest first", lambda m: m["hp"]),
              ("Most kills first", lambda m: -m.get("kills", 0) - 3 * m.get("wrecks", 0)),
              ("By type", lambda m: m["kind"]))

    def reorder(self):
        self.by = (self.by + 1) % len(self.ORDERS)
        self.refresh(self.core.snap)

    def pick(self, side=None, what=None):
        shown = self.desk.shown(self.side)
        self.side = self.side if side is None else shown[side] if side < len(shown) else 0
        self.what = what or self.what
        for c, k in zip(self.kinds, ("men", "hulls")):
            c.set(self.what == k)
        self.offset = 0
        self.refresh(self.core.snap)

    def chosen(self, key):
        m = next((m for m in self.core.snap[self.what] if m["id"] == key), None) if self.core.snap else None
        if m:
            self.desk.select({key})
            self.desk.map.look(m["x"], m["z"], scale=2.5)

    def refresh(self, snap):
        sides = self.core.sides
        self.side = self.side if self.side < len(sides) else 0
        shown = self.desk.shown(self.side)
        for i, c in enumerate(self.chips):
            c.show(i < len(shown))
            if i < len(shown):
                c.set(shown[i] == self.side, intel.side_name(sides[shown[i]], sides))
        team = sides[self.side]
        units = [m for m in snap[self.what] if m["team"] == team and not m["dead"]] if snap else []
        self.order.set(text=self.ORDERS[self.by][0])
        units.sort(key=self.ORDERS[self.by][1])
        rows = []
        for heading, group in self.by_owner(snap, units) if snap else ():
            rows += heading
            rows += [self.line(m) for m in group]
        self.put(self.note, text=f"{len(units)} alive" if snap else "")
        self.fill(rows)

    def line(self, m):
        full = 100.0 if m["man"] else m["max"]
        share = m["hp"] / full if full else 0
        hp = GREEN if share > 0.6 else ORANGE if share > 0.25 else ERROR
        if m["man"]:
            state = "Downed" if m["downed"] else "Surrendered" if m["surrendered"] else m.get("mind", "")
            cells = ((18, intel.name(intel.SOLDIER_TAG, m["kind"], "?"), DIM, "w"), (44, clip(m["name"], 21), TEXT, "w"),
                     (236, clip(state, 17), MUTED, "center"), (350, f"{m['hp']:.0f}", hp, "e"))
        else:
            state = "Abandoned" if m["abandoned"] else "Track off" if m["tracks"] else \
                f"{m['speed'] * 3.6:.0f} km/h" if m["speed"] > 0.3 else "Parked"
            cells = ((18, clip(m["name"], 22), TEXT, "w"), (236, state, MUTED, "center"),
                     (350, f"{m['hp']:.0f} / {m['max']:.0f}", hp, "e"))
        return m["id"], cells, m["id"] in self.desk.selected


class SitesCard(ListCard):
    ICON, TITLE, TOP, ROWS = "supply", "Bases and production", 84, 11
    HEIGHT = TOP + ROWS * 22 + 2

    def build(self):
        for x, t, a in ((18, "BUILDING", "w"), (190, "HP", "e"), (270, "AMMO", "e"), (350, "WORK", "e")):
            self.label(x, 64, t, 11, DIM, BOLD, a)
        self.build_list()

    def chosen(self, key):
        """Show it on the map."""
        b = next((b for b in self.desk.sites() if b["id"] == key), None)
        if b:
            self.desk.select(set(), site=key)
            self.desk.map.look(b["x"], b["z"], scale=1.6)

    def refresh(self, snap):
        rows = []
        for b in sorted(self.desk.sites(), key=lambda b: (b["team"] != snap["team"], b["team"], b["site"])) if snap else ():
            base = b["site"] == "base"
            title = ("Headquarters" if b["main"] else "Outpost" if b["post"] else "Forward base") if base else b["name"]
            who = intel.owner_name(b, snap)
            if who != intel.side_name(b["team"], snap["sides"]) and who != "You":
                title = f"{clip(title, 12)}, {who}"
            work = "Building" if not b["built"] else "Contested" if b.get("contested") else \
                clip(b["next"], 14) if b.get("queue") else ""
            rows.append((b["id"], ((18, title, unit_colour(b, snap, True), "w"),
                                   (190, f"{100 * b['hp'] / b['max']:.0f}%", TEXT, "e"),
                                   (270, f"{b['ammo']:.1f}" if base else "", MUTED, "e"), (350, work, ORANGE, "e")),
                         b["id"] == self.desk.site))
        self.fill(rows)


class GeneralCard(Card):
    ICON, TITLE, HEIGHT = "foe", "Computer generals", 412
    shown_one = None                 # (team, player)
    TRAITS = (("commit", "Commitment", 1.0), ("raid_appetite", "Raiding", 2.0), ("storm_appetite", "Storming", 2.0),
              ("dig_budget", "Digging in", 1.0), ("share_army", "Army spending", 1.0), ("withdraw_at", "Retreats at", 1.0))

    def build(self):
        self.next = self.chip(242, 12, 112, "", self.step, height=26)
        self.who = self.label(18, 70, "", 16, TEXT, BOLD)
        self.money = self.label(354, 70, "", 13, MUTED, anchor="e")
        self.says = []
        for i, title in enumerate(("DOING", "THINKING", "SPENDING")):
            self.label(18, 98 + i * 48, title, 11, DIM, BOLD)
            self.says.append(self.label(18, 106 + i * 48, "", 13, TEXT, anchor="nw", width=336))
        self.row(368, 28, ["Make timid", "Its own way", "Make ruthless"], [
            lambda m=m: self.mood(m)
            for m in ("timid", "normal", "ruthless")])
        self.bars = []
        for i, (_, title, _) in enumerate(self.TRAITS):
            y = 250 + i * 19
            self.label(18, y, title, 13, MUTED)
            self.create_rectangle(136, y - 3, 300, y + 3, fill=FIELD, outline="")
            self.bars.append((y, self.create_rectangle(0, 0, 0, 0, fill=NEUTRAL, outline=""),
                              self.label(354, y, "", 13, TEXT, MONO, "e")))

    def all(self, snap):
        """Enemies first: an ally's general is the last one you come to."""
        found = (snap or {}).get("ai") or {}
        return sorted(found, key=lambda k: (k[0] == snap["team"], k))

    def step(self):
        keys = self.all(self.core.snap)
        if keys:
            self.shown_one = keys[(keys.index(self.shown_one) + 1) % len(keys) if self.shown_one in keys else 0]
        self.refresh(self.core.snap)

    def mood(self, mood):
        if self.shown_one is None:
            return self.core.toast("Start a battle first.", "warn")
        self.core.do("general", team=self.shown_one[0], force=self.shown_one[1], mood=mood)

    def refresh(self, snap):
        keys = self.all(snap)
        if self.shown_one not in keys:
            self.shown_one = keys[0] if keys else None
        ai = snap["ai"][self.shown_one] if keys else {}
        self.next.show(len(keys) > 1)
        self.next.set(text=f"{ai.get('who', '')}  >")
        self.put(self.who, text=" / ".join(t for t in (ai.get("title"), ai.get("kind")) if t) or "No computer general")
        self.put(self.money, text=f"earning {ai['income']:.1f}" if isinstance(ai.get("income"), float) else "")
        for item, key in zip(self.says, ("note", "why", "spend")):
            text = str(ai.get(key) or "—")
            self.put(item, text=clip(text[:1].upper() + text[1:], 92))
        traits = ai.get("traits") or {}
        for (key, _, top), (y, bar, value) in zip(self.TRAITS, self.bars):
            v = traits.get(key)
            self.coords(bar, 136, y - 3, 136 + 164 * min(1.0, (v or 0) / top), y + 3)
            self.put(value, text="—" if v is None else f"{v:.2f}")


class GameCard(Card):
    ICON, TITLE, HEIGHT = "expand", "Game window", 612

    def build(self):
        y = 66
        for title, method, options in (
                ("GRAPHICS", "set_graphics", tuple((t, i) for i, t in enumerate(GRAPHICS[:4]))),
                (None, "set_graphics", tuple((t, i + 4) for i, t in enumerate(GRAPHICS[4:]))),
                ("FRAME LIMIT", "set_fps_cap", (("30", 30), ("60", 60), ("120", 120), ("240", 240), ("Off", 0))),
                ("CAMERA TILT", "set_cam_pitch", (("35°", 35.0), ("45°", 45.0), ("55°", 55.0), ("65°", 65.0), ("80°", 80.0))),
                ("CAMERA SPEED", "set_cam_speed", (("0.5x", 0.5), ("1x", 1.0), ("1.5x", 1.5), ("2x", 2.0), ("3x", 3.0))),
                ("MUSIC", "set_music_level", (("Mute", 0.0), ("25%", 0.25), ("50%", 0.5), ("75%", 0.75), ("100%", 1.0))),
                ("VOLUME", "set_master_level", (("Mute", 0.0), ("25%", 0.25), ("50%", 0.5), ("75%", 0.75), ("100%", 1.0)))):
            if title:
                self.label(18, y, title, 11, DIM, BOLD)
            else:
                y, title = y - 20, "Graphics"
            self.row(y + 9, 26, [t for t, _ in options], [
                lambda m=method, v=v, t=t, n=title: self.core.do("setting", method=m, value=v,
                                                                 label=f"{n.capitalize()}: {t}") for t, v in options])
            y += 52
        for i, (title, method) in enumerate((("FPS counter", "set_show_fps"), ("Blood", "set_blood"),
                                             ("Speech bubbles", "set_speech_bubbles"), ("V-sync", "set_vsync"),
                                             ("Soldier status bars", "set_soldier_ui"),
                                             ("Water reflections", "set_water_reflections"),
                                             ("Look into tunnels", "set_view_below"))):
            at = y + 2 + i * 29
            self.label(18, at, title, 14)
            for x, text, on in ((234, "On", True), (296, "Off", False)):
                self.chip(x, at - 12, 58, text, height=24, command=lambda m=method, v=on, t=title: self.core.do(
                    "setting", method=m, value=v, label=f"{t} {'on' if v else 'off'}"))


class PresetCard(Card):
    ICON, TITLE, HEIGHT = "collapse", "Presets", 162

    def build(self):
        self.load = []
        for i in range(3):
            y = 60 + i * 32
            self.load.append(self.chip(18, y, 246, "", lambda i=i: self.desk.load_preset(i), height=27))
            self.chip(272, y, 82, "Save", lambda i=i: self.desk.save_preset(i), height=27)

    def refresh(self, snap):
        for i, chip in enumerate(self.load):
            p = self.desk.presets[i]
            n = len(p["flags"]) + len(p["tune"]) if p else 0
            chip.set(text=f"Preset {i + 1}: {n} switches and tweaks" if p else f"Preset {i + 1}: empty")


class HotkeyCard(ListCard):
    ICON, TITLE, TOP, ROWS = "pin", "Hotkeys", 84, 12
    HEIGHT = TOP + ROWS * 22 + 2

    def build(self):
        self.waiting = None
        self.put(self.note, text="click one to change it")
        self.label(18, 64, "COMMAND", 11, DIM, BOLD)
        self.label(350, 64, "KEYS", 11, DIM, BOLD, "e")
        self.build_list()

    def chosen(self, key):
        self.waiting = None if self.waiting == key else key
        self.focus_set()
        self.bind("<KeyPress>", self.typed)

    def typed(self, e):
        if self.waiting is None or e.keycode in (16, 17, 18, 20, 91, 92):      # a modifier on its own
            return None
        if e.keycode == 27:
            self.waiting = None
        elif e.keycode in (8, 46):                                             # Backspace, Delete: unbind
            self.core.hotkeys.pop(self.waiting, None)
        else:
            combo = ((bool(e.state & 0x4), bool(e.state & 0x20000), bool(e.state & 0x1)), e.keycode)
            if not any(combo[0]) and not 0x70 <= e.keycode <= 0x87:
                self.core.toast("Use Ctrl, Alt or Shift with that key, or a function key.", "warn")
                return "break"
            for key in [k for k, v in self.core.hotkeys.items() if (tuple(v[0]), v[1]) == combo]:
                del self.core.hotkeys[key]
            self.core.keys_down[self.waiting] = True                           # don't fire while held
            self.core.hotkeys[self.waiting] = combo
        self.waiting = None
        self.desk.window.hotkeys_changed()
        self.desk.save()
        return "break"

    def refresh(self, snap):
        own = {"god_soldiers": "Soldier god mode", "ammo_soldiers": "Infinite soldier ammo",
               "god_vehicles": "Vehicle god mode", "ammo_vehicles": "Infinite vehicle ammo"}
        rows = []
        for key in list(SWITCHES) + list(COMMAND_NAMES):
            title = COMMAND_NAMES.get(key) or own.get(key) or SWITCHES[key][0]
            busy = key == self.waiting
            bound = self.core.hotkeys.get(key)
            rows.append((key, ((18, title, TEXT, "w"),
                               (350, "press keys, Esc cancels" if busy else key_text(bound), ORANGE if busy else
                                MUTED if bound else DIM, "e")), busy))
        self.fill(rows)


class OutlookCard(Card):
    """How the battle stands: what each army is worth, and when the tickets run out."""
    ICON, TITLE, HEIGHT = "live", "Outlook", 262

    def build(self):
        self.label(18, 66, "ARMY WORTH", 11, DIM, BOLD)
        self.bars = [self.create_rectangle(0, 0, 0, 0, outline="", fill=MARKS[i]) for i in range(MOST_SIDES)]
        self.rows = []
        for x, t in ((170, "WORTH"), (262, "LOSSES"), (354, "TICKETS LAST")):
            self.label(x, 112, t, 11, DIM, BOLD, "e")
        for i in range(MOST_SIDES):
            y = 134 + i * 24
            self.rows.append((self.label(18, y, "", 13, INKS[i], BOLD),
                              [self.label(x, y, "", 14, TEXT, MONO, "e") for x in (170, 262, 354)]))
        self.word = self.label(18, 214, "", 14, TEXT, BOLD, width=336, anchor="nw")

    def refresh(self, snap):
        sides, shown, hist = self.core.sides, self.desk.shown(), self.core.history
        value = {t: 0.0 for t in sides}
        for m in (snap["men"] + snap["hulls"]) if snap else ():
            if m["team"] in value:
                value[m["team"]] += intel.worth(m)
        total, x = sum(value[sides[j]] for j in shown) or 1.0, 18.0
        ends = []
        for i, (who, cells) in enumerate(self.rows):
            here = i < len(shown)
            j = shown[i] if here else 0
            team = sides[j]
            w = 336 * value[team] / total if here and snap else 0
            self.put(self.bars[i], state="normal" if w > 3 else "hidden", fill=MARKS[j])
            self.coords(self.bars[i], x, 78, x + max(0, w - 2), 92)
            x += w
            self.put(who, text=intel.side_name(team, sides) if here else "", fill=INKS[j])
            t = snap.get("tickets") if snap else None
            rate = hist.rate("tickets", j, 120) if here and t else None
            left = t[j] * 60 / -rate if rate and rate < -0.05 else None
            if left is not None:
                ends.append((left, j))
            texts = ("", "", "") if not here else ("—",) * 3 if not snap else (
                f"{value[team]:,.0f}", f"{hist.lost.get(team, 0)} + {hist.hulls_lost.get(team, 0)}",
                clock(left) if left is not None else "steady" if t else "—")
            for item, text in zip(cells, texts):
                self.put(item, text=text)
        self.put(self.word, text=self.verdict(snap, value, sides, ends))

    @staticmethod
    def verdict(snap, value, sides, ends):
        if not snap:
            return "Waiting for a battle"
        if snap["over"]:
            return "The battle is over"
        best = max(sides, key=value.get)
        others = max((value[t] for t in sides if t != best), default=0.0)
        lead = {"Team": "Your side"}.get(intel.side_name(best, sides), intel.side_name(best, sides))
        ahead = value[best] / others if others else 9.9
        text = "Armies are about even." if ahead < 1.15 else \
            f"{lead} {'have' if lead in ('You', 'Rebels') else 'has'} the stronger army, {min(ahead, 9.9):.1f} to 1."
        if ends:
            left, j = min(ends)
            who = {"Team": "Your side"}.get(intel.side_name(sides[j], sides), intel.side_name(sides[j], sides))
            text += f" {who} run{'' if who in ('You', 'Rebels') else 's'} out of tickets first."
        return text


class SquadCard(ListCard):
    ICON, TITLE, TOP, ROWS = "soldiers", "Squads", 116, 13
    HEIGHT = TOP + ROWS * 22 + 2

    def build(self):
        self.side = 0
        self.chips = [self.chip(18 + i * 62, 56, 58, "", lambda i=i: self.pick(i), height=26)
                      for i in range(MOST_SIDES)]
        for x, t, a in ((18, "SQUAD", "w"), (96, "MEN", "e"), (112, "ORDER", "w"), (214, "PLAN", "w"), (350, "HP", "e")):
            self.label(x, 94, t, 11, DIM, BOLD, a)
        self.build_list()

    def pick(self, i):
        shown = self.desk.shown(self.side)
        self.side = shown[i] if i < len(shown) else 0
        self.offset = 0
        self.refresh(self.core.snap)

    def members(self, ident):
        snap = self.core.snap if ident else None       # None: the line above a player's squads
        return [m for m in snap["men"] if m.get("squad") == ident and not m["dead"]] if snap else []

    def chosen(self, key):
        men = self.members(key)
        if men:
            self.desk.select({m["id"] for m in men})
            self.desk.map.look(sum(m["x"] for m in men) / len(men), sum(m["z"] for m in men) / len(men), scale=2.0)

    def refresh(self, snap):
        sides = self.core.sides
        self.side = self.side if self.side < len(sides) else 0
        shown = self.desk.shown(self.side)
        for i, c in enumerate(self.chips):
            c.show(i < len(shown))
            if i < len(shown):
                c.set(shown[i] == self.side, intel.side_name(sides[shown[i]], sides))
        groups = {}
        for m in snap["men"] if snap else ():
            if m["team"] == sides[self.side] and not m["dead"] and m.get("squad"):
                groups.setdefault(m["squad"], []).append(m)
        rows = []
        for heading, squads in self.by_owner(snap, list(groups.items()), lambda squad: squad[1][0]) if snap else ():
            rows += heading
            for n, (ident, men) in enumerate(squads, 1):
                q = snap["squads"].get(ident) or {}
                hp = sum(min(100.0, m["hp"]) for m in men) / len(men)
                rows.append((ident, ((18, f"No. {n}", TEXT, "w"), (96, str(len(men)), TEXT, "e"),
                                     (112, clip(q.get("order", ""), 13), ORANGE if q.get("order") == "Assault" else MUTED, "w"),
                                     (214, clip(q.get("plan", ""), 12), MUTED, "w"),
                                     (350, f"{hp:.0f}%", GREEN if hp > 60 else ORANGE if hp > 25 else ERROR, "e")),
                             bool(self.desk.selected) and {m["id"] for m in men} <= self.desk.selected))
        self.put(self.note, text=f"{len(groups)} squads" if snap else "")
        self.fill(rows)


class ArmyCard(ListCard):
    """How many of every type each side has."""
    ICON, TITLE, TOP, ROWS = "vehicles", "Army lists", 84, 14
    HEIGHT = TOP + ROWS * 22 + 2

    def build(self):
        self.heads = [self.label(0, 64, "", 12, TEXT, BOLD, "e") for _ in range(MOST_SIDES)]
        self.build_list()

    def chosen(self, key):
        """Select your units of that type."""
        snap = self.core.snap
        ids = {m["id"] for m in snap["men"] + snap["hulls"] if (m["man"], m["kind"]) == key
               and intel.owned(m, snap) and not m["dead"]} if snap else set()
        if ids:
            self.desk.select(ids)
        else:
            self.core.toast("You have none of those.", "warn")

    def refresh(self, snap):
        sides, shown = self.core.sides, self.desk.shown()
        right = lambda i: 350 - (len(shown) - 1 - i) * 62
        for i, head in enumerate(self.heads):
            here = i < len(shown)
            self.put(head, text=intel.side_name(sides[shown[i]], sides) if here else "", fill=INKS[shown[i] if here else 0])
            self.coords(head, right(i), 64)
        table = {}
        for m in (snap["men"] + snap["hulls"]) if snap else ():
            if not m["dead"] and not m["surrendered"] and m["team"] in sides:
                table.setdefault((m["man"], m["kind"]), {}).setdefault(m["team"], 0)
                table[m["man"], m["kind"]][m["team"]] += 1
        rows = []
        for key in sorted(table, key=lambda k: (k[0], k[1])):
            names = intel.SOLDIERS if key[0] else intel.VEHICLES
            counts = [table[key].get(sides[j], 0) for j in shown]
            rows.append((key, ((18, intel.name(names, key[1]), TEXT if not key[0] else MUTED, "w"),
                               *((right(i), str(n) if n else "·", TEXT if n else DIM, "e") for i, n in enumerate(counts))),
                         False))
        self.put(self.note, text="click a row to select yours" if rows else "")
        self.fill(rows)


class AreaCard(Card):
    """Commands for everyone inside a circle, and quick ways to select units."""
    ICON, TITLE, HEIGHT = "pin", "Area tools and quick select", 330

    def build(self):
        self.label(18, 66, "CIRCLE", 11, DIM, BOLD)
        self.sizes = {r: self.chip(76 + i * 56, 53, 50, f"{r} m", lambda r=r: self.size(r), height=26)
                      for i, r in enumerate((15, 30, 50, 100, 200))}
        self.label(18, 98, "ACTS ON", 11, DIM, BOLD)
        self.whose = {k: self.chip(76 + i * 94, 85, 88, t, lambda k=k: self.who(k), height=26)
                      for i, (k, t) in enumerate((("own", "You"), ("foe", "Enemy"), ("all", "Everyone")))}
        self.tools = {}
        names = (("Kill", "kill"), ("Surrender", "surrender"), ("Recruit", "recruit"), ("Disarm", "disarm"),
                 ("Stop tracks", "immobilise"), ("Heal", "heal"), ("Repair", "repair"), ("Rearm", "rearm"),
                 ("Promote", "promote"))
        for i, (text, command) in enumerate(names):
            self.tools[command] = self.chip(18 + i % 3 * 114, 120 + i // 3 * 32, 108, text,
                                            lambda t=text, c=command: self.tool(t, c), height=28)
        self.label(18, 232, "SELECT YOUR", 11, DIM, BOLD)
        fits = lambda m: m["hp"] < (100.0 if m["man"] else m["max"]) * 0.6
        kinds = (("Everything", lambda m: True), ("Soldiers", lambda m: m["man"]), ("Vehicles", lambda m: not m["man"]),
                 ("Tanks", lambda m: not m["man"] and m["kind"] in intel.TANKS),
                 ("Artillery", lambda m: not m["man"] and m["kind"] in intel.GUNS),
                 ("Aircraft", lambda m: not m["man"] and m["kind"] in intel.AIRCRAFT),
                 ("Wounded", fits), ("Low on ammo", lambda m: m["man"] and m["mags"] <= 1),
                 ("In view", self.in_view))
        for i, (text, test) in enumerate(kinds):
            self.chip(18 + i % 3 * 114, 243 + i // 3 * 28, 108, text, lambda t=test: self.choose(t), height=25)
        self.size(50)
        self.who("foe")

    def in_view(self, m):
        x, y = self.desk.map.to_screen(m["x"], m["z"])
        return 0 <= x <= self.desk.map.size and 0 <= y <= self.desk.map.size

    def size(self, r):
        self.desk.area_r = r
        for k, c in self.sizes.items():
            c.set(k == r)

    def who(self, key):
        self.desk.area_whose = key
        for k, c in self.whose.items():
            c.set(k == key)

    def tool(self, text, command):
        armed = self.desk.armed
        if armed and armed[1] == "area" and armed[2] == command:
            return self.desk.disarm()
        self.desk.arm(f"{text} within the circle", "area", command)

    def choose(self, test):
        snap = self.core.snap
        if not snap:
            return self.core.toast("Start a battle first.", "warn")
        ids = {m["id"] for m in snap["men"] + snap["hulls"] if intel.owned(m, snap) and not m["dead"] and test(m)}
        self.desk.select(ids)
        self.core.toast(f"{len(ids)} selected" if ids else "None of yours fit that", "ok" if ids else "warn")

    def refresh(self, snap):
        armed = self.desk.armed
        for command, chip in self.tools.items():
            chip.set(bool(armed and armed[1] == "area" and armed[2] == command))


class AlertCard(Card):
    ICON, TITLE, HEIGHT = "error", "Warnings", 130

    def build(self):
        self.lines(66, 1, 19)
        self.put(self.label(18, 66, "", 13, MUTED), text="When a base is attacked or an enemy strike is ready:")
        self.sound, self.halt = self.row(84, 30, ["Sound", "Pause the battle"], [self.flip_sound, self.flip_pause])

    def flip_sound(self):
        self.core.alert_sound = not self.core.alert_sound
        self.desk.save()

    def flip_pause(self):
        self.core.alert_pause = not self.core.alert_pause
        self.desk.save()

    def refresh(self, snap):
        self.sound.set(self.core.alert_sound)
        self.halt.set(self.core.alert_pause)


class LaunchCard(Card):
    """Starts a battle from the main menu with the menu's own options; restarts or leaves one."""
    ICON, TITLE, HEIGHT = "power", "New battle", 568

    def build(self):
        self.pick = {"field": 9, "seats": (3, 1), "general": BOTS[0][1], "faction": 0, "enemy": 1, "tickets": 0, "supply": 100, "fog": True}
        self.chips = []
        y = 64
        for title, key, options, per in (
                ("BATTLEFIELD", "field", intel.MAPS, 3),
                ("SIDES", "seats", tuple((t.replace("six-way battle", "Six-way"), k) for k, t in LAYOUTS.items()), 3),
                ("ENEMY GENERALS", "general", BOTS, 3),
                ("YOU PLAY", "faction", tuple((t, i) for i, t in enumerate(intel.FACTIONS)), 3),
                ("ENEMY SUPPLY", "supply", (("50%", 50), ("100%", 100), ("150%", 150), ("200%", 200)), 4),
                ("TICKETS", "tickets", (("Default", 0), ("200", 200), ("400", 400), ("800", 800)), 4)):
            self.label(18, y, title, 11, DIM, BOLD)
            y += 9
            width = (self.width - 36 - 6 * (per - 1)) / per
            for i, (text, value) in enumerate(options):
                c = self.chip(18 + i % per * (width + 6), y + i // per * 29, width, text,
                              lambda k=key, v=value: self.choose(k, v), height=25)
                self.chips.append((key, value, c))
            y += 29 * ((len(options) - 1) // per + 1) + 12
        self.go = self.chip(18, y - 2, self.width - 36, "", self.start, height=32, style=ON)
        self.row(y + 38, 28, ["Restart this battle", "Leave to the menu"],
                 [lambda: self.core.do("restart"), lambda: self.core.do("quit_battle")], confirm=True)
        self.choose("fog", True)

    def choose(self, key, value):
        self.pick[key] = value
        for k, v, c in self.chips:
            c.set(self.pick[k] == v)

    def start(self):
        if self.core.state != "menu":
            return self.core.toast("Leave this battle first: a new one starts from the main menu.", "warn")
        pick = dict(self.pick)
        pick["enemy"] = next(i for i in (1, 0, 2) if i != pick["faction"])
        self.core.do("new_battle", **pick)

    def refresh(self, snap):
        self.go.set(text="Start the battle" if self.core.state == "menu" else "Start (from the main menu)")


class LinkCard(ListCard):
    """What the state reader sees, unfiltered, and every change of state with its time."""
    ICON, TITLE, TOP, ROWS = "live", "Connection", 72, 17
    HEIGHT = TOP + ROWS * 22 + 2

    def build(self):
        self.build_list()

    def refresh(self, snap):
        core, info = self.core, self.core.info
        link, game, window = info.get("link") or {}, core.link, core.window
        yes = lambda x: "yes" if x else "no"
        facts = [("State", intel.STATES[core.state][0]),
                 ("Battle runs in", f"{game.role}, pid {game.pid}" if game else "nothing"),
                 ("Game window", f"pid {window.pid}" if window else "the same process" if game else "not running")]
        if link.get("is_child"):
            facts += [("Local server port", f"127.0.0.1:{link.get('port')}"),
                      ("Window has joined", yes(link.get("had_window"))), ("Held by the window", yes(link.get("held")))]
        if snap:
            facts += [("Clock is moving", yes(core.rate and core.rate > 0.01)),
                      ("Paused by", "nothing" if core.state != "paused" else "the pause menu" if info.get("menu_open")
                       else "the tactical pause or the trainer"),
                      ("Sides", ", ".join(core.sides.names.values()) or str(len(core.sides))),
                      ("Computer generals", ", ".join(str(a.get("title") or "?") for a in snap["ai"].values()) or "none")]
        rows = [(None, ((18, a, MUTED, "w"), (350, clip(b, 34), TEXT, "e")), False) for a, b in facts]
        rows.append((None, ((18, "STATE CHANGES", DIM, "w"),), False))
        for when, state in reversed(core.states):
            rows.append((None, ((18, time.strftime("%H:%M:%S", time.localtime(when)), DIM, "w"),
                                (84, intel.STATES[state][0], TEXT, "w")), False))
        self.fill(rows)


class ReportCard(Card):
    """Writes the battle so far to a folder the user can open in a spreadsheet."""
    ICON, TITLE, HEIGHT = "info", "Battle report", 138

    def build(self):
        self.text = self.lines(68, 2, 19)
        self.row(96, 28, ["Save report", "Open the folder"], [self.save, self.open])

    def save(self):
        snap = self.core.snap
        if not snap:
            return self.core.toast("Start a battle first.", "warn")
        path = write_report(self.core, snap)
        self.core.toast(f"Saved {path.name}")

    def open(self):
        REPORTS.mkdir(exist_ok=True)
        os.startfile(REPORTS)

    def refresh(self, snap):
        n = len(self.core.history.samples)
        self.put(self.text[0], text=f"{len(self.core.history.events)} events and {n} seconds of numbers")
        self.put(self.text[1], text="Saved as tables: events, trends and the roster")


CARDS = (MapCard, BattleCard, SpawnCard, TemplateCard, TroopSwitches, SelectionCard, HullSwitches, WarSwitches, OrdersCard,
         ForcesCard, PlayersCard, EconomyCard, FoeSwitches, TuningCard, OutlookCard, FeedCard, AreaCard, RosterCard, SitesCard,
         ChartCard, SquadCard, ArmyCard, GeneralCard, LaunchCard, LinkCard, GameCard, HotkeyCard, PresetCard,
         AlertCard, ReportCard)


# ============================================================================ the desk
class CommandCenter(tk.Frame):
    def __init__(self, window, width, height, columns):
        super().__init__(window.root, bg=BACKGROUND, width=width, height=height)
        self.pack_propagate(False)
        self.window, self.core = window, window.core
        self.icons, self.frames = window.icons, window.frames
        self.selected, self.site = set(), None
        self.armed = None                        # (title, command, spawn item or None, hint)
        self.aimed = None                        # what the game window is waiting for a click for
        self.clicks = queue.SimpleQueue()        # (start, end) of clicks in the game window
        self.spawn_side, self.spawn_n, self.spawn_every = 0, 1, 0
        self.area_r, self.area_whose = 50, "foe"
        self.groups = [set() for _ in range(5)]
        self.presets = [None] * 3
        self.seen_toast = 0
        self.columns = columns

        self.head = Surface(self, width, HEADER, BACKGROUND)
        self.head.pack(side="top", anchor="w")
        self.foot = Surface(self, width, FOOTER, BACKGROUND)
        self.foot.pack(side="bottom", anchor="w")
        self.body = Surface(self, width, height - HEADER - FOOTER, BACKGROUND, yscrollincrement=1)
        self.body.pack(side="top", anchor="w")
        self.toasts = []
        self._header()
        self._footer()
        self.cards = [make(self) for make in CARDS]
        self.map = self.cards[0].map
        self.places = [self.body.create_window(0, 0, window=c, anchor="nw") for c in self.cards]
        self.page_moved = 0.0
        self.bind_all("<MouseWheel>", self.wheel)
        self.thumb = self.body.create_rectangle(0, 0, 0, 0, fill="#3b495e", outline="")
        self.arrange(width, height, columns)

    @staticmethod
    def width_for(columns):
        return GAP + columns * (CARD + GAP) + 8

    # ---- frame
    def _header(self):
        v = self.head
        self.art = self._faded()
        v.create_image(0, 0, anchor="nw", image=self.art)
        self.window._header_status(v, 35, 91)
        self.said = [v.label(0, 34 + i * 24, "", 15 if i == 0 else 13, TEXT, BOLD if i == 0 else UI, "e")
                     for i in range(3)]

    def _faded(self):
        """The banner with its right edge faded into the window colour."""
        import numpy as np
        src = self.window.banner
        w, h = src.width(), src.height()
        raw = src.tk.call(src, "data", "-format", "ppm")
        raw = raw if isinstance(raw, bytes) else bytes(raw, "latin-1") if isinstance(raw, str) else bytes(raw)
        a = np.frombuffer(raw[-w * h * 3:], np.uint8).reshape(h, w, 3).astype(np.float32)
        fade = np.clip((w - np.arange(w)) / 260.0, 0, 1)[None, :, None] ** 1.5
        back = np.array([int(BACKGROUND[i:i + 2], 16) for i in (1, 3, 5)], np.float32)
        out = (a * fade + back * (1 - fade)).astype(np.uint8)
        return tk.PhotoImage(master=self, data=b"P6 %d %d 255\n" % (w, h) + out.tobytes(), format="ppm")

    def _footer(self):
        v, w = self.foot, self.window
        self.meter = [v.create_polygon(x, 33, x + 5, 19, x + 10, 19, x + 5, 33, fill=EDGE, outline="")
                      for x in range(18, 72, 9)]
        self.enabled = v.label(88, 26, "", 14, MUTED, BOLD)
        v.create_line(216, 17, 216, 35, fill=EDGE)
        w._action(v, 222, 26, "power", "Disable all", w._disable_all)
        v.create_line(346, 17, 346, 35, fill=EDGE)
        v.label(362, 26, "Width", 13, MUTED)
        self.sizes = {n: Chip(v, 404 + (n - 3) * 32, 13, 28, str(n), lambda n=n: w.set_columns(n), height=26)
                      for n in range(3, 8)}
        v.label(580, 26, "Side", 13, MUTED)
        self.docks = {s: Chip(v, 612 + i * 58, 13, 54, s.title(), lambda s=s: w.set_side(s), height=26)
                      for i, s in enumerate(("left", "right"))}
        v.create_line(740, 17, 740, 35, fill=EDGE)
        w._action(v, 748, 26, "collapse", "Full view", lambda: w.show("full"))
        w._action(v, 862, 26, "collapse", "Compact", lambda: w.show("compact"))
        self.pin = Switch(v, 972, 26, 195, w._pin, self.frames, bg=BACKGROUND, icon=self.icons["pin"],
                          title="Always on top")
        v.create_line(1180, 17, 1180, 35, fill=EDGE)
        v.label(1194, 26, "Solid", 13, MUTED)
        self.glass = {p: Chip(v, 1236 + i * 50, 13, 46, f"{p}%", lambda p=p: self.see_through(p), height=26)
                      for i, p in enumerate((100, 85, 70, 50))}
        self.glass[self.window.opacity].set(True)

    def see_through(self, percent):
        self.window.set_opacity(percent)
        for p, chip in self.glass.items():
            chip.set(p == percent)

    def arrange(self, width, height, columns):
        """Pack the cards into columns, always extending the shortest one."""
        self.columns = columns
        self.body.yview_moveto(0)
        self.configure(width=width, height=height)
        self.head.configure(width=width)
        self.foot.configure(width=width)
        self.view_height = height - HEADER - FOOTER
        self.body.configure(width=width, height=self.view_height)
        ends = [4] * columns
        for card, place in zip(self.cards, self.places):
            span = min(card.SPAN, columns)
            at = min(range(columns - span + 1), key=lambda c: (max(ends[c:c + span]), c))
            y = max(ends[at:at + span])
            self.body.coords(place, GAP + at * (CARD + GAP), y)
            ends[at:at + span] = [y + card.HEIGHT + GAP] * span
        self.total = max(ends)
        self.body.configure(scrollregion=(0, 0, width, max(self.total, self.view_height)))
        for i, item in enumerate(self.said):
            self.head.coords(item, width - 24, 34 + i * 25)
        self._thumb()

    def wheel(self, e):
        """The wheel, wherever the pointer is. Lists and the map use it first, except while the page
        is already moving: then whatever slides under the pointer must not catch it."""
        if self.window.mode != "command":
            return
        now = time.monotonic()
        if now - self.page_moved > 0.4:
            if e.widget is self.map:
                return self.map.zoom(e)
            if isinstance(e.widget, ListCard) and e.widget.scroll(e):
                return
        self.page_moved = now
        self.body.yview_scroll(-e.delta, "units")
        self._thumb()

    def _thumb(self):
        a, b = self.body.yview()
        top = self.body.canvasy(0)
        x = self.columns * (CARD + GAP) + GAP + 1
        if b - a > 0.999:
            self.body.coords(self.thumb, 0, 0, 0, 0)
        else:
            self.body.coords(self.thumb, x, top + a * self.view_height, x + 4, top + b * self.view_height)

    def shown(self, chosen=None):
        """Positions in core.sides that fit in a card's columns: you, then the enemies. With more
        than two enemies it's the chosen one (by default the one aimed at) and the next."""
        sides = self.core.sides
        if len(sides) <= MOST_SIDES:
            return list(range(len(sides)))
        if chosen is None:
            chosen = sides.index(self.core.target) if self.core.target in sides[1:] else 1
        first = max(1, chosen)
        return [0, first, first % (len(sides) - 1) + 1]

    def aim_text(self):
        """Who "the enemy" means right now."""
        sides, foes = self.core.sides, self.core.rivals()
        return ("Both enemies" if len(foes) == 2 else "All enemies") if len(foes) > 1 else intel.side_name(foes[0], sides)

    # ---- selection and placing
    def sites(self):
        snap = self.core.snap
        return snap["bases"] + snap["sheds"] if snap else []

    def site_info(self):
        snap = self.core.snap
        if self.site is None or not snap:
            return None
        for what, seq in (("site", self.sites()), ("flag", snap["flags"])):
            for b in seq:
                if b["id"] == self.site:
                    return what, b
        return None

    def select(self, ids, site=None, add=False):
        self.selected = self.selected | ids if add else set(ids)
        self.site = None if ids else site
        self.refresh()

    def arm(self, title, command, item=None, hint=""):
        if not self.core.snap:
            return self.core.toast("Start a battle first.", "warn")
        if command in ("order", "teleport") and not self.selected:
            return self.core.toast("Select units on the map first.", "warn")
        self.armed = (title, command, item, hint)
        self.refresh()

    def aim(self):
        """Whatever waits for a click on the map takes one in the game window as well."""
        aim, key = self.core.aim, self.armed and (*self.armed[:3], self.area_r)
        if key == self.aimed:
            if key and not aim.armed and not aim.failed:      # right click in the game
                self.disarm()
            return
        self.aimed = key
        if not key:
            return aim.disarm()
        _, command, item, _ = self.armed
        aim.arm(lambda start, end: self.clicks.put((start, end)),
                self.area_r if command == "area" else SIZE.get(item[0]) or max(2.0, item[3] / 2) if command == "spawn" else 4.0)

    def arm_spawn(self, item):
        if self.armed and self.armed[2] is item:
            return self.disarm()
        self.core.last_spawn = {"item": item, "count": 1 if item[1] == "plan" else self.spawn_n,
                                "team": self.core.sides[min(self.spawn_side, len(self.core.sides) - 1)]}
        self.arm(item[0], "spawn", item, ", or drag to give it a direction" if item[1] in LANES else "")

    def disarm(self):
        self.armed = None
        self.refresh()

    def fire(self, start, end):
        """The map was clicked while something was armed."""
        _, command, item, _ = self.armed
        if command == "area":
            return self.core.do("area", tool=item, at=end, radius=self.area_r, whose=self.area_whose)
        if command == "spawn":
            team = self.core.sides[min(self.spawn_side, len(self.core.sides) - 1)]
            plan = item[1] == "plan"             # a whole position: once, and one click only
            self.core.last_spawn = {"item": item, "team": team, "count": 1 if plan else self.spawn_n}
            if plan:
                self.core.do("spawn", item=item, at=start, to=end, team=team)
                self.disarm()
            elif self.spawn_every:
                self.core.do("wave", item=item, at=start, team=team, count=self.spawn_n, every=self.spawn_every)
            else:
                self.core.do("spawn", item=item, at=start, to=end, team=team, count=self.spawn_n)
        else:
            self.core.do(command, at=end, ids=set(self.selected))
            self.disarm()

    # ---- switches and presets
    def toggle(self, key):
        self.window.toggle(key)

    def save_preset(self, i):
        core = self.core
        self.presets[i] = {"flags": [k for k, on in core.flags.items() if on],
                           "tune": [[*k, x] for k, x in core.tune.items() if x != 1.0]}
        core.toast(f"Saved as preset {i + 1}")
        self.save()

    def load_preset(self, i):
        p = self.presets[i]
        if not p:
            return self.core.toast(f"Preset {i + 1} is empty. Set things up, then press Save.", "warn")
        for key in self.core.flags:
            self.core.flags[key] = key in p["flags"]
        for key in self.core.tune:
            self.core.tune[key] = 1.0
        for side, stat, x in p["tune"]:
            if (side, stat) in self.core.tune:
                self.core.tune[side, stat] = float(x)
        self.core.toast(f"Preset {i + 1} loaded")

    def save(self):
        self.window.save()

    # ---- refresh
    def refresh(self):
        if self.map.pan:                     # nothing else may take time while the map is dragged
            return self.map.refresh()
        snap = self.core.snap
        if snap:
            alive = {m["id"] for m in snap["men"] + snap["hulls"] if not m["dead"]}
            self.selected &= alive
        else:
            self.selected.clear()
            self.site = self.armed = None
        self.aim()
        while not self.clicks.empty():
            click = self.clicks.get()
            if self.armed:
                self.fire(*click)
        for card in self.cards:
            card.refresh(snap)
        on = sum(self.core.flags.values())
        for i, bar in enumerate(self.meter):
            self.foot.itemconfigure(bar, fill=ORANGE if i < on else "#3b495e")
        self.foot.itemconfigure(self.enabled, text=f"{on} of {len(self.core.flags)} on", fill=ORANGE if on else MUTED)
        for n, chip in self.sizes.items():
            chip.set(n == self.columns)
        for s, chip in self.docks.items():
            chip.set(s == self.window.side)
        self.pin.set(self.window.pinned)
        self._say()

    def _say(self):
        now = time.monotonic()
        for n, text, tone in list(self.core.toasts):
            if n > self.seen_toast:
                self.seen_toast = n
                self.toasts = [(now + 6, text, tone)] + self.toasts[:2]
        self.toasts = [t for t in self.toasts if t[0] > now]
        for i, item in enumerate(self.said):
            t = self.toasts[i] if i < len(self.toasts) else None
            self.head.itemconfigure(item, text=clip(t[1], 70) if t else "",
                                    fill=(TONES[t[2]] if i == 0 else DIM) if t else TEXT)


def write_report(core, snap):
    """Three CSV tables in battle_reports/<date and time>/."""
    folder = REPORTS / time.strftime("%Y-%m-%d %H.%M.%S")
    folder.mkdir(parents=True, exist_ok=True)
    names = [intel.side_name(t, snap["sides"]) for t in snap["sides"]]

    def table(name, head, rows):
        with open(folder / name, "w", newline="", encoding="utf-8-sig") as f:
            out = csv.writer(f)
            out.writerow(head)
            out.writerows(rows)

    table("events.csv", ("clock", "event", "x", "z"),
          [(clock(e["clock"]) if e["clock"] is not None else "", e["text"],
            *(round(c) for c in e["at"] or ())) for e in list(core.history.events)])
    keys = ("supply", "manpower", "men", "hulls", "tickets")
    table("trends.csv", ["battle second"] + [f"{n} {k}" for k in keys for n in names],
          [[round(s["sim"])] + [round(v, 1) if v is not None else "" for k in keys
                                for v in (s.get(k) or [""] * len(names))] for s in list(core.history.samples)])
    table("roster.csv", ("side", "name", "type", "rank", "kills", "vehicles destroyed", "hp", "alive"),
          [(intel.owner_name(m, snap), m["name"],
            intel.name(intel.SOLDIERS if m["man"] else intel.VEHICLES, m["kind"]),
            intel.name(intel.RANKS, m.get("rank"), "") if m["man"] else "", m.get("kills", ""), m.get("wrecks", ""),
            round(m["hp"]), "no" if m["dead"] else "yes") for m in snap["men"] + snap["hulls"]])
    return folder


def load_settings():
    try:
        data = json.loads(SETTINGS.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(data):
    try:
        SETTINGS.write_text(json.dumps(data, indent=1), encoding="utf-8")
    except OSError:
        pass

