import os
import threading
import time

from src.state import save_state

SAVE_INTERVAL_SEC = 5


class CombinedPool:
    """Runs CPU (Rust) and GPU (CUDA) pools simultaneously, each from an independent random starting point."""

    def __init__(self, state: dict, on_found, num_cpu_cores: int = 0, num_gpu_threads: int = 0):
        self.state = state
        self.on_found = on_found
        self._pools = []
        self._monitor_thread = None
        self._alive = False
        self._run_start_time = None

        self._prev_total_guesses = state.get("total_guesses", 0)
        self._prev_total_guess_ns = state.get("total_guess_time_ns", 0)
        self._prev_total_check_ns = state.get("total_check_time_ns", 0)
        self._prev_runtime_sec = state.get("total_runtime_sec", 0.0)
        self._session_paused_at = None

        if num_cpu_cores > 0:
            try:
                from src.rust_worker import RustWorkerPool, is_available as rust_ok
                if rust_ok():
                    cpu_state = self._make_sub_state(state, "cpu")
                    pool = RustWorkerPool(cpu_state, on_found, num_cores=num_cpu_cores, auto_save=False)
                    self._pools.append(("CPU", pool, cpu_state))
            except ImportError:
                pass

        if num_gpu_threads > 0:
            try:
                from src.cuda_worker import CudaWorkerPool, is_available as cuda_ok
                if cuda_ok():
                    gpu_state = self._make_sub_state(state, "gpu")
                    pool = CudaWorkerPool(gpu_state, on_found, num_gpu_threads=num_gpu_threads, auto_save=False)
                    self._pools.append(("GPU", pool, gpu_state))
            except ImportError:
                pass

    @staticmethod
    def _make_sub_state(state: dict, prefix: str) -> dict:
        sub = dict(state)
        saved_key = state.get(f"{prefix}_current_key")
        if saved_key:
            sub["current_key"] = saved_key
            sub["start_key"] = saved_key
        else:
            sub["current_key"] = None
            sub["start_key"] = None
        sub["total_guesses"] = 0
        sub["total_guess_time_ns"] = 0
        sub["total_check_time_ns"] = 0
        return sub

    def start(self):
        for name, pool, sub_state in self._pools:
            pool.start()
            print(f"  {name}: started from {sub_state.get('start_key', '?')}")
        self._alive = True
        self._run_start_time = time.monotonic()
        self._session_paused_at = None
        self.state["status"] = "running"
        self._monitor_thread = threading.Thread(target=self._monitor, daemon=True)
        self._monitor_thread.start()

    def _elapsed_running_sec(self) -> float:
        if self._run_start_time is None:
            return 0.0
        if self._session_paused_at is not None:
            return self._session_paused_at - self._run_start_time
        return time.monotonic() - self._run_start_time

    def _monitor(self):
        while self._alive:
            self._aggregate_stats()
            self.state["total_runtime_sec"] = self._prev_runtime_sec + self._elapsed_running_sec()
            save_state(self.state)
            time.sleep(SAVE_INTERVAL_SEC)

    def pause(self):
        self._session_paused_at = time.monotonic()
        for _, pool, _ in self._pools:
            pool.pause()
        self.state["status"] = "paused"
        self.state["total_runtime_sec"] = self._prev_runtime_sec + self._elapsed_running_sec()
        save_state(self.state)

    def resume(self):
        if self._session_paused_at is not None:
            paused_duration = time.monotonic() - self._session_paused_at
            self._run_start_time += paused_duration
            self._session_paused_at = None
        for _, pool, _ in self._pools:
            pool.resume()
        self.state["status"] = "running"
        save_state(self.state)

    def set_utilization(self, pct: int):
        for _, pool, _ in self._pools:
            pool.set_utilization(pct)

    def _aggregate_stats(self):
        total_guesses = 0
        total_guess_ns = 0
        total_check_ns = 0
        for name, pool, sub_state in self._pools:
            total_guesses += sub_state.get("total_guesses", 0)
            total_guess_ns += sub_state.get("total_guess_time_ns", 0)
            total_check_ns += sub_state.get("total_check_time_ns", 0)
            self.state[f"{name.lower()}_current_key"] = sub_state.get("current_key")
            self.state[f"{name.lower()}_start_key"] = sub_state.get("start_key")
            self.state[f"{name.lower()}_total_guesses"] = sub_state.get("total_guesses", 0)
        self.state["total_guesses"] = self._prev_total_guesses + total_guesses
        self.state["total_guess_time_ns"] = self._prev_total_guess_ns + total_guess_ns
        self.state["total_check_time_ns"] = self._prev_total_check_ns + total_check_ns

    def stop(self):
        self._alive = False
        for _, pool, _ in self._pools:
            pool.stop()
        self._aggregate_stats()
        self.state["total_runtime_sec"] = self._prev_runtime_sec + self._elapsed_running_sec()
        save_state(self.state)

    @property
    def is_running(self):
        return self._alive and any(p.is_running for _, p, _ in self._pools)

    @property
    def is_paused(self):
        return self._alive and self.state.get("status") == "paused"

    @property
    def pool_names(self) -> list[str]:
        return [name for name, _, _ in self._pools]


def calibrate_cpu(wallets: list[str], max_cores: int | None = None, duration_sec: float = 3.0) -> int:
    """Run a brief benchmark at different core counts and return the best one."""
    try:
        from src.rust_worker import RustWorkerPool, _lib as rust_lib, is_available as rust_ok
        if not rust_ok() or rust_lib is None:
            return max(1, (os.cpu_count() or 2) - 1)
    except ImportError:
        return max(1, (os.cpu_count() or 2) - 1)

    if max_cores is None:
        max_cores = os.cpu_count() or 1

    candidates = sorted(set([1, max(1, max_cores // 2), max_cores]))
    best_cores = candidates[0]
    best_rate = 0.0

    print(f"Calibrating CPU ({duration_sec:.0f}s per test, {len(candidates)} configs)...")

    for n in candidates:
        state = {
            "wallets": wallets,
            "current_key": None,
            "total_guesses": 0,
            "total_guess_time_ns": 0,
            "total_check_time_ns": 0,
            "status": "idle",
        }
        pool = RustWorkerPool(state, lambda a, k: None, num_cores=n, auto_save=False)
        pool.start()
        time.sleep(duration_sec)
        guesses = 0
        if pool._handle:
            stats = rust_lib.pool_get_stats(pool._handle)
            guesses = stats.total_guesses
        pool.stop()
        rate = guesses / duration_sec
        print(f"  {n} cores: {rate:,.0f} keys/sec")
        if rate > best_rate:
            best_rate = rate
            best_cores = n

    print(f"  Best: {best_cores} cores ({best_rate:,.0f} keys/sec)")
    return best_cores
