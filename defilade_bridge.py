"""Calls the game's own functions inside the local match server, on its main thread.

Godot runs every script method through ScriptInstance::callp, a virtual function. The bridge copies
the vtable of one script instance (the game.gd node), points that copy's callp at a small
dispatcher and gives the copy to that one instance. Each frame the engine calls the node's
_on_iter_process (also while the battle is paused); the dispatcher first runs whatever the trainer
has queued and then continues into the original function. No game code is patched, no thread is
created, and calls are made exactly where a script of the game's own would make them. detach() puts
the original vtable back.

Layout of the 64 KB block allocated in the target:
  0x000 magic   0x010 original callp   0x018/0x020 trigger names   0x028 state   0x02C count
  0x030 frame counter   0x038 original vtable   0x100 dispatcher   0x400 vtable copy
  0x800 call records (0x50 each)   0x2000 arguments
"""
import ctypes
import struct
import threading
import time

MAGIC = b"DFTRAIN2"
SIZE = 0x10000
CODE, VTABLE, RECORDS, ARGS = 0x100, 0x400, 0x800, 0x2000
RECORD = 0x50
MAX_CALLS = (ARGS - RECORDS) // RECORD
SLOTS = 48                    # vtable entries copied; ScriptInstance has 26
SI_CALLP = 12                 # ScriptInstance::callp
IDLE, QUEUED, DONE, RUNNING = range(4)

# lea r10,[block]; if *name is a trigger: ++frames; if state == QUEUED: run each record through
# Object::callp (virtual slot 14) after checking its ObjectID; state = DONE; jmp original callp
STUB = bytes.fromhex(
    "4c8d15f9feffff498b00493b4218740a493b4220740441ff621049ff4230b80100000041bb03000000f0450fb15a28"
    "75e553565741544883ec5848894c243048895424384c894424404c894c24484c89d3488db3000800008b7b2c85ff74"
    "40488b16488b4608483942507524488d4e284c8d46104c8b4e188b462089442420488d46404889442428488b02ff50"
    "70eb07c74640640000004883c650ffcfebbcc74328020000004989da488b4c2430488b5424384c8b4424404c8b4c24"
    "484883c458415c5f5e5b41ff6210")

ERRORS = {1: "no such function", 2: "wrong argument type", 3: "too many arguments",
          4: "too few arguments", 5: "object is gone", 6: "method is not const", 100: "object is gone"}


class BridgeError(RuntimeError):
    pass


class Obj:
    """An Object argument: pointer plus the ObjectID that proves it is still the same object."""
    __slots__ = ("ptr", "oid")

    def __init__(self, ptr, oid):
        self.ptr, self.oid = ptr, oid


class Vec3(tuple):
    """A Vector3 argument."""
    def __new__(cls, x, y, z):
        return super().__new__(cls, (float(x), float(y), float(z)))


class Vec2i(tuple):
    def __new__(cls, x, y):
        return super().__new__(cls, (int(x), int(y)))


class Vec2(tuple):
    """A Vector2 argument."""
    def __new__(cls, x, y):
        return super().__new__(cls, (float(x), float(y)))


class Color(tuple):
    """A Color argument: red, green, blue, alpha from 0 to 1."""
    def __new__(cls, r, g, b, a=1.0):
        return super().__new__(cls, (float(r), float(g), float(b), float(a)))


class Raw(bytes):
    """A value the game returned, handed back to it untouched: arrays, dictionaries, callables.
    The bridge never frees what a call returned, so the value is still alive."""


INF3 = Vec3(float("inf"), float("inf"), float("inf"))


class Bridge:
    """One per attached process. All public methods may be called from the trainer thread only."""

    def __init__(self, walker, k32):
        self.w, self.p, self.k32 = walker, walker.p, k32
        self.block = 0
        self.si = 0
        self.call_name = 0
        self.names = {}          # script -> {function name: StringName pointer}
        self.kept = {}           # string data -> its address in the game
        self.room = (0, 0)       # address and size of what is left for more strings
        self.lock = threading.Lock()
        k32.VirtualAllocEx.restype = ctypes.c_void_p
        k32.VirtualAllocEx.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
                                       ctypes.c_ulong, ctypes.c_ulong]

    # ---- names
    def functions(self, scr):
        """{name: StringName pointer} of every function in a GDScript."""
        sig = self.p.q(scr + 0xF8)          # the script's path: differs once it has been reloaded
        if scr not in self.names or self.names[scr][0] != sig:
            self.names[scr] = sig, {name: key for name, key, _ in self.w.functions(scr)}
        return self.names[scr][1]

    def _find_call_name(self, scr):
        """StringName "call", taken from the name table of any compiled function that uses it."""
        p = self.p
        for _, _, fn in self.w.functions(scr):
            table = p.q(fn + 0x1F0)
            n = p.q(table - 0x10) if table and table > 0x10000 else None
            if not n or n > 4000:
                continue
            raw = p.read(table, n * 8)
            for ptr in struct.unpack(f"<{n}Q", raw) if raw else ():
                if self.w.sname(ptr) == "call":
                    return ptr
        return 0

    # ---- attach / detach
    def attach(self, game):
        """Give the game node the patched vtable copy. Safe to repeat; reuses an earlier block."""
        p = self.p
        self.names.clear()
        si = p.q(game.obj + 0x60)
        vt = p.q(si)
        if not vt:
            raise BridgeError("the game node has no script instance")
        head = p.read(vt - VTABLE, 8)
        if head == MAGIC:                       # left by an earlier run of the trainer
            self.block, self.si = vt - VTABLE, si
        else:
            names = self.functions(game.scr)
            first = names.get("_on_iter_process") or names.get("_process", 0)
            triggers = [first, names.get("_process", 0)]
            table = p.read(vt - 0x10, 0x10 + SLOTS * 8)
            if not all(triggers) or not table:
                raise BridgeError("this build's game.gd has no _process to ride on")
            block = self.block or self.k32.VirtualAllocEx(p.h, None, SIZE, 0x3000, 0x40)
            if not block:
                raise BridgeError("couldn't allocate memory in the game")
            original = struct.unpack_from("<Q", table, 0x10 + SI_CALLP * 8)[0]
            copy = bytearray(table)
            struct.pack_into("<Q", copy, 0x10 + SI_CALLP * 8, block + CODE)
            ok = p.write(block, MAGIC + bytes(8) + struct.pack("<3QIIQQ", original, *triggers,
                                                               IDLE, 0, 0, vt))
            ok = ok and p.write(block + CODE, STUB) and p.write(block + VTABLE - 0x10, bytes(copy))
            if not ok or p.read(block + CODE, len(STUB)) != STUB:
                raise BridgeError("couldn't write the dispatcher")
            self.block, self.si = block, si
            if not p.write(si, struct.pack("<Q", block + VTABLE)):   # the single switch-over
                raise BridgeError("couldn't install the dispatcher")
        if not self.call_name:
            self.call_name = self._find_call_name(game.scr)

    def detach(self):
        if self.block and self.si and self.p.q(self.si) == self.block + VTABLE:
            original = self.p.q(self.block + 0x38)
            if original:
                self.p.write(self.si, struct.pack("<Q", original))
        self.si = 0

    @property
    def ready(self):
        return bool(self.si) and self.p.q(self.si) == self.block + VTABLE

    def frames(self):
        return self.p.q(self.block + 0x30) if self.block else None

    # ---- marshalling
    def _variant(self, value, heap):
        """24 bytes of a Variant."""
        if value is None:
            return bytes(24)
        if isinstance(value, bool):
            return struct.pack("<QQQ", 1, int(value), 0)
        if isinstance(value, int):
            return struct.pack("<QqQ", 2, value, 0)
        if isinstance(value, float):
            return struct.pack("<QdQ", 3, value, 0)
        if isinstance(value, Vec3):
            return struct.pack("<Q3fI", 9, *value, 0)
        if isinstance(value, Vec2i):
            return struct.pack("<Q2iQ", 6, *value, 0)
        if isinstance(value, Vec2):
            return struct.pack("<Q2fQ", 5, *value, 0)
        if isinstance(value, Color):
            return struct.pack("<Q4f", 20, *value)
        if isinstance(value, Raw):
            return bytes(value).ljust(24, b"\0")[:24]
        if hasattr(value, "oid"):
            return struct.pack("<QQQ", 24, value.oid, value.ptr)
        if isinstance(value, str):
            text = value.encode("utf-32-le") + bytes(4)
            n = len(text) // 4
            # A large reference count: the game may copy and drop the string, never free it.
            return struct.pack("<QQQ", 4, self._keep(struct.pack("<4Q", 1 << 20, n, n, 0) + text) + 0x20, 0)
        raise TypeError(f"can't pass {type(value).__name__} to the game")

    def _keep(self, raw):
        """Address of a string in the game that is never overwritten. The game keeps strings it is
        given (as a dictionary key, say), so they can't live in the arguments, which every batch reuses."""
        if raw not in self.kept:
            size = -(-len(raw) // 16) * 16
            if size > self.room[1]:
                block = self.k32.VirtualAllocEx(self.p.h, None, max(SIZE, size), 0x3000, 0x04)
                if not block:
                    raise BridgeError("couldn't allocate memory in the game")
                self.room = (block, max(SIZE, size))
            at, left = self.room
            if not self.p.write(at, raw):
                raise BridgeError("couldn't write to the game")
            self.kept[raw], self.room = at, (at + size, left - size)
        return self.kept[raw]

    def _record(self, target, method, args, heap):
        key = self.functions(target.scr).get(method) if getattr(target, "scr", 0) else None
        if key is None:            # an engine method: Object.call(name, ...) looks it up by text
            if not self.call_name:
                raise BridgeError("engine calls aren't available in this build")
            key, args = self.call_name, (method, *args)
        oid = target.oid if hasattr(target, "oid") else self.p.q(target.obj + 0x50)
        ptr = target.ptr if hasattr(target, "ptr") else target.obj
        if not oid:
            raise BridgeError("object is gone")
        variants = [self._variant(a, heap) for a in args]
        base = heap.add(b"".join(variants), 8) if variants else 0
        table = heap.add(struct.pack(f"<{len(args)}Q", *(base + 24 * i for i in range(len(args)))),
                         8) if variants else 0
        return struct.pack("<4QI", ptr, oid, key, table, len(args)).ljust(RECORD, b"\0")

    # ---- calls
    def batch(self, calls, timeout=2.0, raw=False):
        """Run [(target, method, *args), ...] in one frame. Returns [(value, error or None), ...];
        with raw=True the value is the returned Variant itself, to pass to a later call."""
        out = []
        for i in range(0, len(calls), MAX_CALLS):
            out += self._batch(calls[i:i + MAX_CALLS], timeout, raw)
        return out

    def _batch(self, calls, timeout, as_raw=False):
        p = self.p
        with self.lock:
            if not self.ready:
                raise BridgeError("not connected to the match")
            state = p.i32(self.block + 0x28)
            if state in (QUEUED, RUNNING):
                raise BridgeError("the game is busy")
            heap = _Heap(self.block + ARGS, SIZE - ARGS)
            records = b"".join(self._record(c[0], c[1], c[2:], heap) for c in calls)
            p.write(self.block + ARGS, bytes(heap.data))
            p.write(self.block + RECORDS, records)
            p.write(self.block + 0x2C, struct.pack("<I", len(calls)))
            p.write(self.block + 0x28, struct.pack("<I", QUEUED))
            end = time.monotonic() + timeout
            while p.i32(self.block + 0x28) != DONE:
                if time.monotonic() > end:
                    # take it back unless the game has just started on it
                    if p.i32(self.block + 0x28) == QUEUED:
                        p.write(self.block + 0x28, struct.pack("<I", IDLE))
                        raise BridgeError("the game isn't running frames right now")
                    if not p.alive() or time.monotonic() > end + 10:
                        raise BridgeError("the game stopped responding")
                time.sleep(0.002)
            raw = p.read(self.block + RECORDS, RECORD * len(calls))
            p.write(self.block + 0x28, struct.pack("<I", IDLE))
        out = []
        for i in range(len(calls)):
            rec = raw[i * RECORD:(i + 1) * RECORD]
            err = struct.unpack_from("<i", rec, 0x40)[0]
            value = Raw(rec[0x28:0x40]) if as_raw else self.w.decode(rec[0x28:0x40])
            out.append((value, ERRORS.get(err, f"error {err}") if err else None))
        return out

    def call(self, target, method, *args, timeout=2.0, raw=False):
        value, error = self.batch([(target, method, *args)], timeout, raw)[0]
        if error:
            raise BridgeError(f"{method}: {error}")
        return value


class _Heap:
    def __init__(self, base, size):
        self.base, self.size, self.data = base, size, bytearray()

    def add(self, raw, align):
        self.data += bytes(-len(self.data) % align)
        at = self.base + len(self.data)
        self.data += raw
        if len(self.data) > self.size:
            raise BridgeError("too many arguments in one batch")
        return at
