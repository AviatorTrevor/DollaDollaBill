import os
import tkinter as tk
from tkinter import messagebox

from src.gui import (AlertWindow, ManageKeysWindow, SettingsWindow, SetupWindow, StatsWindow,
                     UpdateAvailableWindow)
from src.state import load_state, save_state, update_key_history
from src.throttle import UTILIZATION_DEFAULT, clamp_utilization
from src.tray import TrayIcon
from src.version import GITHUB_URL, check_for_update, format_update_message

USE_CUDA = False
USE_RUST = False

try:
    from src.cuda_worker import is_available as cuda_available
    USE_CUDA = cuda_available()
except ImportError:
    pass

try:
    from src.rust_worker import is_available as rust_available
    USE_RUST = rust_available()
except ImportError:
    pass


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
        if "num_gpu_threads" not in self.state:
            self.state["num_gpu_threads"] = 32768 if USE_CUDA else 0

        self.root = tk.Tk()
        self.root.withdraw()

    def run(self):
        found_keys = self.state.get("found_keys", {})
        if found_keys:
            address = next(iter(found_keys))
            private_key = found_keys[address]
            AlertWindow(self.root, address, private_key, on_dismiss=self._quit)
            self.root.mainloop()
            return

        update = check_for_update()
        if update:
            UpdateAvailableWindow(self.root, format_update_message(update), GITHUB_URL,
                                  on_continue=self._launch, on_quit=self.root.quit)
        else:
            self._launch()

        self.root.mainloop()

    def _launch(self):
        has_wallets = bool(self.state.get("wallets"))

        backends = []
        if USE_RUST:
            backends.append("CPU (Rust)")
        if USE_CUDA:
            backends.append("GPU (CUDA)")
        if not backends:
            backends.append("CPU (Python)")
        print(f"DollaDollaBill - Available: {' + '.join(backends)}")

        if self.background or has_wallets:
            self._start_tray()
            if not self.background and has_wallets:
                self._show_stats()
        else:
            self._show_setup()

    def _show_setup(self):
        existing = self.state.get("wallets", [])
        num_cores = self.state.get("num_cores", max(1, (os.cpu_count() or 2) - 1))
        gpu_threads = self.state.get("num_gpu_threads", 0)
        cpu_util = self.state.get("cpu_utilization_pct", UTILIZATION_DEFAULT)
        gpu_util = self.state.get("gpu_utilization_pct", UTILIZATION_DEFAULT)
        gpu_temp_limit = self.state.get("gpu_temp_limit", 0)
        SetupWindow(self.root, existing, self._on_setup_complete,
                    initial_cores=num_cores, gpu_available=USE_CUDA, initial_gpu_threads=gpu_threads,
                    key_history=self.state.get("key_history", []),
                    on_save_history=lambda: save_state(self.state),
                    initial_cpu_utilization=cpu_util,
                    initial_gpu_utilization=gpu_util,
                    initial_gpu_temp_limit=gpu_temp_limit)

    def _show_setup_from_tray(self):
        existing = self.state.get("wallets", [])
        num_cores = self.state.get("num_cores", max(1, (os.cpu_count() or 2) - 1))
        gpu_threads = self.state.get("num_gpu_threads", 0)
        cpu_util = self.state.get("cpu_utilization_pct", UTILIZATION_DEFAULT)
        gpu_util = self.state.get("gpu_utilization_pct", UTILIZATION_DEFAULT)
        gpu_temp_limit = self.state.get("gpu_temp_limit", 0)
        SetupWindow(self.root, existing, self._on_setup_from_tray, on_cancel=lambda: None,
                    initial_cores=num_cores, gpu_available=USE_CUDA, initial_gpu_threads=gpu_threads,
                    key_history=self.state.get("key_history", []),
                    on_save_history=lambda: save_state(self.state),
                    initial_cpu_utilization=cpu_util,
                    initial_gpu_utilization=gpu_util,
                    initial_gpu_temp_limit=gpu_temp_limit)

    def _archive_run(self):
        total_guesses = self.state.get("total_guesses", 0)
        if total_guesses > 0:
            self.state.setdefault("checked_ranges", []).append(
                {"guesses": total_guesses}
            )

    def _on_setup_complete(self, wallets, num_cores, gpu_threads, cpu_utilization, gpu_utilization, gpu_temp_limit=0):
        update_key_history(self.state, wallets)
        self._archive_run()
        self._reset_state(wallets, num_cores, gpu_threads, cpu_utilization, gpu_utilization, gpu_temp_limit)
        self._start_tray()

    def _on_setup_from_tray(self, wallets, num_cores, gpu_threads, cpu_utilization, gpu_utilization, gpu_temp_limit=0):
        update_key_history(self.state, wallets)
        self._archive_run()
        self._reset_state(wallets, num_cores, gpu_threads, cpu_utilization, gpu_utilization, gpu_temp_limit)
        self._start_pool()
        if self.tray:
            self.tray.refresh_menu()

    def _reset_state(self, wallets, num_cores, gpu_threads, cpu_utilization, gpu_utilization, gpu_temp_limit=None):
        self.state["wallets"] = wallets
        self.state["num_cores"] = num_cores
        self.state["num_gpu_threads"] = gpu_threads
        self.state["cpu_utilization_pct"] = clamp_utilization(cpu_utilization)
        self.state["gpu_utilization_pct"] = clamp_utilization(gpu_utilization)
        if gpu_temp_limit is not None:
            self.state["gpu_temp_limit"] = gpu_temp_limit
        self.state.pop("thermal_utilization", None)
        self.state["status"] = "idle"
        self.state["current_key"] = None
        self.state["start_key"] = None
        self.state["cpu_current_key"] = None
        self.state["cpu_start_key"] = None
        self.state["gpu_current_key"] = None
        self.state["gpu_start_key"] = None
        self.state["total_guesses"] = 0
        self.state["total_guess_time_ns"] = 0
        self.state["total_check_time_ns"] = 0
        self.state["total_runtime_sec"] = 0.0
        save_state(self.state)

    def _start_tray(self):
        self.tray = TrayIcon(
            on_toggle=self._toggle,
            on_stats=self._show_stats,
            on_restart=self._restart,
            on_quit=self._quit,
            get_status=lambda: self.state.get("status", "idle"),
            on_settings=self._show_settings,
            on_manage_keys=self._manage_keys,
            on_cpu_utilization=self._set_cpu_utilization,
            get_cpu_utilization=lambda: self.state.get("cpu_utilization_pct", UTILIZATION_DEFAULT),
            on_gpu_utilization=self._set_gpu_utilization,
            get_gpu_utilization=lambda: self.state.get("gpu_utilization_pct", UTILIZATION_DEFAULT),
            on_gpu_temp_limit=self._set_gpu_temp_limit,
            get_gpu_temp_limit=lambda: self.state.get("gpu_temp_limit", 0),
        )
        self.tray.start()

    def _set_cpu_utilization(self, pct):
        pct = clamp_utilization(pct)
        self.state["cpu_utilization_pct"] = pct
        save_state(self.state)
        pool = self.pool
        if pool:
            pool.set_cpu_utilization(pct)

    def _set_gpu_utilization(self, pct):
        pct = clamp_utilization(pct)
        self.state["gpu_utilization_pct"] = pct
        save_state(self.state)
        pool = self.pool
        if pool:
            pool.set_gpu_utilization(pct)

    def _set_gpu_temp_limit(self, temp):
        self.state["gpu_temp_limit"] = temp
        self.state.pop("thermal_utilization", None)
        save_state(self.state)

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
        gpu_threads = self.state.get("num_gpu_threads", 0)

        use_combined = (USE_RUST or USE_CUDA) and (num_cores > 0 or gpu_threads > 0)
        if use_combined:
            from src.combined_pool import CombinedPool
            cpu = num_cores if USE_RUST else 0
            gpu = gpu_threads if USE_CUDA else 0
            return CombinedPool(self.state, self._on_key_found,
                                num_cpu_cores=cpu, num_gpu_threads=gpu)

        from src.worker import WorkerPool as PythonWorkerPool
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
        self.root.after(0, lambda: self._handle_key_found(address, private_key))

    def _handle_key_found(self, address, private_key):
        if self.pool:
            self.pool.stop()
            self.pool = None
        self.state["status"] = "found"
        save_state(self.state)
        if self.tray:
            self.tray.stop()
            self.tray = None
        AlertWindow(self.root, address, private_key, on_dismiss=self._quit)

    def _show_settings(self):
        self.root.after(0, self._do_show_settings)

    def _do_show_settings(self):
        self._was_running_before_settings = self.state.get("status") == "running"
        if self._was_running_before_settings:
            self._pause()
        SettingsWindow(self.root, self.state, self._on_settings_applied,
                       gpu_available=USE_CUDA, on_cancel=self._on_settings_cancel)

    def _on_settings_applied(self, num_cores, gpu_threads, gpu_temp_limit=0):
        if self.pool:
            self.pool.stop()
            self.pool = None
        self.state["num_cores"] = num_cores
        self.state["num_gpu_threads"] = gpu_threads
        self.state["gpu_temp_limit"] = gpu_temp_limit
        self.state.pop("thermal_utilization", None)
        save_state(self.state)
        if getattr(self, "_was_running_before_settings", False):
            self._start_pool()
        if self.tray:
            self.tray.update_icon()

    def _on_settings_cancel(self):
        if getattr(self, "_was_running_before_settings", False):
            self._start_pool()
            if self.tray:
                self.tray.update_icon()

    def _manage_keys(self):
        self.root.after(0, self._do_manage_keys)

    def _do_manage_keys(self):
        self._was_running_before_manage = self.state.get("status") == "running"
        if self._was_running_before_manage:
            self._pause()
        ManageKeysWindow(
            self.root,
            wallets=list(self.state.get("wallets", [])),
            key_history=self.state.get("key_history", []),
            on_apply=self._on_manage_keys_applied,
            on_cancel=self._on_manage_keys_cancel,
            on_save_history=lambda: save_state(self.state),
        )

    def _on_manage_keys_applied(self, wallets):
        update_key_history(self.state, wallets)
        if self.pool:
            self.pool.stop()
            self.pool = None
        self.state["wallets"] = wallets
        save_state(self.state)
        if getattr(self, "_was_running_before_manage", False):
            self._start_pool()
        if self.tray:
            self.tray.update_icon()

    def _on_manage_keys_cancel(self):
        if getattr(self, "_was_running_before_manage", False):
            self._start_pool()
            if self.tray:
                self.tray.update_icon()

    def _show_stats(self):
        pool_names = getattr(self.pool, "pool_names", []) if self.pool else []
        self.root.after(0, lambda: StatsWindow(self.root, self.state, pool_names=pool_names,
                                                on_toggle=self._toggle, on_quit=self._quit,
                                                on_cpu_utilization=self._set_cpu_utilization,
                                                on_gpu_utilization=self._set_gpu_utilization,
                                                gpu_available=USE_CUDA,
                                                on_gpu_temp_limit=self._set_gpu_temp_limit))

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

        self._archive_run()

        self._reset_state(
            self.state.get("wallets", []),
            self.state.get("num_cores", max(1, (os.cpu_count() or 2) - 1)),
            self.state.get("num_gpu_threads", 0),
            self.state.get("cpu_utilization_pct", UTILIZATION_DEFAULT),
            self.state.get("gpu_utilization_pct", UTILIZATION_DEFAULT),
            self.state.get("gpu_temp_limit", 0),
        )

        if self.tray:
            self.tray.stop()
            self.tray = None

        self._show_setup()

    def _quit(self):
        if self.pool:
            self.pool.stop()
            self.pool = None
        self._archive_run()
        save_state(self.state)
        if self.tray:
            self.tray.stop()
        self.root.after(0, self.root.quit)
