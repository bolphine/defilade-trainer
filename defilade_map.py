"""The live battlefield map of the command center."""
import math
import tkinter as tk
import zlib

import defilade_intel as intel
from defilade_ui import (BACKGROUND, BOLD, DIM, EDGE, FIELD, GREEN, MONO, MUTED, ORANGE, TEXT, UI, Surface)

# You, first enemy, second enemy, ... Checked for colour blindness; every side also has its own
# shape (circle, diamond, square) and is named wherever it is counted.
MARKS = ("#3d9fd6", "#e0626b", "#c2931f", "#a07bd0", "#4aa886", "#c27a4e")
INKS = ("#77cfff", "#ff858b", "#f0c66a", "#c9aef0", "#86dcbc", "#e8a981")      # the same sides in text
NEUTRAL = "#9aa8bd"
ALLY = ("#a9d3e8", "#cdeaf8")                              # the other players on your side: mark, text
GROUND = {1: (30, 31, 38), 2: (22, 34, 33), 3: (34, 41, 52)}
OUTSIDE, GRID = (16, 21, 30), (40, 49, 64)
TUNNEL = (104, 84, 150)
PARK, ROAD, BLOCK, TALL, HOUSE, TRENCH = ((28, 49, 45), (62, 73, 92), (44, 55, 74), (57, 70, 93),
                                          (108, 124, 152), (150, 106, 62))
TILE = 256                                                 # pixels along the side of a ground tile
LAYERS = (("own", "You"), ("foe", "Enemy"), ("names", "Names"), ("orders", "Orders"),
          ("cover", "Cover"), ("trench", "Trenches"), ("heat", "AI heat"), ("view", "Camera"), ("graves", "Losses"), ("plans", "Plans"))


def side_colour(team, sides, text=False):
    if team not in sides:
        return NEUTRAL
    return (INKS if text else MARKS)[min(sides.index(team), len(MARKS) - 1)]


def unit_colour(m, snap, text=False):
    """Colour of a unit or building: its side's, or the paler blue of an ally's."""
    if m["team"] == snap["team"] and not intel.owned(m, snap):
        return ALLY[text]
    return side_colour(m["team"], snap["sides"], text)


class MapView(Surface):
    """Drag with the right or middle button to pan, wheel to zoom, left button acts."""

    def __init__(self, parent, size, desk):
        super().__init__(parent, size, size, FIELD, cursor="crosshair", takefocus=True)
        self.size, self.desk, self.core = size, desk, desk.core
        self.layers = {k: k not in ("names", "heat", "plans") for k, _ in LAYERS}
        self.scale, self.cx, self.cz = size / 1480.0, 0.0, 0.0    # pixels per metre, centre
        self.ground = None                       # the terrain being shown
        self.key = self.stamps = self.shapes = self.painter = None
        self.seen_works, self.works_stamp = False, 0
        self.store, self.placed, self.ahead = {}, {}, []      # painted tiles, those on screen, those wanted
        self.ox = self.oy = 0                    # map pixel at the top left corner
        self.hits = []
        self.press = self.pan = self.mouse = None
        self.pending = False
        self.empty = self.label(size / 2, size / 2, "", 16, DIM, BOLD, "center", tags="over")
        for seq, fn in (("<Motion>", self._motion), ("<Leave>", self._leave),
                        ("<ButtonPress-1>", self._down), ("<B1-Motion>", self._drag),
                        ("<ButtonRelease-1>", self._up), ("<Double-Button-1>", self._double),
                        ("<Escape>", lambda e: desk.disarm())):
            self.bind(seq, fn)
        for b in (2, 3):
            self.bind(f"<ButtonPress-{b}>", self._pan_start)
            self.bind(f"<B{b}-Motion>", self._pan_move)
            self.bind(f"<ButtonRelease-{b}>", self._pan_end)

    # ---- coordinates
    def to_screen(self, x, z):
        return x * self.scale - self.ox, z * self.scale - self.oy

    def to_world(self, sx, sy):
        return self.cx + (sx - self.size / 2) / self.scale, self.cz + (sy - self.size / 2) / self.scale

    def fit(self):
        half = self.core.terrain.half if self.core.terrain else 726.0
        self.scale, self.cx, self.cz = round(self.size / (2 * half + 24), 6), 0.0, 0.0
        self.refresh(True)

    def look(self, x, z, scale=None):
        self.cx, self.cz = x, z
        if scale:
            self.scale = max(self.scale, scale)
        self.refresh(True)

    def resize(self, size):
        self.scale *= size / self.size
        self.size = size
        self.configure(width=size, height=size)
        self.coords(self.empty, size / 2, size / 2)
        self.refresh(True)

    # ---- the ground: square tiles, painted once and then only moved about
    def _pixels(self):
        """Everything that is a rectangle, in whole pixels at this scale, in painting order."""
        import numpy as np
        t, s, shapes = self.core.terrain, self.scale, []

        def add(rows, colour, least=1):
            r = np.asarray(rows, float).reshape(-1, 4) * s
            if len(r):
                r[:, 2:] = r[:, :2] + np.maximum(r[:, 2:], least)
                shapes.append((np.rint(r).astype(int), colour))

        h, lines = t.half, [k * 100 for k in range(-int(t.half // 100), int(t.half // 100) + 1)]
        add([(-h, -h, 2 * h, 2 * h)], GROUND.get(t.style, GROUND[1]))
        add([(k, -h, 0, 2 * h) for k in lines] + [(-h, k, 2 * h, 0) for k in lines], GRID)
        add(list(t.parks), PARK)
        before_roads = len(shapes)
        if self.layers["cover"] and len(t.boxes):
            boxes = np.asarray(t.boxes, float).reshape(-1, 5)
            tall = boxes[:, 4] != 0
            add(boxes[~tall, :4], BLOCK, 0)
            add(boxes[tall, :4], TALL, 0)
        add(list(t.buildings), HOUSE, 2)
        works = self.core.works
        if self.layers["trench"] and works and works.tunnels:
            c = works.cell
            add([(x - c / 2, z - c / 2, c, c) for x, z in works.tunnels], TUNNEL, 2)
        return shapes, before_roads

    def _tile(self, ix, iz):
        """One painted tile, from the store if it has been painted before."""
        import numpy as np
        photo = self.store.pop((self.key, ix, iz), None)
        if photo is None:
            img = np.empty((TILE, TILE, 3), np.uint8)
            img[:] = OUTSIDE
            left, top = ix * TILE, iz * TILE
            shapes, before_roads = self.shapes
            for n, (rects, colour) in enumerate(shapes):
                if n == before_roads and len(self.core.terrain.roads):
                    self._roads(img, self.core.terrain.roads, left, top)
                r = rects - (left, top, left, top)
                r = r[(r[:, 0] < TILE) & (r[:, 1] < TILE) & (r[:, 2] > 0) & (r[:, 3] > 0)]
                for x0, y0, x1, y1 in np.maximum(r, 0).tolist():
                    img[y0:y1, x0:x1] = colour
            works, heat, half = self.core.works, self.core.heat, self.core.terrain.half
            if self.layers["trench"] and works and works.trenches is not None:
                self._overlay(img, works.trenches, half, np.array(TRENCH), 1.0, left, top)
            if self.layers["heat"] and heat is not None and heat.max() > 0:
                self._overlay(img, heat / heat.max(), half, np.array((224, 98, 107)), 0.65, left, top)
            photo = tk.PhotoImage(master=self, data=b"P6 %d %d 255\n" % (TILE, TILE) + img.tobytes(), format="ppm")
        self.store[self.key, ix, iz] = photo             # newest last; the oldest are dropped first
        while len(self.store) > 360:
            del self.store[next(iter(self.store))]
        return photo

    def _roads(self, img, segs, left, top):
        import numpy as np
        a, b = segs[:, :2] * self.scale - (left, top), segs[:, 2:4] * self.scale - (left, top)
        near = ((np.maximum(a, b) > -40) & (np.minimum(a, b) < TILE + 40)).all(1)
        a, b = a[near], b[near]
        if not len(a):
            return
        width = max(2, int(5 * self.scale))
        if width > 5:                                    # wide roads: every pixel near the middle line
            reach = width / 2
            for (ax, ay), (bx, by) in zip(a.tolist(), b.tolist()):
                x0, x1 = max(0, int(min(ax, bx) - reach)), min(TILE, int(max(ax, bx) + reach) + 2)
                y0, y1 = max(0, int(min(ay, by) - reach)), min(TILE, int(max(ay, by) + reach) + 2)
                if x0 >= x1 or y0 >= y1:
                    continue
                px, py = np.arange(x0, x1) - ax, (np.arange(y0, y1) - ay)[:, None]
                vx, vy = bx - ax, by - ay
                along = np.clip((px * vx + py * vy) / max(vx * vx + vy * vy, 1e-9), 0.0, 1.0)
                img[y0:y1, x0:x1][(px - along * vx) ** 2 + (py - along * vy) ** 2 <= reach * reach] = ROAD
            return
        step = max(1.0, width / 3)
        count = np.maximum(1, np.ceil(np.hypot(*(b - a).T) / step)).astype(int) + 1
        which = np.repeat(np.arange(len(a)), count)
        along = (np.arange(len(which)) - np.repeat(np.cumsum(count) - count, count)) / (count[which] - 1)
        pts = np.rint(a[which] + (b - a)[which] * along[:, None]).astype(int)
        pts = pts[((pts > -width) & (pts < TILE + width)).all(1)]
        r = width / 2
        for dy in range(-(width // 2), width - width // 2):
            for dx in range(-(width // 2), width - width // 2):
                if width > 3 and dx * dx + dy * dy > r * r:
                    continue
                x, y = pts[:, 0] + dx, pts[:, 1] + dy
                ok = (x >= 0) & (x < TILE) & (y >= 0) & (y < TILE)
                img[y[ok], x[ok]] = ROAD

    def _overlay(self, img, grid, half, colour, strength, left, top):
        """Blend a square world grid (0..1 or bool) over a tile."""
        import numpy as np
        cells = grid.shape[0]
        at = lambda first: np.floor(((np.arange(TILE) + first + 0.5) / self.scale + half)
                                    / (2 * half) * cells).astype(int)
        xs, zs = at(left), at(top)
        okx, okz = (xs >= 0) & (xs < cells), (zs >= 0) & (zs < cells)
        if not okx.any() or not okz.any() or not grid[zs[okz][0]:zs[okz][-1] + 1, xs[okx][0]:xs[okx][-1] + 1].any():
            return                                       # nothing of it on this tile
        alpha = grid[np.clip(zs, 0, cells - 1)[:, None], np.clip(xs, 0, cells - 1)[None, :]]
        alpha = alpha * (okx[None, :] & okz[:, None])
        where = alpha > 0
        a = (alpha[where].astype(np.float32) * strength)[:, None]
        img[where] = (img[where] * (1 - a) + colour * a).astype(np.uint8)

    def _stamps(self):
        """What the changing layers look like now. Held still during a drag, which stays smooth."""
        if self.pan is None or self.stamps is None:
            works, heat = self.core.works, self.core.heat
            if works is not self.seen_works:
                self.seen_works = works
                dug = works.trenches if works else None
                self.works_stamp = (0 if dug is None else zlib.crc32(dug.tobytes()),
                                    tuple(works.tunnels) if works else ())
            self.stamps = (self.works_stamp if self.layers["trench"] else 0, id(heat) if self.layers["heat"] else 0)
        return self.stamps

    def _place(self):
        """Put the tiles where the view needs them. Returns how far the picture moved."""
        s, size, half = self.scale, self.size, self.core.terrain.half
        ox, oy = round(self.cx * s - size / 2), round(self.cz * s - size / 2)
        dx, dy = self.ox - ox, self.oy - oy
        self.ox, self.oy = ox, oy
        key = (s, self.layers["cover"], self._stamps())
        if key != self.key:
            self.key, self.shapes = key, None
            self.delete("ground")
            self.placed = {}
            self.shapes = self._pixels()
        elif dx or dy:
            self.move("ground", dx, dy)
        x0, x1, y0, y1 = ox // TILE, (ox + size - 1) // TILE, oy // TILE, (oy + size - 1) // TILE
        for at in [at for at in self.placed if not (x0 - 2 <= at[0] <= x1 + 2 and y0 - 2 <= at[1] <= y1 + 2)]:
            self.delete(self.placed.pop(at))
        for iz in range(y0, y1 + 1):
            for ix in range(x0, x1 + 1):
                self._put(ix, iz)
        edge = half * s                              # neighbours, painted one by one between frames
        self.ahead = [(ix, iz) for iz in range(y0 - 1, y1 + 2) for ix in range(x0 - 1, x1 + 2)
                      if (ix, iz) not in self.placed and -edge < (ix + 1) * TILE and ix * TILE < edge
                      and -edge < (iz + 1) * TILE and iz * TILE < edge]
        if self.ahead and self.painter is None:
            self.painter = self.after(4, self._paint_ahead)
        return dx, dy

    def _put(self, ix, iz):
        if (ix, iz) not in self.placed:
            self.placed[ix, iz] = self.create_image(ix * TILE - self.ox, iz * TILE - self.oy, anchor="nw",
                                                    image=self._tile(ix, iz), tags="ground")
            self.tag_lower(self.placed[ix, iz])

    def _paint_ahead(self):
        self.painter = None
        if self.ahead and self.key is not None:
            self._put(*self.ahead.pop())
            if self.ahead:
                self.painter = self.after(4, self._paint_ahead)

    # ---- everything that moves
    def refresh(self, force=False):
        core = self.core
        snap, t = core.snap, core.terrain
        if t is None or snap is None:
            if self.key is not None or force or not self.itemcget(self.empty, "text"):
                self.key, self.placed, self.ahead = None, {}, []
                self.delete("dyn", "ground", "tip")
            self.itemconfigure(self.empty, text="The map appears when a battle starts")
            return
        if self.ground is not t:
            self.ground, self.key, self.seen_works = t, None, False
            self.store.clear()
            self.itemconfigure(self.empty, text="")
            self.scale, self.cx, self.cz = round(self.size / (2 * t.half + 24), 6), 0.0, 0.0
        if self.key is None:
            self.itemconfigure(self.empty, text="")
        self._place()
        self._paint_units(snap)

    def _paint_units(self, snap):
        own, sides, desk, show = snap["team"], snap["sides"], self.desk, self.layers
        self.delete("dyn", "fixed")
        self.hits = []
        n, s = self.size, self.scale
        # drawn well past the edge, so that a drag has something to bring into view
        inside = lambda x, y, m=14: -m - 260 < x < n + m + 260 and -m - 260 < y < n + m + 260
        if show["view"]:
            self._camera()
        for b in snap["sheds"] + snap["bases"]:
            if not show["own" if b["team"] == own else "foe"]:
                continue
            x, y = self.to_screen(b["x"], b["z"])
            if not inside(x, y, 30):
                continue
            colour, base = unit_colour(b, snap), b["site"] == "base"
            r = 9 if base else 7
            chosen = desk.site == b["id"]
            self.create_rectangle(x - r, y - r, x + r, y + r, fill=colour if b["built"] else FIELD,
                                  outline=ORANGE if chosen else "#0b0f16" if b["built"] else colour,
                                  width=2, tags="dyn")
            sign = ("H" if b["main"] else "B") if base else b["name"][0]
            self.create_text(x, y, text=sign, font=(BOLD, -12 if base else -10), tags="dyn",
                             fill="#0b0f16" if b["built"] else colour)
            if b["hp"] < b["max"] * 0.995 or not b["built"]:
                self._bar(x, y + r + 4, 20, b["hp"] / b["max"])
            self.hits.append((x, y, "site", b))
        for f in snap["flags"]:
            x, y = self.to_screen(f["x"], f["z"])
            if not inside(x, y, 30):
                continue
            colour = side_colour(f["team"], sides)
            self.create_oval(x - 10, y - 10, x + 10, y + 10, fill=BACKGROUND,
                             outline=ORANGE if desk.site == f["id"] else colour, width=3, tags="dyn")
            self.create_text(x, y, text=f["letter"], font=(BOLD, -12), fill=side_colour(f["team"], sides, True),
                             tags="dyn")
            self.hits.append((x, y, "flag", f))
        if show["trench"] and self.core.works:
            for x, z, team in self.core.works.mines:
                x, y = self.to_screen(x, z)
                if inside(x, y):
                    colour = side_colour(team, sides)
                    self.create_line(x - 3, y - 3, x + 3, y + 3, fill=colour, width=2, tags="dyn")
                    self.create_line(x - 3, y + 3, x + 3, y - 3, fill=colour, width=2, tags="dyn")
        if show["graves"]:
            for when, x, z, team in self.core.history.graves:
                x, y = self.to_screen(x, z)
                if snap["clock"] - when < 180 and inside(x, y):
                    colour = side_colour(team, sides) if snap["clock"] - when < 60 else EDGE
                    self.create_text(x, y, text="+", font=(BOLD, -15), fill=colour, tags="dyn")
        if show["plans"]:
            self._plans(snap, sides, show)
        for d in snap["drops"]:
            x, y = self.to_screen(d["x"], d["z"])
            if inside(x, y, 30):
                self.create_rectangle(x - 6, y - 5, x + 6, y + 7, fill=GREEN, outline="#0b0f16", tags="dyn")
                self.create_arc(x - 9, y - 18, x + 9, y, start=0, extent=180, fill=GREEN, outline="#0b0f16", tags="dyn")
                self.create_text(x, y + 16, text=f"+{d['value']:.0f}", font=(UI, -11), fill=TEXT, tags="dyn")
        for wave in self.core.waves:
            x, y = self.to_screen(*wave["at"])
            if inside(x, y):
                self.create_oval(x - 14, y - 14, x + 14, y + 14, outline=side_colour(wave["team"], sides),
                                 dash=(3, 3), width=2, tags="dyn")
        units = snap["men"] + snap["hulls"]
        size = min(5.0, max(2.6, s * 2.2))
        for m in units:
            if m["dead"] or not show["own" if m["team"] == own else "foe"]:
                continue
            x, y = self.to_screen(m["x"], m["z"])
            if not inside(x, y):
                continue
            chosen = m["id"] in desk.selected
            colour = unit_colour(m, snap)
            if show["orders"] and chosen and m.get("to"):
                tx, ty = self.to_screen(m["to"][0], m["to"][2])
                self.create_line(x, y, tx, ty, fill=ORANGE, dash=(4, 3), arrow="last", tags="dyn")
            if chosen and m["man"] and len(desk.selected) == 1 and m.get("sight"):
                r = m["sight"] * s
                self.create_oval(x - r, y - r, x + r, y + r, outline=EDGE, dash=(4, 4), tags="dyn")
            if chosen:
                r = size + (6 if m["man"] else 9)
                self.create_oval(x - r, y - r, x + r, y + r, outline=ORANGE, width=2, tags="dyn")
            if m["man"]:
                self._man(x, y, size, m, sides.index(m["team"]) if m["team"] in sides else 2, colour)
            else:
                self._hull(x, y, max(6.0, s * 4.0), m, colour)
            if show["names"] and s > 1.1:
                self.create_text(x, y - size - 8, text=m["name"], font=(UI, -11), fill=TEXT, tags="dyn")
            self.hits.append((x, y, "unit", m))
        for a in snap["air"]:
            x, y = self.to_screen(a["x"], a["z"])
            if inside(x, y):
                self.create_text(x, y, text="✈" if a["what"] == "bomber" else "✕", tags="dyn",
                                 font=(BOLD, -18 if a["what"] == "bomber" else -12),
                                 fill=side_colour(a["team"], sides, True) if a["team"] >= 0 else ORANGE)
        self._scale_bar()
        self._cursor()
        self.tag_raise("over")

    def _plans(self, snap, sides, show):
        """An arrow from every squad to where it has been told to go, yours and theirs."""
        where = {}
        for m in snap["men"]:
            if m.get("squad") and not m["dead"]:
                c = where.setdefault(m["squad"], [0.0, 0.0, 0])
                c[0] += m["x"]
                c[1] += m["z"]
                c[2] += 1
        for ident, (sx, sz, n) in where.items():
            q = snap["squads"].get(ident)
            if not q or not q["to"] or not show["own" if q["team"] == sides[0] else "foe"]:
                continue
            x, y = self.to_screen(sx / n, sz / n)
            tx, ty = self.to_screen(q["to"][0], q["to"][2])
            if math.hypot(tx - x, ty - y) < 12:
                continue
            colour = side_colour(q["team"], sides)
            self.create_line(x, y, tx, ty, fill=colour, arrow="last", dash=(6, 4), tags="dyn")
            if self.scale > 0.8 and q["order"] != "No order":
                self.create_text((x + tx) / 2, (y + ty) / 2 - 8, text=f"{q['order']} ({n})", font=(UI, -11),
                                 fill=side_colour(q["team"], sides, True), tags="dyn")

    def _man(self, x, y, r, m, side, colour):
        hollow = m["downed"] or m["surrendered"] or m["below"]
        fill, outline = (FIELD, colour) if hollow else (colour, "#0b0f16")
        if side == 0:
            self.create_oval(x - r, y - r, x + r, y + r, fill=fill, outline=outline, tags="dyn")
        elif side in (3, 5):                     # triangles: up, down
            d = r * 1.2 if side == 3 else -r * 1.2
            self.create_polygon(x, y - d, x + r * 1.2, y + d, x - r * 1.2, y + d, fill=fill, outline=outline,
                                tags="dyn")
        elif side in (2, 4):
            self.create_rectangle(x - r * 0.9, y - r * 0.9, x + r * 0.9, y + r * 0.9, fill=fill, outline=outline,
                                  tags="dyn")
        else:
            r *= 1.25
            self.create_polygon(x, y - r, x + r, y, x, y + r, x - r, y, fill=fill, outline=outline, tags="dyn")
        if self.scale > 1.4 and not hollow:
            self.create_line(x, y, x + math.sin(m["yaw"]) * r * 2.4, y + math.cos(m["yaw"]) * r * 2.4,
                             fill=colour, tags="dyn")

    def _hull(self, x, y, r, m, colour):
        """An arrowhead pointing the way the vehicle faces; aircraft get a cross-bar."""
        fx, fy = math.sin(m["yaw"]), math.cos(m["yaw"])
        gx, gy = -fy, fx
        shape = [(1.15, 0), (-0.85, 0.75), (-0.5, 0), (-0.85, -0.75)]
        pts = [c for a, b in shape for c in (x + (fx * a + gx * b) * r, y + (fy * a + gy * b) * r)]
        if m["kind"] in intel.AIRCRAFT:
            self.create_line(x + gx * r * 1.3, y + gy * r * 1.3, x - gx * r * 1.3, y - gy * r * 1.3,
                             fill=colour, width=2, tags="dyn")
        self.create_polygon(*pts, fill=colour, outline="#0b0f16", tags="dyn")

    def _bar(self, x, y, width, share):
        self.create_rectangle(x - width / 2, y, x + width / 2, y + 3, fill="#0b0f16", outline="", tags="dyn")
        self.create_rectangle(x - width / 2, y, x - width / 2 + width * max(0.0, min(1.0, share)), y + 3,
                              fill=GREEN, outline="", tags="dyn")

    def _camera(self):
        cam = self.core.camera_at
        if not cam:
            return
        x, y = self.to_screen(cam[0], cam[1])
        w = max(8.0, cam[2] * self.scale)
        h = max(5.0, w * 0.42)
        self.create_rectangle(x - w, y - h, x + w, y + h, outline="#c9d4e5", dash=(2, 3), tags="dyn")

    def _scale_bar(self):
        metres = next(m for m in (500, 200, 100, 50, 20, 10, 5) if m * self.scale < 170 or m == 5)
        n, w = self.size, metres * self.scale
        self.create_line(n - 16 - w, n - 16, n - 16, n - 16, fill=MUTED, width=2, tags="fixed")
        self.create_text(n - 16 - w / 2, n - 25, text=f"{metres} m", font=(UI, -12), fill=MUTED, tags="fixed")

    def _cursor(self):
        """The armed item under the pointer, or a tooltip for whatever is there."""
        self.delete("tip")
        if self.mouse is None or self.pan:
            return
        x, y = self.mouse
        if self.press and self.desk.armed is None:
            return
        if self.desk.armed:
            r = max(12, self.desk.area_r * self.scale) if self.desk.armed[1] == "area" else 12
            self.create_oval(x - r, y - r, x + r, y + r, outline=ORANGE, width=2, tags="tip")
            if self.press:
                self.create_line(*self.press, x, y, fill=ORANGE, width=2, arrow="last", tags="tip")
            return
        hit = self.nearest(x, y)
        if hit:
            self._tip(x, y, describe(hit, self.core.snap))
        else:
            wx, wz = self.to_world(x, y)
            self.create_text(16, self.size - 16, text=f"x {wx:.0f}   z {wz:.0f}", anchor="w",
                             font=(MONO, -12), fill=MUTED, tags="tip")

    def _tip(self, x, y, lines):
        width = max(len(t) for t in lines) * 7 + 20
        height = len(lines) * 17 + 14
        x = x + 16 if x + width + 20 < self.size else x - width - 12
        y = min(y + 12, self.size - height - 6)
        self.create_rectangle(x, y, x + width, y + height, fill="#0f1520", outline=EDGE, tags="tip")
        for i, text in enumerate(lines):
            self.create_text(x + 10, y + 15 + i * 17, text=text, anchor="w", tags="tip",
                             font=(BOLD if i == 0 else UI, -13), fill=TEXT if i == 0 else MUTED)

    # ---- pointer
    def nearest(self, x, y, reach=13):
        best, found = reach * reach, None
        for hx, hy, what, m in self.hits:
            d = (hx - x) ** 2 + (hy - y) ** 2
            if d < best:
                best, found = d, (what, m)
        return found

    def _motion(self, e):
        self.mouse = (e.x, e.y)
        self._cursor()

    def _leave(self, e):
        self.mouse = None
        self._cursor()

    def _down(self, e):
        self.focus_set()
        self.press = (e.x, e.y)

    def _drag(self, e):
        self.mouse = (e.x, e.y)
        if self.press and self.desk.armed is None:
            self.delete("box")
            self.create_rectangle(*self.press, e.x, e.y, outline=ORANGE, dash=(3, 2), tags=("box", "over"))
        self._cursor()

    def _up(self, e):
        self.delete("box")
        start, self.press = self.press, None
        if start is None or self.core.snap is None:
            return
        if self.desk.armed:
            return self.desk.fire(self.to_world(*start), self.to_world(e.x, e.y))
        add = bool(e.state & 0x1)
        if abs(e.x - start[0]) + abs(e.y - start[1]) > 8:
            x0, x1 = sorted((start[0], e.x))
            y0, y1 = sorted((start[1], e.y))
            ids = {m["id"] for x, y, what, m in self.hits if what == "unit" and x0 <= x <= x1 and y0 <= y <= y1}
            return self.desk.select(ids, add=add)
        hit = self.nearest(e.x, e.y)
        if hit and hit[0] == "unit":
            self.desk.select({hit[1]["id"]}, add=add)
        else:
            self.desk.select(set(), site=hit[1]["id"] if hit else None, add=add)

    def _double(self, e):
        if not self.desk.armed and self.core.snap:
            self.core.do("camera", at=self.to_world(e.x, e.y))

    def zoom(self, e):
        wx, wz = self.to_world(e.x, e.y)
        # rounded, so that zooming back lands on exactly the same scale and its tiles are used again
        self.scale = round(max(0.3, min(14.0, self.scale * (1.25 if e.delta > 0 else 0.8))), 6)
        self.cx = wx - (e.x - self.size / 2) / self.scale
        self.cz = wz - (e.y - self.size / 2) / self.scale
        self._soon()

    def _pan_start(self, e):
        self.delete("tip")
        self.pan = (e.x, e.y, self.cx, self.cz, False)

    def _pan_move(self, e):
        if self.pan:
            x, y, cx, cz, _ = self.pan
            moved = self.pan[4] or abs(e.x - x) + abs(e.y - y) > 4
            self.pan = (x, y, cx, cz, moved)
            if moved:
                self.cx, self.cz = cx - (e.x - x) / self.scale, cz - (e.y - y) / self.scale
                if self.key is not None:
                    self.move("dyn", *self._place())

    def _pan_end(self, e):
        moved = self.pan and self.pan[4]
        self.pan = None
        if moved:
            self.refresh()
        else:                                      # a plain right click puts the armed item away
            self.desk.disarm()

    def _soon(self):
        if not self.pending:
            self.pending = True
            self.after(1, self._now)

    def _now(self):
        self.pending = False
        self.refresh()


def describe(hit, snap):
    """Tooltip lines for something on the map."""
    what, m = hit
    if what == "flag":
        side = {"You": "Yours", "Team": "Your side's"}.get(intel.side_name(m["team"], snap["sides"]))
        return [f"Flag {m['letter']}  {m['name']}",
                "Neutral" if m["team"] < 0 else side or intel.whose(m["team"], snap["sides"])]
    who = intel.owner(m, snap)
    side = "Neutral" if m["team"] < 0 else {"You": "Yours", "Team": "Your side's"}.get(
        intel.owner_name(m, snap), intel.possessive(intel.owner_name(m, snap)))
    if who and who["general"] and len(snap["players"]) > 2:
        side += f" ({who['general']})"
    if what == "site":
        base = m["site"] == "base"
        title = ("Headquarters" if m["main"] else "Outpost" if m["post"] else "Forward base") if base else m["name"]
        out = [title, f"{side}   HP {m['hp']:.0f} / {m['max']:.0f}"]
        if not m["built"]:
            out.append("Under construction")
        if base:
            out.append(f"Ammo {m['ammo']:.1f} / 12   {m['men']} defenders")
        elif m["queue"]:
            out.append(f"Making: {m['next'] or 'unit'}" + (f", {m['queue'] - 1} more" if m["queue"] > 1 else ""))
        return out
    if m["man"]:
        state = "Downed" if m["downed"] else "Surrendered" if m["surrendered"] else m.get("mind", "")
        return [m["name"], f"{side.replace('Yours', 'Your')} {intel.name(intel.SOLDIERS, m['kind']).lower()}   HP {m['hp']:.0f}",
                f"Rounds {m['ammo']}   magazines {m['mags']}", state or "Idle"]
    out = [m["name"], f"{side}   HP {m['hp']:.0f} / {m['max']:.0f}", f"{m['speed'] * 3.6:.0f} km/h"]
    if m.get("shells_max"):
        out.append(f"Shells {m['shells']} / {m['shells_max']}   belt {m['belt']}")
    if m["tracks"] or m["fuel_dry"] or m["abandoned"]:
        out.append(", ".join(t for t, on in (("track off", m["tracks"]), ("no fuel", m["fuel_dry"]),
                                             ("abandoned", m["abandoned"])) if on).capitalize())
    return out
