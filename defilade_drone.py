"""Drones you fly yourself: endless stock and battery, no range limit, a clear picture.

The game's fpv_pilot.gd works out the radio signal from two numbers, RANGE_GOOD (full signal, 350 m)
and RANGE_LOST (none, 820 m), and drops the drone after 1.6 s without one. Those numbers sit in the
constant table of its compiled _link function, in the game window and in the battle server alike, so
raising them there is all that "no range limit" takes. _blocked is the ray that lets hills and houses
weaken the signal; with an empty collision mask it finds nothing.

Every enemy supply lorry also carries a jammer: within 300 m of one its noise takes up to 0.95 off the
signal, and within 150 m (noise 1.0) the drone is cut off, both here and by the drone itself, which
looks for jammers ten times a second. Switching jammers off altogether would take away your own
lorries' cover, so it is the pilot's side that stops listening: the 0.95 becomes 0, the comparison
with 1.0 is pointed at the raised range instead, and the drone you fly stops looking.

The picture is a second camera drawn at 480 lines through a video-noise shader. That one belongs to
the game window, is built anew for each flight, and is put back when the switch goes off.
"""
import struct

from defilade_bridge import Obj, Vec2i
import defilade_intel as intel

PILOT = "res://scripts/weapons/fpv_pilot.gd"
FN_CODE, FN_CONSTS, FN_NAMES = 0x198, 0x1B8, 0x1F0     # GDScriptFunction: vectors, count 0x10 before the data
CONST = 1 << 24                 # in the code, a constant is this plus its place in the table
T_INT, T_FLOAT = 2, 3
FAR_AWAY = 1e7                  # metres; no map is that large
STOCK = 4                       # drones the game gives each operator
NEVER = 1e9                       # seconds until the drone looks for jammers again
SEE_FAR = 2400.0                # metres the drone's camera draws, corner to corner of the largest map
MAX_LINES = 1080                # of the picture: beyond that it costs more than the normal view

# The drone's camera through the game's own lens, so the aim stays true, and its instruments. The
# game also rolls the picture in a turn, which leaves black corners on a wide screen; this doesn't.
CLEAR = """shader_type canvas_item;
render_mode unshaded;
uniform sampler2D osd_tex : filter_linear, repeat_disable;
uniform vec2 raster = vec2(854.0, 480.0);
uniform float overscan = 1.0;
uniform float barrel = 0.34;
uniform float barrel4 = 0.10;
uniform float crop = 0.76;

void fragment() {
	float aspect = raster.x / raster.y;
	vec2 c = (UV - 0.5) * vec2(aspect, 1.0);
	float r2 = dot(c, c) / (0.25 * (aspect * aspect + 1.0));
	vec2 s = c * crop * (1.0 + barrel * r2 + barrel4 * r2 * r2);
	vec2 seen = s / (vec2(aspect, 1.0) * overscan) + 0.5;
	vec3 col = texture(TEXTURE, clamp(seen, vec2(0.0), vec2(1.0))).rgb;
	vec4 osd = texture(osd_tex, UV);
	COLOR = vec4(mix(col, osd.rgb, osd.a), 1.0);
}
"""


class Unknown(Exception):
    """This build of the game does it differently."""


class Flight:
    def __init__(self, core):
        self.core = core
        self.forget()

    def forget(self):
        self.scripts = {}       # process id -> address of the pilot script there
        self.numbers = {}       # process id -> [(address, the game's bytes, ours)] in the pilot script
        self.shielded = False   # a drone of yours isn't looking for jammers
        self.view = None        # (process id, id of the flight's picture, [(object, property, the game's value)])

    # ---- every pass
    def hold(self, endless, clear):
        core = self.core
        if endless or clear or self.shielded:
            self.own(core.walker, endless, clear)
        if not clear and not self.numbers and not self.view:
            return
        try:
            for link in {id(x): x for x in (core.link, core.window) if x and x.game}.values():
                self.range(link, clear)
            self.picture(core.window or core.link, clear)
        except Unknown as e:
            core.flags["drone_view"] = False
            core.toast(f"Drone range and clear view don't work in this version of the game ({e}).", "error")

    def own(self, wk, endless, clear):
        """Your operators keep their drones; the one you are flying keeps its battery and can't be cut off."""
        snap, self.shielded = self.core.snap, False
        for man in snap["men"]:
            if man["dead"] or not intel.owned(man, snap):
                continue
            soldier = wk.inst(man["id"])
            op = wk.obj_var(soldier, "drone_op") if soldier else None
            if not op:
                continue
            if endless and (wk.get_num(op, "drones_left")[0] or 0) < STOCK:
                self.core.put(op, "drones_left", STOCK)
            drone = wk.obj_var(op, "flying")
            if not drone or not wk.obj_var(drone, "pilot"):
                continue
            if endless and (wk.get_num(drone, "_life")[0] or 0) > 2.0:
                self.core.put(drone, "_life", 1.0)
            if clear:
                self.core.put(drone, "_jam_t", NEVER)
                self.shielded = True
            elif (wk.get_num(drone, "_jam_t")[0] or 0) > 1.0:
                self.core.put(drone, "_jam_t", 0.0)

    # ---- range
    def script(self, link):
        """The pilot script. Nothing keeps a list of loaded scripts, but the button that starts a flight names it."""
        pid = link.proc.pid
        if pid not in self.scripts:
            wk, found = link.walker, None
            desk = wk.obj_var(link.game, "command")
            press = {n: f for n, _, f in wk.functions(desk.scr)}.get("_fly_fpv") if desk else None
            for _, value in self.constants(wk, press) if press else ():
                if hasattr(value, "ptr") and wk.ustr(wk.p.q(value.ptr + 0xF8)) == PILOT:
                    found = value.ptr
            if not found:
                raise Unknown("no pilot script")
            self.scripts[pid] = found
        return self.scripts[pid]

    def constants(self, wk, fn):
        """[(address, value)] of the constants a compiled function works with."""
        data = wk.p.q(fn + FN_CONSTS)
        n = wk.p.q(data - 0x10) if data and data > 0x10000 else 0
        raw = wk.p.read(data, n * 24) if n and n < 4096 else None
        return [(data + i * 24, wk.decode(raw[i * 24:(i + 1) * 24], 0)) for i in range(n)] if raw else []

    def find(self, wk, fn, kind, number):
        """[(place in the table, address)] of a number among a function's constants."""
        return [(i, a) for i, (a, v) in enumerate(self.constants(wk, fn))
                if type(v) in (int, float) and v == number and wk.p.i32(a) == kind]

    def cut_off(self, wk, fn, good):
        """The step `if noise >= 1.0: _lose(...); drone.jam.call_deferred()`: where it names the 1.0, to name
        the range instead. It is the one comparison with 1.0 whose branch makes both of those calls."""
        def vector(offset, size):
            data = wk.p.q(fn + offset)
            n = wk.p.q(data - 0x10) if data and data > 0x10000 else 0
            return data, (wk.p.read(data, n * size) if n and n < 100000 else None) or b""
        data, raw = vector(FN_CODE, 4)
        code = struct.unpack(f"<{len(raw) // 4}i", raw)
        names = [wk.sname(p) for p, in struct.iter_unpack("<Q", vector(FN_NAMES, 8)[1])]
        one, far = self.find(wk, fn, T_FLOAT, 1.0), self.find(wk, fn, T_FLOAT, good)
        found = []
        if len(one) == len(far) == 1 and {"_lose", "call_deferred"} <= set(names):
            for i in range(2, len(code) - 2):
                branch = code[i + 3:code[i + 1]] if i < code[i + 1] <= min(len(code), i + 60) else ()
                if code[i] == CONST + one[0][0] and 0 < code[i - 1] < CONST \
                        and names.index("_lose") in branch and names.index("call_deferred") in branch:
                    found.append(i)
        if len(found) != 1:
            raise Unknown("jamming has changed")
        return data + 4 * found[0], struct.pack("<i", CONST + one[0][0]), struct.pack("<i", CONST + far[0][0])

    def range(self, link, on):
        pid, wk = link.proc.pid, link.walker
        if on and pid not in self.numbers:
            scr = self.script(link)
            fns, todo = {n: f for n, _, f in wk.functions(scr)}, []
            good = wk.constant(scr, "RANGE_GOOD")
            for fn, kind, old, new in (("_link", T_FLOAT, good, FAR_AWAY),
                                       ("_link", T_FLOAT, wk.constant(scr, "RANGE_LOST"), FAR_AWAY * 2),
                                       ("_link", T_FLOAT, 0.95, 0.0),
                                       ("_blocked", T_INT, 1, 0)):
                at = self.find(wk, fns.get(fn, 0), kind, old)
                if len(at) != 1:
                    raise Unknown(f"{fn} has changed")
                pack = "<d" if kind == T_FLOAT else "<q"
                todo.append((at[0][1] + 8, struct.pack(pack, old), struct.pack(pack, new)))
            todo.append(self.cut_off(wk, fns["_link"], good))
            for at, _, new in todo:
                wk.p.write(at, new)
            self.numbers[pid] = todo
        elif not on:
            for at, old, new in self.numbers.pop(pid, ()):
                if wk.p.read(at, len(new)) == new:
                    wk.p.write(at, old)

    # ---- picture
    def picture(self, link, on):
        wk, pid = link.walker, link.proc.pid
        now = wk.statics(self.script(link)).get("current") if on or self.view else None
        pilot = wk.inst(now.ptr) if now else None
        look = intel.view(wk, pilot) if pilot else None
        ref = lambda name: look.any(name, 0) if look else None
        mat, vp, cam, screen = ref("_mat"), ref("_cam_vp"), ref("_cam"), ref("_screen")
        if self.view and (not on or not mat or self.view[1] != mat.oid):
            self.put_back(link)
        if not on or self.view or not (mat and vp and cam):
            return
        br = link.bridge()
        shader, env = br.call(mat, "get", "shader"), br.call(cam, "get", "environment")
        root = wk.root()
        window = br.call(Obj(root, wk.p.q(root + 0x50)), "get", "size")
        was = br.call(vp, "get", "size")
        code = wk.ustr(struct.unpack_from("<Q", br.call(shader, "get", "code", raw=True), 8)[0], 100000)
        if not code or "osd_tex" not in code or "overscan" not in code:
            raise Unknown("the picture is drawn in another way")
        lines = max(was[1], round(was[1] / 480 * min(window[1], MAX_LINES)))
        change = [(shader, "code", code, CLEAR), (cam, "far", br.call(cam, "get", "far"), SEE_FAR),
                  (vp, "size", Vec2i(*was), Vec2i(round(was[0] * lines / was[1]), lines))]
        if env:
            change.append((env, "fog_enabled", br.call(env, "get", "fog_enabled"), False))
        if screen:
            change.append((screen, "texture_filter", br.call(screen, "get", "texture_filter"), 2))      # smooth
        br.batch([(o, "set", name, new) for o, name, _, new in change])
        self.view = (pid, mat.oid, [(o, name, old) for o, name, old, _ in change])

    def put_back(self, link):
        """What is left of a flight goes back to how the game made it; what is gone needs nothing."""
        pid, _, was = self.view
        self.view = None
        if pid != link.proc.pid:
            return
        alive = [(o, "set", name, old) for o, name, old in was if link.proc.q(o.ptr + 0x50) == o.oid]
        if alive:
            link.bridge().batch(alive)

    def release(self):
        """Before the trainer lets go of a battle or closes."""
        core = self.core
        if self.shielded and core.snap and core.link and core.link.proc.alive():
            self.own(core.walker, False, False)
        for link in {id(x): x for x in (core.link, core.window) if x}.values():
            try:
                if link.proc.alive():
                    self.range(link, False)
                    if self.view and self.view[0] == link.proc.pid:
                        self.put_back(link)
            except Exception:
                pass                    # the game is closing; everything above goes with it
        self.forget()
