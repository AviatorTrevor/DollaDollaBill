import threading

import pystray
from PIL import Image, ImageDraw, ImageFont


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
                 on_settings=None, on_manage_keys=None):
        self.on_toggle = on_toggle
        self.on_stats = on_stats
        self.on_restart = on_restart
        self.on_quit = on_quit
        self.get_status = get_status
        self.on_settings = on_settings
        self.on_manage_keys = on_manage_keys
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
            pystray.MenuItem(lambda _: self._toggle_label(), self.on_toggle, default=True),
            pystray.MenuItem("Stats", self.on_stats),
        ]
        if self.on_manage_keys:
            items.append(pystray.MenuItem("Manage Keys", self.on_manage_keys))
        if self.on_settings:
            items.append(pystray.MenuItem("Settings", self.on_settings))
        items += [
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Restart", self.on_restart),
            pystray.MenuItem("Quit", self.on_quit),
        ]
        return pystray.Menu(*items)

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
