"""Windows plumbing: windows, on-screen controls, mouse and keyboard."""
import ctypes
import difflib
import math
import os
import re
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

import comtypes
import comtypes.client

ctypes.windll.shcore.SetProcessDpiAwareness(2)  # real pixels, so clicks land where we look
comtypes.client.GetModule("UIAutomationCore.dll")
from comtypes.gen import UIAutomationClient as UIA  # noqa: E402

user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.GetForegroundWindow.restype = wintypes.HWND
user32.WindowFromPoint.argtypes, user32.WindowFromPoint.restype = (wintypes.POINT,), wintypes.HWND
user32.GetAncestor.argtypes, user32.GetAncestor.restype = (wintypes.HWND, wintypes.UINT), wintypes.HWND
user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

KINDS = {50000: "button", 50002: "checkbox", 50003: "dropdown", 50004: "textbox", 50005: "link",
         50007: "item", 50011: "menu item", 50013: "radio", 50019: "tab", 50024: "tree item",
         50031: "split button", 50030: "document"}


@dataclass(frozen=True)
class Element:
    kind: str
    name: str
    rect: tuple  # left, top, right, bottom in screen pixels

    @property
    def center(self):
        left, top, right, bottom = self.rect
        return (left + right) // 2, (top + bottom) // 2


def foreground():
    return user32.GetForegroundWindow() or 0


def title(hwnd):
    buffer = ctypes.create_unicode_buffer(256)
    user32.GetWindowTextW(wintypes.HWND(hwnd), buffer, 256)
    return buffer.value


def window_rect(hwnd):
    rect = wintypes.RECT()
    # The visible frame, without the invisible resize border.
    if ctypes.windll.dwmapi.DwmGetWindowAttribute(wintypes.HWND(hwnd), 9, ctypes.byref(rect), ctypes.sizeof(rect)):
        user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect))
    return rect.left, rect.top, rect.right, rect.bottom


def idle_ms():
    """Time since the last real or simulated mouse or keyboard input."""
    info = (ctypes.c_uint * 2)(8, 0)
    user32.GetLastInputInfo(ctypes.byref(info))
    return (ctypes.windll.kernel32.GetTickCount() - info[1]) & 0xFFFFFFFF


BROWSER = re.compile(r"(^|[-\u2013\u2014] )(Brave|Google Chrome|Microsoft\W*Edge|Mozilla Firefox|Neo Browser|Opera|Vivaldi)$")


def is_browser(name):
    return bool(BROWSER.search(name))


def names_a_browser(name):
    return bool(re.fullmatch(r"(the |my )?(whole )?(browser|brave|google chrome|chrome|(microsoft )?edge|firefox)( browser| window)?", name.lower().strip()))


def windows():
    """(handle, title) of the windows a user would see in Alt+Tab, front first."""
    found = []

    def collect(hwnd, _):
        handle, hidden = wintypes.HWND(hwnd), ctypes.c_int(0)
        if user32.IsWindowVisible(handle) and (name := title(hwnd)) and name != "Program Manager":
            ctypes.windll.dwmapi.DwmGetWindowAttribute(handle, 14, ctypes.byref(hidden), 4)  # suspended store apps
            if not hidden.value and not user32.GetWindowLongW(handle, -20) & 0x80:           # tool windows
                found.append((hwnd, name))
        return True
    user32.EnumWindows(ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(collect), 0)
    return found


def best_match(name, titles):
    """Index of the title that contains the spoken name, allowing for small mishearings, or None."""
    split = lambda text: re.findall(r"\w+", text.lower())
    spoken = [w for w in split(name) if w not in ("the", "a", "my", "tab", "window", "app", "browser", "one", "in", "on")] or split(name)
    best, score = None, 0.8
    for index, text in enumerate(titles):
        there = split(text)
        if spoken and there:
            fit = sum(max(difflib.SequenceMatcher(None, w, t).ratio() for t in there) for w in spoken) / len(spoken)
            if fit > score:
                best, score = index, fit
    return best


def show(hwnd, how):
    user32.ShowWindowAsync(wintypes.HWND(hwnd), {"minimize": 6, "maximize": 3, "restore": 9}[how])


def focus(hwnd, timeout=1.0):
    """Brings a window to the front. Returns whether it worked."""
    if user32.IsIconic(wintypes.HWND(hwnd)):
        show(hwnd, "restore")
    deadline = time.perf_counter() + timeout
    while foreground() != hwnd and time.perf_counter() < deadline:
        _send([_key(0x87), _key(0x87, flags=0x0002)])  # F24 does nothing, but Windows only lets the last input's owner do this
        user32.SetForegroundWindow(wintypes.HWND(hwnd))
        time.sleep(0.03)
    return foreground() == hwnd


def close_window(hwnd):
    user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE: the app may still ask to save


_starting = threading.Lock()  # Windows automation fails at random if two threads start it at once


def kind_of(item):
    """What to call a control, or None to leave it out. YouTube's search box is officially a dropdown, and when
    it was listed as one, songs were typed into the address bar instead."""
    kind = KINDS.get(item.CachedControlType)
    if kind == "dropdown" and item.GetCachedPropertyValue(UIA.UIA_IsTextPatternAvailablePropertyId):
        return "textbox"
    if kind == "document" and item.GetCachedPropertyValue(UIA.UIA_ValueIsReadOnlyPropertyId):
        return None  # a whole web page: clicking its middle does nothing useful
    return kind


def clean_name(kind, name):
    """Browsers add changing notes to tab names, such as memory use. Only "playing sound" is worth keeping."""
    name = " ".join((name or "").split())
    if kind == "tab":
        playing = "audio playing" in name.lower()
        name = re.split(r" [-\u2013] (?:Audio|Memory usage|High memory|Inactive tab|Part of group)", name)[0]
        return ("(playing) " if playing else "") + name[:60]
    if re.match(r"\d+ (Hours?|Minutes?|Seconds?)\b.* of \d+ (Hours?|Minutes?|Seconds?)", name):
        return "video position, clicking it jumps to the middle"  # its real name changes every second
    return name[:60]


class Scanner:
    """Lists clickable controls. Create one per thread: COM objects can't be shared."""

    def __init__(self):
        with _starting:
            self._set_up()

    def _set_up(self):
        comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
        self.uia = comtypes.client.CreateObject("{e22ad333-b25f-460c-83d0-0581107395c9}", interface=UIA.IUIAutomation)
        # By default Windows waits many seconds for an app that is busy. We would rather go without.
        limits = self.uia.QueryInterface(UIA.IUIAutomation2)
        limits.ConnectionTimeout = limits.TransactionTimeout = 400
        wanted = None
        for kind in KINDS:
            condition = self.uia.CreatePropertyCondition(UIA.UIA_ControlTypePropertyId, kind)
            wanted = condition if wanted is None else self.uia.CreateOrCondition(wanted, condition)
        visible = self.uia.CreatePropertyCondition(UIA.UIA_IsOffscreenPropertyId, False)
        enabled = self.uia.CreatePropertyCondition(UIA.UIA_IsEnabledPropertyId, True)
        self.condition = self.uia.CreateAndCondition(wanted, self.uia.CreateAndCondition(visible, enabled))
        self.any_tab = self.uia.CreatePropertyCondition(UIA.UIA_ControlTypePropertyId, 50019)
        # Fetching all properties in one trip is what makes this about 30 ms instead of 400.
        self.cache = self.uia.CreateCacheRequest()
        for prop in (UIA.UIA_NamePropertyId, UIA.UIA_BoundingRectanglePropertyId, UIA.UIA_ControlTypePropertyId,
                     UIA.UIA_IsTextPatternAvailablePropertyId, UIA.UIA_ValueIsReadOnlyPropertyId):
            self.cache.AddProperty(prop)
        self.cache.AutomationElementMode = UIA.AutomationElementMode_None

    def scan(self, hwnd, limit):
        """The controls in a window, or None if the app didn't answer in time."""
        try:
            root = self.uia.ElementFromHandle(hwnd)
            found = root.FindAllBuildCache(UIA.TreeScope_Descendants, self.condition, self.cache)
            elements, bounds = {}, window_rect(hwnd)
            for i in range(found.Length):
                item = found.GetElement(i)
                r = item.CachedBoundingRectangle
                x, y = (r.left + r.right) // 2, (r.top + r.bottom) // 2
                if r.right - r.left < 4 or r.bottom - r.top < 4:
                    continue
                if not (bounds[0] <= x < bounds[2] and bounds[1] <= y < bounds[3]):
                    continue
                if not (kind := kind_of(item)):
                    continue
                element = Element(kind, clean_name(kind, item.CachedName), (r.left, r.top, r.right, r.bottom))
                elements[element] = None
            # Named controls first if there are too many to show.
            ordered = sorted(elements, key=lambda e: not e.name)[:limit]
            return sorted(ordered, key=lambda e: (e.rect[1], e.rect[0]))
        except (comtypes.COMError, OSError):
            return None


    def tabs(self, hwnd):
        """Every tab of a window, including those Windows calls off-screen because the window is minimized."""
        try:
            found = self.uia.ElementFromHandle(hwnd).FindAllBuildCache(UIA.TreeScope_Descendants, self.any_tab, self.cache)
            items = [found.GetElement(i) for i in range(found.Length)]
            return [Element("tab", clean_name("tab", i.CachedName), (r.left, r.top, r.right, r.bottom))
                    for i in items for r in [i.CachedBoundingRectangle]]
        except (comtypes.COMError, OSError):
            return []

    def focused(self):
        """Where typing would go: "address" for the browser's address bar, "page" for nowhere in particular, else "other"."""
        try:
            item = self.uia.GetFocusedElementBuildCache(self.cache)
            if KINDS.get(item.CachedControlType) == "textbox" and "address" in (item.CachedName or "").lower():
                return "address"
            return "page" if item.CachedControlType == 50030 and kind_of(item) is None else "other"
        except (comtypes.COMError, OSError, ValueError):
            return "other"

    def still_at(self, target, hwnd):
        """Fast check: is this control still under its centre point?"""
        x, y = target.center
        try:
            item = self.uia.ElementFromPointBuildCache(wintypes.POINT(x, y), self.cache)
            r = item.CachedBoundingRectangle
            kind = kind_of(item)
            same = (kind, clean_name(kind, item.CachedName),
                    (r.left, r.top, r.right, r.bottom)) == (target.kind, target.name, target.rect)
            return same and user32.GetAncestor(user32.WindowFromPoint(wintypes.POINT(x, y)), 2) == hwnd
        except (comtypes.COMError, OSError, ValueError):
            return False


def closes(element, elements, window):
    """What a "Close" button closes: the tab it sits on, "window" for the title-bar one, or None if unknown."""
    if element.name.lower() not in ("close", "close tab"):
        return None
    x, y = element.center
    for tab in elements:
        if tab.kind == "tab" and tab.rect[0] <= x < tab.rect[2] and tab.rect[1] <= y < tab.rect[3]:
            return tab.name or "unnamed"
    return "window" if window[2] - x < 70 and y - window[1] < 45 else None


def relocate(target, elements):
    """Finds `target` on the current screen, even if it moved. None if it is gone."""
    same = [e for e in elements if (e.kind, e.name) == (target.kind, target.name)]
    if not same:
        return None
    nearest = min(same, key=lambda e: math.dist(e.center, target.center))
    # Without a unique name we can't tell a moved control from a different one.
    if (not target.name or len(same) > 1) and math.dist(nearest.center, target.center) > 20:
        return None
    return nearest


# --- mouse and keyboard -------------------------------------------------------------------

class _Mouse(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("data", wintypes.DWORD),
                ("flags", wintypes.DWORD), ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]


class _Key(ctypes.Structure):
    _fields_ = [("vk", wintypes.WORD), ("scan", wintypes.WORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]


class _Union(ctypes.Union):
    _fields_ = [("mouse", _Mouse), ("key", _Key)]


class _Input(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("value", _Union)]


def _send(events):
    array = (_Input * len(events))(*events)
    if user32.SendInput(len(events), array, ctypes.sizeof(_Input)) != len(events):
        raise OSError("Windows blocked the input (is an administrator window in front?)")


def _mouse(flags, data=0):
    return _Input(0, _Union(mouse=_Mouse(0, 0, data & 0xFFFFFFFF, flags, 0, 0)))


def _key(vk=0, scan=0, flags=0):
    return _Input(1, _Union(key=_Key(vk, scan, flags, 0, 0)))


def cursor():
    point = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(point))
    return point.x, point.y


def click(x, y, button="left", count=1):
    user32.SetCursorPos(int(x), int(y))
    down, up = (0x0002, 0x0004) if button == "left" else (0x0008, 0x0010)
    _send([_mouse(down), _mouse(up)] * count)


def scroll(clicks):
    _send([_mouse(0x0800, clicks * 120)])


def type_text(text):
    units = text.encode("utf-16-le")
    codes = [int.from_bytes(units[i:i + 2], "little") for i in range(0, len(units), 2)]
    events = [_key(scan=code, flags=0x0004 | up) for code in codes for up in (0, 0x0002)]
    if events:
        _send(events)


VK = {"ctrl": 0x11, "control": 0x11, "alt": 0x12, "shift": 0x10, "win": 0x5B, "enter": 0x0D, "return": 0x0D,
      "tab": 0x09, "esc": 0x1B, "escape": 0x1B, "space": 0x20, "backspace": 0x08, "delete": 0x2E, "home": 0x24,
      "end": 0x23, "pageup": 0x21, "pagedown": 0x22, "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
      "printscreen": 0x2C, "playpause": 0xB3, "nexttrack": 0xB0, "prevtrack": 0xB1,
      **{f"f{n}": 0x6F + n for n in range(1, 13)}}
EXTENDED = {0x2E, 0x24, 0x23, 0x21, 0x22, 0x25, 0x26, 0x27, 0x28, 0x5B, 0x2C, 0xB0, 0xB1, 0xB3}


def press(combo):
    codes = []
    for part in combo.lower().replace(" ", "").split("+"):
        if part in VK:
            codes.append(VK[part])
        elif len(part) == 1 and part.isalnum():
            codes.append(ord(part.upper()))
        else:
            raise ValueError(f"unknown key {part!r}")
    flag = lambda vk: 0x0001 if vk in EXTENDED else 0
    _send([_key(vk, flags=flag(vk)) for vk in codes] + [_key(vk, flags=flag(vk) | 0x0002) for vk in reversed(codes)])


# --- opening apps -------------------------------------------------------------------------

BUILT_IN = {"notepad": "notepad.exe", "calculator": "calc.exe", "calc": "calc.exe", "paint": "mspaint.exe",
            "file explorer": "explorer.exe", "explorer": "explorer.exe", "settings": "ms-settings:",
            "task manager": "taskmgr.exe", "downloads": str(Path.home() / "Downloads"),
            "documents": str(Path.home() / "Documents"), "desktop": str(Path.home() / "Desktop"),
            "pictures": str(Path.home() / "Pictures")}


def installed_apps():
    """Names the agent may open: a few built-ins plus Start menu shortcuts. Never a free-form command."""
    apps = {}
    for base in (os.environ.get("PROGRAMDATA"), os.environ.get("APPDATA")):
        if base:
            for link in Path(base, "Microsoft/Windows/Start Menu/Programs").rglob("*.lnk"):
                if "uninstall" not in link.stem.lower():
                    apps[link.stem.lower()] = str(link)
    return apps | BUILT_IN


SITES = ("YouTube", "Google", "Gmail", "WhatsApp", "Instagram", "LinkedIn", "GitHub", "ChatGPT", "Claude", "Amazon", "Flipkart",
         "Netflix", "Spotify", "Facebook", "Reddit", "Wikipedia")


def known_names(apps, own=()):
    """Up to 50 names the user is likely to say. Their own come first, then sites, then their main apps."""
    main = [Path(path).stem for path in apps.values()
            if Path(path).parent.name == "Programs" and re.fullmatch(r"[A-Za-z][A-Za-z &-]{2,30}", Path(path).stem)]
    names = [*own, *SITES, "Notepad", "Calculator", "Settings", "File Explorer", "Downloads", *sorted(main)]
    return tuple({name.lower(): name[:64] for name in reversed(names)}[key] for key in dict.fromkeys(n.lower() for n in names))[:50]


def website(name):
    """An https address if the name is a website, else None."""
    name = name.strip().removeprefix("https://").removeprefix("http://").removeprefix("www.")
    if name.lower() in {site.lower() for site in SITES}:
        name = {"whatsapp": "web.whatsapp.com", "gmail": "mail.google.com", "claude": "claude.ai", "wikipedia": "wikipedia.org",
                "amazon": "amazon.in"}.get(name.lower(), name.lower() + ".com")
    return "https://" + name if re.fullmatch(r"([a-zA-Z0-9-]+\.)+[a-zA-Z]{2,}(/[^\s\\]*)?", name) else None


def find_app(name, apps):
    name = name.lower().strip(" .\"'").removeprefix("the ").removesuffix(" app")
    if name in apps:
        return apps[name]
    matches = [key for key in apps if name and name in key]
    return apps[min(matches, key=len)] if matches else None


def open_windows():
    found = set()
    collect = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(lambda hwnd, _: found.add(hwnd) or True)
    user32.EnumWindows(collect, 0)
    return {hwnd for hwnd in found if user32.IsWindowVisible(wintypes.HWND(hwnd))}


def open_app(name, apps, timeout=3.0):
    """Starts an app and waits for its window. Returns the window only if it is a new one, so that
    undo can never close something the user already had open."""
    path = find_app(name, apps)
    if not path:
        raise ValueError(f"no app called {name!r}")
    before, existing = foreground(), open_windows()
    os.startfile(path)
    launched = time.perf_counter()
    while time.perf_counter() - launched < timeout:
        if (now := foreground()) and now != before and title(now):
            return now if now not in existing else None
        time.sleep(0.02)
    return None
