import hashlib
import multiprocessing
import os
import secrets
import threading
import time

from ecdsa import SECP256k1, SigningKey

from src.bitcoin_utils import (
    SECP256K1_ORDER,
    categorize_targets,
    decode_address_hash160,
    private_key_to_addresses,
)
from src.state import save_found_key, save_state
from src.throttle import (
    THROTTLE_WINDOW_SEC,
    UTILIZATION_DEFAULT,
    clamp_utilization,
    throttle_sleep,
)

FLUSH_INTERVAL = 500
SAVE_INTERVAL_SEC = 1


def _hash160(data: bytes) -> bytes:
    return hashlib.new("ripemd160", hashlib.sha256(data).digest()).digest()


def _worker_fn(
    worker_id,
    num_workers,
    start_key,
    compressed_targets,
    uncompressed_targets,
    script_targets,
    stop_event,
    pause_event,
    found_queue,
    shared_count,
    shared_guess_ns,
    shared_check_ns,
    utilization,
):
    current = start_key + worker_id
    local_count = 0
    local_guess_ns = 0
    local_check_ns = 0
    window_start = time.perf_counter()

    has_uncompressed = bool(uncompressed_targets)
    has_script = bool(script_targets)

    while not stop_event.is_set():
        if not pause_event.is_set():
            pause_event.wait(timeout=0.5)
            if stop_event.is_set():
                break
            if not pause_event.is_set():
                continue
            window_start = time.perf_counter()  # time spent paused is not work

        t0 = time.perf_counter_ns()
        try:
            sk = SigningKey.from_secret_exponent(current, curve=SECP256k1)
            vk = sk.get_verifying_key()
            x = vk.pubkey.point.x()
            y = vk.pubkey.point.y()
            x_bytes = x.to_bytes(32, "big")
            compressed = (b"\x02" if y % 2 == 0 else b"\x03") + x_bytes
            h160_c = _hash160(compressed)
        except Exception:
            current += num_workers
            if current >= SECP256K1_ORDER:
                current = (current % SECP256K1_ORDER) or 1
            continue
        t1 = time.perf_counter_ns()

        t2 = time.perf_counter_ns()
        found_h160 = None

        if h160_c in compressed_targets:
            found_h160 = h160_c

        if found_h160 is None and has_uncompressed:
            uncompressed = b"\x04" + x_bytes + y.to_bytes(32, "big")
            h160_u = _hash160(uncompressed)
            if h160_u in uncompressed_targets:
                found_h160 = h160_u

        if found_h160 is None and has_script:
            script_hash = _hash160(b"\x00\x14" + h160_c)
            if script_hash in script_targets:
                found_h160 = script_hash

        t3 = time.perf_counter_ns()

        if found_h160 is not None:
            found_queue.put((current, found_h160))

        local_count += 1
        local_guess_ns += t1 - t0
        local_check_ns += t3 - t2

        current += num_workers
        if current >= SECP256K1_ORDER:
            current = (current % SECP256K1_ORDER) or 1

        if local_count >= FLUSH_INTERVAL:
            with shared_count.get_lock():
                shared_count.value += local_count
            with shared_guess_ns.get_lock():
                shared_guess_ns.value += local_guess_ns
            with shared_check_ns.get_lock():
                shared_check_ns.value += local_check_ns
            local_count = 0
            local_guess_ns = 0
            local_check_ns = 0

        now = time.perf_counter()
        if now - window_start >= THROTTLE_WINDOW_SEC:
            throttle_sleep(now - window_start, utilization.value, stop_event.is_set)
            window_start = time.perf_counter()

    if local_count > 0:
        with shared_count.get_lock():
            shared_count.value += local_count
        with shared_guess_ns.get_lock():
            shared_guess_ns.value += local_guess_ns
        with shared_check_ns.get_lock():
            shared_check_ns.value += local_check_ns


class WorkerPool:
    def __init__(self, state: dict, on_found):
        self.state = state
        self.on_found = on_found
        self.num_workers = state.get("num_cores", max(1, (os.cpu_count() or 2) - 1)) or 1

        self._prev_guesses = state.get("total_guesses", 0)
        self._prev_guess_ns = state.get("total_guess_time_ns", 0)
        self._prev_check_ns = state.get("total_check_time_ns", 0)
        self._prev_runtime_sec = state.get("total_runtime_sec", 0.0)
        self._run_start_time = None
        self._session_paused_at = None

        self.shared_count = multiprocessing.Value("Q", 0)
        self.shared_guess_ns = multiprocessing.Value("Q", 0)
        self.shared_check_ns = multiprocessing.Value("Q", 0)
        self.stop_event = multiprocessing.Event()
        self.pause_event = multiprocessing.Event()
        self.pause_event.set()
        self.found_queue = multiprocessing.Queue()
        # Read by every worker process; a plain int, so reads and writes need no lock.
        self.utilization = multiprocessing.Value(
            "i", clamp_utilization(state.get("utilization_pct", UTILIZATION_DEFAULT)), lock=False)

        self._h160_to_address = {}
        for addr in state.get("wallets", []):
            h160 = decode_address_hash160(addr)
            if h160:
                self._h160_to_address[h160] = addr

        self.processes = []
        self._monitor_thread = None
        self._alive = False

    def start(self):
        compressed, uncompressed, script = categorize_targets(self.state.get("wallets", []))

        if self.state.get("current_key") is None:
            start = secrets.randbelow(SECP256K1_ORDER - 1) + 1
            self.state["start_key"] = hex(start)
            self.state["current_key"] = hex(start)
        start = int(self.state["current_key"], 16)

        self.state["status"] = "running"
        save_state(self.state)
        self._alive = True
        self._run_start_time = time.monotonic()
        self._session_paused_at = None

        for i in range(self.num_workers):
            p = multiprocessing.Process(
                target=_worker_fn,
                args=(
                    i,
                    self.num_workers,
                    start,
                    compressed,
                    uncompressed,
                    script,
                    self.stop_event,
                    self.pause_event,
                    self.found_queue,
                    self.shared_count,
                    self.shared_guess_ns,
                    self.shared_check_ns,
                    self.utilization,
                ),
                daemon=True,
            )
            self.processes.append(p)
            p.start()

        self._monitor_thread = threading.Thread(target=self._monitor, daemon=True)
        self._monitor_thread.start()

    def _monitor(self):
        while self._alive and not self.stop_event.is_set():
            try:
                while not self.found_queue.empty():
                    key_int, h160 = self.found_queue.get_nowait()
                    self._handle_found(key_int, h160)
            except Exception:
                pass
            self._sync_state()
            save_state(self.state)
            time.sleep(SAVE_INTERVAL_SEC)
        self._sync_state()
        save_state(self.state)

    def _elapsed_running_sec(self) -> float:
        if self._run_start_time is None:
            return 0.0
        if self._session_paused_at is not None:
            return self._session_paused_at - self._run_start_time
        return time.monotonic() - self._run_start_time

    def _sync_state(self):
        self.state["total_guesses"] = self._prev_guesses + self.shared_count.value
        self.state["total_guess_time_ns"] = self._prev_guess_ns + self.shared_guess_ns.value
        self.state["total_check_time_ns"] = self._prev_check_ns + self.shared_check_ns.value
        self.state["total_runtime_sec"] = self._prev_runtime_sec + self._elapsed_running_sec()
        start_int = int(self.state.get("start_key", "0x1"), 16)
        self.state["current_key"] = hex(start_int + self.shared_count.value)

    def _handle_found(self, key_int, h160):
        address = self._h160_to_address.get(h160, "unknown")
        pk_hex = hex(key_int)
        self.state.setdefault("found_keys", {})[address] = pk_hex

        all_addrs = private_key_to_addresses(key_int)
        save_found_key(address, pk_hex, all_addrs)
        save_state(self.state)
        self.on_found(address, pk_hex)

    def pause(self):
        self.pause_event.clear()
        if self._run_start_time is not None and self._session_paused_at is None:
            self._session_paused_at = time.monotonic()
        self._sync_state()
        self.state["status"] = "paused"
        save_state(self.state)

    def resume(self):
        if self._session_paused_at is not None:
            self._run_start_time += time.monotonic() - self._session_paused_at
            self._session_paused_at = None
        self.pause_event.set()
        self.state["status"] = "running"
        save_state(self.state)

    def set_utilization(self, pct: int):
        self.utilization.value = clamp_utilization(pct)

    def stop(self):
        self._alive = False
        self.stop_event.set()
        self.pause_event.set()
        for p in self.processes:
            p.join(timeout=5)
            if p.is_alive():
                p.terminate()
        self._sync_state()
        save_state(self.state)

    @property
    def is_running(self):
        return self._alive and any(p.is_alive() for p in self.processes)

    @property
    def is_paused(self):
        return self._alive and not self.pause_event.is_set()
