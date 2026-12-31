"""Reads the state of the game: which screen it is on, and everything in the running battle.

Nothing in this file writes to the game. `survey` decides the exact state (menu, loading, waiting
for the window, live, paused, ...) from the game's own flags, `snapshot` reads one moment of the
battle, `Terrain` the things that don't move, and `History` turns snapshots into graphs and events.
"""
import math
import struct
import time
from collections import deque

VSIZE = 0x18
SOLO, MPLAY = "SOLO_SPLIT", "MP_SPLIT"

VEHICLES = ("Tank", "Utility vehicle", "Supply lorry", "Grad", "Technical", "Howitzer", "Hind gunship",
            "2A7V tank", "BMP-3", "M2A3 Bradley", "Ammo truck", "Radar truck", "T-90 tank",
            "Air defence", "Bridge tank", "AH-64 gunship", "UH-60 transport", "MT-LB carrier", "TOS-1A",
            "M1130 Stryker", "BTR-80", "Kozak MRAP", "MaxxPro MRAP", "4x4", "Digger", "Land drone",
            "Scud launcher", "T-72 tank", "Katyusha", "T-90M tank", "M1A2 tank", "KA-52 gunship")
AIRCRAFT = {6, 15, 16, 31}
TANKS = {0, 7, 12, 27, 29, 30}
GUNS = {3, 5, 18, 26, 28}
SUPPORT = {2, 10, 11, 13, 14, 24, 25}
SOLDIERS = ("Rifleman", "Machine gunner", "Marksman", "Medic", "Support", "Rocket man", "Drone operator",
            "Mortar gunner", "Mortar loader", "Medevac", "Engineer", "Tank crew", "Porter", "MANPADS",
            "ATGM gunner", "ATGM loader", "Sniper", "Spotter")
SOLDIER_TAG = ("R", "MG", "DM", "+", "S", "AT", "DR", "M1", "M2", "+", "E", "C", "P", "AA", "TG", "T2",
               "SN", "SP")
FACILITIES = ("Barracks", "Factory", "Research", "Helipad", "Medic tent", "Docks", "Missile silo")
MODES = ("Skirmish", "Conquest", "Trenches", "Operation", "RTS", "Explosion range", "Hold the town",
         "Battle sandbox", "Thumbnail studio", "Survival", "Campaign", "Battle royale",
         "Search and destroy")
STYLES = ("Prototype", "Desert", "Grassland", "Winter")
LAYOUTS = ("Countryside", "City", "Rivers", "Farmland", "Towns and trenches", "Villages")
GENERALS = ("Balanced", "Creative", "Turtle", "Aggressor", "Any")
COMMANDS = ("No order", "Move", "Hold", "Suppress", "Flank left", "Flank right", "Assault", "Capture",
            "Withdraw")
PLANS = ("Advance", "Fix", "Flank", "Assault", "Recover")
MINDS = ("Advancing", "Moving to cover", "In cover", "Peeking", "Repositioning", "Last stand",
         "Manoeuvring", "Going to a casualty", "Dragging a casualty", "Treating a casualty", "Downed",
         "Dead", "Resupplying", "Placing a crate", "Withdrawing", "Fetching a crate", "Scavenging",
         "Sallying out", "Digging", "Drawing ammo", "Escorting", "Crewing up", "Repairing", "Prone",
         "Handing up", "Roping", "Riding a hull")

# The menu's battlefields: (name, index, shown in the game's own list)
MAPS = (("Desert", 9), ("Desert river", 10), ("Soviet city", 12), ("Industrial town", 13),
        ("City and works", 14), ("Eastern village", 15), ("The capital", 16), ("Realistic autumn", 17),
        ("Map generator", 11))
FACTIONS = ("West", "East", "Rebels")
BOTS = (("Gambit", "experimental_gambit"), ("Echelon", "experimental_frontal"), ("Spearhead", "experimental_v2"),
        ("Dem", "experimental_dem"), ("Player 1", "experimental_player1"), ("Experimental", "experimental"))

PROPER = {3, 6, 7, 8, 9, 12, 15, 16, 17, 18, 19, 20, 21, 22, 26, 27, 28, 29, 30, 31}    # model names

RANKS = ("PVT", "PFC", "CPL", "SGT", "SSG")
STRIKE_NAMES = {"strikes": "air strike", "jets": "Su-35 strike", "jdams": "guided bomb", "mines": "mine drop",
                "napalms": "napalm strike", "nukes": "tactical nuke"}

TEAMS = ("Blue", "Red", "Green")

# state -> (short title, tone). Tone is the status light: live, waiting or error.
STATES = {
    "off": ("Game not running", "waiting"),
    "starting": ("Game starting", "waiting"),
    "menu": ("Main menu", "waiting"),
    "server": ("Battle server starting", "waiting"),
    "loading": ("Building the battlefield", "waiting"),
    "joining": ("Waiting for the game window", "waiting"),
    "entering": ("Game window is loading the match", "waiting"),
    "live": ("Battle active", "live"),
    "paused": ("Battle paused", "live"),
    "ended": ("Battle over", "waiting"),
    "closing": ("Match closing", "waiting"),
    "error": ("Trainer error", "error"),
}


class Sides(list):
    """[your team, every enemy team] and what the game calls each of them."""
    names = {}
    people = 1                    # playing, you included; every other seat is the computer's
    force = 0                     # your number among the players of your side
    allied = False                # your side has more players than you

    def top(self, n):
        out = Sides(self[:n])
        out.__dict__.update(self.__dict__)
        return out


def side_name(team, sides):
    """You / Enemy, or You / Red / Rebels once there are two enemies. Team: you and your allies."""
    if team == sides[0]:
        return "Team" if getattr(sides, "allied", False) else "You"
    if team not in sides:
        return "Nobody"
    return "Enemy" if len(sides) == 2 else getattr(sides, "names", {}).get(team) or f"Side {team + 1}"


def possessive(who):
    return {"You": "Your", "Team": "Your side's", "Rebels": "Rebel"}.get(who, who)


def whose(team, sides):
    return possessive(side_name(team, sides))


def tone_of(team, sides):
    """Colour key of a side: own, foe, foe2, ..."""
    i = sides.index(team) if team in sides else -1
    return "info" if i < 0 else "own" if i == 0 else "foe" if i == 1 else f"foe{i}"


def battle_sides(wk, game, team):
    """[your team, every other team in the battle]. Three-sided battles have two enemies."""
    cfg = view(wk, wk.obj_var(game, "cfg"))
    n = cfg.num("teams", 2) if cfg else 2
    n = max(2, min(8, n or 2))
    sides = Sides([team] + [t for t in range(n) if t != team])
    table = wk.statics(game.scr, 1).get("TEAM_NAME") or []        # set by the game for each match
    called = [str(table[t]).title().replace(" Ii", " II") if t < len(table) else name(TEAMS, t, f"Side {t + 1}") for t in range(n)]
    sides.names = {t: called[t] if called.count(called[t]) == 1 else f"{called[t]} {t + 1}" for t in sides}
    sides.force = int(max(0, wk.get_num(game, "player_force")[0] or 0))
    sn = wk.obj_var(game, "supply")
    sides.people = others(wk, game, cfg)
    sides.allied = bool(sn and len(purses(wk, sn, "supply", team)) > 1)
    return sides


def others(wk, game, cfg):
    """How many people are playing, you included. The game keeps an exact head count, so battles against
    the computer always have one, although they too run on a (local) server."""
    ng, mp = wk.obj_var(game, "net_game"), wk.constant(game.scr, MPLAY)
    match = (wk.statics(mp.ptr, 1).get("_mp") if mp is not None else None) or {}
    versus = bool(cfg and cfg.num("versus"))
    return max(match.get("people") or 1, 2 if versus or ng and wk.get_bool(ng, "_in_net_match") else 1)


def purses(wk, sn, res, team):
    """Addresses of a side's supply or manpower, one for each of its players."""
    return wk.purse_slots(sn, res, team)


def own_purse(wk, sn, res, sides):
    mine = purses(wk, sn, res, sides[0])
    return mine[sides.force if sides.force < len(mine) else 0] if mine else None


def funds(wk, sn, res, team, sides):
    """The addresses that supply and manpower cheats write to: yours, or every player's of another side."""
    mine = own_purse(wk, sn, res, sides) if team == sides[0] else None
    return [mine] if mine else purses(wk, sn, res, team)


def players(wk, game, sn, sides):
    """Everyone in the battle, side by side. A side's players are numbered from 0 (the game calls
    that the force), and units, buildings and purses carry the number of the player they belong to."""
    seats = wk.constant(game.scr, "RTS_SEAT")
    table = wk.statics(seats.ptr, 2) if seats is not None else {}
    minds = {}
    for r in table.get("made") or ():
        v = view(wk, wk.inst(r.ptr)) if r else None
        if v:
            minds[v.num("seat_team"), v.num("seat_force")] = v
    out = []
    for team in sides:
        money = {res: [wk.p.d(a) for a in purses(wk, sn, res, team)] if sn else [] for res in ("supply", "manpower")}
        n = max(1, len(money["supply"]))
        crew = []
        for force in range(n):
            me = team == sides[0] and force == (sides.force if sides.force < n else 0)
            bot = ((table.get("bots") or {}).get(team) or {}).get(force) or ""
            if me or bot or n == 1 or sides.people > 1:      # otherwise the seat was left empty
                crew.append({"team": team, "force": force, "me": me,
                             "general": bot_name(bot) or ("" if me or sides.people < 2 else "Person"),
                             "mind": minds.get((team, force)),
                             **{res: x[force] if force < len(x) else None for res, x in money.items()}})
        base, others = "Ally" if team == sides[0] else side_name(team, sides), [p for p in crew if not p["me"]]
        for i, p in enumerate(others):
            p["who"] = base if len(others) == 1 else f"{base} {i + 1}"
        for p in crew:
            p.setdefault("who", "You")
        out += sorted(crew, key=lambda p: not p["me"])
    return out


def bot_name(bot):
    return next((t for t, k in BOTS if k == bot), bot.replace("experimental", "").replace("_", " ").strip().title())


def owner(m, snap):
    """The player a unit or building belongs to, or None where the game doesn't say."""
    crew = [p for p in snap["players"] if p["team"] == m["team"]]
    return crew[0] if len(crew) == 1 else next((p for p in crew if p["force"] == m.get("force")), None)


def owner_name(m, snap):
    p = owner(m, snap)
    return p["who"] if p else side_name(m["team"], snap["sides"])


def owned(m, snap):
    """Yours, not just your side's."""
    p = owner(m, snap)
    return p["me"] if p else m["team"] == snap["team"] and m.get("force") in (None, -1, snap["sides"].force)


def own_jobs(wk, trench, sides, known):
    """Cells of your unfinished building work. Everything men or diggers build, from a base to a
    sandbag, is a job in this one table from the moment it is placed. `known` keeps other players'
    jobs from one call to the next, so that only new ones have to be read."""
    t, raw = wk.variant(wk.var(trench, "works"))
    q = struct.unpack_from("<Q", raw)[0] if t == 27 else 0
    e = wk.p.q(q + 0x20) if q > 0x10000 else 0
    mine, seen = [], {}
    while e and e > 0x10000 and len(seen) + len(mine) < 20000:
        node = wk.p.read(e, 0x40)
        if not node:
            break
        cell, job = wk.decode(node[0x10:0x28], 0), struct.unpack_from("<Q", node, 0x30)[0]
        if known.get(cell) == job:
            seen[cell] = job
        else:
            what = wk.decode(node[0x28:0x40], 1)
            if isinstance(what, dict) and what.get("team") == sides[0] and what.get("by") in (None, -1, sides.force):
                mine.append(cell)
            else:
                seen[cell] = job
        e = struct.unpack_from("<Q", node)[0]
    known.clear()
    known.update(seen)
    return mine


# What a unit costs in the game's own shop, used to weigh armies against each other
SOLDIER_WORTH = (34, 45, 62, 42, 40, 56, 102, 63, 62, 42, 45, 40, 30, 140, 500, 500, 150, 150)
VEHICLE_WORTH = (672, 227, 135, 671, 195, 650, 1552, 610, 421, 421, 158, 285, 672, 400, 240, 1552, 1287, 227,
                 2000, 215, 215, 205, 220, 150, 320, 270, 1500, 672, 186, 672, 610, 1552)
UNIT_NAMES = {200: "Air strike", 201: "Nuke", 202: "Su-35", 203: "Guided bomb", 204: "Mine drop", 205: "Napalm",
              210: "Mech squad", 220: "Rifle squad", 221: "MG team", 222: "AT team", 223: "Recon team",
              224: "Engineers", 225: "MANPADS team", 226: "Mortars", 227: "Sniper pair", 228: "ATGM team",
              229: "Support squad", 230: "Special forces"}


def unit_name(shed, code):
    """What a queue entry of a building is."""
    if code in UNIT_NAMES:
        return UNIT_NAMES[code]
    return name(SOLDIERS if shed in (0, 4) else VEHICLES, code, "Unit")


def worth(m):
    """A unit's price, less what damage has taken off it."""
    table = SOLDIER_WORTH if m["man"] else VEHICLE_WORTH
    if m["dead"] or m["surrendered"] or not 0 <= m["kind"] < len(table):
        return 0.0
    full = 100.0 if m["man"] else m["max"]
    return table[m["kind"]] * (0.3 if m["downed"] else 0.4 + 0.6 * min(1.0, m["hp"] / full if full else 1.0))


def name(table, i, default="Unknown"):
    return table[int(i)] if i is not None and 0 <= i < len(table) else default


class View:
    """All members of one scripted object, copied in a single read."""
    __slots__ = ("wk", "o", "raw")

    def __init__(self, wk, o):
        self.wk, self.o = wk, o
        self.raw = wk.p.read(o.mem, (max(o.idx.values()) + 1) * VSIZE)

    def _at(self, key):
        i = self.o.idx.get(key)
        if i is None or self.raw is None:
            return 0, b""
        b = self.raw[i * VSIZE:i * VSIZE + VSIZE]
        return int.from_bytes(b[:4], "little"), b[8:]

    def num(self, key, default=None):
        """int, float or bool member as a number."""
        t, b = self._at(key)
        if t == 3:
            x = struct.unpack_from("<d", b)[0]
            return x if math.isfinite(x) else default
        if t == 2:
            return struct.unpack_from("<q", b)[0]
        if t == 1:
            return bool(b[0])
        return default

    def vec(self, key):
        """(x, y, z) of a Vector3 member, None while it is unset (infinite)."""
        t, b = self._at(key)
        if t != 9:
            return None
        v = struct.unpack_from("<3f", b)
        return v if all(map(math.isfinite, v)) else None

    def text(self, key):
        t, b = self._at(key)
        return self.wk.ustr(struct.unpack_from("<Q", b)[0]) or "" if t == 4 else ""

    def any(self, key, depth=1):
        t, b = self._at(key)
        return self.wk.decode(struct.pack("<Q", t) + b, depth) if b else None

    def obj(self, key):
        t, b = self._at(key)
        if t != 24:
            return None
        oid, p = struct.unpack_from("<QQ", b)
        return self.wk.inst(p) if p > 0x10000 and self.wk.p.q(p + 0x50) == oid else None

    def count(self, key):
        return self.wk.array(self.o, key)[1]


def view(wk, o):
    v = View(wk, o) if o else None
    return v if v is not None and v.raw else None


# ============================================================================ state machine
def solo_split(wk, game):
    """The game's own record of the window <-> local battle server link, or {}."""
    ng = wk.obj_var(game, "net_game")
    if not ng:
        return {}
    solo = wk.constant(ng.scr, SOLO)
    if solo is None:
        return {}
    st = wk.statics(solo.ptr)
    out = {"is_child": bool(st.get("is_child")), "single": True}
    mp = wk.constant(solo.ptr, MPLAY)
    if mp is not None:
        out["mp_child"] = bool(wk.statics(mp.ptr).get("child"))
    link = view(wk, wk.inst(st["i"].ptr)) if st.get("i") is not None else None
    if link:
        out.update(child_pid=link.num("child_pid", -1), joined=link.num("_joined", False),
                   held=link.num("held", False), had_window=link.num("_had_window", False),
                   link_gone=link.num("_link_gone", False), port=link.num("port", 0))
    return out


def rebuilding(wk):
    """True while a battlefield is being built: the game keeps a load timer under the root for
    exactly that long. This is what tells a restart from a pause; every other flag looks the same."""
    root = wk.root()
    for node in wk.children(root) if root else ():
        o = wk.inst(node)
        if o and "longest_part" in o.idx and "longest_ms" in o.idx:
            return True
    return False


def survey(wk, game, window=None):
    """(state, details) of the process that runs the battle.

    `window` is (walker, game) of the game window when the battle runs in a separate local server.
    The checks are ordered the way a match passes through them."""
    if game is None:
        return ("server" if window else "starting"), {}
    g = view(wk, game)
    ng = view(wk, wk.obj_var(game, "net_game"))
    link = solo_split(wk, game)
    child, live = link.get("is_child"), bool(ng and ng.num("_live"))
    paused = wk.paused()
    cfg = view(wk, wk.obj_var(game, "cfg"))
    mode = cfg.num("mode", 0) if cfg else 0
    info = {"paused": paused, "mode": mode, "link": link, "menu_open": False}

    win = None
    if window and window[1]:
        win = view(window[0], window[1])
        pause = view(window[0], win.obj("pause_menu")) if win else None
        info["menu_open"] = bool(pause and pause.num("is_open"))
    elif g:
        pause = view(wk, g.obj("pause_menu"))
        info["menu_open"] = bool(pause and pause.num("is_open"))

    if not child and (g.obj("tester_menu") or g.obj("menu")):
        return "menu", info
    if child:
        if win and (win.obj("tester_menu") or win.obj("menu")):
            return "closing", info
        if rebuilding(wk):
            return "loading", info
        if g.num("match_over"):
            return "ended", info
        if link.get("link_gone"):
            return "closing", info
        if ng and ng.num("_lobby_paused"):
            return ("entering" if link.get("had_window") else "joining"), info
        if live:
            return ("paused" if paused else "live"), info
        return ("loading" if paused or mode else "server"), info
    if rebuilding(wk):
        return "loading", info
    if not g.obj("pause_menu"):              # made as the very last step of a load
        return ("loading" if paused or mode else "starting"), info
    if g.num("match_over"):
        return "ended", info
    return ("paused" if paused else "live"), info


# ============================================================================ snapshot
def yaw_of(basis):
    """Heading of a 3x3 basis: the model's front is (sin yaw, cos yaw) in world (x, z)."""
    return math.atan2(-basis[2], -basis[8])


def snapshot(wk, game, sides):
    """One moment of the battle. Per-side lists follow the order of `sides`; yours is first."""
    team = sides[0]
    g = view(wk, game)
    sn_o = g.obj("supply")
    sn = view(wk, sn_o)
    snap = {"t": time.monotonic(), "sim": g.num("sim_time", 0.0), "clock": g.num("_round_t", 0.0),
            "team": team, "sides": sides, "over": bool(g.num("match_over")), "winner": g.num("winner", -1),
            "reason": g.text("win_reason"), "men": [], "hulls": [], "bases": [], "sheds": [],
            "flags": [], "air": [], "squads": {}}
    snap["shots"] = numbers(wk, game, "shots")
    snap["hits"] = numbers(wk, game, "hits")
    for o in objects(wk, game, "squads"):
        v = view(wk, o)
        if v:
            snap["squads"][o.obj] = {
                "id": o.obj, "team": v.num("team"), "callsign": v.num("callsign", 0),
                "order": name(COMMANDS, v.num("cmd"), "No order"), "plan": name(PLANS, v.num("plan"), ""),
                "to": v.vec("cmd_at") if v.num("cmd") else v.vec("objective")}
    for o in objects(wk, game, "soldiers"):
        m = soldier(wk, o)
        if m:
            snap["men"].append(m)
    for o in objects(wk, game, "vehicles"):
        m = vehicle(wk, o)
        if m:
            snap["hulls"].append(m)
    for key in ("bombers", "drones"):
        for o in objects(wk, game, key):
            at = wk.origin(o.obj)
            if at:
                v = view(wk, o)
                snap["air"].append({"id": o.obj, "what": key[:-1], "x": at[0], "z": at[2],
                                    "team": v.num("team", -1) if v else -1})
    snap["drops"] = parachutes(wk, game)
    if sn:
        supply_side(wk, sn_o, sn, snap, sides)
    snap["players"] = players(wk, game, sn_o, sides)
    ai = view(wk, g.obj("rts_commander"))
    snap["ai"] = {}                              # (team, player) -> what that general is up to
    for p in [p for p in snap["players"] if p["general"]] or [{"team": t, "force": 0} for t in sides[1:]]:
        mind = p.get("mind") or ai
        if mind:
            snap["ai"][p["team"], p["force"]] = {**commander(wk, mind, p["team"]), "who": p.get("who") or side_name(p["team"], sides)}
    return snap


def parachutes(wk, game):
    """Supply crates on their way down or waiting to be collected."""
    def find():
        for node in wk.children(game.obj):
            o = wk.inst(node)
            if o and wk.script_path(o) == "res://scripts/logistics/supply_drops.gd":
                return o
        return None

    node = wk.memo(game.obj, "drops", find)
    node = wk.revalidate(node) if node else None
    out = []
    for o in objects(wk, node, "drops") if node else ():
        v = view(wk, o)
        at = v and (v.vec("at") or v.vec("to") or v.vec("land"))
        if at:
            out.append({"id": o.obj, "x": at[0], "z": at[2], "value": v.num("value", 0) or 0})
    return out


def objects(wk, o, key):
    """Scripted objects in an Array member, freed ones skipped."""
    d, n = wk.array(o, key)
    raw = wk.p.read(d, n * VSIZE) if d and n else None
    for i in range(n if raw else 0):
        t, oid, p = struct.unpack_from("<QQQ", raw, i * VSIZE)
        if t & 0xFFFFFFFF == 24 and p > 0x10000 and wk.p.q(p + 0x50) == oid:
            inst = wk.inst(p)
            if inst:
                yield inst


def numbers(wk, o, key):
    d, n = wk.array(o, key)
    out = []
    for i in range(min(n, 16) if d else 0):
        x = wk.decode(wk.p.read(d + i * VSIZE, VSIZE) or bytes(24), 0)
        out.append(x if isinstance(x, (int, float)) else 0)
    return out


def soldier(wk, o):
    v = view(wk, o)
    at = wk.origin(o.obj) if v else None
    if not at or v.num("retired"):
        return None
    kind = wk.memo(o.obj, "kind", lambda: (lambda c: c.num("kind", 0) if c else 0)(view(wk, v.obj("cls"))))
    m = {"id": o.obj, "man": True, "kind": kind, "team": v.num("team", -1), "x": at[0], "y": at[1],
         "z": at[2], "yaw": yaw_of(wk.basis(o.obj)), "hp": v.num("hp", 0.0), "dead": bool(v.num("dead")),
         "downed": bool(v.num("downed")), "surrendered": bool(v.num("surrendered")), "force": v.num("force", 0),
         "ammo": v.num("ammo", 0), "mags": v.num("spare_mags", 0), "nades": v.num("grenades", 0),
         "rockets": v.num("rockets", 0), "smokes": v.num("smokes", 0),
         "suppression": v.num("suppression", 0.0), "below": bool(v.num("below")),
         "crew": v.num("crew_id", 0), "reloading": bool(v.num("reloading"))}
    m["name"] = wk.memo(o.obj, "name", lambda: person(wk, v.obj("record"))) or name(SOLDIERS, kind)
    c = view(wk, v.obj("cls"))
    m["sight"] = c.num("sight_range", 0.0) if c else 0.0
    r = view(wk, v.obj("record"))
    if r:
        m["rank"], m["kills"], m["wrecks"] = r.num("grade", 0), r.num("downs", 0), r.num("hulls", 0)
    brain = v.obj("brain")
    b = view(wk, brain)
    if b:
        m["mind"] = name(MINDS, b.num("state"), "")
        m["to"] = b.vec("objective")
        sq = b.obj("squad")
        m["squad"] = sq.obj if sq else 0
    return m


def person(wk, record):
    r = view(wk, record)
    if not r:
        return None
    nick = r.text("nick")
    full = " ".join(x.title() for x in (r.text("first"), r.text("last")) if x)
    return f"{full} “{nick.title()}”" if nick and full else full or None


def vehicle(wk, o):
    v = view(wk, o)
    at = wk.origin(o.obj) if v else None
    if not at:
        return None
    kind = v.num("kind", 0)
    m = {"id": o.obj, "man": False, "kind": kind, "name": name(VEHICLES, kind), "team": v.num("team", -1),
         "x": at[0], "y": at[1], "z": at[2], "yaw": yaw_of(wk.basis(o.obj)), "hp": v.num("hp", 0.0),
         "dead": bool(v.num("dead")), "downed": False, "surrendered": False, "force": v.num("force", 0),
         "speed": abs(v.num("_speed", 0.0)), "to": v.vec("dest"), "belt": v.num("_mg_belt", 0),
         "fuel_dry": bool(v.num("fuel_dry")), "abandoned": bool(v.num("gave_up")), "below": False,
         "tracks": sum(1 for x in v.any("track_gone") or () if x)}
    m["max"] = wk.memo(o.obj, "max", lambda: 300.0 * (wk.scale_of(o.scr, kind) or 1.0))
    ha = view(wk, v.obj("hull_ammo"))
    if ha:
        for k in ("shells", "stow", "tows"):
            m[k], m[k + "_max"] = ha.num(k, 0), ha.num(k + "_max", 0)
    return m


def supply_side(wk, sn_o, sn, snap, sides):
    for key in ("supply", "manpower"):           # what you can spend yourself, and each enemy side's total
        mine = own_purse(wk, sn_o, key, sides)
        found = [[mine] if mine else []] + [purses(wk, sn_o, key, t) for t in sides[1:]]
        snap[key] = [sum(wk.p.d(a) or 0.0 for a in slots) if slots else None for slots in found]
    earned = sn.any("earned") or {}              # the game only counts this for a whole side
    snap["earned"] = [None if t == sides[0] and sides.allied else earned.get(t, 0.0) for t in sides]
    snap["stock"] = {k: [stocked(sn.any(k) or {}, t, sides) for t in sides]
                     for k in ("strikes", "jets", "jdams", "mines", "napalms", "nukes")}
    for o in objects(wk, sn_o, "fobs"):
        b, at = view(wk, o), wk.origin(o.obj)
        if b and at:
            snap["bases"].append({
                "site": "base", "id": o.obj, "team": b.num("team", -1), "force": b.num("force", 0), "x": at[0], "z": at[2], "hp": b.num("hp", 0.0),
                "max": max(900.0 if b.num("post") else 1440.0, b.num("hp", 0.0)), "built": bool(b.num("built")),
                "ammo": b.num("ammo", 0.0), "main": bool(b.num("og")), "post": bool(b.num("post")),
                "contested": bool(b.num("contested")), "men": b.num("defenders", 0),
                "taking": b.num("capture_t", 0.0)})
    for o in objects(wk, sn_o, "facilities"):
        f, at = view(wk, o), wk.origin(o.obj)
        if f and at:
            q = f.any("queue") or []
            snap["sheds"].append({
                "site": "shed", "id": o.obj, "team": f.num("team", -1), "force": f.num("force", 0), "x": at[0], "z": at[2], "hp": f.num("hp", 0.0),
                "max": 700.0, "kind": f.num("kind", 0), "name": name(FACILITIES, f.num("kind")),
                "built": bool(f.num("built")), "queue": len(q), "cycle": f.num("_cycle_t", 0.0),
                "next": unit_name(f.num("kind", 0), q[0]) if q and isinstance(q[0], int) else ""})
    points = sn.obj("points")
    for o in objects(wk, points, "points") if points else ():
        p = view(wk, o)
        at = p and p.vec("at")
        if at:
            snap["flags"].append({"id": o.obj, "x": at[0], "z": at[2], "team": p.num("holder", -1),
                                  "letter": p.text("letter"), "name": p.text("word").title(),
                                  "taker": p.num("capture_team", -1), "taking": p.num("capture_t", 0.0)})
    cq = view(wk, sn.obj("rts_conquest"))
    if cq:
        t = cq.any("tickets") or []
        snap["tickets"] = [t[s] if 0 <= s < len(t) else 0 for s in sides]
        snap["ticket_start"] = cq.num("start", 0) or max(snap["tickets"] + [1])
        bl = cq.any("bleed") or []
        snap["bleed"] = [bl[s] if 0 <= s < len(bl) else 0 for s in sides]
        lost = cq.any("lost", 2) or []
        snap["lost"] = [lost[s] if 0 <= s < len(lost) and isinstance(lost[s], dict) else {} for s in sides]


def stocked(table, team, sides):
    """Air strikes in hand. Sides with several players file them under 16 x (player + 1) + team."""
    if team == sides[0]:
        return table.get(team, 0) + table.get(16 * (sides.force + 1) + team, 0)
    return sum(n for key, n in table.items() if key % 16 == team)


def commander(wk, ai, foe):
    """What the computer general is doing, in its own words."""
    out = {}
    for key, member in (("note", "_last_note"), ("why", "_last_why"), ("spend", "_spend_note"),
                        ("income", "_income_rate")):
        out[key] = (ai.any(member) or {}).get(foe)
    who = (ai.any("generals", 1) or {}).get(foe)
    p = view(wk, wk.inst(who.ptr)) if hasattr(who, "ptr") else None
    if p:
        out["title"] = p.text("title").title()
        out["kind"] = name(GENERALS, p.num("kind"), "")
        out["traits"] = {k: p.num(k, 0.0) for k in ("commit", "raid_appetite", "storm_appetite",
                                                    "dig_budget", "share_army", "max_bases",
                                                    "withdraw_at", "wave_men")}
        out["id"] = who.ptr
    return out


def camera(wk, game):
    """(x, z, metres shown to each side) of the game window's camera."""
    pivot = wk.obj_of(wk.var(game, "_cam_pivot"))
    at = wk.origin(pivot) if pivot else None
    zoom = wk.get_num(game, "_cam_zoom")[0]
    return (at[0], at[2], zoom * 1.24) if at and zoom else None


def battle_config(wk, game):
    c = view(wk, wk.obj_var(game, "cfg"))
    if not c:
        return {}
    bots = c.any("seat_bots") or {}
    return {"mode": name(MODES, c.num("mode")), "style": name(STYLES, c.num("style")),
            "layout": name(LAYOUTS, c.num("layout")), "seed": c.num("map_seed", 0),
            "fog": bool(c.num("rts_fog")), "tickets": c.num("rts_tickets", 0),
            "factions": c.any("factions") or [], "bots": [str(b) for b in bots.values()]}


# ============================================================================ terrain
class Terrain:
    """Everything on the map that doesn't move, as numpy arrays in world metres."""

    def __init__(self, wk, game):
        import numpy as np
        g = view(wk, game)
        ar_o = g.obj("arena")
        ar = view(wk, ar_o)
        if not ar:
            raise LookupError("no arena yet")
        self.half = ar.num("half", 726.4)
        cfg = view(wk, g.obj("cfg"))
        self.style = cfg.num("style", 1) if cfg else 1
        self.seed = cfg.num("map_seed", 0) if cfg else 0
        self.parks = self._rects(wk, ar_o, "parks")
        self.yards = self._rects(wk, ar_o, "_no_build")
        self.buildings = []
        for o in objects(wk, ar_o, "buildings"):
            b = view(wk, o)
            for r in (b.any("wings") or [b.any("rect")]) if b else ():
                if isinstance(r, tuple) and len(r) == 4:
                    self.buildings.append(r)
        self.boxes = self._boxes(wk, ar_o)
        sn_o = g.obj("supply")
        self.roads = roads(wk, sn_o) if sn_o else np.zeros((0, 4), np.float32)
        self.gates = [v for v in (sn_o and view(wk, sn_o).any("gates") or []) if isinstance(v, tuple)]

    @staticmethod
    def _rects(wk, o, key):
        d, n = wk.array(o, key)
        raw = wk.p.read(d, n * VSIZE) if d and n else None
        return [struct.unpack_from("<4f", raw, i * VSIZE + 8) for i in range(n)
                if raw[i * VSIZE] == 7] if raw else []

    @staticmethod
    def _boxes(wk, o):
        """(x, z, width, depth, tall) of cover blocks. Only the first entries of each are needed."""
        d, n = wk.array(o, "boxes")
        raw = wk.p.read(d, n * VSIZE) if d and n else None
        out, read = [], wk.p.read
        for i in range(n if raw else 0):
            dct = struct.unpack_from("<Q", raw, i * VSIZE + 8)[0]
            head = wk.p.q(dct + 0x20)
            centre = size = None
            for _ in range(3):                # id, center, size, in that order
                e = read(head, 0x40) if head and head > 0x10000 else None
                if not e:
                    break
                if struct.unpack_from("<I", e, 0x28)[0] == 9:
                    if centre is None:
                        centre = struct.unpack_from("<3f", e, 0x30)
                    else:
                        size = struct.unpack_from("<3f", e, 0x30)
                head = struct.unpack_from("<Q", e)[0]
            if centre and size and max(size[0], size[2]) >= 1.2:
                out.append((centre[0] - size[0] / 2, centre[2] - size[2] / 2, size[0], size[2],
                            size[1] > 1.6))
        return out


def roads(wk, sn_o):
    """The road network as an array of segments (x, z, x, z)."""
    import numpy as np
    pts = wk.packed(wk.var(sn_o, "_rg_pts"))
    d, n = wk.array(sn_o, "_rg_adj")
    if not pts or len(pts) % 8 or not d:
        return np.zeros((0, 4), np.float32)
    xz = np.frombuffer(pts, "<f4").reshape(-1, 2)
    raw, pairs = wk.p.read(d, n * VSIZE), set()
    for i in range(n if raw else 0):
        t, ap = struct.unpack_from("<QQ", raw, i * VSIZE)
        if t & 0xFFFFFFFF == 28:
            data = wk.p.q(ap + 0x10)
            m = wk.p.q(data - 0x10) if data and data > 0x10000 else 0
            cells = wk.p.read(data, m * VSIZE) if m and m < 64 else None
            for k in range(m if cells else 0):
                link = wk.decode(cells[k * VSIZE:(k + 1) * VSIZE])    # [node, length]
                j = link[0] if isinstance(link, list) and link else -1
                if 0 <= j < len(xz):
                    pairs.add((min(i, j), max(i, j)))
    pairs = np.array(sorted(pairs), dtype=np.int32).reshape(-1, 2)
    return np.hstack([xz[pairs[:, 0]], xz[pairs[:, 1]]]) if len(pairs) else np.zeros((0, 4), np.float32)


def mine_grid(wk, tr):
    """(where it starts, size of a cell) of the grid that mines lie on. Smaller maps start elsewhere."""
    size = 2 * wk.get_num(tr, "half")[0] / (wk.get_num(tr, "gn")[0] - 0.5) if "gn" in tr.idx else 3.6
    size = 3.6 if not 2 < size < 6 else round(size, 1)
    origin = wk.get_num(tr, "origin")[0] or -727.2
    return origin, size


class Works:
    """What has been dug and laid: trenches as a 1 m grid, tunnels, mines and gun nests as points."""

    def __init__(self, wk, game):
        import numpy as np
        self.trenches, self.tunnels, self.mines, self.nests = None, [], [], []
        tr = wk.obj_var(game, "trench")
        if not tr:
            return
        runs = wk.obj_var(tr, "runs")
        raw = wk.packed(wk.var(runs, "_dug_bytes")) if runs else None
        n = math.isqrt(len(raw)) if raw else 0
        if n and n * n == len(raw):
            grid = np.frombuffer(raw, np.uint8).reshape(n, n)
            self.trenches = grid != np.bincount(grid[0]).argmax()      # the map's edge is never dug
        origin, size = mine_grid(wk, tr)
        place = lambda c: (origin + (c[0] + 0.5) * size, origin + (c[1] + 0.5) * size)
        v = view(wk, tr)
        for cell, what in (v.any("mines", 2) or {}).items():
            if isinstance(cell, tuple) and max(cell) < 1000:
                self.mines.append((*place(cell), what.get("team", -1) if isinstance(what, dict) else -1))
        self.nests = [place(c) for c in (v.any("nests") or {}) if isinstance(c, tuple) and max(c) < 1000]
        tunnels = view(wk, wk.obj_var(game, "tunnels"))
        if tunnels:
            self.tunnels = [place(c) for c in (tunnels.any("cells") or {}) if isinstance(c, tuple)]
        self.cell = size


def ai_heat(wk, game, teams):
    """Where the computer generals expect danger, as a square grid, or None."""
    import numpy as np
    ai = view(wk, wk.obj_var(game, "rts_commander"))
    pictures = (ai.any("pictures") or {}) if ai else {}
    total = None
    for t in teams:
        pic = pictures.get(t)
        o = wk.inst(pic.ptr) if hasattr(pic, "ptr") else None
        raw = wk.packed(wk.var(o, "_heat")) if o else None
        n = int(math.isqrt(len(raw) // 4)) if raw else 0
        if n:
            grid = np.frombuffer(raw, "<f4")[:n * n].reshape(n, n)
            total = grid if total is None else np.maximum(total, grid) if total.shape == grid.shape else total
    return total


# ============================================================================ history
class History:
    """Graph samples (one a second, 20 minutes) and the battle's event feed."""
    KEYS = ("supply", "manpower", "men", "hulls", "tickets")

    def __init__(self):
        self.samples = deque(maxlen=1200)
        self.events = deque(maxlen=400)
        self.serial = 0
        self.reset()

    def reset(self):
        self.samples.clear()
        self.last = None
        self.lost, self.hulls_lost = {}, {}      # team -> units lost since the trainer connected
        self.next_sample = 0.0
        self.graves = deque(maxlen=200)          # (battle time, x, z, team) of recent losses
        self.alerts = []                         # sentences the trainer should also show as messages
        self.quiet_until = {}

    def say(self, text, tone="info", at=None, clock=None):
        self.serial += 1
        if clock is None:
            clock = self.last["clock"] if self.last else None
        self.events.append({"n": self.serial, "clock": clock, "text": text, "tone": tone, "at": at})

    def feed(self, snap):
        old, self.last = self.last, snap
        if snap["sim"] >= self.next_sample or not self.samples \
                or snap["sim"] < self.samples[-1]["sim"]:
            self.next_sample = snap["sim"] + 1.0
            self.samples.append(dict(
                sim=snap["sim"], supply=snap.get("supply"), manpower=snap.get("manpower"),
                men=strength(snap, "men"), hulls=strength(snap, "hulls"), tickets=snap.get("tickets"),
                earned=snap.get("earned")))
        if old is None or old["clock"] > snap["clock"] + 1:
            return
        sides = snap["sides"]
        who, tone_for = lambda m: possessive(owner_name(m, snap)), lambda t: tone_of(t, sides)
        was = {m["id"]: m for m in old["men"] + old["hulls"]}
        fresh, fallen = {}, {}
        for m in snap["men"] + snap["hulls"]:
            p = was.pop(m["id"], None)
            at = (m["x"], m["z"])
            tone = tone_for(m["team"])
            label = name(SOLDIERS, m["kind"]).lower() if m["man"] else \
                m["name"] if m["kind"] in PROPER else m["name"].lower()
            if p is None or p["team"] != m["team"] or p["man"] != m["man"]:
                if not m["dead"]:
                    key = (who(m), label)
                    fresh.setdefault(key, [0, at, tone])[0] += 1
                continue
            if m["dead"] and not p["dead"]:
                self.graves.append((snap["clock"], m["x"], m["z"], m["team"]))
                tally = self.lost if m["man"] else self.hulls_lost
                tally[m["team"]] = tally.get(m["team"], 0) + 1
                key = (who(m), label, "killed" if m["man"] else "destroyed")
                fallen.setdefault(key, [0, at, tone, m["name"] if m["man"] else ""])[0] += 1
            elif m["downed"] and not p["downed"]:
                fallen.setdefault((who(m), label, "down"), [0, at, tone, ""])[0] += 1
            elif m["surrendered"] and not p["surrendered"]:
                self.say(f"{who(m)} {label} surrendered", tone, at)
        for m in was.values():                     # removed without being seen dead
            if not m["dead"] and m["downed"]:
                self.lost[m["team"]] = self.lost.get(m["team"], 0) + 1
        for (t, label, fate), (n, at, tone, who_is) in fallen.items():
            self.say(f"{t} {label} {f'x{n} ' if n > 1 else ''}{fate}"
                     + (f" - {who_is}" if who_is and n == 1 else ""), tone, at)
        for (t, label), (n, at, tone) in fresh.items():
            self.say(f"{t} {label}{f' x{n}' if n > 1 else ''} arrived", tone, at)
        for key, what in (("bases", "base"), ("sheds", None), ("flags", None)):
            before = {b["id"]: b for b in old[key]}
            for b in snap[key]:
                p = before.pop(b["id"], None)
                label = what or b["name"].lower() if key != "flags" else f"flag {b['letter']} {b['name']}"
                at, tone = (b["x"], b["z"]), tone_for(b["team"])
                if p is None:
                    if key != "flags":
                        self.say(f"{who(b)} {label} site laid out", tone, at)
                elif p["team"] != b["team"]:
                    taker = side_name(b["team"], sides)
                    taker = {"You": "you", "Team": "your side", "Enemy": "the enemy", "Rebels": "the Rebels"}.get(taker, taker)
                    self.say(label[:1].upper() + label[1:] + (f" taken by {taker}" if b["team"] >= 0
                                                              else " is neutral again"), tone, at)
                elif key != "flags" and b["built"] and not p["built"]:
                    self.say(f"{who(b)} {label} completed", tone, at)
            for b in before.values():
                if key != "flags":
                    self.say(f"{who(b)} {what or b['name'].lower()} destroyed",
                             tone_for(b["team"]), (b["x"], b["z"]))
        self._warn(old, snap)
        for t, ai in snap["ai"].items():
            if ai.get("note") and ai["note"] != old["ai"].get(t, {}).get("note"):
                self.say(f"{possessive(ai['who'])} general: {ai['note']}", "ai")
        if snap["over"] and not old["over"]:
            self.say(("Victory" if snap["winner"] == snap["team"] else "Defeat") + f" - {snap['reason']}", "info")

    def _warn(self, old, snap):
        """Your buildings under attack, and enemy strikes that are ready to be used."""
        before = {b["id"]: b for b in old["bases"] + old["sheds"]}
        for b in snap["bases"] + snap["sheds"]:
            p = before.get(b["id"])
            if b["team"] != snap["team"] or not p or not b["built"] or not p["built"]:
                continue
            what = "base" if b["site"] == "base" else b["name"].lower()
            if b.get("contested") and not p.get("contested"):
                self._alert(b["id"], snap, f"Your {what} is being captured", (b["x"], b["z"]))
            elif b["hp"] < p["hp"] - 0.5:
                self._alert(b["id"], snap, f"Your {what} is under attack", (b["x"], b["z"]))
        for what, counts in snap.get("stock", {}).items():
            for i, t in enumerate(snap["sides"]):
                if i and counts[i] > old.get("stock", {}).get(what, counts)[i]:
                    self._alert((what, t), snap, f"{whose(t, snap['sides'])} {STRIKE_NAMES[what]} is ready", None)

    def _alert(self, key, snap, text, at):
        if self.quiet_until.get(key, -1.0) <= snap["clock"]:
            self.quiet_until[key] = snap["clock"] + 30.0
            self.say(text, "alert", at)
            self.alerts.append(text)

    def income(self, res, i, span=60.0):
        """What a side takes in per minute: deliveries for supply, recruits for manpower. Spending
        isn't counted, and neither is anything the trainer added in one go."""
        if res == "supply":
            return self.rate("earned", i, span)
        if len(self.samples) < 2:
            return None
        recent = [s["manpower"][i] for s in self.samples
                  if s["sim"] >= self.samples[-1]["sim"] - span and s.get("manpower") and s["manpower"][i] is not None]
        if len(recent) < 6:
            return None
        return sum(b - a for a, b in zip(recent, recent[1:]) if 0 < b - a < 3) * 60.0 / (len(recent) - 1)

    def rate(self, key, i, span=60.0):
        """Change per minute of a sampled value over the last `span` battle seconds."""
        if len(self.samples) < 2:
            return None
        last = self.samples[-1]
        first = next((s for s in self.samples if s["sim"] >= last["sim"] - span), last)
        dt = last["sim"] - first["sim"]
        if dt < 5 or not last.get(key) or not first.get(key) or None in (last[key][i], first[key][i]):
            return None
        return (last[key][i] - first[key][i]) * 60.0 / dt


def strength(snap, key):
    """Units alive and fighting, per side."""
    out = dict.fromkeys(snap["sides"], 0)
    for m in snap[key]:
        if not m["dead"] and not m["surrendered"] and m["team"] in out:
            out[m["team"]] += 1
    return list(out.values())
