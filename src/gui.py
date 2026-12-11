import ctypes
import os
import subprocess
import threading
import time
import tkinter as tk
import math
from decimal import Decimal, localcontext
from tkinter import messagebox, ttk

from src.bitcoin_utils import SECP256K1_ORDER, is_searchable_address, validate_bitcoin_address
from src.throttle import (
    UTILIZATION_DEFAULT,
    UTILIZATION_MAX,
    UTILIZATION_MIN,
    UTILIZATION_STEP,
    clamp_utilization,
)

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


class KeyHistoryWindow:
    def __init__(self, parent, key_history, on_add, on_save=None, current_wallets=None):
        self.key_history = key_history
        self.on_add = on_add
        self.on_save = on_save
        self.current_wallets = set(current_wallets or [])

        self.win = tk.Toplevel(parent)
        self.win.title("Key History")
        self.win.geometry("620x420")
        self.win.resizable(False, False)
        self.win.protocol("WM_DELETE_WINDOW", self._close)
        self._center(self.win)

        frame = ttk.Frame(self.win, padding=16)
        frame.pack(fill=tk.BOTH, expand=True)

        ttk.Label(frame, text="Key History", font=("Segoe UI", 14, "bold")).pack(pady=(0, 4))
        ttk.Label(frame, text="Select addresses to add (Ctrl/Shift-click for multiple). Already-active addresses are skipped.",
                  font=("Segoe UI", 9), foreground="gray").pack(pady=(0, 8))

        tree_frame = ttk.Frame(frame)
        tree_frame.pack(fill=tk.BOTH, expand=True)

        self.tree = ttk.Treeview(tree_frame, columns=("address", "label"), show="headings",
                                 selectmode="extended")
        self.tree.heading("address", text="Address")
        self.tree.heading("label", text="Label")
        self.tree.column("address", width=380, minwidth=200)
        self.tree.column("label", width=180, minwidth=80)

        scrollbar = ttk.Scrollbar(tree_frame, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        for entry in key_history:
            addr = entry["address"]
            label = entry.get("label", "")
            tag = ("in_use",) if addr in self.current_wallets else ()
            self.tree.insert("", tk.END, values=(addr, label), tags=tag)

        self.tree.tag_configure("in_use", foreground="gray")

        if not key_history:
            ttk.Label(frame, text="No addresses in history yet.", font=("Segoe UI", 10),
                      foreground="gray").pack(pady=8)

        btn_frame = ttk.Frame(frame)
        btn_frame.pack(fill=tk.X, pady=(8, 0))
        ttk.Button(btn_frame, text="Edit Label", command=self._edit_label).pack(side=tk.LEFT)
        ttk.Button(btn_frame, text="Select All", command=self._select_all).pack(side=tk.LEFT, padx=(6, 0))
        self.tree.bind("<Control-a>", lambda e: (self._select_all(), "break")[1])
        ttk.Button(btn_frame, text="Add Selected", command=self._add_selected).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(btn_frame, text="Close", command=self._close).pack(side=tk.RIGHT)

        self.win.grab_set()
        self.win.focus_force()

    def _center(self, window):
        window.update_idletasks()
        w, h = window.winfo_width(), window.winfo_height()
        x = (window.winfo_screenwidth() - w) // 2
        y = (window.winfo_screenheight() - h) // 2
        window.geometry(f"+{x}+{y}")

    def _edit_label(self):
        selected = self.tree.selection()
        if not selected:
            messagebox.showinfo("Select", "Select an address to edit its label.", parent=self.win)
            return
        item = selected[0]
        values = self.tree.item(item, "values")
        address = values[0]
        current_label = values[1] if len(values) > 1 else ""

        dialog = tk.Toplevel(self.win)
        dialog.title("Edit Label")
        dialog.geometry("420x120")
        dialog.resizable(False, False)
        self._center(dialog)

        df = ttk.Frame(dialog, padding=16)
        df.pack(fill=tk.BOTH, expand=True)

        display_addr = address if len(address) <= 30 else f"{address[:16]}...{address[-8:]}"
        ttk.Label(df, text=f"Label for {display_addr}", font=("Segoe UI", 10)).pack(anchor=tk.W)
        entry = ttk.Entry(df, font=("Segoe UI", 10))
        entry.pack(fill=tk.X, pady=(4, 8))
        entry.insert(0, current_label)
        entry.select_range(0, tk.END)

        def save():
            new_label = entry.get().strip()
            self.tree.item(item, values=(address, new_label))
            for hist_entry in self.key_history:
                if hist_entry["address"] == address:
                    hist_entry["label"] = new_label
                    break
            if self.on_save:
                self.on_save()
            dialog.destroy()

        entry.bind("<Return>", lambda e: save())
        dbtn = ttk.Frame(df)
        dbtn.pack(fill=tk.X)
        ttk.Button(dbtn, text="Save", command=save).pack(side=tk.RIGHT)
        ttk.Button(dbtn, text="Cancel", command=dialog.destroy).pack(side=tk.RIGHT, padx=(0, 6))

        dialog.grab_set()
        dialog.focus_force()
        entry.focus_set()

    def _select_all(self):
        self.tree.selection_set(self.tree.get_children())

    def _add_selected(self):
        selected = self.tree.selection()
        if not selected:
            messagebox.showinfo("Select", "Select addresses to add.", parent=self.win)
            return
        addresses = []
        for item in selected:
            addr = self.tree.item(item, "values")[0]
            if addr not in self.current_wallets:
                addresses.append(addr)
        if addresses:
            self.on_add(addresses)
        self._close()

    def _close(self):
        self.win.destroy()


class SetupWindow:
    GPU_THREAD_OPTIONS = [("Off", 0), ("8K", 8192), ("16K", 16384), ("32K", 32768), ("65K", 65536)]

    GPU_TEMP_OPTIONS = [("Off", 0)] + [(f"{t}°C", t) for t in range(35, 95, 5)]

    def __init__(self, root: tk.Tk, existing_wallets: list, on_complete, on_cancel=None,
                 initial_cores=None, gpu_available=False, initial_gpu_threads=0,
                 key_history=None, on_save_history=None,
                 initial_cpu_utilization=UTILIZATION_DEFAULT,
                 initial_gpu_utilization=UTILIZATION_DEFAULT,
                 initial_gpu_temp_limit=0):
        self.root = root
        self.on_complete = on_complete
        self.on_cancel = on_cancel
        self._initial_cores = initial_cores
        self.key_history = key_history or []
        self.on_save_history = on_save_history

        self.win = tk.Toplevel(root)
        self.win.title("DollaDollaBill - Wallet Setup")
        self.win.geometry("520x665")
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

        cpu_util_frame = ttk.Frame(hw_frame)
        cpu_util_frame.pack(fill=tk.X, pady=(4, 0))
        ttk.Label(cpu_util_frame, text="CPU utilization:", font=("Segoe UI", 10)).pack(side=tk.LEFT)
        self._cpu_util_label = ttk.Label(cpu_util_frame, text="", font=("Segoe UI", 10), width=5, anchor=tk.E)
        self._cpu_util_label.pack(side=tk.RIGHT)
        self.cpu_util_var = tk.DoubleVar(value=clamp_utilization(initial_cpu_utilization))
        tk.Scale(cpu_util_frame, from_=UTILIZATION_MIN, to=UTILIZATION_MAX, resolution=UTILIZATION_STEP,
                 orient=tk.HORIZONTAL, showvalue=False, variable=self.cpu_util_var,
                 command=self._on_cpu_util_change, highlightthickness=0).pack(
            side=tk.LEFT, fill=tk.X, expand=True, padx=(8, 8))
        self._on_cpu_util_change()

        gpu_util_frame = ttk.Frame(hw_frame)
        gpu_util_frame.pack(fill=tk.X, pady=(4, 0))
        ttk.Label(gpu_util_frame, text="GPU utilization:", font=("Segoe UI", 10)).pack(side=tk.LEFT)
        self._gpu_util_label = ttk.Label(gpu_util_frame, text="", font=("Segoe UI", 10), width=5, anchor=tk.E)
        self._gpu_util_label.pack(side=tk.RIGHT)
        self.gpu_util_var = tk.DoubleVar(value=clamp_utilization(initial_gpu_utilization))
        tk.Scale(gpu_util_frame, from_=UTILIZATION_MIN, to=UTILIZATION_MAX, resolution=UTILIZATION_STEP,
                 orient=tk.HORIZONTAL, showvalue=False, variable=self.gpu_util_var,
                 command=self._on_gpu_util_change, highlightthickness=0).pack(
            side=tk.LEFT, fill=tk.X, expand=True, padx=(8, 8))
        self._on_gpu_util_change()
        temp_frame = ttk.Frame(hw_frame)
        temp_frame.pack(fill=tk.X, pady=(4, 0))
        ttk.Label(temp_frame, text="GPU temp limit:", font=("Segoe UI", 10)).pack(side=tk.LEFT)
        default_temp_label = "Off"
        for label, val in self.GPU_TEMP_OPTIONS:
            if val == initial_gpu_temp_limit:
                default_temp_label = label
                break
        self.gpu_temp_var = tk.StringVar(value=default_temp_label)
        if gpu_available:
            gpu_temp_combo = ttk.Combobox(temp_frame, textvariable=self.gpu_temp_var, width=6,
                                          values=[label for label, _ in self.GPU_TEMP_OPTIONS],
                                          state="readonly", font=("Segoe UI", 10))
            gpu_temp_combo.pack(side=tk.RIGHT, padx=(0, 6))
        else:
            ttk.Label(temp_frame, text="(no CUDA GPU)", font=("Segoe UI", 9),
                      foreground="gray").pack(side=tk.RIGHT)

        ttk.Label(hw_frame, text="Lower values leave CPU and GPU time free for other programs.",
                  font=("Segoe UI", 8), foreground="gray").pack(fill=tk.X, pady=(2, 0))

        entry_frame = ttk.Frame(frame)
        entry_frame.pack(fill=tk.X)
        self.entry = ttk.Entry(entry_frame, font=("Consolas", 10))
        self.entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        self.entry.bind("<Return>", lambda e: self._add_address())
        ttk.Button(entry_frame, text="Add", command=self._add_address).pack(side=tk.RIGHT)

        hist_frame = ttk.Frame(frame)
        hist_frame.pack(fill=tk.X, pady=(4, 0))
        ttk.Button(hist_frame, text="Key History", command=self._show_history).pack(side=tk.LEFT)

        self.listbox = tk.Listbox(frame, font=("Consolas", 9), height=10, selectmode=tk.SINGLE)
        self.listbox.pack(fill=tk.BOTH, expand=True, pady=(4, 4))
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

    def _show_history(self):
        if not self.key_history:
            messagebox.showinfo("Key History", "No addresses in history yet.", parent=self.win)
            return
        current = list(self.listbox.get(0, tk.END))
        KeyHistoryWindow(self.win, self.key_history, self._add_from_history,
                         on_save=self.on_save_history, current_wallets=current)

    def _add_from_history(self, addresses):
        existing = set(self.listbox.get(0, tk.END))
        for addr in addresses:
            if addr not in existing:
                self.listbox.insert(tk.END, addr)
                existing.add(addr)

    def _add_address(self):
        addr = self.entry.get().strip()
        if not addr:
            return
        if not validate_bitcoin_address(addr):
            messagebox.showwarning("Invalid Address", f"'{addr}' does not look like a valid Bitcoin address.\n\nExpected formats:\n  1... (P2PKH)\n  3... (P2SH)\n  bc1q... (Bech32)", parent=self.win)
            return
        if not is_searchable_address(addr):
            messagebox.showwarning("Unsupported Address", f"'{addr}' is a valid address but cannot be searched by this tool.\n\nTaproot (bc1p...) and other bech32m addresses do not use a key hash that can be brute-forced.", parent=self.win)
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

    def _cpu_utilization_value(self) -> int:
        return clamp_utilization(self.cpu_util_var.get())

    def _gpu_utilization_value(self) -> int:
        return clamp_utilization(self.gpu_util_var.get())

    def _on_cpu_util_change(self, _value=None):
        self._cpu_util_label.config(text=f"{self._cpu_utilization_value()}%")

    def _on_gpu_util_change(self, _value=None):
        self._gpu_util_label.config(text=f"{self._gpu_utilization_value()}%")

    def _gpu_temp_limit_value(self) -> int:
        for label, val in self.GPU_TEMP_OPTIONS:
            if label == self.gpu_temp_var.get():
                return val
        return 0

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
        cpu_utilization = self._cpu_utilization_value()
        gpu_utilization = self._gpu_utilization_value()
        gpu_temp_limit = self._gpu_temp_limit_value()
        self.win.destroy()
        self.on_complete(wallets, num_cores, gpu_threads, cpu_utilization, gpu_utilization, gpu_temp_limit)

    def _on_close(self):
        self.win.destroy()
        if self.on_cancel:
            self.on_cancel()
        else:
            self.root.quit()


def _abbrev_hex(h: str) -> str:
    h = h.lower()
    if h.startswith("0x"):
        h = h[2:]
    if len(h) > 12:
        return f"0x{h[:6]}...{h[-4:]}"
    return f"0x{h}"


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


_CREATE_NO_WINDOW = 0x08000000

_MAX_ZOOM = 30
_MIN_VISIBLE = 10**9


def _get_gpu_temp():
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=temperature.gpu", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5, creationflags=_CREATE_NO_WINDOW,
        )
        if result.returncode == 0:
            temp = result.stdout.strip().split("\n")[0].strip()
            if temp.isdigit():
                return int(temp)
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        pass
    return None


def _get_cpu_temp():
    try:
        result = subprocess.run(
            ["wmic", "/namespace:\\\\root\\wmi", "PATH",
             "MSAcpi_ThermalZoneTemperature", "get", "CurrentTemperature"],
            capture_output=True, text=True, timeout=5, creationflags=_CREATE_NO_WINDOW,
        )
        if result.returncode == 0:
            for line in result.stdout.strip().split("\n"):
                line = line.strip()
                if line.isdigit():
                    celsius = (int(line) / 10.0) - 273.15
                    return round(celsius)
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        pass
    return None


class StatsWindow:
    GPU_TEMP_OPTIONS = SetupWindow.GPU_TEMP_OPTIONS

    def __init__(self, root: tk.Tk, state: dict, use_rust: bool = False, pool_names: list[str] | None = None,
                 on_toggle=None, on_quit=None, on_cpu_utilization=None, on_gpu_utilization=None,
                 gpu_available=False, on_gpu_temp_limit=None):
        self.root = root
        self.state = state
        self.use_rust = use_rust
        self.pool_names = pool_names or []
        self.on_toggle = on_toggle
        self.on_quit = on_quit
        self.on_cpu_utilization = on_cpu_utilization
        self.on_gpu_utilization = on_gpu_utilization
        self.on_gpu_temp_limit = on_gpu_temp_limit
        self._gpu_available = gpu_available
        self._closed = False
        self._gpu_temp = None
        self._cpu_temp = None
        self._temp_counter = 0

        self.win = tk.Toplevel(root)
        self.win.title(f"DollaDollaBill - {state.get('status', 'idle').upper()}")
        self.win.geometry("569x650")
        self.win.resizable(False, False)
        self.win.protocol("WM_DELETE_WINDOW", self._close)
        self._center(self.win)

        frame = ttk.Frame(self.win, padding=16)
        frame.pack(fill=tk.BOTH, expand=True)

        self.stats_text = tk.Text(frame, font=("Consolas", 10), height=16, state=tk.DISABLED, wrap=tk.WORD, bd=1, relief=tk.SOLID)
        self.stats_text.pack(fill=tk.BOTH, expand=True)

        self.keyspace_canvas = tk.Canvas(frame, height=68, bd=1, relief=tk.SOLID, bg="white")
        self.keyspace_canvas.pack(fill=tk.X, pady=(8, 0))
        self.keyspace_canvas.bind("<MouseWheel>", self._on_scroll)
        self.keyspace_canvas.bind("<ButtonPress-1>", self._on_drag_start)
        self.keyspace_canvas.bind("<B1-Motion>", self._on_drag)
        self.keyspace_canvas.bind("<ButtonRelease-1>", self._on_drag_end)

        self._zoom_level = 0.0
        self._view_center = float(SECP256K1_ORDER) / 2
        self._drag_data = None
        self._zoom_target = None
        self._zoom_target_visible = None
        self._bar_x0 = 16
        self._bar_w = 488

        zoom_frame = ttk.Frame(frame)
        zoom_frame.pack(fill=tk.X, pady=(4, 0))
        self._zoom_cpu_btn = ttk.Button(zoom_frame, text="Zoom CPU", command=lambda: self._zoom_to("cpu"))
        self._zoom_cpu_btn.pack(side=tk.LEFT, padx=(0, 6))
        self._zoom_gpu_btn = ttk.Button(zoom_frame, text="Zoom GPU", command=lambda: self._zoom_to("gpu"))
        self._zoom_gpu_btn.pack(side=tk.LEFT, padx=(0, 6))
        self._zoom_out_btn = ttk.Button(zoom_frame, text="Reset Zoom", command=self._reset_zoom, state=tk.DISABLED)
        self._zoom_out_btn.pack(side=tk.LEFT)

        controls_frame = ttk.Frame(frame)
        controls_frame.pack(fill=tk.X, pady=(6, 0))

        cpu_util_row = ttk.Frame(controls_frame)
        cpu_util_row.pack(fill=tk.X, pady=(0, 2))
        ttk.Label(cpu_util_row, text="CPU util:", font=("Segoe UI", 9)).pack(side=tk.LEFT)
        self._stats_cpu_util_label = ttk.Label(cpu_util_row, text="", font=("Segoe UI", 9), width=5, anchor=tk.E)
        self._stats_cpu_util_label.pack(side=tk.RIGHT)
        self._stats_cpu_util_var = tk.DoubleVar(value=clamp_utilization(state.get("cpu_utilization_pct", UTILIZATION_DEFAULT)))
        tk.Scale(cpu_util_row, from_=UTILIZATION_MIN, to=UTILIZATION_MAX, resolution=UTILIZATION_STEP,
                 orient=tk.HORIZONTAL, showvalue=False, variable=self._stats_cpu_util_var,
                 command=self._on_stats_cpu_util_change, highlightthickness=0).pack(
            side=tk.LEFT, fill=tk.X, expand=True, padx=(4, 4))
        self._on_stats_cpu_util_change()

        gpu_util_row = ttk.Frame(controls_frame)
        gpu_util_row.pack(fill=tk.X, pady=(0, 2))
        ttk.Label(gpu_util_row, text="GPU util:", font=("Segoe UI", 9)).pack(side=tk.LEFT)
        self._stats_gpu_util_label = ttk.Label(gpu_util_row, text="", font=("Segoe UI", 9), width=5, anchor=tk.E)
        self._stats_gpu_util_label.pack(side=tk.RIGHT)
        self._stats_gpu_util_var = tk.DoubleVar(value=clamp_utilization(state.get("gpu_utilization_pct", UTILIZATION_DEFAULT)))
        tk.Scale(gpu_util_row, from_=UTILIZATION_MIN, to=UTILIZATION_MAX, resolution=UTILIZATION_STEP,
                 orient=tk.HORIZONTAL, showvalue=False, variable=self._stats_gpu_util_var,
                 command=self._on_stats_gpu_util_change, highlightthickness=0).pack(
            side=tk.LEFT, fill=tk.X, expand=True, padx=(4, 4))
        self._on_stats_gpu_util_change()

        temp_row = ttk.Frame(controls_frame)
        temp_row.pack(fill=tk.X)
        ttk.Label(temp_row, text="GPU temp limit:", font=("Segoe UI", 9)).pack(side=tk.LEFT)
        cur_temp = state.get("gpu_temp_limit", 0)
        default_temp_label = "Off"
        for label, val in self.GPU_TEMP_OPTIONS:
            if val == cur_temp:
                default_temp_label = label
                break
        self._stats_gpu_temp_var = tk.StringVar(value=default_temp_label)
        if gpu_available:
            ttk.Combobox(temp_row, textvariable=self._stats_gpu_temp_var, width=6,
                         values=[l for l, _ in self.GPU_TEMP_OPTIONS],
                         state="readonly", font=("Segoe UI", 9)).pack(side=tk.RIGHT)
            self._stats_gpu_temp_var.trace_add("write", self._on_stats_gpu_temp_change)
        else:
            ttk.Label(temp_row, text="(no CUDA)", font=("Segoe UI", 8),
                      foreground="gray").pack(side=tk.RIGHT)

        btn_frame = ttk.Frame(frame)
        btn_frame.pack(fill=tk.X, pady=(8, 0))
        if on_toggle:
            self.toggle_btn = ttk.Button(btn_frame, text="Pause", command=self._on_toggle)
            self.toggle_btn.pack(side=tk.LEFT, padx=(0, 6))
        if on_quit:
            ttk.Button(btn_frame, text="Quit", command=self._on_quit).pack(side=tk.LEFT)
        ttk.Button(btn_frame, text="Close", command=self._close).pack(side=tk.RIGHT)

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
        current_guesses = self.state.get("total_guesses", 0)
        guess_ns = self.state.get("total_guess_time_ns", 0)
        check_ns = self.state.get("total_check_time_ns", 0)
        status = self.state.get("status", "idle")
        wallets = self.state.get("wallets", [])
        ranges = self.state.get("checked_ranges", [])
        found = self.state.get("found_keys", {})

        prev_guesses = sum(r.get("guesses", 0) for r in ranges)
        total = current_guesses + prev_guesses

        avg_guess = (guess_ns / current_guesses / 1_000_000) if current_guesses > 0 else 0
        avg_check = (check_ns / current_guesses / 1_000_000) if current_guesses > 0 else 0
        total_time_sec = (guess_ns + check_ns) / 1_000_000_000
        keys_per_sec = current_guesses / total_time_sec if total_time_sec > 0 else 0

        with localcontext() as ctx:
            ctx.prec = 150
            coverage_pct = (Decimal(total) * 100 / Decimal(SECP256K1_ORDER)) if total > 0 else Decimal(0)
            coverage_fixed = f"{coverage_pct:.64f}%"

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
        live_rate = current_guesses / runtime_sec if runtime_sec > 0 else 0

        lines = [
            f"Status:              {status.upper()}",
            f"Backend:             {backend}",
            f"CPU cores:           {num_cores}",
        ]
        if gpu_threads:
            lines.append(f"GPU threads:         {gpu_threads:,}")
        cpu_util = clamp_utilization(self.state.get('cpu_utilization_pct', 100))
        gpu_util = clamp_utilization(self.state.get('gpu_utilization_pct', 100))
        lines.append(f"CPU utilization:     {cpu_util}%")
        lines.append(f"GPU utilization:     {gpu_util}%")
        thermal_util = self.state.get("thermal_utilization")
        gpu_temp_limit = self.state.get("gpu_temp_limit", 0)
        if gpu_temp_limit > 0 and thermal_util is not None:
            effective = min(gpu_util, thermal_util)
            lines.append(f"Thermal limit:       {gpu_temp_limit}°C (effective: {effective}%)")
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
            "Coverage:",
            f"  {coverage_fixed}",
        ]

        cpu_guesses = self.state.get("cpu_total_guesses", 0)
        gpu_guesses = self.state.get("gpu_total_guesses", 0)
        if cpu_guesses or gpu_guesses:
            if cpu_guesses:
                lines.append(f"CPU guesses:         {cpu_guesses:,}")
            if gpu_guesses:
                lines.append(f"GPU guesses:         {gpu_guesses:,}")

        lines.append(f"Previous runs:       {len(ranges)}")

        if prev_guesses:
            lines.append(f"Previous run total:  {prev_guesses:,} guesses")

        if found:
            lines.append("")
            lines.append("=== FOUND KEYS ===")
            for addr, pk in found.items():
                lines.append(f"  {addr}")
                lines.append(f"    -> {pk}")

        self._temp_counter += 1
        if self._temp_counter % 5 == 1:
            threading.Thread(target=self._fetch_temps, daemon=True).start()
        if self._gpu_temp is not None:
            lines.append(f"GPU temperature:     {self._gpu_temp}°C")
        if self._cpu_temp is not None:
            lines.append(f"CPU temperature:     {self._cpu_temp}°C")

        self.stats_text.config(state=tk.NORMAL)
        self.stats_text.delete("1.0", tk.END)
        self.stats_text.insert("1.0", "\n".join(lines))
        self.stats_text.tag_configure("paused", foreground="red")
        if status == "paused":
            idx = self.stats_text.search("PAUSED", "1.0")
            if idx:
                end_idx = f"{idx}+6c"
                self.stats_text.tag_add("paused", idx, end_idx)
        self.stats_text.config(state=tk.DISABLED)

        self.win.title(f"DollaDollaBill - {status.upper()}")

        if hasattr(self, "toggle_btn"):
            self.toggle_btn.config(text="Pause" if status == "running" else "Resume")

        has_cpu = bool(self.state.get("cpu_start_key"))
        has_gpu = bool(self.state.get("gpu_start_key"))
        self._zoom_cpu_btn.config(state=tk.NORMAL if has_cpu else tk.DISABLED)
        self._zoom_gpu_btn.config(state=tk.NORMAL if has_gpu else tk.DISABLED)
        self._zoom_out_btn.config(state=tk.NORMAL if (self._zoom_level > 0 or self._zoom_target) else tk.DISABLED)

        if self._zoom_target:
            zt_s_hex = self.state.get(f"{self._zoom_target}_start_key")
            zt_c_hex = self.state.get(f"{self._zoom_target}_current_key")
            if zt_s_hex and zt_c_hex:
                zt_s = int(zt_s_hex, 16)
                zt_c = int(zt_c_hex, 16)
                zt_range = max(1, zt_c - zt_s)
                self._zoom_target_visible = max(100.0, float(zt_range) / 0.8)
                self._view_center = float(zt_s + zt_c) / 2
                self._clamp_view_center()

        self._draw_keyspace()

        if not self._closed:
            self.win.after(1000, self._update)

    def _visible_range(self):
        if self._zoom_target_visible is not None:
            return self._zoom_target_visible
        if self._zoom_level <= 0:
            return float(SECP256K1_ORDER)
        log_full = math.log(float(SECP256K1_ORDER))
        log_min = math.log(float(_MIN_VISIBLE))
        return math.exp(log_full + (log_min - log_full) * (self._zoom_level / _MAX_ZOOM))

    def _clamp_view_center(self):
        visible = self._visible_range()
        half = visible / 2
        order_f = float(SECP256K1_ORDER)
        self._view_center = max(half, min(order_f - half, self._view_center))

    def _draw_keyspace(self):
        c = self.keyspace_canvas
        c.delete("all")
        c.update_idletasks()
        w = c.winfo_width() or 520
        pad = 16
        bar_x0, bar_x1 = pad, w - pad
        bar_w = bar_x1 - bar_x0
        bar_y0, bar_y1 = 14, 34

        self._bar_x0 = bar_x0
        self._bar_w = bar_w

        c.create_rectangle(bar_x0, bar_y0, bar_x1, bar_y1, fill="#e0e0e0", outline="#999")

        order_f = float(SECP256K1_ORDER)
        visible = self._visible_range()
        view_start = self._view_center - visible / 2
        view_end = self._view_center + visible / 2
        if view_start < 0:
            view_start = 0.0
            view_end = visible
        if view_end > order_f:
            view_end = order_f
            view_start = view_end - visible

        view_start_int = max(0, int(view_start))

        if self._zoom_target:
            zt_s_hex = self.state.get(f"{self._zoom_target}_start_key")
            zt_c_hex = self.state.get(f"{self._zoom_target}_current_key")
            if zt_s_hex and zt_c_hex:
                zt_start = int(zt_s_hex, 16)
                zt_cur = int(zt_c_hex, 16)
                zt_range = max(1, zt_cur - zt_start)
                visible = float(zt_range)
                view_start_int = zt_start

        def key_to_x(k):
            if visible <= 0:
                return bar_x0
            offset = float(int(k) - view_start_int)
            return bar_x0 + offset / visible * bar_w

        cpu_start_hex = self.state.get("cpu_start_key")
        cpu_cur_hex = self.state.get("cpu_current_key")
        markers = []
        if cpu_start_hex:
            cpu_start = int(cpu_start_hex, 16)
            cpu_cur = int(cpu_cur_hex, 16) if cpu_cur_hex else cpu_start
            markers.append(("cpu", "#2266cc", cpu_start, cpu_cur))

        gpu_start_hex = self.state.get("gpu_start_key")
        gpu_cur_hex = self.state.get("gpu_current_key")
        if gpu_start_hex:
            gpu_start = int(gpu_start_hex, 16)
            gpu_cur = int(gpu_cur_hex, 16) if gpu_cur_hex else gpu_start
            markers.append(("gpu", "#22aa44", gpu_start, gpu_cur))

        for name, color, start, cur in markers:
            x_s = key_to_x(start)
            x_c = key_to_x(cur)
            if x_c < bar_x0 or x_s > bar_x1:
                continue
            x0 = max(bar_x0 + 1, x_s)
            x1 = max(x0 + 2, x_c)
            c.create_rectangle(x0, bar_y0 + 1, x1, bar_y1 - 1, fill=color, outline="")
            tri_x = max(bar_x0 + 1, min(bar_x1 - 1, x_s))
            if bar_x0 <= tri_x <= bar_x1:
                tri_y = bar_y1 + 2
                c.create_polygon(tri_x - 4, tri_y + 8, tri_x + 4, tri_y + 8, tri_x, tri_y,
                                 fill=color, outline="")

        if self._zoom_level > 0.5 and not self._zoom_target:
            for name, color, start, cur in markers:
                xs = key_to_x(start)
                xc = key_to_x(cur)
                if xc < bar_x0 or xs > bar_x1:
                    continue
                start_lbl = _abbrev_hex(hex(start))
                cur_lbl = _abbrev_hex(hex(cur))
                c.create_text(max(bar_x0, xs + 2), bar_y0 - 2, text=start_lbl,
                              anchor=tk.SW, font=("Consolas", 7), fill=color)
                c.create_text(min(w - 2, xc), bar_y0 - 2, text=cur_lbl,
                              anchor=tk.SE, font=("Consolas", 7), fill=color)

        if self._zoom_target:
            zt_s_hex = self.state.get(f"{self._zoom_target}_start_key")
            zt_c_hex = self.state.get(f"{self._zoom_target}_current_key")
            if zt_s_hex and zt_c_hex:
                c.create_text(bar_x0, bar_y1 + 14, text=_abbrev_hex(zt_s_hex),
                              anchor=tk.NW, font=("Consolas", 7), fill="#666")
                c.create_text(bar_x1, bar_y1 + 14, text=_abbrev_hex(zt_c_hex),
                              anchor=tk.NE, font=("Consolas", 7), fill="#666")
        elif self._zoom_level > 0:
            left_lbl = _abbrev_hex(hex(max(0, int(view_start))))
            right_lbl = _abbrev_hex(hex(min(SECP256K1_ORDER, int(view_end))))
            c.create_text(bar_x0, bar_y1 + 14, text=left_lbl,
                          anchor=tk.NW, font=("Consolas", 7), fill="#666")
            c.create_text(bar_x1, bar_y1 + 14, text=right_lbl,
                          anchor=tk.NE, font=("Consolas", 7), fill="#666")

    def _on_scroll(self, event):
        self._zoom_target = None
        self._zoom_target_visible = None
        visible = self._visible_range()
        view_start = self._view_center - visible / 2
        if view_start < 0:
            view_start = 0.0
        bar_w = self._bar_w if self._bar_w > 0 else 1
        frac = (event.x - self._bar_x0) / bar_w
        frac = max(0.0, min(1.0, frac))
        key_at_mouse = view_start + frac * visible

        if event.delta > 0:
            if self._zoom_level < _MAX_ZOOM:
                self._zoom_level += 1
        else:
            self._zoom_level = max(0, self._zoom_level - 1)

        new_visible = self._visible_range()
        self._view_center = key_at_mouse + new_visible * (0.5 - frac)
        self._clamp_view_center()
        self._zoom_out_btn.config(state=tk.NORMAL if self._zoom_level > 0 else tk.DISABLED)
        self._draw_keyspace()

    def _on_drag_start(self, event):
        self._zoom_target = None
        self._zoom_target_visible = None
        self._drag_data = (event.x, self._view_center)

    def _on_drag(self, event):
        if not self._drag_data or self._zoom_level <= 0:
            return
        start_x, start_center = self._drag_data
        dx = event.x - start_x
        bar_w = self._bar_w if self._bar_w > 0 else 1
        visible = self._visible_range()
        key_shift = dx / bar_w * visible
        self._view_center = start_center - key_shift
        self._clamp_view_center()
        self._draw_keyspace()

    def _on_drag_end(self, event):
        self._drag_data = None

    def _zoom_to(self, target):
        if target == "cpu":
            start_hex = self.state.get("cpu_start_key")
            cur_hex = self.state.get("cpu_current_key")
        else:
            start_hex = self.state.get("gpu_start_key")
            cur_hex = self.state.get("gpu_current_key")
        if not start_hex or not cur_hex:
            return
        start = int(start_hex, 16)
        cur = int(cur_hex, 16)
        range_size = max(1, cur - start)
        self._zoom_target = target
        self._zoom_target_visible = max(100.0, float(range_size) / 0.8)
        self._zoom_level = _MAX_ZOOM
        self._view_center = float(start + cur) / 2
        self._clamp_view_center()
        self._zoom_out_btn.config(state=tk.NORMAL)
        self._draw_keyspace()

    def _reset_zoom(self):
        self._zoom_target = None
        self._zoom_target_visible = None
        self._zoom_level = 0.0
        self._view_center = float(SECP256K1_ORDER) / 2
        self._zoom_out_btn.config(state=tk.DISABLED)
        self._draw_keyspace()

    def _on_stats_cpu_util_change(self, _value=None):
        pct = clamp_utilization(self._stats_cpu_util_var.get())
        self._stats_cpu_util_label.config(text=f"{pct}%")
        if self.on_cpu_utilization:
            self.on_cpu_utilization(pct)

    def _on_stats_gpu_util_change(self, _value=None):
        pct = clamp_utilization(self._stats_gpu_util_var.get())
        self._stats_gpu_util_label.config(text=f"{pct}%")
        if self.on_gpu_utilization:
            self.on_gpu_utilization(pct)

    def _on_stats_gpu_temp_change(self, *_args):
        if not self.on_gpu_temp_limit:
            return
        for label, val in self.GPU_TEMP_OPTIONS:
            if label == self._stats_gpu_temp_var.get():
                self.on_gpu_temp_limit(val)
                return

    def _on_toggle(self):
        if self.on_toggle:
            self.on_toggle()

    def _on_quit(self):
        self._close()
        if self.on_quit:
            self.on_quit()

    def _fetch_temps(self):
        self._gpu_temp = _get_gpu_temp()
        self._cpu_temp = _get_cpu_temp()

    def _close(self):
        self._closed = True
        self.win.destroy()


class SettingsWindow:
    """Lightweight dialog to change CPU/GPU thread counts without resetting keys."""
    GPU_THREAD_OPTIONS = SetupWindow.GPU_THREAD_OPTIONS
    GPU_TEMP_OPTIONS = SetupWindow.GPU_TEMP_OPTIONS

    def __init__(self, root: tk.Tk, state: dict, on_apply, gpu_available=False, on_cancel=None):
        self.root = root
        self.state = state
        self.on_apply = on_apply
        self.on_cancel = on_cancel

        self.win = tk.Toplevel(root)
        self.win.title("DollaDollaBill - Settings")
        self.win.geometry("400x195")
        self.win.resizable(False, False)
        self.win.protocol("WM_DELETE_WINDOW", self._close)
        self._center(self.win)

        frame = ttk.Frame(self.win, padding=16)
        frame.pack(fill=tk.BOTH, expand=True)

        ttk.Label(frame, text="Hardware Settings", font=("Segoe UI", 14, "bold")).pack(pady=(0, 10))

        hw_frame = ttk.Frame(frame)
        hw_frame.pack(fill=tk.X, pady=(0, 8))

        cores_row = ttk.Frame(hw_frame)
        cores_row.pack(fill=tk.X, pady=(0, 4))
        max_cores = os.cpu_count() or 1
        ttk.Label(cores_row, text="CPU cores:", font=("Segoe UI", 10)).pack(side=tk.LEFT)
        self.cores_var = tk.IntVar(value=state.get("num_cores", max(1, max_cores - 1)))
        ttk.Spinbox(cores_row, from_=0, to=max_cores, textvariable=self.cores_var,
                     width=4, font=("Segoe UI", 10)).pack(side=tk.RIGHT)

        gpu_row = ttk.Frame(hw_frame)
        gpu_row.pack(fill=tk.X, pady=(0, 4))
        ttk.Label(gpu_row, text="GPU threads:", font=("Segoe UI", 10)).pack(side=tk.LEFT)
        if gpu_available:
            cur_gpu = state.get("num_gpu_threads", 0)
            default_label = "Off"
            for label, val in self.GPU_THREAD_OPTIONS:
                if val == cur_gpu:
                    default_label = label
                    break
            self.gpu_var = tk.StringVar(value=default_label)
            ttk.Combobox(gpu_row, textvariable=self.gpu_var, width=6,
                         values=[l for l, _ in self.GPU_THREAD_OPTIONS],
                         state="readonly", font=("Segoe UI", 10)).pack(side=tk.RIGHT)
        else:
            self.gpu_var = tk.StringVar(value="Off")
            ttk.Label(gpu_row, text="(no CUDA)", font=("Segoe UI", 9),
                      foreground="gray").pack(side=tk.RIGHT)

        temp_row = ttk.Frame(hw_frame)
        temp_row.pack(fill=tk.X)
        ttk.Label(temp_row, text="GPU temp limit:", font=("Segoe UI", 10)).pack(side=tk.LEFT)
        cur_temp = state.get("gpu_temp_limit", 0)
        default_temp_label = "Off"
        for label, val in self.GPU_TEMP_OPTIONS:
            if val == cur_temp:
                default_temp_label = label
                break
        self.gpu_temp_var = tk.StringVar(value=default_temp_label)
        if gpu_available:
            ttk.Combobox(temp_row, textvariable=self.gpu_temp_var, width=6,
                         values=[l for l, _ in self.GPU_TEMP_OPTIONS],
                         state="readonly", font=("Segoe UI", 10)).pack(side=tk.RIGHT)
        else:
            ttk.Label(temp_row, text="(no CUDA)", font=("Segoe UI", 9),
                      foreground="gray").pack(side=tk.RIGHT)

        btn_frame = ttk.Frame(frame)
        btn_frame.pack(fill=tk.X, pady=(8, 0))
        ttk.Button(btn_frame, text="Apply", command=self._apply).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(btn_frame, text="Cancel", command=self._close).pack(side=tk.RIGHT)

        self.win.grab_set()
        self.win.focus_force()

    def _center(self, window):
        window.update_idletasks()
        w, h = window.winfo_width(), window.winfo_height()
        x = (window.winfo_screenwidth() - w) // 2
        y = (window.winfo_screenheight() - h) // 2
        window.geometry(f"+{x}+{y}")

    def _gpu_temp_limit_value(self) -> int:
        for label, val in self.GPU_TEMP_OPTIONS:
            if label == self.gpu_temp_var.get():
                return val
        return 0

    def _apply(self):
        num_cores = self.cores_var.get()
        gpu_threads = 0
        for label, val in self.GPU_THREAD_OPTIONS:
            if label == self.gpu_var.get():
                gpu_threads = val
                break
        if num_cores == 0 and gpu_threads == 0:
            messagebox.showwarning("No Hardware",
                                   "Select at least one CPU core or enable GPU threads.",
                                   parent=self.win)
            return
        gpu_temp_limit = self._gpu_temp_limit_value()
        self.win.destroy()
        self.on_apply(num_cores, gpu_threads, gpu_temp_limit)

    def _close(self):
        self.win.destroy()
        if self.on_cancel:
            self.on_cancel()


class ManageKeysWindow:
    def __init__(self, root: tk.Tk, wallets: list, key_history: list,
                 on_apply, on_cancel=None, on_save_history=None):
        self.root = root
        self.on_apply = on_apply
        self.on_cancel = on_cancel
        self.key_history = key_history
        self.on_save_history = on_save_history

        self.win = tk.Toplevel(root)
        self.win.title("DollaDollaBill - Manage Keys")
        self.win.geometry("520x400")
        self.win.resizable(False, False)
        self.win.protocol("WM_DELETE_WINDOW", self._on_close)
        self._center(self.win)

        frame = ttk.Frame(self.win, padding=16)
        frame.pack(fill=tk.BOTH, expand=True)

        ttk.Label(frame, text="Manage Target Keys", font=("Segoe UI", 14, "bold")).pack(pady=(0, 4))
        ttk.Label(frame, text="Add or remove wallet addresses for the current run.",
                  font=("Segoe UI", 9), foreground="gray").pack(pady=(0, 8))

        entry_frame = ttk.Frame(frame)
        entry_frame.pack(fill=tk.X)
        self.entry = ttk.Entry(entry_frame, font=("Consolas", 10))
        self.entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        self.entry.bind("<Return>", lambda e: self._add_address())
        ttk.Button(entry_frame, text="Add", command=self._add_address).pack(side=tk.RIGHT)

        hist_frame = ttk.Frame(frame)
        hist_frame.pack(fill=tk.X, pady=(4, 0))
        ttk.Button(hist_frame, text="Key History", command=self._show_history).pack(side=tk.LEFT)

        self.listbox = tk.Listbox(frame, font=("Consolas", 9), height=12, selectmode=tk.SINGLE)
        self.listbox.pack(fill=tk.BOTH, expand=True, pady=(4, 4))
        for w in wallets:
            self.listbox.insert(tk.END, w)

        btn_frame = ttk.Frame(frame)
        btn_frame.pack(fill=tk.X, pady=(4, 0))
        ttk.Button(btn_frame, text="Remove Selected", command=self._remove_selected).pack(side=tk.LEFT)
        ttk.Button(btn_frame, text="Apply", command=self._apply).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(btn_frame, text="Cancel", command=self._on_close).pack(side=tk.RIGHT)

        self.win.grab_set()
        self.win.focus_force()

    def _center(self, window):
        window.update_idletasks()
        w, h = window.winfo_width(), window.winfo_height()
        x = (window.winfo_screenwidth() - w) // 2
        y = (window.winfo_screenheight() - h) // 2
        window.geometry(f"+{x}+{y}")

    def _show_history(self):
        if not self.key_history:
            messagebox.showinfo("Key History", "No addresses in history yet.", parent=self.win)
            return
        current = list(self.listbox.get(0, tk.END))
        KeyHistoryWindow(self.win, self.key_history, self._add_from_history,
                         on_save=self.on_save_history, current_wallets=current)

    def _add_from_history(self, addresses):
        existing = set(self.listbox.get(0, tk.END))
        for addr in addresses:
            if addr not in existing:
                self.listbox.insert(tk.END, addr)
                existing.add(addr)

    def _add_address(self):
        addr = self.entry.get().strip()
        if not addr:
            return
        if not validate_bitcoin_address(addr):
            messagebox.showwarning("Invalid Address",
                                   f"'{addr}' does not look like a valid Bitcoin address.\n\n"
                                   "Expected formats:\n  1... (P2PKH)\n  3... (P2SH)\n  bc1q... (Bech32)",
                                   parent=self.win)
            return
        if not is_searchable_address(addr):
            messagebox.showwarning("Unsupported Address",
                                   f"'{addr}' is a valid address but cannot be searched by this tool.\n\n"
                                   "Taproot (bc1p...) and other bech32m addresses do not use a key "
                                   "hash that can be brute-forced.",
                                   parent=self.win)
            return
        existing = list(self.listbox.get(0, tk.END))
        if addr in existing:
            messagebox.showinfo("Duplicate", "This address is already in the list.", parent=self.win)
            return
        self.listbox.insert(tk.END, addr)
        self.entry.delete(0, tk.END)

    def _remove_selected(self):
        sel = self.listbox.curselection()
        if sel:
            self.listbox.delete(sel[0])

    def _apply(self):
        wallets = list(self.listbox.get(0, tk.END))
        if not wallets:
            messagebox.showwarning("No Wallets", "Please add at least one wallet address.", parent=self.win)
            return
        self.win.destroy()
        self.on_apply(wallets)

    def _on_close(self):
        self.win.destroy()
        if self.on_cancel:
            self.on_cancel()


class AlertWindow:
    def __init__(self, root: tk.Tk, address: str, private_key_hex: str, on_dismiss=None):
        self.root = root
        self.on_dismiss = on_dismiss
        self._sound_thread = None

        self.win = tk.Toplevel(root)
        self.win.title("Status")
        self.win.geometry("450x220")
        self.win.resizable(False, False)
        self.win.attributes("-topmost", True)
        self.win.protocol("WM_DELETE_WINDOW", lambda: None)
        self._center(self.win)

        frame = ttk.Frame(self.win, padding=20)
        frame.pack(fill=tk.BOTH, expand=True)

        ttk.Label(frame, text="Device Found!", font=("Segoe UI", 22, "bold"), foreground="green").pack(pady=(0, 4))
        ttk.Label(frame, text="Please Notify Trevor!", font=("Segoe UI", 16)).pack(pady=(0, 16))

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
        if self.on_dismiss:
            self.on_dismiss()


class UpdateAvailableWindow:
    """Shown at startup when the running build doesn't match GitHub's latest."""

    def __init__(self, root: tk.Tk, message: str, github_url: str, on_continue, on_quit):
        self.on_continue = on_continue
        self.on_quit = on_quit
        self.github_url = github_url

        self.win = tk.Toplevel(root)
        self.win.title("DollaDollaBill - Update Available")
        self.win.resizable(False, False)
        self.win.attributes("-topmost", True)
        self.win.protocol("WM_DELETE_WINDOW", self._quit)

        frame = ttk.Frame(self.win, padding=20)
        frame.pack(fill=tk.BOTH, expand=True)

        ttk.Label(frame, text="Not Running the Latest Version",
                  font=("Segoe UI", 14, "bold"), foreground="#b36b00").pack(anchor=tk.W, pady=(0, 10))
        ttk.Label(frame, text=message, font=("Consolas", 9), justify=tk.LEFT,
                  wraplength=460).pack(anchor=tk.W, pady=(0, 10))
        ttk.Label(frame, text="Pull the latest code, rebuild, and reinstall to update.",
                  font=("Segoe UI", 10)).pack(anchor=tk.W, pady=(0, 16))

        buttons = ttk.Frame(frame)
        buttons.pack(fill=tk.X)
        ttk.Button(buttons, text="Quit", command=self._quit).pack(side=tk.RIGHT)
        ttk.Button(buttons, text="Continue Anyway", command=self._continue).pack(side=tk.RIGHT, padx=(0, 8))
        ttk.Button(buttons, text="Open GitHub", command=self._open_github).pack(side=tk.LEFT)

        self.win.update_idletasks()
        w, h = self.win.winfo_width(), self.win.winfo_height()
        x = (self.win.winfo_screenwidth() - w) // 2
        y = (self.win.winfo_screenheight() - h) // 2
        self.win.geometry(f"+{x}+{y}")
        self.win.focus_force()
        self.win.grab_set()

    def _open_github(self):
        import webbrowser
        webbrowser.open(self.github_url)

    def _continue(self):
        self.win.destroy()
        self.on_continue()

    def _quit(self):
        self.win.destroy()
        self.on_quit()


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
