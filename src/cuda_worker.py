import ctypes
import os
import secrets
import threading
import time

from ecdsa import SECP256k1
from ecdsa.ellipticcurve import INFINITY

from src.bitcoin_utils import (
    SECP256K1_ORDER,
    decode_address_hash160,
    private_key_to_addresses,
)
from src.state import save_found_key, save_state
from src.throttle import UTILIZATION_DEFAULT, clamp_utilization, idle_seconds

SAVE_INTERVAL_SEC = 5
NUM_GPU_THREADS = 8192
THREADS_PER_BLOCK = 256
# GPU time per slice. Pause and stop take effect within about one slice.
SLICE_NS = 100_000_000

_DLL_SEARCH = [
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "gpu", "dolladollabill_gpu.dll"),
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "dolladollabill_gpu.dll"),
]

G = SECP256k1.generator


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
            if not hasattr(lib, "gpu_pool_run_slice"):
                print(f"GPU: {path} is from an older build - rebuild it with gpu\\build.bat. GPU search disabled.")
                return None
            lib.gpu_pool_create.restype = ctypes.c_void_p
            lib.gpu_pool_create.argtypes = [ctypes.c_uint32]
            lib.gpu_pool_set_starts.restype = None
            lib.gpu_pool_set_starts.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint8), ctypes.c_uint32]
            lib.gpu_pool_set_step.restype = None
            lib.gpu_pool_set_step.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint8)]
            lib.gpu_pool_set_targets.restype = None
            lib.gpu_pool_set_targets.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint8), ctypes.c_uint32]
            lib.gpu_pool_run_slice.restype = ctypes.c_int
            lib.gpu_pool_run_slice.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
            lib.gpu_pool_stop.restype = None
            lib.gpu_pool_stop.argtypes = [ctypes.c_void_p]
            lib.gpu_pool_get_stats.restype = _PoolStats
            lib.gpu_pool_get_stats.argtypes = [ctypes.c_void_p]
            lib.gpu_pool_check_found.restype = _FoundResult
            lib.gpu_pool_check_found.argtypes = [ctypes.c_void_p]
            lib.gpu_pool_get_num_threads.restype = ctypes.c_uint32
            lib.gpu_pool_get_num_threads.argtypes = [ctypes.c_void_p]
            lib.gpu_pool_destroy.restype = None
            lib.gpu_pool_destroy.argtypes = [ctypes.c_void_p]
            return lib
    return None


_lib = _load_dll()


def is_available() -> bool:
    return _lib is not None


def _point_to_bytes_be(point) -> bytes:
    x = point.x()
    y = point.y()
    return x.to_bytes(32, "big") + y.to_bytes(32, "big")


def _precompute_starts(start_key: int, count: int) -> bytes:
    point = G * start_key
    parts = []
    for _ in range(count):
        parts.append(_point_to_bytes_be(point))
        point = point + G
    return b"".join(parts)


def _compute_step_point(grid_stride: int) -> bytes:
    point = G * grid_stride
    return _point_to_bytes_be(point)


class CudaWorkerPool:
    def __init__(self, state: dict, on_found, num_gpu_threads: int | None = None, auto_save: bool = True):
        self.state = state
        self.on_found = on_found
        self.auto_save = auto_save
        self._handle = None
        self._driver_thread = None
        self._monitor_thread = None
        self._alive = False
        self._grid_stride = num_gpu_threads or NUM_GPU_THREADS
        self._start_key_int = 0
        self._utilization = clamp_utilization(state.get("utilization_pct", UTILIZATION_DEFAULT))
        # _run_gate is cleared while paused. _wake ends the rest between slices early when the pool
        # stops or the utilization changes.
        self._run_gate = threading.Event()
        self._wake = threading.Event()

        self._prev_guesses = state.get("total_guesses", 0)
        self._prev_guess_ns = state.get("total_guess_time_ns", 0)
        self._prev_check_ns = state.get("total_check_time_ns", 0)

        self._h160_to_address = {}
        for addr in state.get("wallets", []):
            h160 = decode_address_hash160(addr)
            if h160:
                self._h160_to_address[h160] = addr

    def start(self):
        if self.state.get("current_key") is None:
            start = secrets.randbelow(SECP256K1_ORDER - 1) + 1
            self.state["start_key"] = hex(start)
            self.state["current_key"] = hex(start)
        self._start_key_int = int(self.state["current_key"], 16)

        self._handle = _lib.gpu_pool_create(self._grid_stride)

        print(f"GPU: Precomputing {self._grid_stride} starting points...")
        t0 = time.time()
        starts_bytes = _precompute_starts(self._start_key_int, self._grid_stride)
        starts_arr = (ctypes.c_uint8 * len(starts_bytes))(*starts_bytes)
        _lib.gpu_pool_set_starts(self._handle, starts_arr, self._grid_stride)
        t1 = time.time()
        print(f"GPU: Starting points computed in {t1 - t0:.1f}s")

        step_bytes = _compute_step_point(self._grid_stride)
        step_arr = (ctypes.c_uint8 * 64)(*step_bytes)
        _lib.gpu_pool_set_step(self._handle, step_arr)

        all_targets = set()
        for addr in self.state.get("wallets", []):
            h160 = decode_address_hash160(addr)
            if h160:
                all_targets.add(h160)
        if all_targets:
            flat = b"".join(all_targets)
            targets_arr = (ctypes.c_uint8 * len(flat))(*flat)
            _lib.gpu_pool_set_targets(self._handle, targets_arr, len(all_targets))

        self._alive = True
        self._run_gate.set()
        self.state["status"] = "running"
        if self.auto_save:
            save_state(self.state)

        self._driver_thread = threading.Thread(target=self._drive, daemon=True)
        self._driver_thread.start()
        self._monitor_thread = threading.Thread(target=self._monitor, daemon=True)
        self._monitor_thread.start()
        print(f"GPU: Search running with {self._grid_stride} threads")

    def _drive(self):
        """Runs the search in slices, resting between them so the GPU is busy for the utilization share of the time."""
        while self._alive:
            self._run_gate.wait()
            if not self._alive:
                break
            t0 = time.perf_counter()
            err = _lib.gpu_pool_run_slice(self._handle, SLICE_NS)
            if err != 0:
                print(f"GPU: CUDA error {err} during search - GPU search stopped")
                break
            busy = time.perf_counter() - t0
            self._wake.clear()  # cleared before reading the utilization, so a change is never missed
            idle = idle_seconds(busy, self._utilization)
            if idle > 0:
                self._wake.wait(idle)

    def _monitor(self):
        while self._alive:
            if self._handle:
                result = _lib.gpu_pool_check_found(self._handle)
                if result.found:
                    tid_bytes = bytes(result.private_key[:4])
                    step_bytes = bytes(result.private_key[4:12])
                    found_tid = int.from_bytes(tid_bytes, "little")
                    found_step = int.from_bytes(step_bytes, "little")
                    private_key_int = self._start_key_int + found_tid + found_step * self._grid_stride
                    private_key_int %= SECP256K1_ORDER
                    key_bytes = private_key_int.to_bytes(32, "big")
                    hash_bytes = bytes(result.matched_hash)
                    self._handle_found(key_bytes, hash_bytes)

                stats = _lib.gpu_pool_get_stats(self._handle)
                self.state["total_guesses"] = self._prev_guesses + stats.total_guesses
                self.state["total_guess_time_ns"] = self._prev_guess_ns + stats.total_guess_ns
                self.state["total_check_time_ns"] = self._prev_check_ns + stats.total_check_ns
                start_int = int(self.state.get("start_key", "0x1"), 16)
                self.state["current_key"] = hex(start_int + self.state["total_guesses"])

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
        self._run_gate.clear()
        self.state["status"] = "paused"
        if self.auto_save:
            save_state(self.state)

    def resume(self):
        self.state["status"] = "running"
        self._run_gate.set()
        if self.auto_save:
            save_state(self.state)

    def set_utilization(self, pct: int):
        self._utilization = clamp_utilization(pct)
        self._wake.set()

    def stop(self):
        self._alive = False
        self._run_gate.set()
        self._wake.set()
        if self._handle:
            _lib.gpu_pool_stop(self._handle)  # ends the slice in progress, if any
        driver_stuck = False
        if self._driver_thread:
            self._driver_thread.join(timeout=10)
            driver_stuck = self._driver_thread.is_alive()
            self._driver_thread = None
        if self._monitor_thread:
            self._monitor_thread.join(timeout=10)
            self._monitor_thread = None
        # Never free the pool while the driver may still be inside a CUDA call on it.
        if self._handle and not driver_stuck:
            _lib.gpu_pool_destroy(self._handle)
            self._handle = None
        if self.auto_save:
            save_state(self.state)

    @property
    def is_running(self):
        return self._alive and self._handle is not None

    @property
    def is_paused(self):
        return self._alive and self.state.get("status") == "paused"
