import ctypes
import math
import os
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk

from src.bitcoin_utils import SECP256K1_ORDER, validate_bitcoin_address

try:
    import winsound

    HAS_WINSOUND = True
except ImportError:
    HAS_WINSOUND = False


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


def _get_mouse_pos():
    pt = _POINT()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
    return (pt.x, pt.y)


class SetupWindow:
    GPU_THREAD_OPTIONS = [("Off", 0), ("8K", 8192), ("16K", 16384), ("32K", 32768), ("65K", 65536)]

    def __init__(self, root: tk.Tk, existing_wallets: list, on_complete, on_cancel=None,
                 initial_cores=None, gpu_available=False, initial_gpu_threads=0):
        self.root = root
        self.on_complete = on_complete
        self.on_cancel = on_cancel
        self._initial_cores = initial_cores

        self.win = tk.Toplevel(root)
        self.win.title("DollaDollaBill - Wallet Setup")
        self.win.geometry("520x480")
        self.win.resizable(False, False)
        self.win.protocol("WM_DELETE_WINDOW", self._on_close)
        self._center(self.win)

        frame = ttk.Frame(self.win, padding=16)
        frame.pack(fill=tk.BOTH, expand=True)

        ttk.Label(frame, text="DollaDollaBill", font=("Segoe UI", 18, "bold")).pack()
        ttk.Label(frame, text="Enter your Bitcoin wallet addresses below.", font=("Segoe UI", 10)).pack(pady=(4, 12))

        hw_frame = ttk.LabelFrame(frame, text="Hardware", padding=8)
        hw_frame.pack(fill=tk.X, pady=(0, 8))

        cores_frame = ttk.Frame(hw_frame)
        cores_frame.pack(fill=tk.X, pady=(0, 4))
        max_cores = os.cpu_count() or 1
        ttk.Label(cores_frame, text="CPU cores:", font=("Segoe UI", 10)).pack(side=tk.LEFT)
        ttk.Label(cores_frame, text=f"(max: {max_cores})", font=("Segoe UI", 9), foreground="gray").pack(side=tk.RIGHT)
        default_cores = self._initial_cores if self._initial_cores else max(1, max_cores - 1)
        self.cores_var = tk.IntVar(value=default_cores)
        cores_spin = ttk.Spinbox(cores_frame, from_=0, to=max_cores, textvariable=self.cores_var, width=4, font=("Segoe UI", 10))
        cores_spin.pack(side=tk.RIGHT, padx=(0, 6))
        self._calibrate_btn = ttk.Button(cores_frame, text="Auto", width=5, command=self._calibrate_cpu)
        self._calibrate_btn.pack(side=tk.RIGHT, padx=(0, 4))

        gpu_frame = ttk.Frame(hw_frame)
        gpu_frame.pack(fill=tk.X)
        ttk.Label(gpu_frame, text="GPU threads:", font=("Segoe UI", 10)).pack(side=tk.LEFT)
        if gpu_available:
            default_label = "32K"
            for label, val in self.GPU_THREAD_OPTIONS:
                if val == initial_gpu_threads:
                    default_label = label
                    break
            self.gpu_var = tk.StringVar(value=default_label)
            gpu_combo = ttk.Combobox(gpu_frame, textvariable=self.gpu_var, width=6,
                                     values=[label for label, _ in self.GPU_THREAD_OPTIONS],
                                     state="readonly", font=("Segoe UI", 10))
            gpu_combo.pack(side=tk.RIGHT, padx=(0, 6))
        else:
            self.gpu_var = tk.StringVar(value="Off")
            ttk.Label(gpu_frame, text="(no CUDA GPU detected)", font=("Segoe UI", 9),
                      foreground="gray").pack(side=tk.RIGHT)

        entry_frame = ttk.Frame(frame)
        entry_frame.pack(fill=tk.X)
        self.entry = ttk.Entry(entry_frame, font=("Consolas", 10))
        self.entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        self.entry.bind("<Return>", lambda e: self._add_address())
        ttk.Button(entry_frame, text="Add", command=self._add_address).pack(side=tk.RIGHT)

        self.listbox = tk.Listbox(frame, font=("Consolas", 9), height=10, selectmode=tk.SINGLE)
        self.listbox.pack(fill=tk.BOTH, expand=True, pady=(8, 4))
        for w in existing_wallets:
            self.listbox.insert(tk.END, w)

        btn_frame = ttk.Frame(frame)
        btn_frame.pack(fill=tk.X, pady=(4, 0))
        ttk.Button(btn_frame, text="Remove Selected", command=self._remove_selected).pack(side=tk.LEFT)
        ttk.Button(btn_frame, text="Start", command=self._start).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(btn_frame, text="Cancel", command=self._on_close).pack(side=tk.RIGHT)

        self.win.grab_set()
        self.win.focus_force()

    def _center(self, window):
        window.update_idletasks()
        w, h = window.winfo_width(), window.winfo_height()
        x = (window.winfo_screenwidth() - w) // 2
        y = (window.winfo_screenheight() - h) // 2
        window.geometry(f"+{x}+{y}")

    def _add_address(self):
        addr = self.entry.get().strip()
        if not addr:
            return
        if not validate_bitcoin_address(addr):
            messagebox.showwarning("Invalid Address", f"'{addr}' does not look like a valid Bitcoin address.\n\nExpected formats:\n  1... (P2PKH)\n  3... (P2SH)\n  bc1q... (Bech32)", parent=self.win)
            return
        existing = list(self.listbox.get(0, tk.END))
        if addr in existing:
            messagebox.showinfo("Duplicate", "This address is already in the list.", parent=self.win)
            return
        self.listbox.insert(tk.END, addr)
        self.entry.delete(0, tk.END)

    def _calibrate_cpu(self):
        wallets = list(self.listbox.get(0, tk.END))
        if not wallets:
            messagebox.showinfo("Calibrate", "Add at least one wallet address first.", parent=self.win)
            return
        self._calibrate_btn.config(state=tk.DISABLED, text="...")
        self.win.update()
        threading.Thread(target=self._run_calibration, args=(wallets,), daemon=True).start()

    def _run_calibration(self, wallets):
        try:
            from src.combined_pool import calibrate_cpu
            best = calibrate_cpu(wallets, duration_sec=3.0)
            self.win.after(0, lambda: self._apply_calibration(best))
        except Exception as e:
            self.win.after(0, lambda: self._apply_calibration(None, str(e)))

    def _apply_calibration(self, best_cores, error=None):
        self._calibrate_btn.config(state=tk.NORMAL, text="Auto")
        if error:
            messagebox.showerror("Calibration Error", error, parent=self.win)
        elif best_cores is not None:
            self.cores_var.set(best_cores)
            messagebox.showinfo("Calibration", f"Optimal: {best_cores} CPU cores", parent=self.win)

    def _remove_selected(self):
        sel = self.listbox.curselection()
        if sel:
            self.listbox.delete(sel[0])

    def _start(self):
        wallets = list(self.listbox.get(0, tk.END))
        if not wallets:
            messagebox.showwarning("No Wallets", "Please add at least one wallet address.", parent=self.win)
            return
        num_cores = self.cores_var.get()
        gpu_threads = 0
        for label, val in self.GPU_THREAD_OPTIONS:
            if label == self.gpu_var.get():
                gpu_threads = val
                break
        if num_cores == 0 and gpu_threads == 0:
            messagebox.showwarning("No Hardware", "Select at least one CPU core or enable GPU threads.", parent=self.win)
            return
        self.win.destroy()
        self.on_complete(wallets, num_cores, gpu_threads)

    def _on_close(self):
        self.win.destroy()
        if self.on_cancel:
            self.on_cancel()
        else:
            self.root.quit()


def _format_duration(seconds: float) -> str:
    s = int(seconds)
    if s < 60:
        return f"{s}s"
    m, s = divmod(s, 60)
    if m < 60:
        return f"{m}m {s}s"
    h, m = divmod(m, 60)
    if h < 24:
        return f"{h}h {m}m {s}s"
    d, h = divmod(h, 24)
    return f"{d}d {h}h {m}m"


class StatsWindow:
    def __init__(self, root: tk.Tk, state: dict, use_rust: bool = False, pool_names: list[str] | None = None):
        self.root = root
        self.state = state
        self.use_rust = use_rust
        self.pool_names = pool_names or []
        self._closed = False

        self.win = tk.Toplevel(root)
        self.win.title("DollaDollaBill - Statistics")
        self.win.geometry("480x420")
        self.win.resizable(False, False)
        self.win.protocol("WM_DELETE_WINDOW", self._close)
        self._center(self.win)

        frame = ttk.Frame(self.win, padding=16)
        frame.pack(fill=tk.BOTH, expand=True)

        ttk.Label(frame, text="Statistics", font=("Segoe UI", 16, "bold")).pack(pady=(0, 12))

        self.stats_text = tk.Text(frame, font=("Consolas", 10), height=18, state=tk.DISABLED, wrap=tk.WORD, bd=1, relief=tk.SOLID)
        self.stats_text.pack(fill=tk.BOTH, expand=True)

        ttk.Button(frame, text="Close", command=self._close).pack(pady=(10, 0))

        self._update()
        self.win.grab_set()

    def _center(self, window):
        window.update_idletasks()
        w, h = window.winfo_width(), window.winfo_height()
        x = (window.winfo_screenwidth() - w) // 2
        y = (window.winfo_screenheight() - h) // 2
        window.geometry(f"+{x}+{y}")

    def _update(self):
        if self._closed:
            return
        total = self.state.get("total_guesses", 0)
        guess_ns = self.state.get("total_guess_time_ns", 0)
        check_ns = self.state.get("total_check_time_ns", 0)
        status = self.state.get("status", "idle")
        current = self.state.get("current_key", "N/A")
        start = self.state.get("start_key", "N/A")
        wallets = self.state.get("wallets", [])
        ranges = self.state.get("checked_ranges", [])
        found = self.state.get("found_keys", {})

        avg_guess = (guess_ns / total / 1_000_000) if total > 0 else 0
        avg_check = (check_ns / total / 1_000_000) if total > 0 else 0
        total_time_sec = (guess_ns + check_ns) / 1_000_000_000
        keys_per_sec = total / total_time_sec if total_time_sec > 0 else 0

        coverage_pct = (total / SECP256K1_ORDER) * 100 if total > 0 else 0.0
        coverage_fixed = f"{coverage_pct:.10f}%"
        if total > 0:
            coverage_exp = math.log10(total) - math.log10(SECP256K1_ORDER) + 2
            coverage_sci = f"(~10^{coverage_exp:.1f} %)"
        else:
            coverage_sci = ""

        num_cores = self.state.get("num_cores", "?")
        gpu_threads = self.state.get("num_gpu_threads", 0)
        active_pools = self.pool_names or (["CPU"] if not gpu_threads else [])
        if active_pools:
            backend = " + ".join(active_pools)
        elif self.use_rust:
            backend = "Rust (libsecp256k1)"
        else:
            backend = "Python (ecdsa)"

        runtime_sec = self.state.get("total_runtime_sec", 0.0)
        runtime_str = _format_duration(runtime_sec)
        live_rate = total / runtime_sec if runtime_sec > 0 else 0

        lines = [
            f"Status:              {status.upper()}",
            f"Backend:             {backend}",
            f"CPU cores:           {num_cores}",
        ]
        if gpu_threads:
            lines.append(f"GPU threads:         {gpu_threads:,}")
        lines += [
            f"Target wallets:      {len(wallets)}",
            f"Found keys:          {len(found)}",
            "",
            f"Total runtime:       {runtime_str}",
            f"Total guesses:       {total:,}",
            f"Throughput (live):   {live_rate:,.1f} keys/sec",
            f"Avg guess time:      {avg_guess:.4f} ms",
            f"Avg check time:      {avg_check:.6f} ms",
            "",
            f"Keyspace coverage:   {coverage_fixed}",
            f"                     {coverage_sci}",
            f"Keyspace size:       ~2^256 ({SECP256K1_ORDER:.4e})",
            "",
        ]

        cpu_guesses = self.state.get("cpu_total_guesses", 0)
        gpu_guesses = self.state.get("gpu_total_guesses", 0)
        if cpu_guesses or gpu_guesses:
            if cpu_guesses:
                cpu_key = self.state.get("cpu_current_key", "N/A")
                lines.append(f"CPU guesses:         {cpu_guesses:,}")
                lines.append(f"CPU current key:     {cpu_key}")
            if gpu_guesses:
                gpu_key = self.state.get("gpu_current_key", "N/A")
                lines.append(f"GPU guesses:         {gpu_guesses:,}")
                lines.append(f"GPU current key:     {gpu_key}")
        else:
            lines.append(f"Current key:         {current}")
            lines.append(f"Run start key:       {start}")

        lines.append(f"Previous runs:       {len(ranges)}")

        total_prev = sum(r.get("guesses", 0) for r in ranges)
        if total_prev:
            lines.append(f"Previous run total:  {total_prev:,} guesses")

        if found:
            lines.append("")
            lines.append("=== FOUND KEYS ===")
            for addr, pk in found.items():
                lines.append(f"  {addr}")
                lines.append(f"    -> {pk}")

        self.stats_text.config(state=tk.NORMAL)
        self.stats_text.delete("1.0", tk.END)
        self.stats_text.insert("1.0", "\n".join(lines))
        self.stats_text.config(state=tk.DISABLED)

        if not self._closed:
            self.win.after(1000, self._update)

    def _close(self):
        self._closed = True
        self.win.destroy()


class AlertWindow:
    def __init__(self, root: tk.Tk, address: str, private_key_hex: str):
        self.root = root
        self._sound_thread = None

        self.win = tk.Toplevel(root)
        self.win.title("!!! KEY FOUND !!!")
        self.win.geometry("450x280")
        self.win.resizable(False, False)
        self.win.attributes("-topmost", True)
        self.win.protocol("WM_DELETE_WINDOW", lambda: None)
        self._center(self.win)

        frame = ttk.Frame(self.win, padding=20)
        frame.pack(fill=tk.BOTH, expand=True)

        ttk.Label(frame, text="Device Found!", font=("Segoe UI", 22, "bold"), foreground="green").pack(pady=(0, 4))
        ttk.Label(frame, text="Please Notify Trevor!", font=("Segoe UI", 16)).pack(pady=(0, 16))

        ttk.Label(frame, text=f"Address: {address}", font=("Consolas", 9), wraplength=400).pack(anchor=tk.W)
        ttk.Label(frame, text="Private key saved to disk.", font=("Segoe UI", 10)).pack(anchor=tk.W, pady=(4, 16))

        ttk.Button(frame, text="OK", command=self._dismiss).pack()

        self._start_alert_sound()
        self.win.grab_set()

    def _center(self, window):
        window.update_idletasks()
        w, h = window.winfo_width(), window.winfo_height()
        x = (window.winfo_screenwidth() - w) // 2
        y = (window.winfo_screenheight() - h) // 2
        window.geometry(f"+{x}+{y}")

    def _start_alert_sound(self):
        self._sound_thread = _AlertSound()
        self._sound_thread.start()

    def _dismiss(self):
        if self._sound_thread:
            self._sound_thread.request_stop()
        self.win.destroy()


class _AlertSound(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self._stop_requested = threading.Event()

    def request_stop(self):
        self._stop_requested.set()

    def run(self):
        if not HAS_WINSOUND:
            return
        start_time = time.time()
        initial_pos = _get_mouse_pos()

        while not self._stop_requested.is_set():
            winsound.Beep(880, 180)
            winsound.Beep(1100, 180)
            winsound.Beep(1320, 180)
            time.sleep(0.4)

            elapsed = time.time() - start_time
            current_pos = _get_mouse_pos()
            mouse_moved = current_pos != initial_pos
            if elapsed >= 60 and mouse_moved:
                break
