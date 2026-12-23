"""The status panel: a small pill in the bottom right corner that opens while you speak.

It is drawn with Pillow into a layered window, which gives smooth edges and a real shadow. It never takes
focus, and clicks pass straight through it, except on the language tag. The agent can't see it (see Observer._hide)."""
import ctypes
import math
import queue
import re
import threading
import time
from ctypes import wintypes
from functools import lru_cache

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

SURFACE, TEXT, MUTED = (20, 22, 28), (245, 246, 248), (152, 158, 170)
CORAL, GREEN, AMBER, BLUE = (255, 122, 89), (94, 214, 160), (247, 190, 84), (125, 170, 255)
OPEN, SMALL_HEIGHT = (560, 84), 44     # size of the pill, before display scaling
MARGIN = 28                            # room around the pill for its shadow
COLLAPSE_AFTER = 4.0                   # seconds of quiet before it shrinks again
COLORS = {"ready": MUTED, "listening": CORAL, "thinking": BLUE, "done": GREEN, "problem": AMBER, "paused": AMBER, "starting": MUTED, "offline": AMBER}
RESTING = {"ready": "Ready", "paused": "Paused", "starting": "Starting", "offline": "Reconnecting"}


@lru_cache(None)
def font(size, bold=False):
    name = "seguisb.ttf" if bold else "segoeui.ttf"
    try:
        return ImageFont.truetype(name, size)
    except OSError:
        return ImageFont.load_default(size)


class HindiFont:
    """Pillow puts Hindi vowel signs in the wrong place, so Windows draws the text instead."""

    def __init__(self, size, bold):
        self.size, self.bold = size, bold

    def getlength(self, text):
        return self.mask(text).width

    @lru_cache(512)
    def mask(self, text):
        g, handle = ctypes.WinDLL("gdi32"), ctypes.c_void_p
        for name in ("CreateCompatibleDC", "CreateDIBSection", "SelectObject", "CreateFontW"):
            getattr(g, name).restype = handle
        g.CreateFontW.argtypes = [ctypes.c_int] * 5 + [wintypes.DWORD] * 8 + [wintypes.LPCWSTR]
        g.CreateDIBSection.argtypes = [handle, handle, wintypes.UINT, handle, handle, wintypes.DWORD]
        dc = handle(g.CreateCompatibleDC(None))
        face = handle(g.CreateFontW(-self.size * 4, 0, 0, 0, 600 if self.bold else 400, 0, 0, 0, 1, 0, 0, 4, 0, "Nirmala UI"))
        g.SelectObject(dc, face)
        size, count = wintypes.SIZE(), len(text.encode("utf-16-le")) // 2
        g.GetTextExtentPoint32W(dc, text, count, ctypes.byref(size))
        width, height, bits = max(1, size.cx), max(1, size.cy), handle()
        bitmap = handle(g.CreateDIBSection(dc, ctypes.byref(_Bitmap(40, width, -height, 1, 32)), 0, ctypes.byref(bits), None, 0))
        g.SelectObject(dc, bitmap)
        g.SetBkMode(dc, 1)
        g.SetTextColor(dc, 0xFFFFFF)
        g.TextOutW(dc, 0, 0, text, count)
        g.GdiFlush()
        pixels = np.frombuffer(ctypes.string_at(bits, width * height * 4), np.uint8).reshape(height, width, 4)[:, :, 1]
        g.DeleteDC(dc)
        g.DeleteObject(bitmap)
        g.DeleteObject(face)
        return Image.fromarray(pixels).resize((max(1, width // 4), max(1, height // 4)), Image.LANCZOS)  # smooth edges


hindi_font = lru_cache(None)(HindiFont)


def pick(text, size, bold=False):
    return (hindi_font if any("\u0900" <= c <= "\u097f" for c in text) else font)(size, bold)


def write(image, x, middle, text, face, color, centered=False):
    """Draws one line of text, vertically centred on `middle`."""
    if isinstance(face, HindiFont):
        mask = face.mask(text)
        layer = Image.new("RGBA", mask.size, color + (255,))
        layer.putalpha(mask)
        image.alpha_composite(layer, (round(x - mask.width / 2 if centered else x), round(middle - mask.height / 2)))
    else:
        ImageDraw.Draw(image).text((x, middle), text, fill=color, font=face, anchor="mm" if centered else "lm")


def fit(text, face, width, keep_end=False):
    """Shortens text to a width. While the user is speaking, the newest words matter most."""
    if face.getlength(text) <= width:
        return text
    while text and face.getlength("…" + text) > width:
        shorter = text.partition(" ")[2] if keep_end else text.rpartition(" ")[0]
        text = shorter or (text[1:] if keep_end else text[:-1])  # whole words, unless one word is too long
    return "…" + text if keep_end else text.rstrip(" ,.-|") + "…"


def friendly(description):
    """'click button "Save"' -> 'Clicked Save'"""
    if m := re.match(r'(click|double|right) [\w ]+? "(.*?)"', description):
        return {"click": "Clicked ", "double": "Double-clicked ", "right": "Right-clicked "}[m[1]] + m[2]
    description = re.sub(r'(played|results for) "(.*)"', r"\1 \2", description)
    description = re.sub(r'(closed the (?:tab|window)|switched to|typed) "(.*)"', r"\1 \2", description)
    return description[:1].upper() + description[1:]


@lru_cache(64)
def surface(width, height, scale):
    """The empty pill with its shadow and hairline border."""
    k, margin = 3, round(MARGIN * scale)
    size = (width + 2 * margin, height + 2 * margin)
    radius = min(height / 2, 24 * scale)

    def shape(inset=0.0):
        mask = Image.new("L", (size[0] * k, size[1] * k))
        ImageDraw.Draw(mask).rounded_rectangle(
            [(margin + inset) * k, (margin + inset) * k, (margin + width - inset) * k - 1, (margin + height - inset) * k - 1],
            (radius - inset) * k, fill=255)
        return mask.resize(size, Image.LANCZOS)

    shadow = Image.new("L", size)
    shadow.paste(shape(), (0, round(6 * scale)))
    shadow = shadow.filter(ImageFilter.GaussianBlur(10 * scale)).point(lambda a: a * 0.42)
    image = Image.merge("RGBA", [Image.new("L", size)] * 3 + [shadow])
    image.alpha_composite(Image.composite(Image.new("RGBA", size, (62, 66, 78, 255)), Image.new("RGBA", size), shape()))
    image.alpha_composite(Image.composite(Image.new("RGBA", size, SURFACE + (255,)), Image.new("RGBA", size), shape(1.0 * scale)))
    return image


def draw_icon(state, level, clock, size):
    """A square picture that shows the state: voice bars, thinking dots, a tick, an exclamation or a pause sign."""
    k = 3
    n, color = size * k, COLORS[state]
    image = Image.new("RGBA", (n, n))
    draw = ImageDraw.Draw(image)
    if state == "listening":
        for i in range(5):
            wave = 0.55 + 0.45 * math.sin(clock * 9 + i * 1.35)
            tall = n * (0.14 + 0.72 * min(1, level) * wave * (1 - 0.18 * abs(i - 2)))
            x, w = n * (0.14 + i * 0.18), n * 0.095
            draw.rounded_rectangle([x - w / 2, (n - tall) / 2, x + w / 2, (n + tall) / 2], w / 2, fill=color)
    elif state in ("thinking", "starting", "offline"):
        for i in range(3):
            lift = max(0.0, math.sin(clock * 6 - i * 0.8))
            r, x, y = n * 0.075, n * (0.27 + i * 0.23), n * (0.54 - 0.13 * lift)
            draw.ellipse([x - r, y - r, x + r, y + r], fill=color + (round(130 + 125 * lift),))
    elif state == "ready":
        r = n * 0.15
        draw.ellipse([n / 2 - r, n / 2 - r, n / 2 + r, n / 2 + r], fill=GREEN)
    else:
        r = n * 0.42
        draw.ellipse([n / 2 - r, n / 2 - r, n / 2 + r, n / 2 + r], fill=color + (46,))
        w = round(n * 0.085)
        if state == "done":
            points = [(n * 0.32, n * 0.51), (n * 0.45, n * 0.64), (n * 0.69, n * 0.38)]
            draw.line(points, fill=color, width=w, joint="curve")
            for x, y in points:
                draw.ellipse([x - w / 2, y - w / 2, x + w / 2, y + w / 2], fill=color)
        elif state == "paused":
            for x in (0.41, 0.59):
                draw.rounded_rectangle([n * x - w / 2, n * 0.35, n * x + w / 2, n * 0.65], w / 2, fill=color)
        else:
            draw.rounded_rectangle([(n - w) / 2, n * 0.29, (n + w) / 2, n * 0.56], w / 2, fill=color)
            draw.ellipse([(n - w * 1.2) / 2, n * 0.64, (n + w * 1.2) / 2, n * 0.64 + w * 1.2], fill=color)
    return image.resize((size, size), Image.LANCZOS)


def pill_shape(size, radius, color):
    big = Image.new("RGBA", (size[0] * 3, size[1] * 3))
    ImageDraw.Draw(big).rounded_rectangle([0, 0, size[0] * 3 - 1, size[1] * 3 - 1], radius * 3, fill=color)
    return big.resize(size, Image.LANCZOS)


def tag_box(tag, width, height, openness, scale):
    """Where the language tag is inside the pill: left, top, right, bottom."""
    s = lambda value: round(value * scale)
    w, h, right = round(pick(tag, s(12), True).getlength(tag)) + s(18), s(24), width - s(10 + 10 * openness)
    return right - w, (height - h) // 2, right, (height - h) // 2 + h


def render(state, words="", detail="", ms=None, tag="", hover=False, level=0.0, clock=0.0, openness=1.0, scale=1.0):
    """The whole panel as an RGBA picture. `openness` goes from 0 (small) to 1 (open)."""
    s = lambda value: round(value * scale)
    tag_width = (pick(tag, s(12), True).getlength(tag) + s(26)) / scale if tag else 0
    small = 58 + pick(detail, 14).getlength(detail) + tag_width if openness < 1 else 0
    width, height = s(small + (OPEN[0] - small) * openness), s(SMALL_HEIGHT + (OPEN[1] - SMALL_HEIGHT) * openness)
    image = surface(width, height, scale).copy()
    left, top, middle = s(MARGIN), s(MARGIN), s(MARGIN) + height // 2
    content = Image.new("RGBA", image.size)
    if openness < 0.5:
        face, icon = pick(detail, s(14)), s(24)
        content.paste(draw_icon(state, level, clock, icon), (left + s(14), middle - icon // 2))
        write(content, left + s(46), middle, fit(detail, face, width - s(48 + tag_width)), face, TEXT)
        strength = 1 - openness * 2
    else:
        icon = s(44)
        content.paste(draw_icon(state, level, clock, icon), (left + s(20), middle - icon // 2))
        x, right = left + s(82), left + width - s(24 + tag_width)
        if ms is not None:
            badge = f"{ms} ms" if ms < 1000 else f"{ms / 1000:.1f} s"
            face, color = font(s(14), True), GREEN if ms < 1000 else AMBER
            w = round(face.getlength(badge)) + s(24)
            content.paste(pill_shape((w, s(28)), s(14), color + (40,)), (right - w, middle - s(14)))
            write(content, right - w / 2, middle, badge, face, color, centered=True)
            right -= w + s(16)
        title, note = pick(words, s(18), True), pick(detail, s(14))
        if words:
            write(content, x, middle - s(12), fit(words, title, right - x, state == "listening"), title, TEXT)
            write(content, x, middle + s(15), fit(detail, note, right - x), note, AMBER if state == "problem" else MUTED)
        else:
            write(content, x, middle, fit(detail, title, right - x), title, TEXT)
        strength = openness * 2 - 1
    if strength < 1:
        content.putalpha(content.getchannel("A").point(lambda a: a * strength))
    image.alpha_composite(content)
    if tag:
        box = tag_box(tag, width, height, openness, scale)
        image.alpha_composite(pill_shape((box[2] - box[0], box[3] - box[1]), s(8), (255, 255, 255, 60 if hover else 24)), (left + box[0], top + box[1]))
        write(image, left + (box[0] + box[2]) / 2, middle, tag, pick(tag, s(12), True), TEXT if hover else (200, 204, 214), centered=True)
    return image


class _Blend(ctypes.Structure):
    _fields_ = [("op", ctypes.c_ubyte), ("flags", ctypes.c_ubyte), ("alpha", ctypes.c_ubyte), ("format", ctypes.c_ubyte)]


class _Bitmap(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("width", wintypes.LONG), ("height", wintypes.LONG), ("planes", wintypes.WORD),
                ("bits", wintypes.WORD), ("rest", wintypes.DWORD * 6)]


class Panel(threading.Thread):
    """Owns the window. `show` may be called from any thread."""

    def __init__(self, level=lambda: 0.0, resting=lambda: "ready", on_pause=lambda: None, on_quit=lambda: None,
                 on_language=lambda: None, tag=lambda: ""):
        super().__init__(daemon=True, name="panel")
        self.level, self.resting, self.tag = level, resting, tag
        self.actions = {1: on_pause, 2: on_quit, 3: on_language}
        self.updates = queue.Queue()
        self.tag_rect = None             # where the language tag is on screen
        self.small_rect = None           # what it covers when closed
        self.rect = None                 # what the panel covers now
        self.area = None                 # the most it ever covers, with its shadow
        self.has_keys, self.created = False, threading.Event()
        self.view = {"state": "starting", "words": "", "detail": "Starting", "ms": None}

    def show(self, state, words=None, detail="", ms=None):
        """words=None keeps the words that are already shown."""
        self.updates.put({"state": state, "detail": detail, "ms": ms} | ({} if words is None else {"words": words}))

    def _create(self):
        # A private copy of each library, so our argument types don't affect the rest of the program.
        self.user, self.gdi = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
        handle, u, g = ctypes.c_void_p, self.user, self.gdi
        u.CreateWindowExW.restype = u.GetDC.restype = handle
        u.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD] + [ctypes.c_int] * 4 + [handle] * 4
        u.GetDC.argtypes = u.DestroyWindow.argtypes = [handle]
        u.ReleaseDC.argtypes = [handle, handle]
        u.UpdateLayeredWindow.argtypes = [handle, handle, handle, handle, handle, handle, wintypes.DWORD, handle, wintypes.DWORD]
        u.RegisterHotKey.argtypes = [handle, ctypes.c_int, wintypes.UINT, wintypes.UINT]
        g.CreateCompatibleDC.restype = g.CreateDIBSection.restype = g.SelectObject.restype = handle
        g.CreateCompatibleDC.argtypes = g.DeleteDC.argtypes = g.DeleteObject.argtypes = [handle]
        g.CreateDIBSection.argtypes = [handle, handle, wintypes.UINT, handle, handle, wintypes.DWORD]
        g.SelectObject.argtypes = [handle, handle]
        u.SetWindowLongPtrW.argtypes = [handle, ctypes.c_int, ctypes.c_ssize_t]
        u.SetWindowLongPtrW.restype = ctypes.c_ssize_t
        # layered, always on top, not in Alt+Tab, never takes focus; 0x20: clicks pass through
        self.style = 0x80000 | 0x8 | 0x80 | 0x08000000
        self.hwnd = u.CreateWindowExW(self.style | 0x20, "Static", "Agent status", 0x80000100, 0, 0, 1, 1, None, None, None, None)
        u.ShowWindow(handle(self.hwnd), 4)  # without activating it
        self.scale = u.GetDpiForSystem() / 96
        area = wintypes.RECT()
        u.SystemParametersInfoW(0x30, 0, ctypes.byref(area), 0)  # the screen without the taskbar
        self.right, self.bottom = area.right - round(24 * self.scale), area.bottom - round(20 * self.scale)
        width, height, margin = (round(value * self.scale) for value in (*OPEN, MARGIN))
        self.open_rect = (self.right - width, self.bottom - height, self.right, self.bottom)
        self.area = (self.right - width - margin, self.bottom - height - margin, self.right + margin, self.bottom + margin)
        # Ctrl+Alt+P pauses, Q quits, L changes the language. 0x4000: holding the keys down doesn't repeat.
        self.has_keys = all([u.RegisterHotKey(None, number, 0x4003, ord(key)) for number, key in ((1, "P"), (2, "Q"), (3, "L"))])
        self.created.set()

    def _over_tag(self):
        point, box = wintypes.POINT(), self.tag_rect
        self.user.GetCursorPos(ctypes.byref(point))
        return bool(box) and box[0] <= point.x < box[2] and box[1] <= point.y < box[3]

    def _paint(self, image, tag, openness):
        pixels = np.asarray(image).astype(np.uint16)
        alpha = pixels[:, :, 3:]
        bgra = np.concatenate([pixels[:, :, 2::-1] * alpha // 255, alpha], axis=2).astype(np.uint8)
        margin, u, g = round(MARGIN * self.scale), self.user, self.gdi
        x, y = self.right + margin - image.width, self.bottom + margin - image.height  # grows from its bottom right corner
        self.small_rect = (x + margin, y + margin, self.right, self.bottom)
        box = tag_box(tag, image.width - 2 * margin, image.height - 2 * margin, openness, self.scale) if tag else None
        self.tag_rect = box and (x + margin + box[0], y + margin + box[1], x + margin + box[2], y + margin + box[3])
        header = _Bitmap(40, image.width, -image.height, 1, 32)
        bits = ctypes.c_void_p()
        screen = u.GetDC(None)
        memory = g.CreateCompatibleDC(screen)
        bitmap = g.CreateDIBSection(memory, ctypes.byref(header), 0, ctypes.byref(bits), None, 0)
        ctypes.memmove(bits, bgra.tobytes(), bgra.size)
        old = g.SelectObject(memory, bitmap)
        u.UpdateLayeredWindow(self.hwnd, screen, ctypes.byref(wintypes.POINT(x, y)),
                              ctypes.byref(wintypes.SIZE(image.width, image.height)), memory, ctypes.byref(wintypes.POINT(0, 0)), 0,
                              ctypes.byref(_Blend(0, 0, 255, 1)), 2)
        g.SelectObject(memory, old)
        g.DeleteObject(bitmap)
        g.DeleteDC(memory)
        u.ReleaseDC(None, screen)

    def run(self):
        self._create()
        openness = goal = 0.0
        level, touched, drawn, over_since, clickable = 0.0, time.perf_counter(), None, None, False
        message = wintypes.MSG()
        while True:
            while self.user.PeekMessageW(ctypes.byref(message), None, 0, 0, 1):
                if message.message == 0x312:  # a shortcut
                    self.actions[message.wParam]()
                elif message.message == 0x201 and self._over_tag():  # a click on the tag
                    self.actions[3]()
                self.user.DispatchMessageW(ctypes.byref(message))
            while not self.updates.empty():
                self.view |= self.updates.get()
                touched = time.perf_counter()
            now, state, resting = time.perf_counter(), self.view["state"], self.resting()
            busy = state in ("listening", "thinking")
            goal = 1.0 if busy or (now - touched < COLLAPSE_AFTER and state != "starting") else 0.0
            openness = goal if abs(goal - openness) < 0.02 else openness + (goal - openness) * 0.34
            level += (self.level() - level) * 0.45
            # The tag only takes clicks once the mouse has rested on it, so the agent's own clicks, which move
            # and press at once, still reach whatever is underneath.
            over_since = (over_since or now) if self._over_tag() else None
            hover = bool(over_since and now - over_since > 0.12)
            if hover != clickable:
                clickable = hover
                self.user.SetWindowLongPtrW(self.hwnd, -20, self.style | (0 if clickable else 0x20))
            view = self.view | {"tag": self.tag(), "hover": hover}
            if openness < 0.5:
                view = view | {"state": resting, "detail": RESTING[resting]}
            moving = openness != goal or busy or resting in ("starting", "offline")
            if moving or (view, openness) != drawn:
                self._paint(render(**view, level=level, clock=now, openness=openness, scale=self.scale), view["tag"], openness)
                drawn = (dict(view), openness)
            self.rect = self.open_rect if openness or goal else self.small_rect
            time.sleep(0.03 if moving or over_since else 0.05)
