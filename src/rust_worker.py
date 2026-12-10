import ctypes
import os
import secrets
import threading
import time

from src.bitcoin_utils import (
    SECP256K1_ORDER,
    categorize_targets,
    decode_address_hash160,
    private_key_to_addresses,
)
from src.state import save_found_key, save_state
from src.throttle import UTILIZATION_DEFAULT, clamp_utilization

SAVE_INTERVAL_SEC = 1

_DLL_SEARCH = [
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "core", "target", "release", "dolladollabill_core.dll"),
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "dolladollabill_core.dll"),
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "dolladollabill_core.dll"),
]


class _PoolConfig(ctypes.Structure):
    _fields_ = [
        ("compressed_targets", ctypes.POINTER(ctypes.c_uint8)),
        ("compressed_count", ctypes.c_uint32),
        ("uncompressed_targets", ctypes.POINTER(ctypes.c_uint8)),
        ("uncompressed_count", ctypes.c_uint32),
        ("script_targets", ctypes.POINTER(ctypes.c_uint8)),
        ("script_count", ctypes.c_uint32),
        ("start_key", ctypes.POINTER(ctypes.c_uint8)),
        ("num_threads", ctypes.c_uint32),
        ("utilization_pct", ctypes.c_uint32),
    ]


class _PoolStats(ctypes.Structure):
    _fields_ = [
        ("total_guesses", ctypes.c_uint64),
        ("total_guess_ns", ctypes.c_uint64),
        ("total_check_ns", ctypes.c_uint64),
    ]


class _FoundResult(ctypes.Structure):
    _fields_ = [
        ("found", ctypes.c_uint8),
        ("private_key", ctypes.c_uint8 * 32),
        ("matched_hash", ctypes.c_uint8 * 20),
    ]


def _load_dll():
    for path in _DLL_SEARCH:
        if os.path.exists(path):
            lib = ctypes.CDLL(path)
            if not hasattr(lib, "pool_set_utilization"):
                print(f"Rust core: {path} is from an older build - rebuild it with build.bat. CPU search disabled.")
                return None
            lib.pool_create.restype = ctypes.c_void_p
            lib.pool_create.argtypes = [ctypes.POINTER(_PoolConfig)]
            lib.pool_pause.restype = None
            lib.pool_pause.argtypes = [ctypes.c_void_p]
            lib.pool_resume.restype = None
            lib.pool_resume.argtypes = [ctypes.c_void_p]
            lib.pool_set_utilization.restype = None
            lib.pool_set_utilization.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
            lib.pool_stop.restype = None
            lib.pool_stop.argtypes = [ctypes.c_void_p]
            lib.pool_get_stats.restype = _PoolStats
            lib.pool_get_stats.argtypes = [ctypes.c_void_p]
            lib.pool_check_found.restype = _FoundResult
            lib.pool_check_found.argtypes = [ctypes.c_void_p]
            lib.pool_destroy.restype = None
            lib.pool_destroy.argtypes = [ctypes.c_void_p]
            return lib
    return None


_lib = _load_dll()


def is_available() -> bool:
    return _lib is not None


def _targets_to_array(target_set: set[bytes]):
    if not target_set:
        return None, 0
    flat = b"".join(target_set)
    arr = (ctypes.c_uint8 * len(flat))(*flat)
    return arr, len(target_set)


class RustWorkerPool:
    def __init__(self, state: dict, on_found, num_cores: int | None = None, auto_save: bool = True):
        self.state = state
        self.on_found = on_found
        self.auto_save = auto_save
        self.num_cores = num_cores or state.get("num_cores", max(1, (os.cpu_count() or 2) - 1))
        self._utilization = clamp_utilization(state.get("utilization_pct", UTILIZATION_DEFAULT))
        self._handle = None
        self._lock = threading.Lock()  # tray callbacks and stop() can reach the handle from different threads
        self._monitor_thread = None
        self._alive = False

        self._prev_guesses = state.get("total_guesses", 0)
        self._prev_guess_ns = state.get("total_guess_time_ns", 0)
        self._prev_check_ns = state.get("total_check_time_ns", 0)

        self._h160_to_address = {}
        for addr in state.get("wallets", []):
            h160 = decode_address_hash160(addr)
            if h160:
                self._h160_to_address[h160] = addr

    def start(self):
        compressed, uncompressed, script = categorize_targets(self.state.get("wallets", []))
        c_arr, c_count = _targets_to_array(compressed)
        u_arr, u_count = _targets_to_array(uncompressed)
        s_arr, s_count = _targets_to_array(script)

        if self.state.get("current_key") is None:
            start = secrets.randbelow(SECP256K1_ORDER - 1) + 1
            self.state["start_key"] = hex(start)
            self.state["current_key"] = hex(start)
        start_int = int(self.state["current_key"], 16)
        start_bytes = start_int.to_bytes(32, "big")
        start_arr = (ctypes.c_uint8 * 32)(*start_bytes)

        config = _PoolConfig(
            compressed_targets=c_arr,
            compressed_count=c_count,
            uncompressed_targets=u_arr,
            uncompressed_count=u_count,
            script_targets=s_arr,
            script_count=s_count,
            start_key=start_arr,
            num_threads=self.num_cores,
            utilization_pct=self._utilization,
        )

        self._handle = _lib.pool_create(ctypes.byref(config))
        self._alive = True
        self.state["status"] = "running"
        if self.auto_save:
            save_state(self.state)

        self._monitor_thread = threading.Thread(target=self._monitor, daemon=True)
        self._monitor_thread.start()

    def _monitor(self):
        while self._alive:
            if self._handle:
                result = _lib.pool_check_found(self._handle)
                if result.found:
                    key_bytes = bytes(result.private_key)
                    hash_bytes = bytes(result.matched_hash)
                    self._handle_found(key_bytes, hash_bytes)

                stats = _lib.pool_get_stats(self._handle)
                self.state["total_guesses"] = self._prev_guesses + stats.total_guesses
                self.state["total_guess_time_ns"] = self._prev_guess_ns + stats.total_guess_ns
                self.state["total_check_time_ns"] = self._prev_check_ns + stats.total_check_ns
                start_int = int(self.state.get("start_key", "0x1"), 16)
                self.state["current_key"] = hex(start_int + stats.total_guesses)

            if self.auto_save:
                save_state(self.state)
            time.sleep(SAVE_INTERVAL_SEC)

    def _handle_found(self, key_bytes: bytes, h160: bytes):
        address = self._h160_to_address.get(h160, "unknown")
        key_int = int.from_bytes(key_bytes, "big")
        pk_hex = hex(key_int)
        self.state.setdefault("found_keys", {})[address] = pk_hex
        all_addrs = private_key_to_addresses(key_int)
        save_found_key(address, pk_hex, all_addrs)
        if self.auto_save:
            save_state(self.state)
        self.on_found(address, pk_hex)

    def pause(self):
        with self._lock:
            if self._handle:
                _lib.pool_pause(self._handle)
        self.state["status"] = "paused"
        if self.auto_save:
            save_state(self.state)

    def resume(self):
        with self._lock:
            if self._handle:
                _lib.pool_resume(self._handle)
        self.state["status"] = "running"
        if self.auto_save:
            save_state(self.state)

    def set_utilization(self, pct: int):
        self._utilization = clamp_utilization(pct)
        with self._lock:
            if self._handle:
                _lib.pool_set_utilization(self._handle, self._utilization)

    def stop(self):
        self._alive = False
        if self._monitor_thread:
            self._monitor_thread.join(timeout=10)
            self._monitor_thread = None
        with self._lock:
            if self._handle:
                stats = _lib.pool_get_stats(self._handle)
                self.state["total_guesses"] = self._prev_guesses + stats.total_guesses
                self.state["total_guess_time_ns"] = self._prev_guess_ns + stats.total_guess_ns
                self.state["total_check_time_ns"] = self._prev_check_ns + stats.total_check_ns
                start_int = int(self.state.get("start_key", "0x1"), 16)
                self.state["current_key"] = hex(start_int + stats.total_guesses)
                _lib.pool_stop(self._handle)
                _lib.pool_destroy(self._handle)
                self._handle = None
        if self.auto_save:
            save_state(self.state)

    @property
    def is_running(self):
        return self._alive and self._handle is not None

    @property
    def is_paused(self):
        return self._alive and self.state.get("status") == "paused"
