"""Shared pieces of the utilization setting.

utilization_pct is the share of time each compute worker may be busy: 100 means no throttling.
Below 100, a worker that has been busy for a while rests for the idle share that keeps its busy
fraction at that percentage, which leaves the rest of the CPU or GPU time free for other programs.
"""

import time

UTILIZATION_MIN = 5
UTILIZATION_MAX = 100
UTILIZATION_STEP = 5
UTILIZATION_DEFAULT = UTILIZATION_MAX
UTILIZATION_PRESETS = (10, 25, 50, 60, 70, 80, 90, 100)

# Python-side workers measure busy time in windows this long and rest once per window.
THROTTLE_WINDOW_SEC = 0.010
_SLEEP_STEP_SEC = 0.05


def clamp_utilization(value) -> int:
    """Return value as a whole percentage between UTILIZATION_MIN and UTILIZATION_MAX, in steps."""
    try:
        pct = int(round(float(value) / UTILIZATION_STEP)) * UTILIZATION_STEP
    except (TypeError, ValueError):
        return UTILIZATION_DEFAULT
    return max(UTILIZATION_MIN, min(UTILIZATION_MAX, pct))


def idle_seconds(busy_sec: float, utilization_pct: int) -> float:
    """Idle time that should follow busy_sec of work so the busy share equals utilization_pct."""
    if utilization_pct >= UTILIZATION_MAX:
        return 0.0
    pct = max(1, utilization_pct)
    return busy_sec * (UTILIZATION_MAX - pct) / pct


def throttle_sleep(busy_sec: float, utilization_pct: int, should_stop) -> None:
    """Rest for idle_seconds(busy_sec, utilization_pct), in short steps so a stop is noticed quickly."""
    idle = idle_seconds(busy_sec, utilization_pct)
    if idle <= 0:
        return
    deadline = time.monotonic() + idle
    while not should_stop():
        left = deadline - time.monotonic()
        if left <= 0:
            return
        time.sleep(min(left, _SLEEP_STEP_SEC))
