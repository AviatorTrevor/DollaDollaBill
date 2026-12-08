import tkinter as tk
from tkinter import messagebox

from src.gui import AlertWindow, SetupWindow, StatsWindow
from src.state import load_state, save_state
from src.tray import TrayIcon
from src.worker import WorkerPool


class App:
    def __init__(self, background=False):
        self.background = background
        self.state = load_state()
        self.pool = None
        self.tray = None

        if self.state.get("status") == "running":
            self.state["status"] = "paused"
            save_state(self.state)

        self.root = tk.Tk()
        self.root.withdraw()

    def run(self):
        has_wallets = bool(self.state.get("wallets"))

        if self.background or has_wallets:
            self._start_tray()
        else:
            self._show_setup()

        self.root.mainloop()

    def _show_setup(self):
        existing = self.state.get("wallets", [])
        SetupWindow(self.root, existing, self._on_setup_complete)

    def _on_setup_complete(self, wallets):
        self.state["wallets"] = wallets
        self.state["status"] = "idle"
        self.state["current_key"] = None
        self.state["start_key"] = None
        self.state["total_guesses"] = 0
        self.state["total_guess_time_ns"] = 0
        self.state["total_check_time_ns"] = 0
        save_state(self.state)
        self._start_tray()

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

    def _show_setup_from_tray(self):
        existing = self.state.get("wallets", [])
        SetupWindow(self.root, existing, self._on_setup_from_tray, on_cancel=lambda: None)

    def _on_setup_from_tray(self, wallets):
        self.state["wallets"] = wallets
        self.state["status"] = "idle"
        self.state["current_key"] = None
        self.state["start_key"] = None
        self.state["total_guesses"] = 0
        self.state["total_guess_time_ns"] = 0
        self.state["total_check_time_ns"] = 0
        save_state(self.state)
        self._start_pool()

    def _start_pool(self):
        if self.pool and self.pool.is_paused:
            self.pool.resume()
        else:
            if self.pool and self.pool.is_running:
                return
            self.pool = WorkerPool(self.state, self._on_key_found)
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
        self.root.after(0, lambda: StatsWindow(self.root, self.state))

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
