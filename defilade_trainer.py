#!/usr/bin/env python3
"""
Defilade trainer - for single player and skirmish against the AI, with two to six sides.

Views (switch with the buttons at the bottom of the window):
  Compact   the six main switches
  Full      the same switches plus supply and manpower values
  Command   a wide panel for the side of an ultrawide screen: live map, spawn menu with repeating
            waves, unit selection, groups and orders, economy, forces, trends, event feed, roster,
            bases, enemy generals, fine tuning, game window settings, presets and hotkeys. It can
            also set up, start, restart and leave battles, show exactly what the state reader
            sees, and save a battle report (battle_reports folder). Its width, side and layers
            are remembered in trainer_settings.json.

Default hotkeys (change them on the Hotkeys card of the command view):
  Ctrl+F1  Soldiers: god mode (HP 10000, downed men stand back up; HP restored when off)
  Ctrl+F2  Soldiers: infinite ammo, magazines, grenades, rockets, smokes
  Ctrl+F3  Vehicles: god mode (previous HP restored when off)
  Ctrl+F4  Vehicles: infinite ammo - tank shells & ATGMs, artillery rounds, helicopter
           rockets & Hellfires, MG belts
  Ctrl+F5  Lock supply          Ctrl+F6  Lock manpower
  Ctrl+F7  Reveal the map       Ctrl+F8  Heal, repair and rearm everyone
  Ctrl+F9  Pause / resume       Ctrl+F10 / Ctrl+F11  Slower / faster
  Ctrl+F12 Spawn the last picked item where the game camera looks

Skirmish runs in a second, headless Defilade.exe that the game window starts (a local server on
127.0.0.1); the window only mirrors it, so values written there flip back. The trainer attaches
to that server process whenever it exists, and follows it from match to match.

Run:    python defilade_trainer.py                 (start it before or after the game)
        python defilade_trainer.py --diagnose      print the pointer walk, write nothing
        python defilade_trainer.py --resolve EXE   find the SceneTree address in an exe file only
Needs:  Windows, 64-bit Python 3.9+, numpy
        Keep the other defilade_*.py files and the trainer_art folder beside this script.

Files:  defilade_trainer.py   processes, memory access, the switches and the trainer thread
        defilade_intel.py     what is going on: exact game state, battle snapshots, map, events
        defilade_actions.py   everything that is done by calling the game's own functions
        defilade_aim.py       placing things by clicking in the game's own window
        defilade_plans.py     templates: whole bases and defences laid out by one click
        defilade_bridge.py    how those calls are made
        defilade_ui.py        window, full and compact views
        defilade_command.py   command view; defilade_map.py is its map
        original/             the trainer as it was before the command view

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
from collections import deque

PROCESS_NAME = "defilade.exe"

# Godot 4.7.1.stable.defilade object layout. Worked out on the demo build (8.12.2026);
# SceneTree::root re-checked in the release exe's SceneTree constructor (15.12.2026).
TREE_ROOT = 0x290                                    # SceneTree::root (Window*)
CHILD_N, CHILD_ARR = 0x138, 0x140                    # Node children: count dword, Node** data
OBJ_ID, OBJ_SI = 0x50, 0x60                          # Object: own ObjectID, ScriptInstance*
SI_OWNER = 0x10                                      # GDScriptInstance: owner, script, -, members
GDS_PATH, GDS_MEMBERS, GDS_COUNT = 0xF8, 0x188, 0x19C  # GDScript: path, member_indices list
GDS_STATIC_IDX, GDS_STATICS = 0x1D8, 0x1F8           # static variables: name -> index, values
GDS_CONSTS, GDS_FUNCS = 0x210, 0x238                 # constants and functions by name
NODE_XFORM = 0x360                                   # Node3D: own transform (3x3 basis, origin)
TREE_PAUSED = 0x2AA                                  # SceneTree::paused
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
MORE_FLAGS = [
    "steady", "no_jam", "no_breakdown", "fast_guns", "auto_service",            # own units
    "god_bases", "fast_build", "fast_train", "free_strikes", "hold_flags", "lock_tickets",
    "free_drones", "drone_view",                                                # drones you fly yourself
    "drain_supply", "drain_manpower", "foe_dry", "foe_pinned", "foe_fragile",   # enemy
    "no_fog"]
TUNING = ("run", "drive", "damage", "rate", "reload", "aim", "sight")   # multipliers, 1 = normal
SPEEDS = (0.25, 0.5, 1.0, 1.5, 2.0, 3.0, 4.0, 6.0, 8.0)
ACTIVE = ("live", "paused")            # states in which the battle may be changed
READ_EVERY = 0.2                       # seconds between snapshots of the battle

# name -> ((Ctrl, Alt, Shift), virtual key). Names are switches or HOTKEY_COMMANDS.
CTRL = (True, False, False)
HOTKEYS = {key: (CTRL, 0x70 + i) for i, key in enumerate(FLAGS)}        # Ctrl + F1..F6
HOTKEYS.update(no_fog=(CTRL, 0x76), service=(CTRL, 0x77), pause=(CTRL, 0x78),
               slower=(CTRL, 0x79), faster=(CTRL, 0x7A), spawn_here=(CTRL, 0x7B))   # Ctrl + F7..F12
HOTKEY_COMMANDS = {
    "service": ("service", {"team": "own"}), "pause": ("pause", {}),
    "slower": ("step_speed", {"by": -1}), "faster": ("step_speed", {"by": 1}),
    "kill_men": ("kill_men", {"team": "foe"}), "kill_hulls": ("kill_hulls", {"team": "foe"}),
    "win": ("win", {"team": "own"}), "spawn_here": ("spawn_at_camera", {})}
MENU_COMMANDS = ("new_battle",)        # allowed while the main menu is open
LEAVE_COMMANDS = ("restart", "quit_battle")   # also allowed once a battle is over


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


def processes():
    """{pid: (parent pid, threads)} of every running Defilade.exe."""
    snap = k32.CreateToolhelp32Snapshot(0x2, 0)
    if not snap or snap == INVALID_HANDLE:
        return {}
    pe = PROCESSENTRY32W()
    pe.dwSize = ctypes.sizeof(pe)
    procs = {}
    ok = k32.Process32FirstW(snap, ctypes.byref(pe))
    while ok:
        if pe.szExeFile.lower() == PROCESS_NAME:
            procs[pe.th32ProcessID] = (pe.th32ParentProcessID, pe.cntThreads)
        ok = k32.Process32NextW(snap, ctypes.byref(pe))
    k32.CloseHandle(snap)
    return procs


def find_pair(want=None):
    """(pid, role, window pid) of the process that runs the match, or (None, None, None).

    During a skirmish the game window starts a headless Defilade.exe as a local server and only
    mirrors it, so a Defilade.exe whose parent is Defilade.exe wins ("match server"). Otherwise
    (menus, or a build that simulates in the window) the busiest Defilade.exe ("game")."""
    procs = processes()
    if want:
        parent = procs.get(want, (None,))[0]
        return want, "pid given", parent if parent in procs else want
    servers = [pid for pid, (parent, _) in procs.items() if parent in procs]
    if servers:
        pid = max(servers, key=lambda p: procs[p][1])
        return pid, "match server", procs[pid][0]
    if procs:
        pid = max(procs, key=lambda p: procs[p][1])
        return pid, "game", pid
    return None, None, None


def find_target():
    return find_pair()[:2]


def find_process():
    return find_pair()[0]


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

    def d(self, addr):
        b = self.read(addr, 8)
        return struct.unpack("<d", b)[0] if b else None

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


class Ref:
    """An object found inside a container: pointer and the ObjectID that proves it is the same one."""
    __slots__ = ("ptr", "oid")

    def __init__(self, obj, oid):
        self.ptr, self.oid = obj, oid


class Walker:
    def __init__(self, proc, st_addr):
        self.p = proc
        self.st_addr = st_addr   # address of SceneTree::singleton in Defilade.exe
        self.maps = {}           # GDScript* -> (path pointer, {member name: index})
        self.consts, self.memos = {}, {}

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

    # ---- strings, constants and whole objects (used by defilade_intel and defilade_bridge)
    def ustr(self, p, limit=200):
        """Godot String -> str, any characters."""
        if not ptr(p):
            return None
        n = self.p.q(p - 0x10)
        if n is None or not 1 <= n <= 1000000:
            return None
        b = self.p.read(p, min(n - 1, limit) * 4) if n > 1 else b""
        return b.decode("utf-32-le", "replace") if b is not None else None

    def sname(self, p):
        """StringName -> str. Not cached: the game frees names when it reloads its scripts."""
        return self.ustr(self.p.q(p + 8)) if ptr(p) else None

    def _hashmap(self, addr, size):
        """[(key name, key pointer, value bytes)] of a HashMap<StringName, ...> in a GDScript."""
        raw = self.p.read(addr, 0x18)
        if not raw:
            return []
        e, _, _, n = struct.unpack("<QQII", raw)
        out = []
        while ptr(e) and len(out) < min(n, 20000):
            node = self.p.read(e, 0x18 + size)
            if not node:
                break
            e, _, key = struct.unpack_from("<3Q", node)
            out.append((self.sname(key), key, node[0x18:]))
        return out

    def functions(self, scr):
        return [(n, k, int.from_bytes(v, "little")) for n, k, v in self._hashmap(scr + GDS_FUNCS, 8)]

    def constant(self, scr, name, depth=1):
        """A `const` of a script. Never changes while the script is loaded."""
        sig = self.p.q(scr + GDS_PATH)
        if scr not in self.consts or self.consts[scr][0] != sig:
            self.consts[scr] = sig, {n: v for n, _, v in self._hashmap(scr + GDS_CONSTS, VSIZE)}
        raw = self.consts[scr][1].get(name)
        return self.decode(raw, depth) if raw else None

    def statics(self, scr, depth=0):
        """{name: value} of a script's static variables."""
        d = self.p.q(scr + GDS_STATICS)
        n = self.p.q(d - 0x10) if ptr(d) else None
        raw = self.p.read(d, n * VSIZE) if n and n < 4096 else None
        out = {}
        for name, _, v in self._hashmap(scr + GDS_STATIC_IDX, 8) if raw else ():
            i = int.from_bytes(v[:4], "little")
            if i < n:
                out[name] = self.decode(raw[i * VSIZE:(i + 1) * VSIZE], depth)
        return out

    def decode(self, b, depth=1):
        """A Variant as a Python value; objects become Ref(ptr, oid), containers open to `depth`."""
        t, q = struct.unpack_from("<I4xQ", b)
        if t == T_BOOL:
            return bool(b[8])
        if t == T_INT:
            return struct.unpack_from("<q", b, 8)[0]
        if t == T_FLOAT:
            return struct.unpack_from("<d", b, 8)[0]
        if t == 4:
            return self.ustr(q) or ""
        if t == 21:
            return self.sname(q) or ""
        if t in (5, 7, 9, 20):
            return struct.unpack_from({5: "<2f", 7: "<4f", 9: "<3f", 20: "<4f"}[t], b, 8)
        if t in (6, 10):
            return struct.unpack_from("<2i" if t == 6 else "<3i", b, 8)
        if t == T_OBJECT:
            oid, obj = struct.unpack_from("<QQ", b, 8)
            return Ref(obj, oid) if ptr(obj) and self.p.q(obj + OBJ_ID) == oid else None
        if t == T_ARRAY and depth > 0 and ptr(q):
            d = self.p.q(q + 0x10)
            n = self.p.q(d - 0x10) if ptr(d) else 0
            raw = self.p.read(d, n * VSIZE) if n and n <= 20000 else None
            return [self.decode(raw[i * VSIZE:(i + 1) * VSIZE], depth - 1) for i in range(n)] if raw else []
        if t == 27 and depth > 0 and ptr(q):
            out, e = {}, self.p.q(q + 0x20)
            while ptr(e) and len(out) < 20000:
                node = self.p.read(e, 0x40)
                if not node:
                    break
                key = self.decode(node[0x10:0x28], 0)
                out[key.ptr if isinstance(key, Ref) else key] = self.decode(node[0x28:0x40], depth - 1)
                e = struct.unpack_from("<Q", node)[0]
            return out
        return None

    def packed(self, v):
        """Raw bytes of a Packed*Array member (byte, int, float, Vector2/3 arrays)."""
        t, raw = self.variant(v)
        size = {29: 1, 30: 4, 31: 8, 32: 4, 33: 8, 35: 8, 36: 12}.get(t)
        q = struct.unpack_from("<Q", raw)[0] if size else 0
        d = self.p.q(q + 0x18) if ptr(q) else None
        n = self.p.q(d - 0x10) if ptr(d) else 0
        return self.p.read(d, n * size) if n and n * size <= 1 << 24 else None

    def memo(self, obj, key, make):
        """make() once per living object: names and kinds don't change."""
        oid = self.p.q(obj + OBJ_ID)
        rec = self.memos.get(obj)
        if rec is None or rec[0] != oid:
            rec = self.memos[obj] = (oid, {})
        if key not in rec[1]:
            rec[1][key] = make()
        return rec[1][key]

    def scale_of(self, scr, kind):
        table = self.constant(scr, "HP_SCALE") or []
        return table[kind] if 0 <= kind < len(table) else 1.0

    def origin(self, obj):
        """World position of a unit, base or other Node3D placed directly in the world."""
        b = self.p.read(obj + NODE_XFORM + 36, 12)
        v = struct.unpack("<3f", b) if b else None
        return v if v and all(abs(x) < 1e6 for x in v) else None

    def basis(self, obj):
        b = self.p.read(obj + NODE_XFORM, 36)
        return struct.unpack("<9f", b) if b else (1, 0, 0, 0, 1, 0, 0, 0, 1)

    def paused(self):
        st = self.p.q(self.st_addr)
        b = self.p.read(st + TREE_PAUSED, 1) if ptr(st) else None
        return bool(b and b[0])

    def scripts(self, scr):
        """{path: Ref} of every script reachable from `scr` through `preload` constants."""
        found, todo = {}, [scr]
        while todo:
            s = todo.pop()
            path = self.ustr(self.p.q(s + GDS_PATH))
            if not path or path in found:
                continue
            found[path] = Ref(s, self.p.q(s + OBJ_ID))
            self.constant(s, "")
            for raw in self.consts[s][1].values():
                v = self.decode(raw, 0) if raw[0] == T_OBJECT else None
                path = self.ustr(self.p.q(v.ptr + GDS_PATH), 120) if v else None
                if path and path.startswith("res://") and path.endswith(".gd") and path not in found:
                    todo.append(v.ptr)
        return found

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

    def purse_slots(self, sn, name, team):
        """The same, one address for each player of the team. Players who share a side have a purse
        each; supply[team] and manpower[team] are then only totals that the game works out again."""
        t, raw = self.variant(self.var(sn, {"supply": "fsupply", "manpower": "fmen"}[name]))
        q = struct.unpack_from("<Q", raw)[0] if t == 27 else 0
        e = self.p.q(q + 0x20) if ptr(q) else 0
        for _ in range(16):
            node = self.p.read(e, 0x40) if ptr(e) else None
            if not node:
                break
            e, kt, key, vt, ap = struct.unpack_from("<Q8xI4xq8xI4xQ", node)
            if (kt, key, vt) == (T_INT, team, T_ARRAY):
                d = self.p.q(ap + 0x10)
                n = self.p.q(d - 0x10) if ptr(d) else 0
                slots = [d + i * VSIZE for i in range(n if n and n <= 16 else 0)]
                if slots and all(self.variant(v)[0] == T_FLOAT for v in slots):
                    return [v + 8 for v in slots]
        slot = self.team_slot(sn, name, team)
        return [slot] if slot else []


# ============================================================================ trainer core
class Link:
    """One attached Defilade process: its memory, its game node and the call bridge into it."""

    def __init__(self, pid, rva, role):
        self.pid, self.role = pid, role
        mod = main_module(pid)
        if not mod:
            raise OSError(f"Defilade.exe (pid {pid}) is still starting")
        self.proc = Proc(pid)
        self.walker = Walker(self.proc, mod[0] + rva)
        self.game = None
        self._bridge, self._singletons = None, {}
        self.script = None                   # runs lines of the game's script language, see defilade_plans
        self.next_find = 0.0

    def refresh(self):
        """Follow the game node; looks for a new one at most once a second."""
        self.game = self.walker.revalidate(self.game) if self.game else None
        if self.game is None and time.monotonic() >= self.next_find:
            self.next_find = time.monotonic() + 1.0
            self.game = self.walker.find_game()
        return self.game

    def bridge(self):
        from defilade_bridge import Bridge, BridgeError
        if not self.game:
            raise BridgeError("no battle is loaded")
        if self._bridge is None:
            self._bridge = Bridge(self.walker, k32)
        if not self._bridge.ready:
            self._bridge.attach(self.game)
        return self._bridge

    def tree(self):
        st = self.proc.q(self.walker.st_addr)
        return Ref(st, self.proc.q(st + OBJ_ID))

    def engine(self):
        return self.singleton("Engine")

    def singleton(self, wanted):
        """One of Godot's singletons, from the script language's table of globals."""
        if wanted not in self._singletons:
            p = self.proc
            vtable = p.q(p.q(self.game.obj + OBJ_SI))
            fn = p.q(vtable + 23 * 8)                          # ScriptInstance::get_language
            lang = p.q(fn + 7 + p.i32(fn + 3))
            for name, _, v in self.walker._hashmap(lang + 0x110, 8):
                if name == wanted:
                    raw = p.read(p.q(lang + 0xE8) + int.from_bytes(v[:4], "little") * VSIZE, VSIZE)
                    oid, obj = struct.unpack_from("<QQ", raw, 8)
                    self._singletons[wanted] = Ref(obj, oid)
                    break
            else:
                raise LookupError(f"{wanted} not found")
        return self._singletons[wanted]

    def close(self):
        if self.proc.alive() and self._bridge:
            try:
                self._bridge.detach()
            except Exception:
                pass
        self.proc.close()


class Core(threading.Thread):
    def __init__(self, pid=None):
        super().__init__(daemon=True)
        from defilade_actions import Actions
        from defilade_aim import Aim
        from defilade_drone import Flight
        from defilade_intel import History, Sides
        self.want_pid = pid
        self.flags = {k: False for k in FLAGS + MORE_FLAGS}
        self.lock_val = {"supply": 99999.0, "manpower": 99999.0}
        self.tune = {(side, stat): 1.0 for side in ("own", "foe") for stat in TUNING}
        self.hotkeys = dict(HOTKEYS)
        self.pending = queue.SimpleQueue()   # (resource, "own"/"foe", value)
        self.jobs = queue.SimpleQueue()      # (command, arguments) for defilade_actions
        self.toasts = deque(maxlen=20)       # (serial, text, tone)
        self.toast_n = 0
        self.stop = threading.Event()
        self.status_lock = threading.Lock()
        self.status = {"text": "Starting...", "battle": False, "state": "off"}
        self.actions, self.history = Actions(self), History()
        self.flight = Flight(self)
        self.aim = Aim(self)                 # placing things by clicking in the game window
        self.link = self.window = None       # simulation; game window when that's another process
        self.state, self.info = "off", {}
        self.sides = Sides([0, 1])                # your team first, then every enemy team
        self.target = None                   # the one enemy that enemy commands act on; None = all
        self.snap = self.terrain = self.config = None
        self.works = self.heat = None
        self.want_heat = False
        self.last_spawn = None               # what spawn_at_camera repeats
        self.waves = []                      # spawns that repeat, see Actions.wave
        self.plans = []                      # templates being built, see defilade_plans
        self.plan_troops = True              # templates come with their garrison
        self.next_service = 0.0
        self.alert_sound, self.alert_pause = True, False     # what a warning does besides appearing
        self.states = deque(maxlen=40)       # (wall clock time, state) each time it changed
        self.camera_at = None                # (x, z, metres shown to each side) of the game camera
        self.follow = None                   # unit id the game camera is kept on
        self.time_scale, self.rate = 1.0, None
        self._rate_at = None
        self.next_read = self.next_slow = self.next_site = self.next_fog = 0.0
        self.match_key = None
        self.base_hp, self.belt, self.tuned = {}, {}, {}
        self.ammo_floor = {}                 # highest ammo seen, for stores with no _max field
        self.tune_now, self.flags_now = dict(self.tune), dict(self.flags)    # as of the last pass
        self.moods = {}                      # general's object -> {trait: original value}
        self.jobs_known = {}                 # building work that isn't yours, see intel.own_jobs
        self.fog_off = False
        self.keys_down = {}
        self.resolved = {}   # (exe path, size, mtime) -> rva
        self.how = ""

    @property
    def walker(self):
        return self.link.walker if self.link else None

    @property
    def game(self):
        return self.link.game if self.link else None

    @property
    def team(self):
        return self.sides[0]

    def rivals(self):
        """The enemy teams that switches and commands against "the enemy" act on."""
        foes = self.sides[1:]
        return [self.target] if self.target in foes else foes

    def bridge(self):
        return self.link.bridge()

    def engine(self):
        return self.link.engine()

    def script(self):
        from defilade_plans import Script
        if self.link.script is None:
            self.link.script = Script(self.link)
        return self.link.script

    def solo_node(self, link):
        """The game's SoloSplit node, which owns the window's connection to the local server."""
        wk = link.walker
        ng = wk.obj_var(link.game, "net_game")
        solo = wk.constant(ng.scr, "SOLO_SPLIT") if ng else None
        node = wk.statics(solo.ptr).get("i") if solo else None
        return wk.inst(node.ptr) if node else None

    # ---- messages
    def toast(self, text, tone="ok"):
        self.toast_n += 1
        self.toasts.append((self.toast_n, text, tone))

    def do(self, command, **args):
        self.jobs.put((command, args))

    def note_state(self):
        if not self.states or self.states[-1][1] != self.state:
            self.states.append((time.time(), self.state))

    def set_status(self, **kw):
        kw.setdefault("state", self.state)
        self.note_state()
        with self.status_lock:
            self.status = kw

    def get_status(self):
        with self.status_lock:
            return dict(self.status)

    # ---- attach / detach
    def attach(self):
        pid, role, win = find_pair(self.want_pid)
        if not pid:
            self.state = "off"
            return self.set_status(text="Waiting for Defilade.exe...", battle=False)
        if self.state == "off":
            self.state = "starting"
        mod = main_module(pid)
        if not mod:
            self.state = "starting" if win == pid else "server"
            return self.set_status(text=f"Defilade.exe (pid {pid}) is still starting...", battle=False)
        base, path = mod
        rva, how = self.scenetree_rva(path)
        if rva is None:  # exe unreadable: try the known builds
            proc = Proc(pid)
            for label, cand in KNOWN_SCENETREE:
                if Walker(proc, base + cand).root():
                    rva, how = cand, f"known address ({label})"
                    break
            proc.close()
        if rva is None:
            self.state = "error"
            return self.set_status(text="Couldn't locate SceneTree in this build - run with --diagnose",
                                   battle=False)
        link = Link(pid, rva, role)
        if win and win != pid:
            try:
                self.window = Link(win, rva, "window")
            except OSError:
                self.window = None
        self.link = link
        self.how = f"{role} pid {pid}, SceneTree at Defilade.exe+{rva:#x} ({how})"
        self.survey()                        # know the real state before saying anything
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

    def survey(self):
        """Work out the exact state of the game; see defilade_intel.survey."""
        import defilade_intel as intel
        game = self.link.refresh()
        if self.window:
            if self.window.proc.alive():
                self.window.refresh()
            else:
                self.window.close()
                self.window = None
        window = (self.window.walker, self.window.game) if self.window else None
        before = self.state
        self.state, self.info = intel.survey(self.walker, game, window)
        if self.state == "starting" and before in ("menu", "loading", "closing", *ACTIVE, "ended"):
            self.state = "loading"           # the frame or two between two screens
        self.note_state()
        return game

    def detach(self, text):
        # when only the battle server has gone, the game itself is still there
        alone = not (self.window and self.window.proc.alive() or self.link and self.link.proc.alive())
        self.leave_match()
        for link in (self.window, self.link):
            if link:
                link.close()
        self.link = self.window = None
        self.state, self.info = "off" if alone else "closing", {}
        self.set_status(text=text if alone else "The battle server is closing...", battle=False)

    def leave_match(self):
        """Forget everything that belonged to one battle."""
        self.aim.disarm()
        self.aim.pump()
        self.flight.release()
        self.base_hp.clear()
        self.belt.clear()
        self.ammo_floor.clear()
        self.tuned.clear()
        self.moods.clear()
        self.jobs_known.clear()
        self.snap = self.terrain = self.config = self.works = self.heat = None
        self.waves.clear()
        self.plans.clear()
        self.camera_at = self.follow = self.match_key = self.rate = self._rate_at = None
        self.time_scale, self.fog_off = 1.0, False
        self.history.reset()

    # ---- main loop
    def run(self):
        prev = dict(self.flags)
        next_tick = next_attach = 0.0
        while not self.stop.is_set():
            now = time.monotonic()
            self.poll_hotkeys()
            if self.link is None:
                self.drain("Defilade isn't running.")
                if now >= next_attach:
                    next_attach = now + 1.0
                    try:
                        self.attach()
                    except Exception as e:
                        self.set_status(text=f"Attach failed: {e}", battle=False, state="error")
            elif not self.link.proc.alive():  # the match server exits when a match ends
                self.detach("Match ended or game closed. Waiting for Defilade.exe...")
                next_attach = 0.0
            else:
                if not self.want_pid and now >= next_attach:
                    next_attach = now + 1.0
                    if find_process() not in (None, self.link.pid):  # a match server started
                        self.detach("Switching to the match server...")
                        next_attach = 0.0
                        continue
                if now >= next_tick:
                    next_tick = now + TICK
                    try:
                        self.tick(prev)
                    except Exception as e:
                        self.set_status(text=f"Error: {e}", battle=False, state="error")
                    prev = self.flags_now
                if self.flags["fast_build"] and self.state in ACTIVE and self.snap:
                    self.finish_sites()
                if self.state in ACTIVE:
                    self.aim.pump()
            self.stop.wait(KEY_POLL)
        self.shutdown(prev)

    def shutdown(self, prev):
        """Leave the battle as the game would have it: normal HP, stats, speed and fog."""
        if self.link and self.link.proc.alive():
            for k in self.flags:
                self.flags[k] = False
            for k in self.tune:
                self.tune[k] = 1.0
            try:
                if self.time_scale != 1.0 and self.state in ACTIVE:
                    self.actions.speed(1.0)
                self.next_fog = 0.0
                self.tick(prev)
            except Exception:
                pass
            self.aim.disarm()
            self.aim.pump()
            self.flight.release()
        for link in (self.window, self.link):
            if link:
                link.close()

    def poll_hotkeys(self):
        if sys.platform != "win32":
            return
        held = lambda vk: bool(u32.GetAsyncKeyState(vk) & 0x8000)
        mods = (held(0x11), held(0x12), held(0x10))            # Ctrl, Alt, Shift
        for key, (want, vk) in list(self.hotkeys.items()):
            down = mods == tuple(want) and held(vk)
            if down and not self.keys_down.get(key):
                self.trigger(key)
            self.keys_down[key] = down

    def trigger(self, key):
        """A hotkey: flips a switch, or runs the one-off command of that name."""
        if key in self.flags:
            self.flags[key] = not self.flags[key]
            k32.Beep(1400 if self.flags[key] else 700, 70)
        elif key in HOTKEY_COMMANDS:
            command, args = HOTKEY_COMMANDS[key]
            args = {k: self.team if v == "own" else self.rivals() if v == "foe" else v for k, v in args.items()}
            if command == "step_speed":
                i = min(range(len(SPEEDS)), key=lambda n: abs(SPEEDS[n] - self.time_scale))
                i = max(0, min(len(SPEEDS) - 1, i + args["by"]))
                command, args = "speed", {"value": SPEEDS[i]}
            self.do(command, **args)
            k32.Beep(1100, 50)

    def drain(self, why, allowed=()):
        """Throw away queued requests that can't be carried out now, and say so once."""
        dropped, keep = False, []
        for q in (self.pending, self.jobs):
            while not q.empty():
                job = q.get()
                if job[0] in allowed:
                    keep.append(job)
                else:
                    dropped = True
        for command, args in keep:
            self.run_job(command, args)
        if dropped:
            self.toast(why, "warn")

    # ---- one pass
    def tick(self, prev):
        import defilade_intel as intel
        wk = self.walker
        game = self.survey()
        title = intel.STATES[self.state][0]
        team = wk.get_num(game, "player_team")[0] if game else None
        if self.state not in ACTIVE + ("ended",) or team is None or not 0 <= team <= 7:
            if self.match_key is not None:
                self.leave_match()
            self.drain("That needs a running battle.", MENU_COMMANDS if self.state == "menu" else ())
            return self.set_status(text=f"{title}\n{self.how}", battle=False)

        self.sides = intel.battle_sides(wk, game, int(team))
        sim, clock = wk.get_num(game, "sim_time")[0] or 0.0, wk.get_num(game, "_round_t")[0] or 0.0
        arena = wk.obj_var(game, "arena")
        key = (game.obj, arena.obj if arena else 0)
        if key != self.match_key:            # each battle builds a new arena
            self.leave_match()
            self.match_key = key
            self.next_read = self.next_slow = 0.0
            self.config = intel.battle_config(wk, game)
            self.history.say(f"Connected: {self.config.get('mode', 'battle')}, "
                             f"{self.config.get('layout', 'unknown map')}", "info", clock=clock)
        now = time.monotonic()
        if self._rate_at is None or now - self._rate_at[0] >= 1.0:
            if self._rate_at:
                self.rate = max(0.0, (sim - self._rate_at[1]) / (now - self._rate_at[0]))
            self._rate_at = (now, sim)

        active = self.state in ACTIVE
        if self.snap is None or now >= self.next_read:
            self.next_read = now + READ_EVERY
            snap = intel.snapshot(wk, game, self.sides)
            self.history.feed(snap)
            self.snap = snap
            while self.history.alerts:
                self.toast(self.history.alerts.pop(0), "error")
                if self.alert_sound:
                    threading.Thread(target=k32.Beep, args=(520, 180), daemon=True).start()
                if self.alert_pause and self.state == "live":
                    self.do("pause", on=True)
            view = self.window or self.link
            self.camera_at = intel.camera(view.walker, view.game) if view.game else None
        own, foes = self.resources(wk, game, active)
        if active:
            self.cheats(wk, game, prev)
            self.run_jobs()
            self.build_plans()
            self.slow_cheats(wk, now)
        else:
            self.drain("The battle is over.", LEAVE_COMMANDS)
        if now >= self.next_slow:
            self.next_slow = now + 2.0
            if self.terrain is None:
                self.terrain = intel.Terrain(wk, game)
            self.works = intel.Works(wk, game)
            self.heat = intel.ai_heat(wk, game, self.rivals()) if self.want_heat else None

        val = lambda a: wk.p.d(a) if a else None
        men, cars = intel.strength(self.snap, "men")[0], intel.strength(self.snap, "hulls")[0]
        self.set_status(text=f"{title}: team {self.team}, {men} soldiers, {cars} vehicles alive\n{self.how}",
                        battle=active, team=self.team, soldiers=men, vehicles=cars,
                        **{f"{r}_own": val(a) for r, a in own.items()},
                        **{f"{r}_foe": [val(a) for a in found] for r, found in foes.items()})

    def resources(self, wk, game, active):
        """Addresses of your own supply and manpower, and of every enemy player's."""
        import defilade_intel as intel
        f = self.flags
        sn = wk.obj_var(game, "supply")
        own, foes = {}, {}
        slots = lambda res, team: intel.funds(wk, sn, res, team, self.sides) if sn else []
        for res in ("supply", "manpower"):
            own[res] = intel.own_purse(wk, sn, res, self.sides) if sn else None
            foes[res] = [a for t in self.rivals() for a in intel.purses(wk, sn, res, t)] if sn else []
        if not active:
            return own, foes
        shown = own, foes
        own = {res: next(iter(slots(res, self.team)), None) for res in own}              # what is written to
        foes = {res: [a for t in self.rivals() for a in slots(res, t)] for res in foes}
        while not self.pending.empty():
            res, side, value = self.pending.get()      # side: "own", "foe", a team or (team, player)
            if side in ("own", "foe"):
                where = [own[res]] if side == "own" else foes[res]
            elif isinstance(side, tuple):
                where = intel.purses(wk, sn, res, side[0])[side[1]:side[1] + 1] if sn else []
            else:
                where = slots(res, side)
            for a in where:
                if a:
                    wk.p.write(a, struct.pack("<d", float(value)))
        for res in ("supply", "manpower"):
            if f["lock_" + res] and own[res]:
                wk.p.write(own[res], struct.pack("<d", float(self.lock_val[res])))
            if f["drain_" + res]:
                for a in foes[res]:
                    wk.p.write(a, bytes(8))
        return shown

    def run_jobs(self):
        while not self.jobs.empty():
            self.run_job(*self.jobs.get())

    def build_plans(self):
        """Take every template that is being built a few steps further."""
        from defilade_actions import Refused
        for site in list(self.plans):
            try:
                start = time.perf_counter()
                while time.perf_counter() - start < 0.05:
                    next(site.steps)
                continue
            except StopIteration:
                self.toast(site.report(), "warn" if site.missed or site.undone else "ok")
            except Refused as e:
                self.toast(str(e), "warn")
            except Exception as e:
                self.toast(f"{site.name} stopped: {e}", "error")
            self.plans.remove(site)

    def run_job(self, command, args):
        from defilade_actions import Refused
        try:
            done = self.actions.run(command, args)
            if done:
                self.toast(done)
        except Refused as e:
            self.toast(str(e), "warn")
        except Exception as e:
            self.toast(f"{command.replace('_', ' ').capitalize()} failed: {e}", "error")

    def cheats(self, wk, game, prev):
        """The switches that are held by writing memory every pass."""
        f = self.flags_now = dict(self.flags)
        # One pass works from one copy: the window may change the originals at any moment, and the
        # values to put back are only forgotten once a whole pass has run at 1.
        tune = self.tune_now = dict(self.tune)
        tuned = bool(self.tuned) or any(x != 1.0 for x in tune.values())
        for s in self.own_units(wk, game, "soldiers"):
            if f["god_soldiers"]:
                self.revive(s)
                if wk.get_bool(s, "downed") is False:
                    self.boost_hp(s, SOLDIER_FULL)
            elif prev.get("god_soldiers"):
                self.restore_hp(s, SOLDIER_FULL)
            if f["ammo_soldiers"]:
                self.fill_soldier(s)
            if f["steady"]:
                self.put(s, "suppression", 0)
                self.put(s, "hit_limp", 0)
            if f["no_jam"]:
                self.put(s, "jam_state", 0)
            if tuned:
                self.tune_soldier(s, "own")
        for s in self.own_units(wk, game, "vehicles"):
            if f["god_vehicles"]:
                self.boost_hp(s, None)
            elif prev.get("god_vehicles"):
                self.restore_hp(s, None)
            if f["ammo_vehicles"]:
                self.fill_vehicle(s)
            if f["no_breakdown"]:
                self.put(s, "fuel_dry", 0)
            if f["fast_guns"]:
                self.put(s, "_reload_t", 0)
                self.put(s, "_mg_reload", 0)
            if tuned:
                self.scale(s, "mobility", tune["own", "drive"])
        rivals = self.rivals()
        for team in self.sides[1:] if tuned or f["foe_dry"] or f["foe_pinned"] or f["foe_fragile"] else ():
            if team not in rivals:           # not aimed at: only undo what was tuned before
                for s in wk.units(game, "soldiers", team) if tuned else ():
                    self.tune_soldier(s, None)
                for s in wk.units(game, "vehicles", team) if tuned else ():
                    self.scale(s, "mobility", 1.0)
                continue
            for s in wk.units(game, "soldiers", team):
                if f["foe_dry"]:
                    for k in ("ammo", "spare_mags", "grenades", "rockets"):
                        self.put(s, k, 0)
                if f["foe_pinned"]:
                    self.put(s, "suppression", 1)
                if f["foe_fragile"] and (wk.get_num(s, "hp")[0] or 0) > 1:
                    self.put(s, "hp", 1)
                if tuned:
                    self.tune_soldier(s, "foe")
            for s in wk.units(game, "vehicles", team):
                if f["foe_fragile"] and (wk.get_num(s, "hp")[0] or 0) > 1:
                    self.put(s, "hp", 1)
                if f["foe_dry"]:
                    self.put(s, "_mg_belt", 0)
                    ha = wk.obj_var(s, "hull_ammo")
                    for k in ("shells", "stow", "tows") if ha else ():
                        self.put(ha, k, 0)
                if tuned:
                    self.scale(s, "mobility", tune["foe", "drive"])
        if tuned and all(x == 1.0 for x in tune.values()):
            self.tuned.clear()               # every value above was just put back
        self.flight.hold(f["free_drones"], f["drone_view"])

    def own_units(self, wk, game, key):
        """Your units still alive, without those of an ally: units carry their player's number."""
        return [s for s in wk.units(game, key, self.team)
                if wk.get_num(s, "force")[0] in (None, -1, self.sides.force)]

    def finish_sites(self):
        """Finish what you just placed: does all the work of each job at once, the way a digger does it.
        Reading the jobs takes a fraction of a millisecond, so this runs far more often than a pass."""
        import defilade_intel as intel
        from defilade_bridge import Vec2i
        try:
            trench = self.walker.obj_var(self.game, "trench")
            cells = intel.own_jobs(self.walker, trench, self.sides, self.jobs_known) if trench else []
            self.actions.batch([(trench, "machine_work", Vec2i(*c), 1e6) for c in cells if isinstance(c, tuple)])
        except Exception:
            pass                             # the game is just loading or closing; jobs are still there next time

    def slow_cheats(self, wk, now):
        """Switches that act on buildings, stocks and the game window, twice a second."""
        import defilade_intel as intel
        f, snap, team = self.flags, self.snap, self.team
        if self.follow:
            unit = next((m for m in snap["men"] + snap["hulls"] if m["id"] == self.follow), None)
            if unit and not unit["dead"]:
                self.quiet("camera", at=(unit["x"], unit["z"]))
            else:
                self.follow = None
        if now >= self.next_fog:
            self.next_fog = now + 0.5
            self.fog(f["no_fog"])
        if now < self.next_site:
            return
        self.next_site = now + 0.5
        for wave in self.waves:
            if snap["clock"] >= wave["next"]:
                wave["next"] = snap["clock"] + wave["every"]
                self.quiet("spawn", item=wave["item"], at=wave["at"], team=wave["team"], count=wave["count"])
        if f["auto_service"] and snap["clock"] >= self.next_service or self.next_service > snap["clock"] + 10:
            self.next_service = snap["clock"] + 10.0
            if f["auto_service"]:
                self.quiet("service", team=team)
        for b in snap["bases"] + snap["sheds"]:
            o = wk.inst(b["id"]) if b["team"] == team and intel.owned(b, snap) else None
            if not o:
                continue
            if f["god_bases"]:
                if b["hp"] < b["max"]:
                    self.put(o, "hp", b["max"])
                if "ammo" in b:
                    self.put(o, "ammo", 12)
                    self.put(o, "capture_t", 0)
            if f["fast_build"] and not b["built"]:
                self.quiet("base_finish", ident=b["id"])
            if f["fast_train"] and b.get("queue"):
                self.put(o, "_cycle_t", 999)
        if f["hold_flags"] and any(x["team"] != team for x in snap["flags"]):
            self.quiet("flag", team=team)
        if f["lock_tickets"] and snap.get("tickets") and snap["tickets"][0] < snap["ticket_start"]:
            self.quiet("tickets", team=team, value=snap["ticket_start"])
        if f["free_strikes"]:
            for what, counts in snap.get("stock", {}).items():
                if counts[0] < 1:
                    self.quiet("stock", what=what, team=team)
        if f["no_breakdown"]:
            broken = {m["id"] for m in snap["hulls"] if intel.owned(m, snap) and not m["dead"] and m["tracks"]}
            if broken:
                self.quiet("repair", ids=broken)

    def quiet(self, command, **args):
        """Run a command on behalf of a switch: no message, and a refusal isn't an error."""
        try:
            self.actions.run(command, args)
        except Exception:
            pass

    def fog(self, off):
        """Fog of war is drawn by the game window; stopping its node leaves everything revealed."""
        if not off and not self.fog_off:
            return
        link = self.window or self.link
        fog = link.walker.obj_var(link.game, "fog") if link.game else None
        if not fog:
            return
        try:
            on = not off
            calls = [(fog, "set_process", on), (fog, "set_physics_process", on)]
            link.bridge().batch(calls + ([(fog, "reveal_all")] if off else []))
            self.fog_off = off
        except Exception:
            pass

    # ---- writing numbers
    def put(self, o, key, value):
        """Set a number or bool member, keeping its type."""
        wk = self.walker
        v = wk.var(o, key)
        t, raw = wk.variant(v)
        if t == T_BOOL:
            if raw[0] != bool(value):
                wk.p.write(v + 8, bytes([bool(value)]))
        elif t in (T_INT, T_FLOAT):
            wk.set_num(v, t, value)

    def tune_soldier(self, s, side):
        tune = self.tune_now if side else dict.fromkeys(((None, k) for k in TUNING), 1.0)
        self.scale(s, "move_speed", tune[side, "run"])
        cls = self.walker.obj_var(s, "cls")
        if cls:
            self.scale(cls, "damage", tune[side, "damage"])
            self.scale(cls, "fire_interval", 1.0 / max(0.05, tune[side, "rate"]))
            self.scale(cls, "reload_time", 1.0 / max(0.05, tune[side, "reload"]))
            self.scale(cls, "spread", 1.0 / max(0.05, tune[side, "aim"]))
            self.scale(cls, "sight_range", tune[side, "sight"])

    def scale(self, o, key, factor):
        """Hold a member at factor x its own value. The original is remembered and put back at 1;
        if the game changes the value meanwhile, that becomes the new original."""
        rec = self.tuned.get((o.obj, key))
        if rec is None and factor == 1.0:
            return
        x, v, t = self.walker.get_num(o, key)
        if x is None:
            return
        base = rec[0] if rec and abs(x - rec[1]) < 1e-6 else x
        want = base * factor
        if abs(want - x) > 1e-6:
            self.walker.set_num(v, t, want)
        self.tuned[o.obj, key] = (base, want)

    # ---- cheats (ported from Defilade_Demo.CT)
    def boost_hp(self, s, full):
        """The HP to go back to is taken once, before the first boost: later on, HP below BOOST only
        means the unit has been hit since the last pass."""
        hp, v, t = self.walker.get_num(s, "hp")
        if hp is not None and hp < BOOST:
            oid = self.walker.p.q(s.obj + OBJ_ID)          # memory of a dead unit is used again
            if self.base_hp.get(s.obj, (None,))[0] != oid:
                self.base_hp[s.obj] = oid, max(full or 0, hp)
            self.walker.set_num(v, t, BOOST)

    def restore_hp(self, s, full):
        hp, v, t = self.walker.get_num(s, "hp")
        oid, base = self.base_hp.pop(s.obj, (None, full))
        if oid not in (None, self.walker.p.q(s.obj + OBJ_ID)):
            base = full
        if hp is not None and base is not None and hp > base:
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

    def _top_to_max(self, o, k, mx_name=None):
        """Raise store `k` to its maximum (member `k`_max, or `mx_name`)."""
        wk = self.walker
        x, xv, xt = wk.get_num(o, k)
        mx = wk.get_num(o, mx_name or k + "_max")[0]
        if x is not None and mx is not None and x < mx:
            wk.set_num(xv, xt, mx)

    def _top_pairs(self, o):
        """Raise every store that has a matching `<name>_max` member up to that max."""
        for k in list(o.idx):
            if k + "_max" in o.idx:
                self._top_to_max(o, k)

    def _floor_up(self, o, k, key, seed=None):
        """Hold store `k` at the highest value ever seen (optionally seeded from member
        `seed`), for stores the game gives no _max for, like launcher rounds."""
        wk = self.walker
        x, xv, xt = wk.get_num(o, k)
        if x is None:
            return
        floor = self.ammo_floor.get(key, 0)
        if seed:
            sv = wk.get_num(o, seed)[0]
            if sv is not None:
                floor = max(floor, sv)
        floor = self.ammo_floor[key] = max(floor, x)
        if x < floor:
            wk.set_num(xv, xt, floor)

    def fill_vehicle(self, s):
        wk = self.walker
        belt, v, t = wk.get_num(s, "_mg_belt")
        if belt is not None:
            self.belt[s.obj] = max(self.belt.get(s.obj, 0), belt)
            if belt < self.belt[s.obj]:
                wk.set_num(v, t, self.belt[s.obj])
        ha = wk.obj_var(s, "hull_ammo")        # tanks, IFVs: shells, stowed rounds, ATGMs
        if ha:
            for k in ("shells", "stow", "tows"):
                self._top_to_max(ha, k)
        heli = wk.obj_var(s, "heli")           # helicopters: rockets, Hellfires (and cannon)
        if heli:
            self._top_pairs(heli)
            self._floor_up(heli, "_cannon_left", ("heli_cannon", s.obj), seed="cannon_burst")
        lau = wk.obj_var(s, "launcher")        # artillery: loaded rounds and the reserve to reload from
        if lau:
            kind = wk.get_num(s, "kind")[0]
            for k in ("rounds", "reserve_rounds"):
                self._floor_up(lau, k, ("launcher", kind, k))


# ============================================================================ window
def run_gui(core):
    import tkinter as tk
    from defilade_ui import TrainerWindow

    sys.setswitchinterval(0.001)          # the window gets its turn quickly while the core is reading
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
