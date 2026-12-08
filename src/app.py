import os
import tkinter as tk
from tkinter import messagebox

from src.gui import AlertWindow, SetupWindow, StatsWindow
from src.state import load_state, save_state
from src.tray import TrayIcon

USE_CUDA = False
USE_RUST = False

try:
    from src.cuda_worker import CudaWorkerPool, is_available as cuda_available
    USE_CUDA = cuda_available()
except ImportError:
    pass

if not USE_CUDA:
    try:
        from src.rust_worker import RustWorkerPool, is_available as rust_available
        USE_RUST = rust_available()
    except ImportError:
        pass

if not USE_CUDA and not USE_RUST:
    from src.worker import WorkerPool as PythonWorkerPool


class App:
    def __init__(self, background=False):
        self.background = background
        self.state = load_state()
        self.pool = None
        self.tray = None

        if self.state.get("status") == "running":
            self.state["status"] = "paused"
            save_state(self.state)

        if "num_cores" not in self.state:
            self.state["num_cores"] = max(1, (os.cpu_count() or 2) - 1)

        self.root = tk.Tk()
        self.root.withdraw()

    def run(self):
        has_wallets = bool(self.state.get("wallets"))

        if USE_CUDA:
            backend = "CUDA GPU (RTX)"
        elif USE_RUST:
            backend = "Rust (libsecp256k1)"
        else:
            backend = "Python (ecdsa)"
        print(f"DollaDollaBill - Backend: {backend}")

        if self.background or has_wallets:
            self._start_tray()
        else:
            self._show_setup()

        self.root.mainloop()

    def _show_setup(self):
        existing = self.state.get("wallets", [])
        num_cores = self.state.get("num_cores", max(1, (os.cpu_count() or 2) - 1))
        SetupWindow(self.root, existing, self._on_setup_complete, initial_cores=num_cores)

    def _show_setup_from_tray(self):
        existing = self.state.get("wallets", [])
        num_cores = self.state.get("num_cores", max(1, (os.cpu_count() or 2) - 1))
        SetupWindow(self.root, existing, self._on_setup_from_tray, on_cancel=lambda: None, initial_cores=num_cores)

    def _on_setup_complete(self, wallets, num_cores):
        self.state["wallets"] = wallets
        self.state["num_cores"] = num_cores
        self.state["status"] = "idle"
        self.state["current_key"] = None
        self.state["start_key"] = None
        self.state["total_guesses"] = 0
        self.state["total_guess_time_ns"] = 0
        self.state["total_check_time_ns"] = 0
        save_state(self.state)
        self._start_tray()

    def _on_setup_from_tray(self, wallets, num_cores):
        self.state["wallets"] = wallets
        self.state["num_cores"] = num_cores
        self.state["status"] = "idle"
        self.state["current_key"] = None
        self.state["start_key"] = None
        self.state["total_guesses"] = 0
        self.state["total_guess_time_ns"] = 0
        self.state["total_check_time_ns"] = 0
        save_state(self.state)
        self._start_pool()

    def _start_tray(self):
        self.tray = TrayIcon(
            on_toggle=self._toggle,
            on_stats=self._show_stats,
            on_restart=self._restart,
            on_quit=self._quit,
            get_status=lambda: self.state.get("status", "idle"),
        )
        self.tray.start()

    def _toggle(self):
        if not self.state.get("wallets"):
            self.root.after(0, self._show_setup_from_tray)
            return

        status = self.state.get("status", "idle")
        if status == "running":
            self._pause()
        else:
            self._start_pool()

    def _create_pool(self):
        num_cores = self.state.get("num_cores", max(1, (os.cpu_count() or 2) - 1))
        if USE_CUDA:
            return CudaWorkerPool(self.state, self._on_key_found)
        if USE_RUST:
            return RustWorkerPool(self.state, self._on_key_found, num_cores=num_cores)
        return PythonWorkerPool(self.state, self._on_key_found)

    def _start_pool(self):
        if self.pool and self.pool.is_paused:
            self.pool.resume()
        else:
            if self.pool and self.pool.is_running:
                return
            self.pool = self._create_pool()
            self.pool.start()
        if self.tray:
            self.tray.update_icon()

    def _pause(self):
        if self.pool:
            self.pool.pause()
        if self.tray:
            self.tray.update_icon()

    def _on_key_found(self, address, private_key):
        self.root.after(0, lambda: AlertWindow(self.root, address, private_key))

    def _show_stats(self):
        self.root.after(0, lambda: StatsWindow(self.root, self.state, use_rust=USE_RUST))

    def _restart(self):
        self.root.after(0, self._do_restart)

    def _do_restart(self):
        result = messagebox.askyesno(
            "Restart",
            "Are you sure you want to restart?\n\n"
            "This will stop the current search and open the wallet setup window.",
        )
        if not result:
            return

        if self.pool:
            self.pool.stop()
            self.pool = None

        if self.state.get("start_key") and self.state.get("current_key"):
            self.state.setdefault("checked_ranges", []).append(
                {
                    "start": self.state["start_key"],
                    "end": self.state["current_key"],
                    "guesses": self.state["total_guesses"],
                }
            )

        self.state["status"] = "idle"
        self.state["current_key"] = None
        self.state["start_key"] = None
        self.state["total_guesses"] = 0
        self.state["total_guess_time_ns"] = 0
        self.state["total_check_time_ns"] = 0
        save_state(self.state)

        if self.tray:
            self.tray.stop()
            self.tray = None

        self._show_setup()

    def _quit(self):
        if self.pool:
            self.pool.stop()
            self.pool = None
        save_state(self.state)
        if self.tray:
            self.tray.stop()
        self.root.after(0, self.root.quit)
