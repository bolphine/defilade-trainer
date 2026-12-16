#!/usr/bin/env python3
"""
Defilade trainer - for single player and skirmish against the AI.

Cheats (your own team only):
  Ctrl+F1  Soldiers: god mode (HP 10000, downed men stand back up; HP restored when off)
  Ctrl+F2  Soldiers: infinite ammo, magazines, grenades, rockets, smokes
  Ctrl+F3  Vehicles: god mode (previous HP restored when off)
  Ctrl+F4  Vehicles: infinite shells, stowed rounds, ATGMs, MG belt
  Ctrl+F5  Lock supply at the value in the Supply box
  Ctrl+F6  Lock manpower at the value in the Manpower box
  plus: set your own and the enemy's supply and manpower.
Skirmish runs in a second, headless Defilade.exe that the game window starts (a local server on
127.0.0.1); the window only mirrors it, so values written there flip back. The trainer attaches
to that server process whenever it exists, and follows it from match to match.

Run:    python defilade_trainer.py                 (start it before or after the game)
        python defilade_trainer.py --diagnose      print the pointer walk, write nothing
        python defilade_trainer.py --resolve EXE   find the SceneTree address in an exe file only
Needs:  Windows, 64-bit Python 3.9+, numpy
        Keep defilade_ui.py and the trainer_art folder beside this script for the GUI.

How it works: no memory scanning and no per-patch address table. On attach it reads
Defilade.exe from disk and finds SceneTree::singleton inside Godot's SceneTree constructor
(the `if (singleton == nullptr)` check just before it loads the string
"debug/shapes/collision/shape_color"). From there it follows Godot's own structures:
SceneTree -> root Window -> the node running res://scripts/core/game.gd -> GDScript members
by name (soldiers, vehicles, supply, ...). Same approach as Defilade_Demo.CT.
"""
import argparse
import ctypes
import os
import queue
import struct
import sys
import threading
import time

PROCESS_NAME = "defilade.exe"

# Godot 4.7.1.stable.defilade object layout. Worked out on the demo build (8.12.2026);
# SceneTree::root re-checked in the release exe's SceneTree constructor (15.12.2026).
TREE_ROOT = 0x290                                    # SceneTree::root (Window*)
CHILD_N, CHILD_ARR = 0x138, 0x140                    # Node children: count dword, Node** data
OBJ_ID, OBJ_SI = 0x50, 0x60                          # Object: own ObjectID, ScriptInstance*
SI_OWNER = 0x10                                      # GDScriptInstance: owner, script, -, members
GDS_PATH, GDS_MEMBERS, GDS_COUNT = 0xF8, 0x188, 0x19C  # GDScript: path, member_indices list
VSIZE = 0x18                                         # sizeof(Variant)
T_BOOL, T_INT, T_FLOAT, T_OBJECT, T_ARRAY = 1, 2, 3, 24, 28
GAME_PATH = "res://scripts/core/game.gd"

ANCHOR = b"debug/shapes/collision/shape_color\0"
KNOWN_SCENETREE = [  # used only if the exe can't be read; each is checked before use
    ("release 15.12.2026", 0x573D180),
    ("demo 8.12.2026", 0x5738100),
]

BOOST = 10000.0        # HP while invulnerable
SOLDIER_FULL = 100.0   # full soldier HP
TICK = 0.1             # seconds between cheat passes
KEY_POLL = 0.025       # seconds between hotkey polls

FLAGS = ["god_soldiers", "ammo_soldiers", "god_vehicles", "ammo_vehicles",
         "lock_supply", "lock_manpower"]
HOTKEYS = {0x70 + i: key for i, key in enumerate(FLAGS)}  # Ctrl + F1..F6


def ptr(p):
    return p is not None and 0x10000 < p < 0x7FFFFFFFFFFF


# ============================================================================ exe signature
def pe_sections(data):
    lfanew = struct.unpack_from("<I", data, 0x3C)[0]
    nsec = struct.unpack_from("<H", data, lfanew + 6)[0]
    opt = struct.unpack_from("<H", data, lfanew + 20)[0]
    off = lfanew + 24 + opt
    out = {}
    for _ in range(nsec):
        name = data[off:off + 8].rstrip(b"\0").decode(errors="replace")
        vsize, va, rsize, raw = struct.unpack_from("<IIII", data, off + 8)
        out[name] = (va, max(vsize, rsize), raw, rsize)
        off += 40
    return out


def _rip_targets(a, text_va, rex, opcode, insn_len):
    """(offsets, targets) of every  REX opcode modrm[rip+disp32] ...  in the .text bytes."""
    import numpy as np
    i = np.nonzero(a[1:-7] == opcode)[0] + 1
    i = i[np.isin(a[i - 1], rex) & ((a[i + 1] & 0xC7) == 0x05)]
    d = (a[i + 2].astype(np.int64) | (a[i + 3].astype(np.int64) << 8)
         | (a[i + 4].astype(np.int64) << 16) | (a[i + 5].astype(np.int64) << 24))
    d = np.where(d >= 2**31, d - 2**32, d)
    start = i - 1
    return start, text_va + start + insn_len + d


def resolve_scenetree(exe_path):
    """RVA of SceneTree::singleton, read out of the SceneTree constructor."""
    import numpy as np
    with open(exe_path, "rb") as f:
        data = f.read()
    secs = pe_sections(data)
    t_va, _, t_raw, t_size = secs[".text"]
    in_sec = lambda rva, n: n in secs and secs[n][0] <= rva < secs[n][0] + secs[n][1]

    anchors, pos = set(), data.find(ANCHOR)
    while pos > 0:
        for va, _, raw, rsize in secs.values():
            if raw <= pos < raw + rsize and data[pos - 1] == 0:
                anchors.add(va + pos - raw)
        pos = data.find(ANCHOR, pos + 1)
    if not anchors:
        raise LookupError("SceneTree anchor string not found in the exe")

    a = np.frombuffer(data, np.uint8, count=t_size, offset=t_raw)
    lea_at, lea_to = _rip_targets(a, t_va, [0x48, 0x4C], 0x8D, 7)
    leas = lea_at[np.isin(lea_to, list(anchors))]
    st_at, st_to = _rip_targets(a, t_va, [0x48, 0x4C], 0x89, 7)
    stored = set(int(x) for x in st_to)

    found = []
    for lea in leas:
        # nearest  cmp qword [rip+X], 0  (48 83 3D disp32 00) in the 0x200 bytes before the lea
        lo = max(0, int(lea) - 0x200)
        win = bytes(a[lo:int(lea)])
        p = win.rfind(b"\x48\x83\x3D")
        while p >= 0:
            if p + 8 <= len(win) and win[p + 7] == 0:
                disp = struct.unpack_from("<i", win, p + 3)[0]
                x = t_va + lo + p + 8 + disp
                if (in_sec(x, ".bss") or in_sec(x, ".data")) and x in stored:
                    found.append(x)
                    break
            p = win.rfind(b"\x48\x83\x3D", 0, p)
    found = sorted(set(found))
    if len(found) != 1:
        raise LookupError(f"SceneTree::singleton not pinned down (candidates: {[hex(x) for x in found]})")
    return found[0]


# ============================================================================ Win32
if sys.platform == "win32":
    from ctypes import wintypes as w

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    u32 = ctypes.WinDLL("user32", use_last_error=True)

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [("dwSize", w.DWORD), ("cntUsage", w.DWORD), ("th32ProcessID", w.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", w.DWORD),
                    ("cntThreads", w.DWORD), ("th32ParentProcessID", w.DWORD),
                    ("pcPriClassBase", ctypes.c_long), ("dwFlags", w.DWORD),
                    ("szExeFile", ctypes.c_wchar * 260)]

    class MODULEENTRY32W(ctypes.Structure):
        _fields_ = [("dwSize", w.DWORD), ("th32ModuleID", w.DWORD), ("th32ProcessID", w.DWORD),
                    ("GlblcntUsage", w.DWORD), ("ProccntUsage", w.DWORD),
                    ("modBaseAddr", ctypes.c_void_p), ("modBaseSize", w.DWORD),
                    ("hModule", w.HMODULE), ("szModule", ctypes.c_wchar * 256),
                    ("szExePath", ctypes.c_wchar * 260)]

    k32.CreateToolhelp32Snapshot.restype = w.HANDLE
    k32.CreateToolhelp32Snapshot.argtypes = [w.DWORD, w.DWORD]
    for fn, st in (("Process32FirstW", PROCESSENTRY32W), ("Process32NextW", PROCESSENTRY32W),
                   ("Module32FirstW", MODULEENTRY32W), ("Module32NextW", MODULEENTRY32W)):
        getattr(k32, fn).argtypes = [w.HANDLE, ctypes.POINTER(st)]
        getattr(k32, fn).restype = w.BOOL
    k32.CloseHandle.argtypes = [w.HANDLE]
    k32.OpenProcess.restype = w.HANDLE
    k32.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    for fn in ("ReadProcessMemory", "WriteProcessMemory"):
        getattr(k32, fn).restype = w.BOOL
        getattr(k32, fn).argtypes = [w.HANDLE, ctypes.c_void_p, ctypes.c_void_p,
                                     ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
    k32.GetExitCodeProcess.restype = w.BOOL
    k32.GetExitCodeProcess.argtypes = [w.HANDLE, ctypes.POINTER(w.DWORD)]
    k32.Beep.argtypes = [w.DWORD, w.DWORD]
    u32.GetAsyncKeyState.restype = ctypes.c_short
    u32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    INVALID_HANDLE = ctypes.c_void_p(-1).value


def find_target():
    """(pid, role) of the process that runs the match, or (None, None).

    During a skirmish the game window starts a headless Defilade.exe as a local server and only
    mirrors it, so a Defilade.exe whose parent is Defilade.exe wins ("match server"). Otherwise
    (menus, or a build that simulates in the window) the busiest Defilade.exe ("game")."""
    snap = k32.CreateToolhelp32Snapshot(0x2, 0)
    if not snap or snap == INVALID_HANDLE:
        return None, None
    pe = PROCESSENTRY32W()
    pe.dwSize = ctypes.sizeof(pe)
    procs = {}  # pid -> (parent pid, threads)
    ok = k32.Process32FirstW(snap, ctypes.byref(pe))
    while ok:
        if pe.szExeFile.lower() == PROCESS_NAME:
            procs[pe.th32ProcessID] = (pe.th32ParentProcessID, pe.cntThreads)
        ok = k32.Process32NextW(snap, ctypes.byref(pe))
    k32.CloseHandle(snap)
    servers = [pid for pid, (parent, _) in procs.items() if parent in procs]
    if servers:
        return max(servers, key=lambda p: procs[p][1]), "match server"
    if procs:
        return max(procs, key=lambda p: procs[p][1]), "game"
    return None, None


def find_process():
    return find_target()[0]


def main_module(pid):
    """(base address, exe path) of Defilade.exe inside the process, or None."""
    for _ in range(5):  # snapshots can fail while the process is still loading modules
        snap = k32.CreateToolhelp32Snapshot(0x8 | 0x10, pid)
        if snap and snap != INVALID_HANDLE:
            break
        time.sleep(0.2)
    else:
        return None
    me = MODULEENTRY32W()
    me.dwSize = ctypes.sizeof(me)
    found = None
    ok = k32.Module32FirstW(snap, ctypes.byref(me))
    while ok:
        if me.szModule.lower() == PROCESS_NAME:
            found = (me.modBaseAddr, me.szExePath)
            break
        ok = k32.Module32NextW(snap, ctypes.byref(me))
    k32.CloseHandle(snap)
    return found


class Proc:
    ACCESS = 0x0008 | 0x0010 | 0x0020 | 0x0400  # VM_OPERATION, VM_READ, VM_WRITE, QUERY_INFORMATION

    def __init__(self, pid):
        self.pid = pid
        self.h = k32.OpenProcess(self.ACCESS, False, pid)
        if not self.h:
            raise OSError(f"OpenProcess failed (error {ctypes.get_last_error()}); "
                          "try running from an Administrator terminal")
        self._buf = ctypes.create_string_buffer(4096)
        self._got = ctypes.c_size_t()

    def close(self):
        if self.h:
            k32.CloseHandle(self.h)
            self.h = None

    def alive(self):
        code = w.DWORD()
        return bool(k32.GetExitCodeProcess(self.h, ctypes.byref(code))) and code.value == 259

    def read(self, addr, n):
        if not ptr(addr):
            return None
        buf = self._buf if n <= 4096 else ctypes.create_string_buffer(n)
        if not k32.ReadProcessMemory(self.h, addr, buf, n, ctypes.byref(self._got)) \
                or self._got.value != n:
            return None
        return ctypes.string_at(buf, n)

    def q(self, addr):
        b = self.read(addr, 8)
        return int.from_bytes(b, "little") if b else None

    def i32(self, addr):
        b = self.read(addr, 4)
        return int.from_bytes(b, "little", signed=True) if b else None

    def write(self, addr, data):
        got = ctypes.c_size_t()
        return bool(k32.WriteProcessMemory(self.h, addr, data, len(data), ctypes.byref(got)))


# ============================================================================ Godot walker
class Inst:
    """A live object with a GDScript attached."""
    __slots__ = ("obj", "mem", "idx", "scr")

    def __init__(self, obj, mem, idx, scr):
        self.obj, self.mem, self.idx, self.scr = obj, mem, idx, scr


class Walker:
    def __init__(self, proc, st_addr):
        self.p = proc
        self.st_addr = st_addr   # address of SceneTree::singleton in Defilade.exe
        self.maps = {}           # GDScript* -> (path pointer, {member name: index})

    # ---- primitives
    def str32(self, p, max_len=96):
        """Godot String (UTF-32) -> str, None unless plain ASCII."""
        if not ptr(p):
            return None
        n = max_len * 4
        b = self.p.read(p, n)
        if b is None:  # string near the end of a page
            b = self.p.read(p, min(n, 4096 - (p & 0xFFF)))
            if b is None:
                return None
        out = []
        for (c,) in struct.iter_unpack("<I", b[:len(b) // 4 * 4]):
            if c == 0:
                return "".join(out)
            if c < 32 or c > 126:
                return None
            out.append(chr(c))
        return None

    def members(self, scr):
        p = self.p
        sig = p.q(scr + GDS_PATH)
        cached = self.maps.get(scr)
        if cached and cached[0] == sig:
            return cached[1]
        count = p.i32(scr + GDS_COUNT)
        if not count or count < 1 or count > 20000:
            return None
        idx, e, n = {}, p.q(scr + GDS_MEMBERS), 0
        while ptr(e) and n <= count:
            node = p.read(e, 0x1C)
            if node is None:
                break
            nxt, _, key, mi = struct.unpack("<QQQi", node)
            if ptr(key):
                name = self.str32(p.q(key + 8), 64)
                if name:
                    idx[name] = mi
            e, n = nxt, n + 1
        self.maps[scr] = (sig, idx)
        return idx

    def inst(self, obj):
        if not ptr(obj):
            return None
        si = self.p.q(obj + OBJ_SI)
        hdr = ptr(si) and self.p.read(si + SI_OWNER, 0x20)
        if not hdr:
            return None
        owner, scr, _, mem = struct.unpack("<4Q", hdr)
        if owner != obj or not ptr(scr) or not ptr(mem):
            return None
        idx = self.members(scr)
        return Inst(obj, mem, idx, scr) if idx else None

    def script_path(self, o):
        return self.str32(self.p.q(o.scr + GDS_PATH), 96)

    def var(self, o, name):
        i = o.idx.get(name)
        return o.mem + i * VSIZE if i is not None else None

    def variant(self, v):
        b = self.p.read(v, VSIZE) if v else None
        return (struct.unpack_from("<I", b)[0], b[8:]) if b else (None, None)

    def get_num(self, o, name):
        """(value, variant address, type) of an int/float member, else (None, None, None)."""
        v = self.var(o, name)
        t, raw = self.variant(v)
        if t == T_FLOAT:
            return struct.unpack_from("<d", raw)[0], v, t
        if t == T_INT:
            return struct.unpack_from("<q", raw)[0], v, t
        return None, None, None

    def set_num(self, v, t, x):
        if t == T_FLOAT:
            self.p.write(v + 8, struct.pack("<d", float(x)))
        elif t == T_INT:
            self.p.write(v + 8, struct.pack("<q", int(x)))

    def get_bool(self, o, name):
        t, raw = self.variant(self.var(o, name))
        return raw[0] != 0 if t == T_BOOL else None

    def obj_of(self, v):
        t, raw = self.variant(v)
        if t != T_OBJECT:
            return None
        oid, obj = struct.unpack_from("<QQ", raw)
        return obj if ptr(obj) and self.p.q(obj + OBJ_ID) == oid else None

    def obj_var(self, o, name):
        return self.inst(self.obj_of(self.var(o, name)))

    def array(self, o, name):
        """(data address, element count) of an Array member, else (None, 0)."""
        t, raw = self.variant(self.var(o, name))
        if t != T_ARRAY:
            return None, 0
        ap = struct.unpack_from("<Q", raw)[0]
        d = self.p.q(ap + 0x10) if ptr(ap) else None
        if not ptr(d):
            return None, 0
        n = self.p.q(d - 0x10)
        return (d, n) if n is not None and 0 <= n <= 100000 else (None, 0)

    # ---- scene
    def root(self):
        st = self.p.q(self.st_addr)
        r = self.p.q(st + TREE_ROOT) if ptr(st) else None
        return r if ptr(r) else None

    def children(self, node):
        n, arr = self.p.i32(node + CHILD_N), self.p.q(node + CHILD_ARR)
        if not n or n < 1 or n > 4096 or not ptr(arr):
            return []
        b = self.p.read(arr, n * 8)
        return list(struct.unpack(f"<{n}Q", b)) if b else []

    def find_game(self, depth=3, budget=3000):
        """The node running game.gd: a child of root in the demo; searched a few levels deep."""
        root = self.root()
        level = [root] if root else []
        for _ in range(depth):
            nxt = []
            for node in level:
                for c in self.children(node):
                    budget -= 1
                    o = self.inst(c)
                    if o and self.script_path(o) == GAME_PATH:
                        return o
                    nxt.append(c)
                if budget <= 0:
                    return None
            level = nxt
        return None

    def revalidate(self, o):
        """Fresh Inst for an object found earlier, or None once it is gone or reused."""
        i = self.inst(o.obj)
        return i if i is not None and i.scr == o.scr else None

    def units(self, game, key, team):
        """Living units of a team from game.<key> (soldiers / vehicles)."""
        d, n = self.array(game, key)
        out = []
        for i in range(n if d else 0):
            s = self.inst(self.obj_of(d + i * VSIZE))
            if s and "hp" in s.idx and self.get_num(s, "team")[0] == team \
                    and self.get_bool(s, "dead") is False:
                out.append(s)
        return out

    def team_slot(self, sn, name, team):
        """Address of the double holding supply[team] / manpower[team]."""
        d, n = self.array(sn, name)
        if not d or not 0 <= team < n:
            return None
        v = d + team * VSIZE
        return v + 8 if self.variant(v)[0] == T_FLOAT else None


# ============================================================================ trainer core
class Core(threading.Thread):
    def __init__(self, pid=None):
        super().__init__(daemon=True)
        self.want_pid = pid
        self.flags = {k: False for k in FLAGS}
        self.lock_val = {"supply": 99999.0, "manpower": 99999.0}
        self.pending = queue.SimpleQueue()   # (resource, "own"/"foe", value)
        self.stop = threading.Event()
        self.status_lock = threading.Lock()
        self.status = {"text": "Starting...", "battle": False}
        self.proc = self.walker = None
        self.game = None
        self.next_find = 0.0
        self.base_hp, self.belt = {}, {}
        self.keys_down = {}
        self.resolved = {}   # (exe path, size, mtime) -> rva

    # ---- attach / detach
    def set_status(self, **kw):
        with self.status_lock:
            self.status = kw

    def get_status(self):
        with self.status_lock:
            return dict(self.status)

    def attach(self):
        pid, role = (self.want_pid, "pid given") if self.want_pid else find_target()
        if not pid:
            return self.set_status(text="Waiting for Defilade.exe...", battle=False)
        mod = main_module(pid)
        if not mod:
            return self.set_status(text=f"Defilade.exe (pid {pid}) is still starting...", battle=False)
        base, path = mod
        rva, how = self.scenetree_rva(path)
        proc = Proc(pid)
        if rva is None:  # exe unreadable: try the known builds
            for label, cand in KNOWN_SCENETREE:
                if Walker(proc, base + cand).root():
                    rva, how = cand, f"known address ({label})"
                    break
        if rva is None:
            proc.close()
            return self.set_status(text="Couldn't locate SceneTree in this build - run with --diagnose",
                                   battle=False)
        self.proc, self.walker = proc, Walker(proc, base + rva)
        self.how = f"{role} pid {pid}, SceneTree at Defilade.exe+{rva:#x} ({how})"
        self.set_status(text=f"Attached to {role} (pid {pid})", battle=False)

    def scenetree_rva(self, path):
        try:
            key = (path, os.path.getsize(path), os.path.getmtime(path))
        except OSError:
            return None, None
        if key not in self.resolved:
            self.set_status(text="Reading Defilade.exe to find SceneTree...", battle=False)
            try:
                self.resolved[key] = resolve_scenetree(path)
            except Exception:
                self.resolved[key] = None
        rva = self.resolved[key]
        return (rva, "found in exe") if rva is not None else (None, None)

    def detach(self, text):
        if self.proc:
            self.proc.close()
        self.proc = self.walker = self.game = None
        self.base_hp.clear()
        self.belt.clear()
        self.set_status(text=text, battle=False)

    # ---- main loop
    def run(self):
        prev = dict(self.flags)
        next_tick = next_attach = 0.0
        while not self.stop.is_set():
            now = time.monotonic()
            self.poll_hotkeys()
            if self.proc is None:
                if now >= next_attach:
                    next_attach = now + 1.0
                    try:
                        self.attach()
                    except Exception as e:
                        self.set_status(text=f"Attach failed: {e}", battle=False)
            elif not self.proc.alive():  # the match server exits when a match ends
                self.detach("Match ended or game closed. Waiting for Defilade.exe...")
                next_attach = 0.0
            else:
                if not self.want_pid and now >= next_attach:
                    next_attach = now + 1.0
                    if find_process() not in (None, self.proc.pid):  # a match server started
                        self.detach("Switching to the match server...")
                        next_attach = 0.0
                        continue
                if now >= next_tick:
                    next_tick = now + TICK
                    try:
                        self.tick(prev)
                    except Exception as e:
                        self.set_status(text=f"Error: {e}", battle=False)
                    prev = dict(self.flags)
            self.stop.wait(KEY_POLL)
        # leave nobody at 10000 HP
        if self.proc and self.proc.alive():
            for k in FLAGS:
                self.flags[k] = False
            try:
                self.tick(prev)
            except Exception:
                pass
        if self.proc:
            self.proc.close()

    def poll_hotkeys(self):
        if sys.platform != "win32":
            return
        ctrl = u32.GetAsyncKeyState(0x11) & 0x8000
        for vk, key in HOTKEYS.items():
            down = bool(ctrl and u32.GetAsyncKeyState(vk) & 0x8000)
            if down and not self.keys_down.get(vk):
                self.flags[key] = not self.flags[key]
                k32.Beep(1400 if self.flags[key] else 700, 70)
            self.keys_down[vk] = down

    # ---- one pass
    def tick(self, prev):
        wk, f = self.walker, self.flags
        game = wk.revalidate(self.game) if self.game else None
        if game is None and time.monotonic() >= self.next_find:  # tree search: at most 1/s
            self.next_find = time.monotonic() + 1.0
            game = wk.find_game()
            self.base_hp.clear()
            self.belt.clear()
        self.game = game
        team = wk.get_num(game, "player_team")[0] if game else None
        if team is None or not 0 <= team <= 7:
            self.game = None
            while not self.pending.empty():
                self.pending.get()
            return self.set_status(text=f"No battle running (menu or loading)\n{self.how}", battle=False)
        team = int(team)
        foe = 1 if team == 0 else 0

        # A mirror (net_game.gd: _in_net_match) takes every value from its server's snapshots,
        # so anything written here flips back. Normally we're attached to the local server
        # instead; this only shows when no server process could be found on this PC.
        ng = wk.obj_var(game, "net_game")
        if ng and wk.get_bool(ng, "_in_net_match"):
            while not self.pending.empty():
                self.pending.get()
            return self.set_status(text="Attached to a mirror of the match, no server process found -\n"
                                        f"changes would flip back, so nothing is written. {self.how}",
                                   battle=False)

        # resources
        sn = wk.obj_var(game, "supply")
        slots = {}
        for res in ("supply", "manpower"):
            slots[res, "own"] = sn and wk.team_slot(sn, res, team)
            slots[res, "foe"] = sn and wk.team_slot(sn, res, foe)
        while not self.pending.empty():
            res, side, value = self.pending.get()
            if slots.get((res, side)):
                wk.p.write(slots[res, side], struct.pack("<d", float(value)))
        for res in ("supply", "manpower"):
            if f["lock_" + res] and slots[res, "own"]:
                wk.p.write(slots[res, "own"], struct.pack("<d", float(self.lock_val[res])))

        # soldiers
        men = wk.units(game, "soldiers", team)
        for s in men:
            if f["god_soldiers"]:
                self.revive(s)
                if wk.get_bool(s, "downed") is False:
                    self.boost_hp(s, SOLDIER_FULL)
            elif prev["god_soldiers"]:
                self.restore_hp(s, SOLDIER_FULL)
            if f["ammo_soldiers"]:
                self.fill_soldier(s)

        # vehicles
        cars = wk.units(game, "vehicles", team)
        for s in cars:
            if f["god_vehicles"]:
                self.boost_hp(s, None)
            elif prev["god_vehicles"]:
                self.restore_hp(s, None)
            if f["ammo_vehicles"]:
                self.fill_vehicle(s)

        def val(a):
            b = a and wk.p.read(a, 8)
            return struct.unpack("<d", b)[0] if b else None

        self.set_status(text=f"Battle: team {team}, {len(men)} soldiers, {len(cars)} vehicles alive\n{self.how}",
                        battle=True, team=team, soldiers=len(men), vehicles=len(cars),
                        **{f"{r}_{s}": val(slots[r, s]) for r, s in slots})

    # ---- cheats (ported from Defilade_Demo.CT)
    def boost_hp(self, s, full):
        hp, v, t = self.walker.get_num(s, "hp")
        if hp is not None and hp < BOOST:
            self.base_hp[s.obj] = max(self.base_hp.get(s.obj, 0), full if full is not None else hp, hp)
            self.walker.set_num(v, t, BOOST)

    def restore_hp(self, s, full):
        hp, v, t = self.walker.get_num(s, "hp")
        if hp is None or hp <= (full or 0):
            return
        base = self.base_hp.get(s.obj, full)
        if base is not None and hp > base:
            self.walker.set_num(v, t, base)

    def revive(self, s):
        """Being downed sets hp to 0 at once, so a downed man is stood up again instead."""
        wk = self.walker
        v = wk.var(s, "downed")
        t, raw = wk.variant(v)
        if t != T_BOOL or raw[0] == 0 or wk.get_bool(s, "being_dragged"):
            return
        wk.p.write(v + 8, b"\0")
        _, tv, tt = wk.get_num(s, "downed_t")
        if tv:
            wk.set_num(tv, tt, 0)

    def fill_soldier(self, s):
        wk = self.walker
        cls = wk.obj_var(s, "cls")
        if not cls:
            return

        def top(name, want):
            x, v, t = wk.get_num(s, name)
            if x is not None and want is not None and x < want:
                wk.set_num(v, t, want)

        top("ammo", wk.get_num(cls, "mag_size")[0])
        top("spare_mags", wk.get_num(cls, "mags")[0])
        top("grenades", wk.get_num(cls, "grenades")[0])
        rockets = wk.get_num(cls, "rockets")[0]
        if rockets and rockets > 0:
            top("rockets", rockets)
        top("smokes", wk.get_num(s, "smokes_issued")[0])

    def fill_vehicle(self, s):
        wk = self.walker
        belt, v, t = wk.get_num(s, "_mg_belt")
        if belt is not None:
            self.belt[s.obj] = max(self.belt.get(s.obj, 0), belt)
            if belt < self.belt[s.obj]:
                wk.set_num(v, t, self.belt[s.obj])
        ha = wk.obj_var(s, "hull_ammo")
        if ha:
            for k in ("shells", "stow", "tows"):
                x, xv, xt = wk.get_num(ha, k)
                mx = wk.get_num(ha, k + "_max")[0]
                if x is not None and mx is not None and x < mx:
                    wk.set_num(xv, xt, mx)


# ============================================================================ window
def run_gui(core):
    import tkinter as tk
    from defilade_ui import TrainerWindow

    root = tk.Tk()
    window = TrainerWindow(root, core)
    root.protocol("WM_DELETE_WINDOW", window.close)
    root.mainloop()


# ============================================================================ diagnose
def diagnose(pid=None):
    """Print every step of the pointer walk. Reads only."""
    pid, role = (pid, "pid given") if pid else find_target()
    if not pid:
        sys.exit("Defilade.exe isn't running.")
    base, path = main_module(pid) or sys.exit("Couldn't read the module list.")
    print(f"{role} pid {pid}  base {base:#x}  {path}")
    try:
        rva = resolve_scenetree(path)
        print(f"SceneTree::singleton  Defilade.exe+{rva:#x}  (found in exe)")
    except Exception as e:
        print(f"signature failed: {e}")
        rva = KNOWN_SCENETREE[0][1]
        print(f"falling back to {rva:#x}")
    proc = Proc(pid)
    wk = Walker(proc, base + rva)
    st = proc.q(base + rva)
    print(f"SceneTree*  {st:#x}" if st else "SceneTree*  (null)")
    root = wk.root()
    if not root:
        sys.exit("root window not readable - the game may still be loading")
    kids = wk.children(root)
    print(f"root*  {root:#x}  children: {len(kids)}")
    for c in kids:
        o = wk.inst(c)
        print(f"   {c:#x}  {wk.script_path(o) if o else '(no script)'}")
    game = wk.find_game()
    if not game:
        sys.exit("game.gd not found (start a battle and run this again)")
    print(f"\ngame.gd node {game.obj:#x}, {len(game.idx)} members:")
    print("   " + ", ".join(sorted(game.idx)))
    team = wk.get_num(game, "player_team")[0]
    print(f"player_team = {team}")
    ng = wk.obj_var(game, "net_game")
    if ng:
        print(f"net_game: _in_net_match = {wk.get_bool(ng, '_in_net_match')}, "
              f"snaps_read = {wk.get_num(ng, 'snaps_read')[0]}  (True = this process mirrors a server)")
    for key in ("soldiers", "vehicles"):
        d, n = wk.array(game, key)
        print(f"\n{key}: Array of {n}  (data {d:#x})" if d else f"\n{key}: not an Array")
        if d:
            print(f"   CowData words before data: -0x10 = {proc.q(d - 0x10)}, -0x8 = {proc.q(d - 0x8)}")
            mine = wk.units(game, key, int(team)) if team is not None else []
            print(f"   alive on player team: {len(mine)}")
            if mine:
                s = mine[0]
                print(f"   first: {wk.script_path(s)}, {len(s.idx)} members")
                print("   " + ", ".join(sorted(s.idx)))
                for m in ("hp", "team", "dead", "downed", "ammo", "spare_mags", "grenades", "_mg_belt"):
                    if m in s.idx:
                        num = wk.get_num(s, m)[0]
                        print(f"     {m} = {num if num is not None else wk.get_bool(s, m)}")
    sn = wk.obj_var(game, "supply")
    if sn:
        print(f"\nsupply node: {wk.script_path(sn)}")
        for res in ("supply", "manpower"):
            d, n = wk.array(sn, res)
            vals = [wk.variant(d + i * VSIZE) for i in range(n)] if d else []
            vals = [struct.unpack_from("<d", raw)[0] if t == T_FLOAT else (t, "not a float")
                    for t, raw in vals if raw]
            print(f"   {res} per team: {vals}")
    else:
        print("\nsupply node: not found")
    proc.close()


def main():
    ap = argparse.ArgumentParser(description="Defilade trainer (single player / skirmish)")
    ap.add_argument("--pid", type=int, help="attach to this process id")
    ap.add_argument("--diagnose", action="store_true", help="print the pointer walk, write nothing")
    ap.add_argument("--resolve", metavar="EXE", help="find SceneTree::singleton in an exe file")
    args = ap.parse_args()

    if args.resolve:
        print(f"SceneTree::singleton = Defilade.exe+{resolve_scenetree(args.resolve):#x}")
        return
    if sys.platform != "win32":
        sys.exit("This trainer only runs on Windows.")
    if struct.calcsize("P") != 8:
        sys.exit("Use 64-bit Python (the game is 64-bit).")
    if args.diagnose:
        return diagnose(args.pid)
    core = Core(args.pid)
    core.start()
    run_gui(core)


if __name__ == "__main__":
    main()
