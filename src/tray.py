import threading

import pystray
from PIL import Image, ImageDraw, ImageFont

from src.throttle import UTILIZATION_PRESETS

GPU_TEMP_PRESETS = [0, 50, 55, 60, 65, 70, 75, 80, 85, 90]


def _create_icon_image(running=False):
    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    bg = (34, 139, 34) if running else (218, 165, 32)
    draw.ellipse([2, 2, size - 2, size - 2], fill=bg)

    try:
        font = ImageFont.truetype("C:/Windows/Fonts/arialbd.ttf", 38)
    except OSError:
        font = ImageFont.load_default()
    bbox = draw.textbbox((0, 0), "$", font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    x = (size - tw) // 2 - bbox[0]
    y = (size - th) // 2 - bbox[1]
    draw.text((x, y), "$", fill="white", font=font)
    return img


class TrayIcon:
    def __init__(self, on_toggle, on_stats, on_restart, on_quit, get_status,
                 on_settings=None, on_manage_keys=None,
                 on_cpu_utilization=None, get_cpu_utilization=None,
                 on_gpu_utilization=None, get_gpu_utilization=None,
                 on_gpu_temp_limit=None, get_gpu_temp_limit=None):
        self.on_toggle = on_toggle
        self.on_stats = on_stats
        self.on_restart = on_restart
        self.on_quit = on_quit
        self.get_status = get_status
        self.on_settings = on_settings
        self.on_manage_keys = on_manage_keys
        self.on_cpu_utilization = on_cpu_utilization
        self.get_cpu_utilization = get_cpu_utilization
        self.on_gpu_utilization = on_gpu_utilization
        self.get_gpu_utilization = get_gpu_utilization
        self.on_gpu_temp_limit = on_gpu_temp_limit
        self.get_gpu_temp_limit = get_gpu_temp_limit
        self.icon = None
        self._thread = None

    def _menu(self):
        status = self.get_status()
        if status == "running":
            toggle_text = "Pause"
        elif status == "paused":
            toggle_text = "Resume"
        else:
            toggle_text = "Start"

        items = [
            pystray.MenuItem(lambda _: self._toggle_label(), self.on_toggle),
            pystray.MenuItem("Stats", self.on_stats, default=True),
        ]
        if self.on_manage_keys:
            items.append(pystray.MenuItem("Manage Keys", self.on_manage_keys))
        if self.on_settings:
            items.append(pystray.MenuItem("Settings", self.on_settings))
        if self.on_cpu_utilization and self.get_cpu_utilization:
            items.append(pystray.MenuItem(
                lambda _: f"CPU Util: {self.get_cpu_utilization()}%", self._cpu_utilization_menu()))
        if self.on_gpu_utilization and self.get_gpu_utilization:
            items.append(pystray.MenuItem(
                lambda _: f"GPU Util: {self.get_gpu_utilization()}%", self._gpu_utilization_menu()))
        if self.on_gpu_temp_limit and self.get_gpu_temp_limit:
            items.append(pystray.MenuItem(
                lambda _: self._gpu_temp_label(), self._gpu_temp_menu()))
        items += [
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Restart", self.on_restart),
            pystray.MenuItem("Quit", self.on_quit),
        ]
        return pystray.Menu(*items)

    def _cpu_utilization_menu(self):
        items = []
        for pct in UTILIZATION_PRESETS:
            items.append(pystray.MenuItem(
                f"{pct}%",
                self._cpu_utilization_action(pct),
                checked=lambda _item, p=pct: self.get_cpu_utilization() == p,
                radio=True,
            ))
        return pystray.Menu(*items)

    def _cpu_utilization_action(self, pct):
        def action():
            self.on_cpu_utilization(pct)
        return action

    def _gpu_utilization_menu(self):
        items = []
        for pct in UTILIZATION_PRESETS:
            items.append(pystray.MenuItem(
                f"{pct}%",
                self._gpu_utilization_action(pct),
                checked=lambda _item, p=pct: self.get_gpu_utilization() == p,
                radio=True,
            ))
        return pystray.Menu(*items)

    def _gpu_utilization_action(self, pct):
        def action():
            self.on_gpu_utilization(pct)
        return action

    def _gpu_temp_label(self):
        limit = self.get_gpu_temp_limit()
        return f"GPU Temp Limit: {'Off' if limit == 0 else f'{limit}°C'}"

    def _gpu_temp_menu(self):
        items = []
        for temp in GPU_TEMP_PRESETS:
            label = "Off" if temp == 0 else f"{temp}°C"
            items.append(pystray.MenuItem(
                label,
                self._gpu_temp_action(temp),
                checked=lambda _item, t=temp: self.get_gpu_temp_limit() == t,
                radio=True,
            ))
        return pystray.Menu(*items)

    def _gpu_temp_action(self, temp):
        def action():
            self.on_gpu_temp_limit(temp)
        return action

    def refresh_menu(self):
        """Rebuild the menu so its check marks and labels show changes made outside the menu."""
        if self.icon:
            self.icon.update_menu()

    def _toggle_label(self):
        status = self.get_status()
        if status == "running":
            return "Pause"
        if status == "paused":
            return "Resume"
        return "Start"

    def _tooltip(self):
        status = self.get_status()
        return f"DollaDollaBill [{status.upper()}]"

    def start(self):
        running = self.get_status() == "running"
        self.icon = pystray.Icon(
            "DollaDollaBill",
            _create_icon_image(running),
            self._tooltip(),
            self._menu(),
        )
        self._thread = threading.Thread(target=self.icon.run, daemon=True)
        self._thread.start()

    def update_icon(self):
        if self.icon:
            running = self.get_status() == "running"
            self.icon.icon = _create_icon_image(running)
            self.icon.title = self._tooltip()

    def stop(self):
        if self.icon:
            self.icon.stop()
            self.icon = None
