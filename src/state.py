import json
import os
import threading
import time

STATE_DIR = os.path.join(os.getenv("APPDATA", os.path.expanduser("~")), "DollaDollaBill")
STATE_FILE = os.path.join(STATE_DIR, "state.json")
FOUND_KEYS_FILE = os.path.join(STATE_DIR, "found_keys.txt")

DEFAULT_STATE = {
    "wallets": [],
    "start_key": None,
    "current_key": None,
    "total_guesses": 0,
    "total_guess_time_ns": 0,
    "total_check_time_ns": 0,
    "total_runtime_sec": 0.0,
    "found_keys": {},
    "status": "idle",
    "checked_ranges": [],
    "key_history": [],
    "utilization_pct": 100,
    "gpu_temp_limit": 0,
}

# The monitor thread and tray callbacks both save; serialize them so the temp file is not shared.
_save_lock = threading.Lock()


def _ensure_dir():
    os.makedirs(STATE_DIR, exist_ok=True)


def load_state() -> dict:
    _ensure_dir()
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r") as f:
                state = json.load(f)
            for key, default in DEFAULT_STATE.items():
                if key not in state:
                    state[key] = default.copy() if isinstance(default, (list, dict)) else default
            return state
        except (json.JSONDecodeError, OSError):
            pass
    return {k: (v.copy() if isinstance(v, (list, dict)) else v) for k, v in DEFAULT_STATE.items()}


def save_state(state: dict):
    _ensure_dir()
    temp = STATE_FILE + ".tmp"
    with _save_lock:
        try:
            with open(temp, "w") as f:
                json.dump(state, f, indent=2)
            os.replace(temp, STATE_FILE)
        except OSError:
            pass


def update_key_history(state: dict, wallets: list[str]):
    history = state.setdefault("key_history", [])
    existing = {entry["address"] for entry in history}
    for addr in wallets:
        if addr not in existing:
            history.append({"address": addr, "label": ""})
            existing.add(addr)


def save_found_key(address: str, private_key_hex: str, all_addresses: dict | None = None):
    _ensure_dir()
    with open(FOUND_KEYS_FILE, "a") as f:
        timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
        f.write(f"{'=' * 60}\n")
        f.write(f"FOUND: {timestamp}\n")
        f.write(f"Matched Address: {address}\n")
        f.write(f"Private Key (hex): {private_key_hex}\n")
        if all_addresses:
            f.write("All derived addresses:\n")
            for atype, addr in all_addresses.items():
                f.write(f"  {atype}: {addr}\n")
        f.write(f"{'=' * 60}\n\n")
