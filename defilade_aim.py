"""Pointing in the game's own window: pick something in the trainer, click the ground in the game.

While armed, the game's command desk (selecting, ordering, box dragging) stops listening to the mouse;
its buttons, the camera and the wheel go on working. The trainer watches the mouse buttons itself, so
there is no system-wide mouse hook. A timer inside the game gives the desk its input back should the
trainer stop answering.
"""
import ctypes
import queue
import struct
import threading
import time

from defilade_bridge import BridgeError, Color, Obj, Vec2, Vec3

NOWHERE = Vec2(float("inf"), float("inf"))
HOLD = 3.0              # seconds the game waits for a sign of life before the desk listens again
BEAT = 0.7              # seconds between signs of life
WATCH = 0.005           # seconds between looks at the mouse buttons
LANE = 8.0              # metres the mouse has to be dragged for a lane


class Mouse:
    """The real mouse, in physical pixels whatever the display scaling."""

    def __init__(self):
        from ctypes import wintypes as w
        self.w, self.u = w, ctypes.WinDLL("user32")
        self.u.WindowFromPoint.argtypes, self.u.WindowFromPoint.restype = [w.POINT], w.HWND
        self.u.GetAncestor.argtypes, self.u.GetAncestor.restype = [w.HWND, w.UINT], w.HWND
        self.u.GetWindowThreadProcessId.argtypes = [w.HWND, ctypes.POINTER(w.DWORD)]
        self.u.ClientToScreen.argtypes = [w.HWND, ctypes.POINTER(w.POINT)]
        self.u.GetAsyncKeyState.argtypes, self.u.GetAsyncKeyState.restype = [ctypes.c_int], ctypes.c_short
        self.u.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        self.u.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p

    def begin(self):
        """On the thread that uses this object."""
        self.u.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4 & 0xFFFFFFFFFFFFFFFF))    # per monitor, v2
        swapped = self.u.GetSystemMetrics(23)
        self.left, self.right = (2, 1) if swapped else (1, 2)

    def state(self):
        """(left held, right held, Esc held, screen position)"""
        p = self.w.POINT()
        self.u.GetCursorPos(ctypes.byref(p))
        held = lambda vk: bool(self.u.GetAsyncKeyState(vk) & 0x8000)
        return held(self.left), held(self.right), held(0x1B), (p.x, p.y)

    def in_window(self, pid, at):
        """The position inside the client area of the window there, or None if it isn't the game's."""
        h = self.u.GetAncestor(self.u.WindowFromPoint(self.w.POINT(*at)), 2)
        owner = self.w.DWORD()
        self.u.GetWindowThreadProcessId(h, ctypes.byref(owner))
        if owner.value != pid:
            return None
        o, size = self.w.POINT(0, 0), self.w.RECT()
        self.u.ClientToScreen(h, ctypes.byref(o))
        self.u.GetClientRect(h, ctypes.byref(size))
        x, y = at[0] - o.x, at[1] - o.y
        return (x, y) if 0 <= x < size.right and 0 <= y < size.bottom else None      # not its title bar


class Aim:
    """`arm` and `disarm` may be called from any thread; `pump` runs on the trainer thread."""

    def __init__(self, core, mouse=None):
        self.core, self.mouse = core, mouse or Mouse()
        self.want = None                 # (serial, what to do with a click, metres of the ring, colour)
        self.serial = 0
        self.live = None                 # what is set up in the game right now
        self.failed = False              # the game window can't be used; the trainer's map still can
        self.events = queue.SimpleQueue()
        self.lock = threading.Lock()
        self.watcher = None

    # ---- from the window
    def arm(self, place, radius=6.0, colour=(0.35, 0.8, 1.0)):
        """place(start, end): two (x, z) points on the ground, the same one unless a lane was dragged."""
        with self.lock:
            self.serial += 1
            self.want, self.failed = (self.serial, place, radius, colour), False
            if not self.watcher or not self.watcher.is_alive():
                self.watcher = threading.Thread(target=self._watch, daemon=True)
                self.watcher.start()

    def disarm(self):
        self.want = None

    @property
    def armed(self):
        return self.want is not None

    # ---- mouse thread: only Windows calls here
    def _watch(self):
        self.mouse.begin()
        left = right = esc = True        # a button already down when arming (the click that armed) isn't a click
        start = None
        while self.want:
            link = self.core.window or self.core.link
            l, r, e, at = self.mouse.state()
            if link and l and not left:
                start = self.mouse.in_window(link.pid, at)
                if start:
                    self.events.put(("press", start))
            elif start and left and not l:
                self.events.put(("release", self.mouse.in_window(link.pid, at) or start))
                start = None
            if e and not esc or r and not right and link and self.mouse.in_window(link.pid, at):
                self.events.put(("cancel", None))
            left, right, esc = l, r, e
            time.sleep(WATCH)

    # ---- trainer thread
    def pump(self):
        """Call on every turn of the main loop."""
        try:
            self._pump()
        except Exception as e:
            self.want, self.failed = None, True
            self.core.toast(f"Clicking in the game doesn't work right now ({e}). The trainer's map still does.", "warn")
            if self.live:
                self._let_go()

    def _pump(self):
        want = self.want
        link = self.core.window or self.core.link
        if self.live and (not want or not link or self.live["link"] is not link or not link.game):
            self._let_go()
        if not want or not link or not link.game:
            return
        if not self.live:
            while not self.events.empty():
                self.events.get()
            self._take(link)
        now = time.monotonic()
        if now >= self.live["beat"]:
            self.live["beat"] = now + BEAT
            link.bridge().batch([(self.live["tween"], "stop"), (self.live["tween"], "play")])
        while not self.events.empty():
            kind, at = self.events.get()
            if kind == "cancel":
                self.disarm()
                return self._let_go()
            if kind == "press":
                self.live["from"] = self._ground(link, at)
            elif self.live["from"]:
                a, b = self.live["from"], self._ground(link, at, False) or self.live["from"]
                self.live["from"] = None
                far = (a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 >= LANE ** 2
                want[1](a, b if far else a)
        self._preview(link, want)

    def _take(self, link):
        br, wk, game = link.bridge(), link.walker, link.game
        classes = link.singleton("ClassDB")
        make = lambda kind, **kw: self._new(br, classes, kind, kw)
        whole = Obj(game.obj, wk.p.q(game.obj + 0x50))
        desk = wk.obj_var(game, "command")
        node = make("Node", process_mode=3)                              # always, also while paused
        br.call(whole, "add_child", node)
        # An empty tween is dropped on the next frame unless its node is out of the tree meanwhile.
        tween = br.batch([(node, "create_tween"), (whole, "remove_child", node)])[0][0]
        listen = br.call(desk, "get", "set_process_unhandled_input", raw=True)       # a Callable
        for v, error in br.batch([(tween, "set_ignore_time_scale", True), (tween, "tween_interval", HOLD),
                                  (tween, "tween_method", listen, 1, 1, 0.01)]):
            if error or v is None:
                br.batch([(tween, "kill"), (node, "queue_free")])
                raise BridgeError("the game didn't take the input timer")
        mat = make("StandardMaterial3D", shading_mode=0, transparency=1, no_depth_test=True, render_priority=20)
        mesh = make("TorusMesh", inner_radius=0.94, outer_radius=1.0, rings=48, ring_segments=4, material=mat)
        ring = make("MeshInstance3D", mesh=mesh, cast_shadow=0, visible=False)
        br.batch([(whole, "add_child", node), (whole, "add_child", ring),
                  (desk, "set_process_unhandled_input", False)])
        self.live = {"link": link, "desk": desk, "node": node, "tween": tween, "ring": ring, "mat": mat, "mesh": mesh,
                     "beat": time.monotonic() + BEAT, "from": None, "look": None, "at": None}

    @staticmethod
    def _new(br, classes, kind, values):
        o = br.call(classes, "instantiate", kind)
        if o is None:
            raise BridgeError(f"the game can't make a {kind}")
        br.batch([(o, "set", k, v) for k, v in values.items()])
        return o

    def _ground(self, link, at, hud=True):
        """(x, z) under a pixel of the game window; None on the game's own panels or beyond the ground."""
        br, wk, desk = link.bridge(), link.walker, self.live["desk"]
        r = wk.root()
        top = Obj(r, wk.p.q(r + 0x50))
        t = br.call(top, "get_final_transform", raw=True)
        t = struct.unpack("<6f", wk.p.read(struct.unpack_from("<Q", t, 8)[0], 24))
        x, y = (at[0] - t[4]) / t[0], (at[1] - t[5]) / t[3]
        out = br.batch([(desk, "set", "stage_pointer", Vec2(x, y)), (desk, "_ground_under_mouse"),
                        (desk, "set", "stage_pointer", NOWHERE), (desk, "panel_rects", True),
                        (top, "gui_get_hovered_control")])
        spot, rects, over = out[1][0], out[3][0] or [], out[4][0]
        if hud and (over or any(a <= x < a + w and b <= y < b + h for a, b, w, h in rects)):
            return None
        return (spot[0], spot[2]) if isinstance(spot, tuple) and all(abs(v) < 1e5 for v in spot) else None

    def _preview(self, link, want):
        live = self.live
        calls = [(live["desk"], "_ground_under_mouse")]
        if live["look"] != want[0]:
            live["look"] = want[0]
            calls += [(live["mat"], "set", "albedo_color", Color(*want[3], 0.85)),
                      (live["mesh"], "set", "inner_radius", 1.0 - min(0.08, 0.7 / want[2])),
                      (live["ring"], "set", "scale", Vec3(want[2], 1.0, want[2]))]
        if live["at"]:
            calls += [(live["ring"], "set_global_position", Vec3(live["at"][0], live["at"][1] + 0.15, live["at"][2])),
                      (live["ring"], "set", "visible", True)]
        spot = link.bridge().batch(calls)[0][0]
        live["at"] = spot if isinstance(spot, tuple) and all(abs(v) < 1e5 for v in spot) else live["at"]

    def _let_go(self):
        live, self.live = self.live, None
        link = live["link"]
        try:
            if link.proc.alive() and link.game:
                link.bridge().batch([(live["desk"], "set_process_unhandled_input", True), (live["tween"], "kill"),
                                     (live["ring"], "queue_free"), (live["node"], "queue_free")])
        except BridgeError:
            pass                         # the timer in the game does it
