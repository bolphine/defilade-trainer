"""Everything the trainer can make the game do, and the catalogue the menus are built from.

Each public method of Actions is one command. It runs on the trainer thread, calls the game's own
functions through the bridge, and returns the sentence shown to the user. Problems the user can do
something about raise Refused with the reason.
"""
import math
import struct
import time

from defilade_bridge import BridgeError, Obj, Vec3
from defilade_intel import BOTS, FACILITIES, RANKS, SOLDIERS, VEHICLES, VSIZE, funds, owned, purses, side_name, view

# ---- catalogue ------------------------------------------------------------------------------
# A spawn item: (label, action, argument, spacing between units in metres)
INFANTRY = tuple((SOLDIERS[k], "men", k, 3.0) for k in
                 (0, 1, 2, 4, 5, 6, 7, 8, 9, 10, 11, 13, 14, 15, 16, 17))
SQUADS = (("Rifle squad", "card", 67, 14.0), ("MG team", "card", 68, 12.0), ("AT team", "card", 69, 10.0),
          ("Recon team", "card", 70, 10.0), ("Engineers", "card", 71, 12.0), ("MANPADS team", "card", 72, 8.0),
          ("Mortar section", "card", 73, 10.0), ("Sniper pair", "card", 74, 8.0), ("ATGM team", "card", 76, 10.0),
          ("Support squad", "card", 77, 10.0), ("Special forces", "card", 83, 12.0))
# Vehicle kind -> faction whose roster contains it (0 = western, 1 = eastern, 2 = rebel)
ROSTER = {7: 0, 1: 0, 5: 0, 22: 0, 15: 0, 9: 0, 16: 0, 19: 0, 10: 0, 11: 0, 13: 0, 14: 0, 24: 0, 25: 0,
          12: 1, 17: 1, 3: 1, 21: 1, 6: 1, 8: 1, 18: 1, 20: 1, 27: 2, 28: 2, 4: 2, 23: 2, 26: 2, 31: 2}
_hull = lambda *kinds: tuple((VEHICLES[k], "hull", k, 11.0) for k in kinds)
ARMOUR = _hull(7, 12, 27, 9, 8, 19, 20, 17, 1, 21, 22, 4, 23)
HEAVY = _hull(5, 3, 18, 28, 26, 13, 10, 11, 14, 24, 25)
AIR = tuple((VEHICLES[k], "hull", k, 24.0) for k in (15, 6, 31, 16))
BUILDINGS = (("Forward base", "base", None, 60.0),) + tuple(
    (FACILITIES[k], "shed", k, 24.0) for k in (0, 1, 2, 3, 4, 6))
DEFENCES = (("MG nest", "nest", None, 6.0), ("Guard tower", "tower", None, 10.0),
            ("Tank pit", "pit", None, 14.0), ("Ammo crate", "crate", None, 3.0))
STRIKES = (("Explosion", "blast", "small", 10.0), ("Heavy shell", "blast", "large", 16.0),
           ("Su-35 strike", "jet", None, 25.0), ("Guided bomb", "jdam", None, 25.0),
           ("Napalm run", "napalm", None, 40.0), ("B-52 bomb run", "bombs", None, 30.0),
           ("Mine drop", "mines", None, 40.0), ("Tactical nuke", "nuke", None, 120.0))
DROPS = (("Paratroopers", "para", None, 30.0), ("Supply crate 500", "parcel", 500, 18.0),
         ("Supply crate 2000", "parcel", 2000, 18.0))
# Whole positions, see defilade_plans. Dragging sets which way they face, or the line itself.
TEMPLATES = tuple((name, "plan", name, 150.0) for name in
                  ("Fortress base", "Defences around a base", "Bridge defence", "Flag strongpoint", "Defence line",
                   "Artillery park"))
LANES = ("bombs", "napalm", "mines", "plan")   # dragged out on the map
SPAWN_TABS = (("Infantry", INFANTRY), ("Squads", SQUADS), ("Armour", ARMOUR), ("Guns & support", HEAVY),
              ("Aircraft", AIR), ("Buildings", BUILDINGS), ("Defences", DEFENCES + DROPS), ("Strikes", STRIKES))
BLASTS = {"small": (4.0, 10.0, 260.0, 120.0, 1.0), "large": (9.0, 24.0, 900.0, 700.0, 2.2)}
# kill radius, reach (metres), damage to men, damage to armour, size of the picture
MAX_SPAWN = 40
LAYOUTS = {(2, 1): "1v1", (2, 2): "2v2", (2, 3): "3v3", (3, 1): "1v1v1", (3, 2): "2v2v2", (6, 1): "six-way battle"}
MOODS = {
    "normal": {},
    "timid": {"commit": 0.05, "raid_appetite": 0.0, "storm_appetite": 0.0, "assault_max": 0, "press_on": 0.1,
              "max_bases": 1, "withdraw_at": 0.95, "share_army": 0.1, "plan_assault": 0.0, "plan_armour": 0.0},
    "ruthless": {"commit": 1.0, "raid_appetite": 2.5, "storm_appetite": 2.5, "assault_max": 5, "press_on": 2.0,
                 "max_bases": 10, "withdraw_at": 0.1, "share_army": 0.8, "plan_assault": 2.0, "plan_rush": 1.5}}

GRAPHICS = ("Potato", "Ultra low", "Low", "Medium", "High", "Ultra", "Ultra max", "Extreme")


def some(n, what):
    return f"{n} {what}{'' if n == 1 else 's'}"


class Refused(RuntimeError):
    pass


class Actions:
    """`team` is a team number; commands on units and buildings also take a list of teams."""

    def __init__(self, core):
        self.core = core
        self.heights = {}                  # ground heights looked up for the command in hand

    # ---- plumbing
    def run(self, command, args):
        return getattr(self, command)(**args)

    @property
    def wk(self):
        return self.core.walker

    @property
    def game(self):
        if not self.core.game:
            raise Refused("Start a battle first.")
        return self.core.game

    def call(self, target, method, *args):
        return self.core.bridge().call(target, method, *args)

    def batch(self, calls):
        return self.core.bridge().batch(calls) if calls else []

    def ref(self, o):
        return Obj(o.obj, self.wk.p.q(o.obj + 0x50))

    def supply(self):
        sn = self.wk.obj_var(self.game, "supply")
        if not sn:
            raise Refused("This mode has no supply network.")
        return sn

    def side(self, team):
        if isinstance(team, (list, tuple)):
            return "every enemy" if len(team) > 1 else self.side(team[0])
        who = side_name(team, self.core.sides)
        return {"You": "your side", "Team": "your side", "Enemy": "the enemy", "Rebels": "the Rebels"}.get(who, who)

    def pick(self, key, team=None, ids=None, dead=False):
        """Units (Inst) from the latest snapshot that still exist. Your side means your own units, not an
        ally's; units picked by hand (ids) are taken as they are."""
        out, snap = [], self.core.snap
        teams = team if team is None or isinstance(team, (list, tuple)) else (team,)
        for m in snap[key] if snap else ():
            if (teams is None or m["team"] in teams and (m["team"] != snap["team"] or owned(m, snap))) \
                    and (ids is None or m["id"] in ids) \
                    and (dead or not m["dead"]):
                o = self.wk.inst(m["id"])
                if o and "hp" in o.idx:
                    out.append(o)
        return out

    def clamp(self, x, z, margin=6.0):
        half = (self.core.terrain.half if self.core.terrain else 726.0) - margin
        return max(-half, min(half, x)), max(-half, min(half, z))

    def survey(self, points):
        """Look up the height of the ground at some points, all in one frame."""
        sn = self.wk.obj_var(self.game, "supply")
        self.heights = {}
        if sn:
            out = self.batch([(sn, "ground_y", Vec3(x, 0, z)) for x, z in points])
            self.heights = {p: v for p, (v, error) in zip(points, out) if error is None and isinstance(v, float)}

    def at(self, x, z, above=0.0):
        """A point on the ground: hills and terraces are up to several metres high."""
        if (x, z) not in self.heights:
            sn = self.wk.obj_var(self.game, "supply")
            y = self.call(sn, "ground_y", Vec3(x, 0, z)) if sn else 0.0
            self.heights[x, z] = y if isinstance(y, float) else 0.0
        return Vec3(x, self.heights[x, z] + above, z)

    def spread(self, at, n, gap):
        """n points around `at`, nearest first, `gap` metres apart."""
        side = math.ceil(math.sqrt(n))
        cells = sorted(((i - (side - 1) / 2, j - (side - 1) / 2) for i in range(side) for j in range(side)),
                       key=lambda c: c[0] ** 2 + c[1] ** 2)[:n]
        return [self.clamp(at[0] + i * gap, at[1] + j * gap) for i, j in cells]

    # ---- spawning
    def spawn(self, item, at, to=None, team=0, count=1):
        label, kind, arg, gap = item
        count = max(1, min(MAX_SPAWN, int(count)))
        spots = self.spread(at, count, gap)
        self.survey(spots)
        done = getattr(self, "_put_" + kind)(arg, spots, team, to or at)
        if not done:
            raise Refused(f"No room there for: {label.lower()}. Try clearer ground.")
        short = f" ({done} of {count})" if done < count else ""
        return f"{label}{f' x{done}' if done > 1 else ''} for {self.side(team)}{short}"

    def _count(self, results):
        return sum(1 for value, error in results if error is None and value not in (None, False))

    def _put_men(self, kind, spots, team, to):
        return self._count(self.batch([(self.game, "spawn_rts_infantry", team, self.at(x, z), kind)
                                       for x, z in spots]))

    def _put_card(self, tool, spots, team, to):
        return self._count(self.batch([(self.game, "spawn_squad_card", team, self.at(x, z), tool)
                                       for x, z in spots]))

    def _put_hull(self, kind, spots, team, to):
        """The game swaps a hull for the nearest one in the side's own roster, so the side is lent
        the right faction for the few milliseconds the call takes."""
        wk = self.wk
        cfg = wk.obj_var(self.game, "cfg")
        d, n = wk.array(cfg, "factions") if cfg else (None, 0)
        slot = d + team * VSIZE if d and 0 <= team < n else None
        own = wk.p.read(slot + 8, 8) if slot and wk.variant(slot)[0] == 2 else None
        want = struct.pack("<q", ROSTER.get(kind, 0))
        try:
            if own and own != want:
                wk.p.write(slot + 8, want)
            out = self.batch([(self.game, "_spawn_rts_vehicle", team, self.at(x, z), kind, None)
                              for x, z in spots])
        finally:
            if own and own != want:
                wk.p.write(slot + 8, own)
        return self._count(out)

    def _put_base(self, _, spots, team, to):
        sn, done = self.supply(), 0
        for x, z in spots:
            why = self.call(sn, "placement_error", self.at(x, z), team, False, True)
            if why:
                raise Refused(f"Can't build there: {why.lower()}.")
            done += self._raise(self.free(team, "build_fob", self.at(x, z), team))
        return done

    def _put_shed(self, kind, spots, team, to):
        sn, done = self.supply(), 0
        helper = self._any_shed(sn)
        for x, z in spots:
            at = self.at(x, z)
            if helper:
                why = self.call(helper, "placement_error", self.ref(self.game), at, team, kind)
                if why:
                    raise Refused(f"Can't build there: {why.lower()}.")
            done += self._raise(self.free(team, "build_facility", at, team, kind))
        return done

    def free(self, team, method, *args):
        """Bases and sheds are the only things here that the game charges for, and it builds nothing for
        a side that can't pay. The side has plenty for the few milliseconds the call takes."""
        wk, sn = self.wk, self.supply()
        slots = {*wk.purse_slots(sn, "supply", team), wk.team_slot(sn, "supply", team)} - {None}
        had = [(a, wk.p.read(a, 8)) for a in slots]
        try:
            for a, _ in had:
                wk.p.write(a, struct.pack("<d", 99999.0))
            return self.call(sn, method, *args)
        finally:
            for a, raw in had:
                wk.p.write(a, raw)

    def _any_shed(self, sn):
        d, n = self.wk.array(sn, "facilities")
        return self.wk.inst(self.wk.obj_of(d)) if d and n else None

    def _raise(self, ref):
        """Complete a building that was just laid out. 1 if there is one."""
        o = self.wk.inst(ref.ptr) if ref else None
        if not o:
            return 0
        if "finish_now" in self.core.bridge().functions(o.scr):       # towers and tank pits
            self.call(o, "finish_now")
        else:
            self.call(o, "_raise", False)
        return 1

    def _put_works(self, method, spots, team):
        out = self.batch([(self.game, method, self.at(x, z), team) for x, z in spots])
        return sum(self._raise(ref) for ref, error in out if error is None)

    def _put_nest(self, _, spots, team, to):
        return self._count(self.batch([(self.game, "build_mg_nest", self.at(x, z), team,
                                        self._toward(x, z, team)) for x, z in spots]))

    def _put_tower(self, _, spots, team, to):
        return self._put_works("build_tower", spots, team)

    def _put_pit(self, _, spots, team, to):
        return self._put_works("build_tank_pit", spots, team)

    def _put_crate(self, _, spots, team, to):
        return self._count(self.batch([(self.game, "put_crate", team, self.at(x, z), 0.0) for x, z in spots]))

    def _toward(self, x, z, team):
        """Unit vector from a point to the nearest base of another side (or the map's middle)."""
        goal = min(((b["x"], b["z"]) for b in self.core.snap["bases"] if b["team"] not in (team, -1)),
                   key=lambda p: math.hypot(p[0] - x, p[1] - z), default=(0.0, 0.0))
        d = math.hypot(goal[0] - x, goal[1] - z) or 1.0
        return Vec3((goal[0] - x) / d, 0, (goal[1] - z) / d)

    def _put_blast(self, size, spots, team, to):
        lethal, radius, damage, armour, look = BLASTS[size]
        out = []
        for x, z in spots:
            at = self.at(x, z, 0.2)
            out += self.batch([(self.game, "apply_blast", at, team, None, lethal, radius, damage, armour),
                               (self.game, "on_explosion", at, team, Vec3(0, 1, 0), look)])
        return sum(1 for _, error in out[::2] if error is None)

    def _put_jet(self, _, spots, team, to):
        return self._count(self.batch([(self.game, "spawn_jet", team, self.at(x, z)) for x, z in spots]))

    def _put_bombs(self, _, spots, team, to):
        x, z = spots[0]
        if math.hypot(to[0] - x, to[1] - z) < 8:          # a plain click: a 60 m lane toward the enemy
            d = self._toward(x, z, team)
            to = (x + d[0] * 60, z + d[2] * 60)
        dx, dz = to[0] - x, to[1] - z
        return self._count(self.batch([
            (self.game, "spawn_bomber", team, self.at(sx, sz), self.at(sx + dx, sz + dz)) for sx, sz in spots]))

    def script(self, path):
        """A script of the game by its path under res://scripts, for calling its static functions."""
        link = self.core.link
        if not getattr(link, "scripts", None) or not self.wk.ustr(self.wk.p.q(link.scripts[0] + 0xF8)):
            link.scripts = (self.game.scr, self.wk.scripts(self.game.scr))
        found = link.scripts[1].get("res://scripts/" + path)
        if not found:
            raise Refused("This build of the game doesn't have that.")
        return found

    def _lane(self, x, z, team, to, length=60):
        """End of a lane: where the mouse was let go, or straight at the enemy after a plain click."""
        if math.hypot(to[0] - x, to[1] - z) >= 8:
            return to
        d = self._toward(x, z, team)
        return x + d[0] * length, z + d[2] * length

    def _put_jdam(self, _, spots, team, to):
        """A strike jet that is sent on a bomb run instead of strafing. Ordering the jet directly
        skips the shop's rules: no price, no need to see the target, no waiting for the last jet."""
        done = 0
        for n, (x, z) in enumerate(spots):
            jet = self.call(self.game, "spawn_jet", team, self.at(x, z))
            o = self.wk.inst(jet.ptr) if jet else None
            if o:
                self.call(o, "bomb_run", n)
                done += 1
        return done

    def _put_napalm(self, _, spots, team, to):
        fire, calls = self.script("logistics/napalm_strike.gd"), []
        for x, z in spots:
            ex, ez = self._lane(x, z, team, to)
            d = math.hypot(ex - x, ez - z) or 1.0
            calls.append((fire, "fly", self.ref(self.game), team, self.at(x, z), Vec3((ex - x) / d, 0, (ez - z) / d)))
        return self._count(self.batch(calls))

    def _put_mines(self, _, spots, team, to):
        field, calls = self.script("weapons/mine_field.gd"), []
        for x, z in spots:
            ex, ez = self._lane(x, z, team, to)
            calls.append((field, "drop", self.ref(self.game), team, self.at(x, z), self.at(ex, ez)))
        return self._count(self.batch(calls))

    def _child(self, path):
        """The game's own helper node running a given script."""
        for node in self.wk.children(self.game.obj):
            o = self.wk.inst(node)
            if o and self.wk.script_path(o) == "res://scripts/" + path:
                return o
        raise Refused("That isn't part of this battle.")

    def _put_para(self, _, spots, team, to):
        planes, done = self._child("logistics/para_drop.gd"), 0
        for x, z in spots:
            why = self.call(planes, "call_down", team, -1, self.at(x, z), True)
            if why:
                if done:
                    break
                raise Refused(f"The paratroopers were refused: {why.lower()}.")
            done += 1
        return done

    def _put_parcel(self, value, spots, team, to):
        """A crate by parachute. Whoever reaches it first gets the supply, so mind the place."""
        drops, n = self._child("logistics/supply_drops.gd"), 0
        for x, z in spots:
            serial = int(self.wk.get_num(drops, "_serial")[0] or 0) + 1
            self._set(drops, "_serial", serial)
            n += self._count(self.batch([(drops, "start", serial, self.at(x, z), value, 1.0, 0.0)]))
        return n

    def _put_plan(self, name, spots, team, to):
        from defilade_plans import Site
        for spot in spots:
            self.core.plans.append(Site(self, name, spot, to if len(spots) == 1 else None, team, self.core.plan_troops))
        return len(spots)

    def _put_nuke(self, _, spots, team, to):
        x, z = spots[0]
        return self._count(self.batch([(self.game, "spawn_nuke", team, self.at(x, z), 1, 0.0, True)]))

    def spawn_at_camera(self):
        """The item last picked in the spawn menu, where the game camera looks. Made for a hotkey."""
        order, cam = self.core.last_spawn, self.core.camera_at
        if not order:
            raise Refused("Pick something in the spawn menu first.")
        if not cam:
            raise Refused("The camera's position isn't known yet.")
        return self.spawn(at=self.clamp(cam[0], cam[1]), **order)

    def wave(self, item, at, team, count, every):
        """Repeat a spawn every so many battle seconds until waves are stopped."""
        self.core.waves.append({"item": item, "at": at, "team": team, "count": count, "every": every,
                                "next": self.core.snap["clock"] + every})
        self.spawn(item, at, None, team, count)
        return f"{item[0]} x{count} for {self.side(team)} every {every} s"

    def stop_waves(self):
        n = len(self.core.waves)
        self.core.waves.clear()
        return f"{some(n, 'wave')} stopped" if n else "No waves were running"

    # ---- units: `ids` limits a command to the selection
    def heal(self, team=None, ids=None):
        men = self.pick("men", team, ids)
        for o in men:
            self.core.revive(o)
            self._set(o, "hp", 100.0, floor=True)
            for k in ("suppression", "hit_limp"):
                self._set(o, k, 0.0)
        return f"{some(len(men), 'soldier')} healed and back on their feet"

    def repair(self, team=None, ids=None):
        cars = self.pick("hulls", team, ids)
        full = {m["id"]: m["max"] for m in self.core.snap["hulls"]}
        for o in cars:
            self._set(o, "hp", full.get(o.obj, 300.0), floor=True)
            self._set(o, "fuel_dry", False)
        self.batch([(o, "repair_gear") for o in cars])
        return f"{some(len(cars), 'vehicle')} repaired"

    def rearm(self, team=None, ids=None):
        men, cars = self.pick("men", team, ids), self.pick("hulls", team, ids)
        for o in men:
            self.core.fill_soldier(o)
        for o in cars:
            self.core.fill_vehicle(o)
        return f"{some(len(men), 'soldier')} and {some(len(cars), 'vehicle')} rearmed"

    def service(self, team=None, ids=None):
        self.heal(team, ids)
        self.repair(team, ids)
        self.rearm(team, ids)
        return "Healed, repaired and rearmed"

    def kill(self, team=None, ids=None):
        men, cars = self.pick("men", team, ids), self.pick("hulls", team, ids)
        self._shoot(men)
        self.batch([(o, "make_wreck") for o in cars])
        return f"{some(len(men), 'soldier')} and {some(len(cars), 'vehicle')} taken out"

    def kill_men(self, team):
        men = self.pick("men", team)
        self._shoot(men)
        return f"{some(len(men), 'soldier')} killed"

    def _shoot(self, men):
        """The first hit only puts a man down, where a medic can still save him; the second kills."""
        self.batch([(o, "take_damage", 99999.0, None) for o in men for _ in (0, 1)])

    def kill_hulls(self, team):
        cars = self.pick("hulls", team)
        self.batch([(o, "make_wreck") for o in cars])
        return f"{some(len(cars), 'vehicle')} wrecked"

    def surrender(self, team=None, ids=None):
        keeper = self.wk.obj_var(self.game, "surrender")
        men = self.pick("men", team, ids)
        if not keeper:
            raise Refused("Nobody can surrender in this mode.")
        out = self.batch([(keeper, "force", self.ref(o)) for o in men])
        return f"{self._count(out)} of {some(len(men), 'soldier')} surrendered"

    def recruit(self, team=None, ids=None):
        """Enemy soldiers change sides and join your squads."""
        men = [o for o in self.pick("men", team, ids) if self.wk.get_num(o, "team")[0] != self.core.team]
        if not men:
            raise Refused("Select enemy soldiers first.")
        self.heal(ids={o.obj for o in men})
        game = self.ref(self.game)
        out = self.batch([(game, "convert_prisoner", self.ref(o), self.core.team, None) for o in men])
        return f"{self._count(out)} of {some(len(men), 'soldier')} now fight for you"

    def area(self, tool, at, radius, whose):
        """Run a unit command on everyone within `radius` metres of a point."""
        teams = {"own": [self.core.team], "foe": self.core.rivals(), "all": list(self.core.sides)}[whose]
        snap = self.core.snap
        ids = {m["id"] for m in snap["men"] + snap["hulls"] if m["team"] in teams and not m["dead"]
               and math.hypot(m["x"] - at[0], m["z"] - at[1]) <= radius}
        if not ids:
            raise Refused(f"Nobody of {'your side' if whose == 'own' else 'the enemy' if whose == 'foe' else 'either side'}"
                          f" within {radius} m of that point.")
        return getattr(self, tool)(ids=ids)

    def immobilise(self, team=None, ids=None):
        cars = self.pick("hulls", team, ids)
        self.batch([(o, "shed_track", s, Vec3(0, 0, 0)) for o in cars for s in (0, 1)])
        return f"{some(len(cars), 'vehicle')} stopped in their tracks"

    def disarm(self, team=None, ids=None):
        men, cars = self.pick("men", team, ids), self.pick("hulls", team, ids)
        for o in men:
            for k in ("ammo", "spare_mags", "grenades", "rockets", "smokes"):
                self._set(o, k, 0)
        for o in cars:
            self._set(o, "_mg_belt", 0)
            ha = self.wk.obj_var(o, "hull_ammo")
            for k in ("shells", "stow", "tows") if ha else ():
                self._set(ha, k, 0)
        return f"{some(len(men), 'soldier')} and {some(len(cars), 'vehicle')} out of ammunition"

    def _set(self, o, key, value, floor=False):
        """Write a number or bool member, keeping its type. floor: only ever raise it."""
        wk = self.wk
        v = wk.var(o, key)
        t, raw = wk.variant(v)
        if t == 1:
            wk.p.write(v + 8, bytes([bool(value)]))
        elif t in (2, 3):
            if not floor or wk.get_num(o, key)[0] < value:
                wk.set_num(v, t, value)

    def teleport(self, at, ids):
        units = self.pick("men", None, ids) + self.pick("hulls", None, ids)
        if not units:
            raise Refused("Select units on the map first.")
        spots = self.spread(at, len(units), 9.0 if self.pick("hulls", None, ids) else 2.5)
        self.survey(spots)
        self.batch([(o, "set_global_position", self.at(x, z, 0.05)) for o, (x, z) in zip(units, spots)])
        return f"{some(len(units), 'unit')} moved"

    def order(self, at, ids):
        """Send the selection somewhere with the game's own orders."""
        snap = self.core.snap
        squads = {m["squad"] for m in snap["men"] if m["id"] in ids and m.get("squad")}
        cars = self.pick("hulls", None, ids)
        calls = []
        for p in squads:
            o = self.wk.inst(p)
            if o:
                team = self.wk.get_num(o, "team")[0]
                calls.append((o, "order_move", Vec3(at[0], 0, at[1]), self._toward(*at, team)))
        for o, (x, z) in zip(cars, self.spread(at, max(1, len(cars)), 10.0)):
            calls.append((o, "order_to", Vec3(x, 0, z)))
        if not calls:
            raise Refused("Select units on the map first.")
        self.batch(calls)
        return f"{some(len(squads), 'squad')} and {some(len(cars), 'vehicle')} on their way"

    def promote(self, team=None, ids=None):
        """Top rank: steadier, faster soldiers, with the stripes to show for it."""
        men, calls = self.pick("men", team, ids), []
        top = len(RANKS) - 1
        for o in men:
            record = self.wk.obj_var(o, "record")
            if record:
                self._set(record, "grade", top, floor=True)
                calls.append((o, "wear_rank", top))
        self.batch(calls)
        return f"{some(len(calls), 'soldier')} promoted to {RANKS[top]}"

    def general(self, team, mood, force=0):
        """Change how a computer general plays. "normal" puts its own character back."""
        ai = self.core.snap["ai"].get((team, force)) or {}
        o = self.wk.inst(ai["id"]) if ai.get("id") else None
        if not o or "commit" not in o.idx:
            raise Refused("That side has no computer general.")
        own = self.core.moods.setdefault(o.obj, {})
        for key in {k for m in MOODS.values() for k in m}:
            now = self.wk.get_num(o, key)[0]
            if now is not None:
                own.setdefault(key, now)
                self._set(o, key, MOODS[mood].get(key, own[key]))
        return f"{ai['title'] or 'The general'} ({ai['who'].lower()}) now plays {mood}"

    def stop(self, ids):
        cars, men = self.pick("hulls", None, ids), self.pick("men", None, ids)
        self.batch([(o, "cancel_orders") for o in cars] + [(o, "stop") for o in cars]
                   + [(o, "halt") for o in men])
        return f"{some(len(cars) + len(men), 'unit')} halted"

    def set_hp(self, value, ids):
        units = self.pick("men", None, ids) + self.pick("hulls", None, ids)
        for o in units:
            self._set(o, "hp", float(value))
        return f"HP set to {value:g} on {some(len(units), 'unit')}"

    # ---- bases, flags, match
    def _site(self, ident):
        o = self.wk.inst(ident)
        if not o or "hp" not in o.idx:
            raise Refused("That building is gone.")
        return o

    def base_take(self, ident, team):
        o = self._site(ident)
        if "ammo_train_t" in o.idx:
            self.call(o, "change_team", team)
            if team == self.core.team:           # yours, not an ally's
                self._set(o, "force", self.core.sides.force)
            return f"Base now belongs to {self.side(team)}"
        raise Refused("Only bases can change hands; their buildings follow.")

    def base_finish(self, ident):
        self.call(self._site(ident), "_raise", False)
        return "Construction finished"

    def base_destroy(self, ident):
        self.call(self._site(ident), "take_blast", 99999.0)
        return "Building destroyed"

    def base_fill(self, ident):
        o = self._site(ident)
        self._set(o, "ammo", 12.0)
        full = next((b["max"] for b in self.core.snap["bases"] + self.core.snap["sheds"] if b["id"] == ident), 700.0)
        self._set(o, "hp", full, floor=True)
        return "Building repaired and stocked"

    def bases_fill(self, team):
        snap = self.core.snap
        mine = [b for b in snap["bases"] + snap["sheds"] if b["team"] == team and (team != snap["team"] or owned(b, snap))]
        for b in mine:
            o = self.wk.inst(b["id"])
            if o:
                self._set(o, "hp", b["max"], floor=True)
                self._set(o, "ammo", 12.0)
        return f"{some(len(mine), 'building')} repaired and stocked"

    def bases_destroy(self, team):
        mine = [self.wk.inst(b["id"]) for b in self.core.snap["bases"] + self.core.snap["sheds"]
                if b["team"] in (team if isinstance(team, (list, tuple)) else (team,))]
        self.batch([(o, "take_blast", 99999.0) for o in mine if o])
        return f"{some(len(mine), 'building')} destroyed"

    def flag(self, team, ident=None):
        n = 0
        for f in self.core.snap["flags"]:
            if ident is None or f["id"] == ident:
                o = self.wk.inst(f["id"])
                if o:
                    self._set(o, "holder", team)
                    self._set(o, "capture_t", 0.0)
                    n += 1
        if not n:
            raise Refused("There are no flags in this battle.")
        return f"{n} flag{'s' * (n != 1)} given to {self.side(team)}" if team >= 0 else f"{n} flags neutral"

    def tickets(self, team, value):
        cq = self.wk.obj_var(self.supply(), "rts_conquest")
        slot = self.wk.team_slot(cq, "tickets", team) if cq else None
        if not slot:
            raise Refused("This battle has no tickets.")
        self.wk.p.write(slot, struct.pack("<d", max(0.0, float(value))))
        return f"Tickets of {self.side(team)} set to {value:g}"

    def win(self, team):
        """Runs every other side out of tickets; the game then ends the match by its own rules."""
        for other in self.core.sides:
            if other != team:
                self.tickets(other, 0)
        return f"The battle goes to {self.side(team)}"

    def knock_out(self, team):
        """Takes sides out of the battle by their tickets."""
        for t in team if isinstance(team, (list, tuple)) else (team,):
            self.tickets(t, 0)
        return f"{self.side(team).capitalize()} ran out of tickets"

    def credit(self, res, team, amount, force=None):
        """To you on your own side, to every player of another side, or to the one player `force`."""
        sides, sn = self.core.sides, self.supply()
        if force is not None:
            slots = purses(self.wk, sn, res, team)[force:force + 1]
        else:
            slots = funds(self.wk, sn, res, team, sides)
        if not any(slots):
            raise Refused(f"This battle has no {res}.")
        for slot in slots:
            self.wk.p.write(slot, struct.pack("<d", max(0.0, (self.wk.p.d(slot) or 0.0) + amount)))
        who = next((p["who"] for p in self.core.snap["players"] if (p["team"], p["force"]) == (team, force)), None)
        who = {"You": "you", None: "you" if team == sides[0] else self.side(team)}.get(who, who)
        return f"{amount:+,g} {res} for {who}{', each player' if len(slots) > 1 else ''}"

    def stock(self, what, team, count=1):
        sn = self.supply()
        method = {"strikes": "stock_strike", "jets": "stock_jet", "jdams": "stock_jdam",
                  "mines": "stock_mines", "napalms": "stock_napalm", "nukes": "stock_nuke"}[what]
        self.call(sn, method, team, int(count))
        return f"+{count} {what} in stock for {self.side(team)}"

    def lorry(self, team, ammo=False):
        ok = self.call(self.supply(), "buy_ammo_truck" if ammo else "buy_truck", team)
        if not ok:
            raise Refused("No base can take another lorry right now.")
        return "Ammo truck ordered" if ammo else "Supply lorry ordered"

    # ---- battles
    def _window(self):
        link = self.core.window or self.core.link
        if not link or not link.game:
            raise Refused("The game window isn't ready.")
        return link

    def _hand_over(self, link, target, method, *args):
        """Calls that tear the battle down don't return in time; that isn't a failure."""
        try:
            link.bridge().call(target, method, *args, timeout=1.5)
        except BridgeError as e:
            if "stopped responding" not in str(e) and "running frames" not in str(e):
                raise

    def new_battle(self, field, seats=(2, 1), faction=0, enemy=1, tickets=0, supply=100, fog=True,
                   general=None):
        """From the main menu: fill in the menu's own options and press its start button, so the
        battle is built exactly as if it had been set up by hand. seats is (sides, players each)."""
        link = self._window()
        wk, menu = link.walker, link.walker.obj_var(link.game, "tester_menu")
        if not menu:
            raise Refused("Go to the main menu first.")
        br = link.bridge()
        page = wk.constant(menu.scr, "SEATS_PAGE")
        if page is None:
            raise Refused("This build of the game has no seats page.")
        for _ in range(12):
            if wk.statics(page.ptr, 2).get("lay") == tuple(seats):
                break
            br.call(page, "step_layout")
        else:
            raise Refused("The game doesn't offer that number of sides.")
        # The page only fills the first seat of each enemy side. Yours is w1; allies get the game's default.
        bots = lambda: wk.statics(page.ptr, 2).get("bots") or {}
        for side in sorted({seat[0] for seat in bots()} | {"w"}):
            for seat in (f"{side}{i + 1}" for i in range(seats[1])):
                for _ in range(8 if seat != "w1" else 0):
                    if bots().get(seat) and (general in (None, bots()[seat]) or side == "w"):
                        break
                    br.call(page, "step_seat", seat)
        for key, value in (("map_idx", field), ("faction_idx", faction), ("enemy_idx", enemy),
                           ("rts_tickets", tickets), ("ai_supply", supply), ("fog_idx", int(fog))):
            self._set(menu, key, value)
        self._hand_over(link, link.game, "_on_tester_play", field)
        return f"Starting a {LAYOUTS[tuple(seats)]}"

    def restart(self):
        link = self._window()
        solo = self.core.solo_node(link) if self.core.window else None
        if solo:
            self._hand_over(link, solo, "restart")
        else:
            self._hand_over(link, link.game, "restart_match")
        return "Restarting the battle"

    def quit_battle(self):
        link = self._window()
        self._hand_over(link, link.game, "_quit_to_tester_menu")
        return "Back to the main menu"

    # ---- time
    def speed(self, value):
        value = max(0.1, min(8.0, float(value)))
        self.call(self.core.engine(), "set", "time_scale", value)
        if self.core.window:                       # the window shows the battle at its own rate
            w = self.core.window
            w.bridge().call(w.engine(), "set", "time_scale", value)
        self.core.time_scale = value
        return f"Game speed {value:g}x"

    def pause(self, on=None):
        on = self.core.state != "paused" if on is None else on
        link = self.core.window or self.core.link
        br, wk, game = link.bridge(), link.walker, link.game
        solo = self.core.solo_node(link) if self.core.window else None
        if solo:
            br.call(solo, "hold_for", Obj(game.obj, wk.p.q(game.obj + 0x50)), on)
        else:
            br.call(link.tree(), "set", "paused", on)
        if on:
            return "Battle paused"
        closed = self._let_go(link, solo)
        running = self.core.link.walker
        for _ in range(30):                        # the server follows the window a moment later
            if not running.paused() and not wk.paused():
                return "Battle resumed" + (f", closed {' and '.join(closed)}" if closed else "")
            time.sleep(0.05)
        raise Refused("The game is still holding the battle. Look for an open window or message in the game.")

    def _let_go(self, link, solo):
        """Put away whatever of the game's own is stopping the battle. Returns what that was."""
        br, wk, game, closed = link.bridge(), link.walker, link.game, []
        menu = wk.obj_var(game, "pause_menu")
        if menu and wk.get_bool(menu, "is_open"):
            br.call(menu, "close")
            closed.append("the pause menu")
        for o in map(wk.inst, wk.children(game.obj)):
            if o and wk.script_path(o) == "res://scripts/modes/tactical_pause.gd" and wk.get_bool(o, "held"):
                br.call(o, "hold", False)
                closed.append("the tactical pause")
        split = wk.constant(wk.obj_var(game, "net_game").scr, "SOLO_SPLIT") if solo else None
        table = (wk.statics(split.ptr, 1).get("_held_by") or {}) if split else {}
        for who in [br.call(weak, "get_ref") for weak in table.values() if weak]:     # everyone else who asked for it
            o = wk.inst(who.ptr) if who else None
            if o and (wk.script_path(o) or "").endswith("/report_guide.gd"):
                br.batch([(o, "put_away")])
                closed.append("the game's guide")
            if who:
                br.call(solo, "hold_for", who, False)
        return closed

    # ---- the game window: camera, fog, settings
    def camera(self, at):
        link = self.core.window or self.core.link
        link.bridge().call(link.game, "look_at_ground", Vec3(at[0], 0, at[1]))
        return None

    def setting(self, method, value, label):
        link = self.core.window or self.core.link
        link.bridge().call(link.game, method, value)
        return label
