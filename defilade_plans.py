"""Templates: a whole position - a forward base, the defences of a bridge - laid out by one click.

A layout is written down in metres to the right of the place that was clicked and forward of it,
where forward is toward the nearest enemy base, or the way the mouse was dragged. Every piece asks
the game whether the ground will take it and moves to the nearest place that will; long lines leave
out the stretches that won't, and keep gates and roads open.

Everything is ordered through the calls the game's own build menu ends in (plan_stroke, plan_line,
plan_job) and then finished with machine_work, as the instant building switch does it. The game has
shorter calls that lay a line at once, but those never tell the game window about it.

A template is a generator that does a little on every pass of the trainer, so the battle runs on.
"""
import math
import re
import time

import defilade_intel as intel
from defilade_bridge import Obj, Vec2i, Vec3

FIRE, COMMUNICATION = 0, 1                 # kinds of trench
MOMENT = 0.04                              # seconds the game may stand still for one round of questions
SHED_R = {0: 6.5, 1: 8.5, 2: 7.0, 3: 11.0, 4: 6.0, 6: 11.0}      # half a building's plot, by kind
TANKS = {0: 7, 1: 12, 2: 27}               # faction -> main battle tank
MG, AT, RIFLES, ATGM, AIR, MORTARS, SNIPERS, ENGINEERS, SUPPORT = 68, 69, 67, 76, 72, 73, 74, 71, 77
LOOK = [(0.0, 0.0)] + [(r * math.cos(a * math.pi / 6), r * math.sin(a * math.pi / 6))
                       for r in (3, 6, 9, 12, 16, 20) for a in range(12)]      # where else a piece may go


# ============================================================================ shapes
def arc(radius, start, end, step=2.0):
    """Points of a circle around the middle. Degrees: 0 is forward, 90 right, 180 the rear."""
    n = max(2, math.ceil(abs(math.radians(end - start)) * radius / step))
    return [polar(radius, start + (end - start) * i / n) for i in range(n + 1)]


def polar(radius, degrees):
    return radius * math.sin(math.radians(degrees)), radius * math.cos(math.radians(degrees))


def dense(points, step=1.0):
    """The same line with a point about every `step` metres."""
    out = [points[0]]
    for (ax, ay), (bx, by) in zip(points, points[1:]):
        n = max(1, round(math.hypot(bx - ax, by - ay) / step))
        out += [(ax + (bx - ax) * i / n, ay + (by - ay) * i / n) for i in range(1, n + 1)]
    return out


def stretches(points, good, shortest):
    """The parts of a line whose points are all good."""
    out, now = [], []
    for p, ok in list(zip(points, good)) + [(None, False)]:
        if ok:
            now.append(p)
            continue
        if len(now) > 1 and sum(math.dist(a, b) for a, b in zip(now, now[1:])) >= shortest:
            out.append(now)
        now = []
    return out


def off_segment(x, z, seg):
    ax, az, bx, bz = seg
    dx, dz = bx - ax, bz - az
    t = max(0.0, min(1.0, ((x - ax) * dx + (z - az) * dz) / (dx * dx + dz * dz or 1.0)))
    return math.hypot(x - ax - t * dx, z - az - t * dz)


def vectors(points):
    return "PackedVector2Array([" + ",".join(f"Vector2({x:.2f},{z:.2f})" for x, z in points) + "])"


class Script:
    """Runs lines of the game's own script language. The bridge can pass numbers, text and objects;
    Godot's Expression makes the rest: lists of points, dictionaries. $name stands for an object
    given to it; those are kept as metadata of the Expression, so nothing of the game's is touched."""

    def __init__(self, link):
        self.link, br = link, link.bridge()
        made = br.call(link.singleton("ClassDB"), "instantiate", "Expression")
        self.ex = Obj(made.ptr, made.oid)
        br.call(self.ex, "parse", "[]")
        self.nothing = br.call(self.ex, "execute", raw=True)

    def know(self, **objects):
        self.link.bridge().batch([(self.ex, "set_meta", name, o) for name, o in objects.items()])

    def run(self, lines):
        """The value of each line, None where it failed. As many in one frame as will go."""
        calls = []
        for text in lines:
            calls += [(self.ex, "parse", re.sub(r"\$(\w+)", r"get_meta('\1')", text)),
                      (self.ex, "execute", self.nothing, self.ex, False)]
        out = self.link.bridge().batch(calls) if calls else []
        return [value if error is None else None for value, error in out[1::2]]


# ============================================================================ the builder
class Site:
    """One template being built. `steps` is run a little at a time by Core."""

    def __init__(self, actions, name, at, to, team, troops):
        self.a, self.core, self.team, self.troops = actions, actions.core, team, troops
        self.wk, self.name = actions.wk, name
        self.at, self.drag = at, to if to and math.dist(at, to) >= 8 else None
        self.done, self.missed, self.undone = {}, {}, 0
        self.blocks = []                   # (x, z, radius) of what stands inside the position
        self.roads, self.gates = [], []
        self.jobs = set()                  # cells of our own work the game hasn't finished yet
        self.pits = []
        self.steps = self._run()

    # ---- frame of reference
    def face(self, middle, forward, reach=130.0):
        """Where the layout's own metres start, which way is forward, and how far it stretches."""
        n = math.hypot(*forward) or 1.0
        self.mid, self.fwd = middle, (forward[0] / n, forward[1] / n)
        self.roads = [r for r in intel.roads(self.wk, self.a.supply()) if off_segment(*middle, r) < reach]

    def world(self, u, v):
        (cx, cz), (fx, fz) = self.mid, self.fwd
        return cx - fz * u + fx * v, cz + fx * u + fz * v

    def toward_enemy(self, middle):
        if self.drag:
            return self.drag[0] - self.at[0], self.drag[1] - self.at[1]
        d = self.a._toward(*middle, self.team)
        return d[0], d[2]

    def add(self, what, n=1):
        self.done[what] = self.done.get(what, 0) + n

    def miss(self, what, n=1):
        self.missed[what] = self.missed.get(what, 0) + n

    # ---- asking and ordering
    def _scripts(self):
        """The game's scripts that judge a place, found through the functions that use them."""
        wk, game, sn = self.wk, self.a.game, self.a.supply()
        found = {}
        for o, fn in ((game, "build_tower"), (game, "build_tank_pit"), (game, "build_bunker"),
                      (sn, "build_facility"), (wk.obj_var(game, "trench"), "plan_stroke"),
                      (wk.obj_var(game, "command"), "_commit_brush")):
            code = {n: f for n, _, f in wk.functions(o.scr)}.get(fn) if o else None
            for _, v in self.core.flight.constants(wk, code) if code else ():
                path = wk.ustr(wk.p.q(v.ptr + 0xF8)) if hasattr(v, "ptr") else None
                if path:
                    found[path.rsplit("/", 1)[-1][:-3]] = Obj(v.ptr, v.oid)
        return found

    def spot(self, places, script, keep=None):
        """The first of some places that is free and allowed by the game's own rules, or None. Each is
        (u, v, *what else the game's placement_error wants to know). Result: ((x, z), *the same).
        keep: metres to leave to roads, gates and our own work, for what the game doesn't mind."""
        a = self.a
        tries = [(self.world(u, v), *more) for u, v, *more in places]
        tries = [t for t in tries if t[0] == a.clamp(*t[0]) and (keep is None or self.clear(*t[0], keep))]
        many = 4
        while tries:
            part, tries = tries[:many], tries[many:]
            a.survey([t[0] for t in part])
            start = time.perf_counter()
            for t, (why, error) in zip(part, self.core.bridge().batch(
                    [(script, "placement_error", a.ref(a.game), a.at(*p), self.team, *more) for p, *more in part])):
                if error is None and why == "":
                    return t
            many = max(1, min(25, int(many * MOMENT / (time.perf_counter() - start))))
            yield
        return None

    def judge(self, parts, question):
        """What the game has against every point of some lines: 0 is fine."""
        verdicts = []
        for p in parts:
            flags, = self.script.run([question(vectors(p))])
            verdicts.append(flags if flags and len(flags) == len(p) else [0] * len(p))
            yield
        return verdicts

    def clear(self, x, z, room):
        """Off the roads, the gates and everything already put here."""
        return all(math.hypot(x - bx, z - bz) >= r + room for bx, bz, r in self.blocks) \
            and all(off_segment(x, z, s) >= 4.5 + room for s in self.roads) \
            and all(off_segment(x, z, s) >= half + min(room, 1.0) for s, half in self.gates)

    def works(self):
        """Every building job on the map, by cell."""
        trench = self.wk.obj_var(self.a.game, "trench")
        found = intel.view(self.wk, trench).any("works", 1) or {}
        return {c for c in found if isinstance(c, tuple)}

    def order(self, lines):
        """Order building work; what is new in the game's list of jobs afterwards is ours to finish."""
        before = self.works()
        out = self.script.run(lines)
        self.jobs |= self.works() - before
        return out

    def finish(self):
        """Do all the work of our jobs, a few every pass: each piece of trench cuts the ground anew."""
        fewest, since, told = None, 0.0, False
        while self.jobs:
            self.jobs &= self.works()
            trench = self.wk.obj_var(self.a.game, "trench")
            self.core.bridge().batch([(trench, "machine_work", Vec2i(*c), 1e6) for c in sorted(self.jobs)[:24]])
            yield
            left = len(self.jobs)
            if self.core.state == "paused":        # the game only digs while the battle runs
                if left and not told:
                    told = self.core.toast(f"{self.name}: the digging is done as soon as the battle runs again.") or True
                since = time.monotonic()
            elif fewest is None or left < fewest:
                fewest, since = left, time.monotonic()
            elif time.monotonic() - since > 6:     # some work can't be finished
                self.undone += left
                self.jobs.clear()

    @staticmethod
    def wait(seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            yield
            time.sleep(0.01)

    def raise_(self, ref):
        return self.a._raise(ref) if ref else 0

    def own(self, ref):
        """In a team battle a building belongs to one player: you."""
        o = self.wk.inst(ref.ptr) if ref else None
        if o and self.team == self.core.team and self.core.sides.allied:
            self.a._set(o, "force", self.core.sides.force)

    # ---- pieces
    def base(self):
        """The forward base itself, as near to the click as the game allows."""
        a, sn = self.a, self.a.supply()
        rings = [(0.0, 0.0)] + [(r * math.cos(k * math.pi / 8), r * math.sin(k * math.pi / 8))
                                for r in range(4, 44, 4) for k in range(16)]
        tries = [a.clamp(self.at[0] + dx, self.at[1] + dz, 60) for dx, dz in rings]
        why = "there is no room"
        for i in range(0, len(tries), 24):
            part = tries[i:i + 24]
            a.survey(part)
            for p, (said, error) in zip(part, self.core.bridge().batch(
                    [(sn, "placement_error", a.at(*p), self.team, False, True) for p in part])):
                if error is None and said == "":
                    ref = a.free(self.team, "build_fob", a.at(*p), self.team, False)
                    if self.raise_(ref):
                        self.own(ref)
                        self.add("base")
                        return p
                elif i == 0 and said:
                    why = said.lower()
        from defilade_actions import Refused
        raise Refused(f"No forward base fits within 40 m of there: {why}.")

    def shed(self, kind, u, v):
        """The game wants its sheds within 46 m of a base."""
        near = [(x, y, kind) for x in range(-45, 46, 3) for y in range(-45, 46, 3) if 12 <= math.hypot(x, y) <= 45]
        near.sort(key=lambda p: math.dist(p[:2], (u, v)))
        found = yield from self.spot(near, self.known["facility"])
        name, at = intel.FACILITIES[kind].lower(), found and found[0]
        ref = self.a.free(self.team, "build_facility", self.a.at(*at), self.team, kind) if at else None
        if not self.raise_(ref):
            return self.miss(name)
        self.own(ref)
        self.blocks.append((*at, SHED_R[kind] * 1.25))
        self.add(name)

    def tower(self, u, v):
        found = yield from self.spot([(u + du, v + dv) for du, dv in LOOK], self.known["tower"], keep=2.5)
        at = found and found[0]
        if not (at and self.raise_(self.a.call(self.a.game, "build_tower", self.a.at(*at), self.team))):
            return self.miss("tower")
        self.blocks.append((*at, 3.5))
        self.add("tower")

    def pit(self, places):
        """A dug-in, netted bay for a tank, at the first of some places (u, v, degrees right of forward)."""
        found = yield from self.spot([(u, v, self.yaw(turn)) for u, v, turn in places], self.known["tank_pit"], keep=5.0)
        at, yaw = found or (None, 0.0)
        ref = self.a.call(self.a.game, "build_tank_pit", self.a.at(*at), self.team, yaw) if at else None
        if not self.raise_(ref):
            return self.miss("tank pit")
        self.blocks.append((*at, 6.5))
        self.pits.append((ref, at))
        self.add("tank pit")

    def yaw(self, turn):
        a, (fx, fz) = math.radians(turn), self.fwd
        return math.atan2(fx * math.cos(a) - fz * math.sin(a), fz * math.cos(a) + fx * math.sin(a))

    def trench(self, points, kind=FIRE, front=None, room=1.5):
        """A trench along the points, in as many parts as the ground allows."""
        line = [self.world(*p) for p in dense(points)]
        parts = stretches(line, [self.clear(*p, room) for p in line], 6.0)
        flags = yield from self.judge(parts, lambda v: f"Array($brush.check_line({v}, {kind}, $trench, $trench.runs, $trench.half, false, false))")
        lines, length = [], 0.0
        for p, bad in zip(parts, flags):
            for q in stretches(p, [not x for x in bad], 6.0):
                m = q[len(q) // 2]
                fx, fz = front(*m) if front else self.fwd
                lines.append(f"$trench.plan_stroke({vectors(q[::2] + ([] if len(q) % 2 else [q[-1]]))}, {kind}, "
                             f"Vector2({fx:.3f},{fz:.3f}), {self.team}, {{}})")
                length += len(q)
        for one in lines:
            self.order([one])
            yield
        self.add("m of trench", round(length))

    def line(self, job, points, what, room=1.5):
        """Wire, tank traps, nets or blast walls along the points."""
        line = [self.world(*p) for p in dense(points)]
        parts = stretches(line, [self.clear(*p, room) for p in line], 4.0)
        flags = yield from self.judge(parts, lambda v: f"Array($trench._line_jobs['{job}'].check({v}, {self.team}, {{}}))")
        lines, length = [], 0
        for p, bad in zip(parts, flags):
            for q in stretches(p, [not x for x in bad], 4.0):
                lines.append(f"$trench.plan_line({vectors(q[::3] + ([] if (len(q) - 1) % 3 == 0 else [q[-1]]))}, '{job}', {self.team}, {{}})")
                length += len(q)
        for one in lines:
            self.order([one])
            yield
        self.add(what, round(length))

    def nests(self, slots):
        """Machine guns, one for each list of places, at the first place that takes it: on the lip of a
        trench that has been dug, or else behind sandbags of their own."""
        a, waiting = self.a, [[self.world(*p) for p in places] for places in slots]
        for i in range(max(map(len, waiting))):
            now = [places[i] for places in waiting if i < len(places)]
            a.survey(now)
            got = self.order([f"$trench.plan_lip_nest($trench.nest_lip(Vector3({x:.2f},{a.at(x, z)[1]:.2f},{z:.2f}), {self.team}), "
                              f"{self.team}, 0.0)" for x, z in now])
            taken = {p for p, ok in zip(now, got) if ok is True}
            self.add("machine gun", len(taken))
            waiting = [places for places in waiting if not taken & set(places)]
            yield
            if not waiting:
                return
        for places in waiting:
            free = next((p for p in places if self.clear(*p, 2.0)), None)
            d = (free[0] - self.mid[0], free[1] - self.mid[1]) if free else (0, 0)
            n = math.hypot(*d) or 1.0
            ref = a.call(a.game, "build_mg_nest", a.at(*free), self.team, Vec3(d[0] / n, 0, d[1] / n)) if free else None
            self.add("machine gun") if ref else self.miss("machine gun")

    def bunkers(self, slots):
        """Roofed stretches of a dug trench, one for each list of places."""
        a = self.a
        for places in slots:
            at = [self.world(*p) for p in places]
            a.survey(at)
            for x, z in at:
                ref, = self.script.run([f"$game.build_bunker($bunker.fit($game, Vector3({x:.2f},{a.at(x, z)[1]:.2f},{z:.2f}), "
                                        f"{self.team}), {self.team})"])
                if self.raise_(ref):
                    self.add("bunker")
                    break
            else:
                self.miss("bunker")
            yield

    def mines(self, spots):
        """One near every spot: the game refuses some cells for a tree or a rock."""
        trench, left, laid = self.wk.obj_var(self.a.game, "trench"), [self.world(*s) for s in spots], set()
        origin, size = intel.mine_grid(self.wk, trench)
        for dx, dz in ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (-1, -1)):
            ask = {}
            for x, z in left:
                cell = int((x - origin) // size) + dx, int((z - origin) // size) + dz
                if cell not in laid and self.clear(x + dx * size, z + dz * size, 1.5):
                    ask[cell] = (x, z)
            out = self.core.bridge().batch([(trench, "place_mine", Vec2i(*c), self.team) for c in ask])
            good = {c for c, (ok, error) in zip(ask, out) if ok is True and error is None}
            laid |= good
            settled = {ask[c] for c in good}
            left = [p for p in left if p not in settled]
            yield
        self.add("mine", len(laid))

    def crates(self, spots):
        at = [self.world(*s) for s in spots]
        self.a.survey(at)
        self.core.bridge().batch([(self.a.game, "put_crate", self.team, self.a.at(*p), 0.0) for p in at])
        self.add("ammo crate", len(at))

    # ---- people
    def squad(self, card, u, v):
        x, z = self.a.clamp(*self.world(u, v))
        if self.troops:
            ok = self.a._put_card(card, [(x, z)], self.team, None)
            self.add("squad") if ok else self.miss("squad")

    def hull(self, kind, u, v, always=False):
        if self.troops or always:
            for du, dv in LOOK[:25]:
                p = self.world(u + du, v + dv)
                if self.clear(*p, 3.0) and self.a._put_hull(kind, [self.a.clamp(*p)], self.team, None):
                    self.blocks.append((*p, 4.0))
                    return self.add("vehicle")
            self.miss("vehicle")

    def man_pits(self):
        """A tank for every pit."""
        if not self.troops:
            return
        cfg = intel.view(self.wk, self.wk.obj_var(self.a.game, "cfg"))
        factions = (cfg.any("factions") if cfg else None) or []
        tank = TANKS.get(factions[self.team] if self.team < len(factions) else 0, 7)
        for ref, at in self.pits:
            before = {o.obj for o in self.wk.units(self.a.game, "vehicles", self.team)}
            self.a._put_hull(tank, [at], self.team, None)
            pit = self.wk.inst(ref.ptr)
            for o in self.wk.units(self.a.game, "vehicles", self.team):
                if o.obj not in before:
                    if pit:                    # it stands in its bay right away, instead of driving there
                        car, pit = self.a.ref(o), self.a.ref(pit)
                        self.core.bridge().batch([(pit, "claim", car), (car, "enter_pit", pit), (pit, "seat_now", car)])
                    self.add("vehicle")

    # ---- running
    def _run(self):
        self.known = self._scripts()
        self.script = self.core.script()
        game = self.a.ref(self.a.game)
        trench = self.wk.obj_var(self.a.game, "trench")
        self.script.know(game=game, trench=self.a.ref(trench),
                         **{k: self.known[f] for k, f in (("brush", "trench_brush"), ("bunker", "bunker")) if f in self.known})
        yield from LAYOUTS[self.name](self)
        yield from self.finish()

    def report(self):
        """What was built, in one sentence."""
        say = lambda d: ", ".join(f"{n} {k}" if k.startswith("m of") else f"{n} {k}{'' if n == 1 else 's'}" for k, n in d.items() if n)
        return f"{self.name}: {say(self.done) or 'nothing'}" + (f". No room for {say(self.missed)}" if self.missed else "") \
            + (f". {self.undone} pieces of digging weren't finished" if self.undone else "")


# ============================================================================ layouts
def on_ring(radius, bearing, reach=20, step=5):
    """Places along a circle, nearest to a bearing first."""
    return [polar(radius, bearing + o) for k in range(0, reach + 1, step) for o in ((k, -k) if k else (0,))]


def on_line(u, v, reach=12, step=3):
    return [(u + o, v) for k in range(0, reach + 1, step) for o in ((k, -k) if k else (0,))]


def around(u, v, turn=0.0):
    return [(u + du, v + dv, turn) for du, dv in LOOK]


def gate(s, bearing, inner, outer, half=4.5):
    s.gates.append(((*s.world(*polar(inner, bearing)), *s.world(*polar(outer, bearing))), half))


def ring(s, radius, gates=(45, 135, 225, 315), pits=(0, 90, 180, 270), nests=8, bunkers=4):
    """All-round defence: a trench with machine guns, bunkers and tanks dug in between its parts,
    then wire, tank traps and mines. `gates` are bearings kept open through every belt."""
    for g in gates:
        gate(s, g, radius - 18, radius + 50)
    for b in pits:
        yield from s.pit([(*polar(radius + 1, b + o), b + o) for o in (0, 6, -6, 12, -12, 18, -18, 24, -24, 30, -30)])
    yield from s.trench(arc(radius, 0, 360), front=lambda x, z: (x - s.mid[0], z - s.mid[1]))
    yield from s.finish()
    yield from s.nests([on_ring(radius + 1.5, 360 * (i + 0.5) / nests) for i in range(nests)])
    yield from s.bunkers([on_ring(radius, 360 * (i + 0.5) / bunkers - 14, 24, 4) for i in range(bunkers)])
    yield from s.finish()
    yield from s.line("wire", arc(radius + 13, 0, 360), "m of wire")
    yield from s.finish()
    yield from s.line("traps", arc(radius + 20, 0, 360), "m of tank traps")
    yield from s.finish()
    yield from s.mines([polar(radius + r, a + (r % 2) * 3) for r in (27, 33) for a in range(0, 360, 6)])


def garrison(s, places):
    for card, u, v in places:
        s.squad(card, u, v)
        yield


def fortress(s):
    """A forward base with every building, behind walls, trenches, wire, traps and mines."""
    s.face(s.at, (0.0, 1.0))
    at = s.base()
    s.face(at, s.toward_enemy(at))
    s.blocks.append((*at, 13.0))
    yield from s.wait(1.2)                 # the supply road is laid out a moment after the base
    s.face(at, s.fwd)
    # The game wants a factory and research to stand before it builds a helipad.
    for kind, bearing, r in ((1, 235, 32), (2, 125, 30), (3, 180, 34), (0, 60, 28), (4, 300, 28)):
        yield from s.shed(kind, *polar(r, bearing))
    wall = min(60.0, max([math.dist(at, (x, z)) + r for x, z, r in s.blocks] + [40.0]) + 4)
    for g in (45, 135, 225, 315):
        gate(s, g, wall - 14, wall + 14)
    for b in (22, 158, 202, 338):
        yield from s.tower(*polar(wall - 5, b))
    yield from s.line("hesco", arc(wall, 0, 360), "m of blast wall")
    yield from s.finish()
    yield from ring(s, wall + 14)
    s.crates([polar(20, a) for a in (30, 150, 270)])
    s.man_pits()
    yield
    yield from garrison(s, [(card, *polar(wall + r, a)) for card, r, a in (
        (MG, 10, 20), (MG, 10, 340), (MG, 10, 160), (MG, 10, 200), (AT, 10, 65), (AT, 10, 295), (RIFLES, 10, 110), (RIFLES, 10, 250),
        (ATGM, 5, 10), (AIR, -10, 90), (AIR, -10, 270), (MORTARS, -14, 180), (SNIPERS, 5, 350), (ENGINEERS, -16, 200))])
    for a in (75, 285):
        s.hull(13, *polar(wall - 10, a))   # air defence


def around_base(s):
    """The fortress's defences for a base that stands already."""
    from defilade_actions import Refused
    bases = [b for b in s.core.snap["bases"] if b["team"] == s.team]
    b = min(bases, key=lambda b: math.dist(s.at, (b["x"], b["z"])), default=None)
    if not b or math.dist(s.at, (b["x"], b["z"])) > 90:
        raise Refused("Click on or near a base of that side.")
    at = b["x"], b["z"]
    s.face(at, s.toward_enemy(at))
    s.blocks.append((*at, 13.0))
    for shed in s.core.snap["sheds"]:
        if math.dist(at, (shed["x"], shed["z"])) < 60:
            s.blocks.append((shed["x"], shed["z"], SHED_R.get(shed["kind"], 9.0) * 1.25))
    inner = max(34.0, min(62.0, max(math.dist(at, (x, z)) + r for x, z, r in s.blocks) + 4))
    for b in (22, 158, 202, 338):
        yield from s.tower(*polar(inner - 4, b))
    yield from ring(s, inner + 12)
    s.crates([polar(20, a) for a in (30, 150, 270)])
    s.man_pits()
    yield
    yield from garrison(s, [(card, *polar(inner + r, a)) for card, r, a in (
        (MG, 8, 20), (MG, 8, 340), (MG, 8, 180), (AT, 8, 65), (AT, 8, 295), (RIFLES, 8, 110), (RIFLES, 8, 250),
        (ATGM, 3, 10), (AIR, -6, 90), (MORTARS, -8, 180))])


def bridge(s):
    """Both sides of the road on your bank, looking down the bridge, and a belt on the far bank."""
    from defilade_actions import Refused
    arena, found = s.wk.obj_var(s.a.game, "arena"), []
    for o in intel.objects(s.wk, arena, "bridges"):
        v = intel.view(s.wk, o)
        mid, ax = v.vec("origin"), v.vec("ax")
        if mid and ax:
            found.append((math.dist(s.at, (mid[0], mid[2])), (mid[0], mid[2]), (ax[0], ax[2]), v.num("half_len", 15.0), v.num("deck_w", 8.0)))
    if not found or min(found)[0] > 90:
        raise Refused("Click on or near a bridge." if found else "This map has no bridges.")
    _, mid, ax, half, wide = min(found)
    goal = s.toward_enemy(mid)
    if ax[0] * goal[0] + ax[1] * goal[1] < 0:
        ax = -ax[0], -ax[1]
    s.face((mid[0] - ax[0] * half, mid[1] - ax[1] * half), ax)          # your end of the bridge
    s.gates.append(((*s.world(0, -70), *s.world(0, 2 * half + 60)), wide / 2 + 1.5))
    far = 2 * half
    for side in (-1, 1):
        yield from s.tower(side * 13, -30)
        yield from s.pit(around(side * 21, -34, -side * 12))
    for side in (-1, 1):
        yield from s.trench([(side * u, v) for u, v in ((8, -13), (20, -12), (34, -13), (46, -18), (54, -26))])
        yield from s.trench([(side * u, v) for u, v in ((28, -13), (30, -24), (27, -36), (30, -46))], COMMUNICATION)
    yield from s.finish()
    yield from s.nests([[(side * (u + o), v) for o in (0, 2, -2, 4, -4)] for side in (-1, 1) for u, v in ((12, -11), (25, -10.5), (40, -13.5))])
    yield from s.bunkers([[(side * (u + o), -12.4) for u in (18, 32) for o in (0, 2, -2, 3, -3)] for side in (-1, 1)])
    yield from s.finish()
    for side in (-1, 1):
        yield from s.line("wire", [(side * 7, -5), (side * 50, -5)], "m of wire")
        yield from s.line("wire", [(side * 6, far + 12), (side * 44, far + 12)], "m of wire")
        yield from s.line("traps", [(side * 6, far + 20), (side * 44, far + 20)], "m of tank traps")
    yield from s.finish()
    yield from s.mines([(side * u, far + v) for side in (-1, 1) for u in range(6, 56, 5) for v in (27, 33, 39, 45)])
    s.crates([(-11, -22), (11, -22)])
    s.man_pits()
    yield
    yield from garrison(s, ((MG, -14, -15), (MG, 14, -15), (AT, 24, -16), (AT, -24, -16), (RIFLES, -38, -19), (RIFLES, 38, -19),
                            (ATGM, 12, -26), (AIR, -14, -40), (MORTARS, 12, -58), (SNIPERS, 30, -40)))


def strongpoint(s):
    """All-round defence of a flag, or of open ground."""
    flags = [(math.dist(s.at, (f["x"], f["z"])), (f["x"], f["z"])) for f in s.core.snap["flags"]]
    mid = min(flags)[1] if flags and min(flags)[0] <= 60 else s.at
    s.face(mid, s.toward_enemy(mid))
    for b in (90, 270):
        yield from s.tower(*polar(18, b))
    yield from ring(s, 32, gates=(60, 240), pits=(0, 180), nests=6, bunkers=3)
    s.crates([(6, -4)])
    s.man_pits()
    yield
    yield from garrison(s, [(card, *polar(r, a)) for card, r, a in (
        (MG, 28, 20), (MG, 28, 200), (AT, 28, 90), (RIFLES, 28, 280), (AIR, 12, 200), (ATGM, 24, 340))])


def front_line(s):
    """A defended line along the drag, or 110 m across the enemy's way after a plain click."""
    if s.drag:
        (ax, az), (bx, bz) = s.at, s.drag
        mid, half = ((ax + bx) / 2, (az + bz) / 2), math.dist(s.at, s.drag) / 2
        way, foe = (-(bz - az), bx - ax), s.a._toward(*mid, s.team)
        s.face(mid, way if way[0] * foe[0] + way[1] * foe[2] >= 0 else (-way[0], -way[1]), half + 60)
    else:
        s.face(s.at, s.toward_enemy(s.at))
        half = 55.0
    along = lambda every: [half * (2 * i + 1 - n) / n for n in [max(1, round(2 * half / every))] for i in range(n)]
    s.gates.append(((*s.world(0, -40), *s.world(0, 60)), 4.5))
    for u in along(45):
        yield from s.pit(around(u + 9, -18))
    for u in (-half * 0.92, half * 0.92):
        yield from s.tower(u, -20)
    yield from s.trench([(u, 2.0 * math.sin(u / 7.0)) for u in (-half + 2 * i for i in range(int(half) + 1))])
    for u in along(45):
        yield from s.trench([(u - 9, -1), (u - 11, -14), (u - 8, -28)], COMMUNICATION)
    yield from s.finish()
    yield from s.nests([on_line(u, 2.5, 6, 2) for u in along(18)])
    yield from s.bunkers([on_line(u, 0, 9, 1) for u in along(40)])
    yield from s.finish()
    yield from s.line("wire", [(-half, 15), (half, 15)], "m of wire")
    yield from s.line("traps", [(-half, 22), (half, 22)], "m of tank traps")
    yield from s.finish()
    yield from s.mines([(-half + u, v) for u in range(0, int(2 * half) + 1, 7) for v in (30, 37, 44)])
    s.crates([(u, -8) for u in along(60)])
    s.man_pits()
    yield
    yield from garrison(s, [((MG, RIFLES, AT, SUPPORT)[i % 4], u, -4) for i, u in enumerate(along(24))]
                        + [(ATGM, -half / 2, -12), (AIR, half / 2, -24), (MORTARS, 6, -42)])


def gun_park(s):
    """Artillery behind blast walls, with air defence and a guard."""
    s.face(s.at, s.toward_enemy(s.at))
    s.gates.append(((*s.world(0, -10), *s.world(0, -75)), 5.0))
    for u, v, kind in ((-26, 6, 5), (-9, 6, 3), (9, 6, 3), (26, 6, 5), (-20, -14, 10), (12, -14, 11), (28, -14, 13)):
        s.hull(kind, u, v, always=True)        # with or without a garrison: they are what it is for
        yield
    yield from s.line("hesco", [(-40, -24), (-40, 18), (40, 18), (40, -24), (-40, -24)], "m of blast wall")
    yield from s.finish()
    yield from s.nests([[(u, v), (u * 1.08, v), (u, v * 1.15), (u * 1.15, v * 1.15)] for u in (-44, 44) for v in (23, -29)])
    for u in (-30, 30):
        yield from s.tower(u, 28)
    yield from s.finish()
    yield from s.line("wire", arc(64, 0, 360), "m of wire")
    yield from s.finish()
    s.crates([(-30, -6), (30, -6)])
    yield from garrison(s, ((MG, -36, 26), (MG, 36, 26), (MG, -36, -30), (MG, 36, -30), (AIR, -30, -18), (AIR, 34, -20),
                            (RIFLES, 0, 26), (ENGINEERS, 6, -20)))


LAYOUTS = {"Fortress base": fortress, "Defences around a base": around_base, "Bridge defence": bridge,
           "Flag strongpoint": strongpoint, "Defence line": front_line, "Artillery park": gun_park}
SIZE = {"Fortress base": 105, "Defences around a base": 95, "Bridge defence": 60, "Flag strongpoint": 65,
        "Defence line": 55, "Artillery park": 64}                    # metres from the middle to the edge
