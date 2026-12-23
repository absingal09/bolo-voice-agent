"""Loop 1: keep one up-to-date picture of the active window ready at all times.

Runs in its own thread, because capture and image encoding would block the async loop.
Only the newest snapshot is kept. The model never works through a backlog of old frames."""
import io
import threading
import time
from dataclasses import dataclass, field

import mss
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from agent import win


@dataclass(frozen=True)
class Snapshot:
    version: int
    hwnd: int
    title: str
    rect: tuple
    elements: tuple
    jpeg: bytes          # the window with a number drawn on each control
    taken_at: float
    pixels: np.ndarray = field(repr=False, compare=False, default=None)
    others: tuple = ()   # titles of the other open windows


# Browsers list a page's controls a moment after drawing it, when the picture no longer changes. So the
# list is read again this many seconds after each change. YouTube's search box was missing without this.
RECHECKS = (0.2, 0.6, 1.5, 3.0)


def shrink(pixels):
    return pixels[::8, ::8].astype(np.int16)


def changed(a, b, threshold):
    if a is None or a.shape != b.shape:
        return True
    return float((np.abs(a - b).max(axis=2) > 24).mean()) > threshold


def blank(pixels, rect, area):
    if area:
        x0, y0 = max(0, area[0] - rect[0]), max(0, area[1] - rect[1])
        x1, y1 = area[2] - rect[0], area[3] - rect[1]
        if x1 > x0 and y1 > y0:
            pixels = pixels.copy()
            pixels[y0:y1, x0:x1] = 128
    return pixels


def annotate(image, elements, rect, width):
    scale = min(1.0, width / image.width)
    if scale < 1:
        image = image.resize((round(image.width * scale), round(image.height * scale)), Image.BILINEAR)
    draw, font = ImageDraw.Draw(image), ImageFont.load_default(size=13)
    for number, element in enumerate(elements, 1):
        x = max(0, (element.rect[0] - rect[0]) * scale)
        y = max(0, (element.rect[1] - rect[1]) * scale)
        w = 6 + 8 * len(str(number))
        draw.rectangle((x, y, x + w, y + 15), fill="#dc2626")
        draw.text((x + w / 2, y + 8), str(number), fill="white", font=font, anchor="mm")
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=75)
    return buffer.getvalue()


class Observer(threading.Thread):
    def __init__(self, config, panel=None):
        super().__init__(daemon=True, name="observe")
        self.config, self.panel = config, panel
        self.covered = None  # what our panel hid when `latest` was taken
        self.latest = None
        self.checked_at = 0.0  # when the screen was last confirmed to match `latest`
        self.frames = self.snapshots = 0
        self.torn = 0  # screens that changed while we were reading them
        self.last_error = None
        self.stopping = threading.Event()
        self.ready = threading.Event()

    def run(self):
        scanner, reference, last_hwnd, rescan_at, rechecks = win.Scanner(), None, None, 0.0, []
        with mss.MSS() as screen:
            while not self.stopping.is_set():
                started = time.perf_counter()
                try:
                    hwnd = self.config.watch_window or win.foreground()
                    rect = win.window_rect(hwnd) if hwnd else None
                    if rect:
                        full = screen.monitors[0]
                        rect = (max(rect[0], full["left"]), max(rect[1], full["top"]),
                                min(rect[2], full["left"] + full["width"]), min(rect[3], full["top"] + full["height"]))
                    if rect and rect[2] - rect[0] > 40 and rect[3] - rect[1] > 40:
                        grab = lambda: self._grab(screen, rect)
                        pixels = grab()
                        self.frames += 1
                        small = self._comparable(pixels, rect)
                        uncovered = self.panel and self.covered and self.covered != self.panel.rect == self.panel.small_rect
                        if (hwnd != last_hwnd or changed(reference, small, self.config.change_threshold)
                                or started > rescan_at > 0 or uncovered):
                            complete = self._publish(scanner, hwnd, rect, pixels, grab)
                            rescan_at = 0.0 if complete else time.perf_counter() + 0.2
                            reference, last_hwnd = self._comparable(self.latest.pixels, rect), hwnd
                            rechecks = [time.perf_counter() + wait for wait in RECHECKS]
                        elif rechecks and started > rechecks[0]:
                            rechecks.pop(0)
                            if self._controls_differ(scanner, hwnd):
                                self._publish(scanner, hwnd, rect, pixels, grab)
                                reference = self._comparable(self.latest.pixels, rect)
                        self.checked_at = started
                        self.ready.set()
                except (mss.ScreenShotError, OSError) as error:
                    self.last_error = error  # locked screen or a window that just closed; try again next frame
                self.stopping.wait(max(0.0, 1 / self.config.max_fps - (time.perf_counter() - started)))

    def _grab(self, screen, rect):
        shot = screen.grab(rect)
        pixels = np.frombuffer(shot.raw, np.uint8).reshape(shot.height, shot.width, 4)[:, :, :3]
        return self._hide(pixels, rect)

    def _hide(self, pixels, rect):
        """Blanks our own status panel, so the model doesn't read it."""
        return blank(pixels, rect, self.panel and self.panel.rect)

    def _comparable(self, pixels, rect):
        """A small copy for spotting changes. It leaves out everywhere the panel can be, so that
        the panel opening, moving and closing never counts as a change."""
        return shrink(blank(pixels, rect, self.panel and self.panel.area))

    def _controls_differ(self, scanner, hwnd):
        found = scanner.scan(hwnd, self.config.max_elements)
        return bool(found) and tuple(found) != self.latest.elements

    def _publish(self, scanner, hwnd, rect, pixels, grab):
        """Returns False if the controls couldn't be read. The screenshot is still usable without them."""
        # Reading the controls takes a moment. If the screen moved meanwhile, the numbers would be drawn
        # on the wrong controls, so the picture and the list must come from the same screen.
        for _ in range(4):
            taken_at, self.covered = time.perf_counter(), self.panel and self.panel.rect
            found = scanner.scan(hwnd, self.config.max_elements)
            after = grab()
            if not changed(self._comparable(pixels, rect), self._comparable(after, rect), self.config.change_threshold):
                break
            pixels = after
            self.torn += 1
        elements = tuple(found or ())
        image = Image.fromarray(pixels[:, :, ::-1])
        self.snapshots += 1
        self.latest = Snapshot(self.snapshots, hwnd, win.title(hwnd), rect, elements,
                               annotate(image, elements, rect, self.config.image_width), taken_at, pixels,
                               tuple(name for other, name in win.windows() if other != hwnd))
        return bool(found)

    def stop(self):
        self.stopping.set()
