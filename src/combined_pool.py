import secrets
import threading
import time

from src.bitcoin_utils import SECP256K1_ORDER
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

        self._prev_total_guesses = state.get("total_guesses", 0)
        self._prev_total_guess_ns = state.get("total_guess_time_ns", 0)
        self._prev_total_check_ns = state.get("total_check_time_ns", 0)

        wallets = state.get("wallets", [])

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
        saved_start = state.get(f"{prefix}_start_key")
        if saved_key:
            sub["current_key"] = saved_key
            sub["start_key"] = saved_start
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
        self.state["status"] = "running"
        self._monitor_thread = threading.Thread(target=self._monitor, daemon=True)
        self._monitor_thread.start()

    def _monitor(self):
        while self._alive:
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
            save_state(self.state)
            time.sleep(SAVE_INTERVAL_SEC)

    def pause(self):
        for _, pool, _ in self._pools:
            pool.pause()
        self.state["status"] = "paused"
        save_state(self.state)

    def resume(self):
        for _, pool, _ in self._pools:
            pool.resume()
        self.state["status"] = "running"
        save_state(self.state)

    def stop(self):
        self._alive = False
        for _, pool, _ in self._pools:
            pool.stop()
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
