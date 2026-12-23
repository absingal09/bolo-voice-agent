"""Loop 4: carry out actions, after checking that the target is still there."""
import re
import time

import numpy as np

from agent import sound, win, youtube
from agent.infer import NUMBERED

# Controls that send, pay, publish or destroy. These wait for a longer silence.
RISKY = re.compile(r"\b(send|submit|delete|remove|erase|discard|pay|buy|order|purchase|checkout|transfer|post|"
                   r"publish|share|format|uninstall|shut ?down|restart|sign out|log ?out|don'?t save|empty)\b", re.I)


# Hindi command words and the English ones the rules below look for.
HINDI = {r"band[h]?|khatam": "close", r"bh?ej\w*": "send", r"hata\w*|mita\w*": "delete remove", r"kh?ar[ie]+d\w*": "buy",
         r"sab|sabhi|saare|sare|dono": "all everything", r"ha+n|theek|thik": "yes", r"khali": "empty",
         r"(save|sev) (mat|nahi|nahin|na)( \w+)?|(mat|bina|nahi) (save|sev)\w*( \w+)?": "don't save"}
NOT = r"mat|nahi|nahin|na"


def in_english(words):
    """Adds English for the Hindi command words, so one set of rules covers both. "mat bhejo" and
    "bhejna mat" mean "don't send", so a word next to a "not" is left out."""
    found = []
    for hindi, english in HINDI.items():
        for m in re.finditer(rf"\b({hindi})\b", words, re.I):
            before, after = words[:m.start()], words[m.end():]
            if "save" in english or not (re.search(rf"\b({NOT})\s*$", before, re.I) or re.match(rf"(\s+kar\w*)?\s+({NOT})\b", after, re.I)):
                found.append(english)
    return f"{words} ({' '.join(found)})" if found else words


class Refused(Exception):
    """The action was not carried out. The message says why."""


class TargetChanged(Refused):
    """The screen no longer matches what the model saw, so it should look again."""


def risky_words(control):
    """Long names are titles, such as a tab called "Post | LinkedIn", not labels of buttons that post."""
    return [m[0] for m in RISKY.finditer(control.name)] if control and len(control.name) <= 40 else []


def control_of(action, snapshot):
    verb, value = action
    return snapshot.elements[value - 1] if verb in NUMBERED and 1 <= value <= len(snapshot.elements) else None


def is_risky(action, snapshot):
    verb, value = action
    if verb in NUMBERED:
        return bool(risky_words(control_of(action, snapshot)))
    if verb == "key":
        return value.lower().replace(" ", "") in ("delete", "shift+delete", "alt+f4", "ctrl+enter")
    # A closed browser tab can be reopened. A closed browser window takes every tab with it.
    return verb == "close" and (win.names_a_browser(value) or value == ("window" if win.is_browser(snapshot.title) else "tab"))


CLOSING = re.compile(r"\b(clos(e|es|ed|ing)|quit|exit|shut|kill|end|remove|stop)\b", re.I)
# Words that mean the browser's address bar, not the search box of the website that is open.
WHOLE_WEB = re.compile(r"\b(address|url|google|web|internet|online|website|browser)\b|\w\.(com|in|org|net)\b", re.I)
WHOLE = re.compile(r"\b(windows?|browser|brave|chrome|edge|firefox|apps?|everything|quit|exit)\b", re.I)


def search_box(snapshot):
    """The number of the open website's own search box, or None."""
    return next((number for number, e in enumerate(snapshot.elements, 1) if e.kind == "textbox"
                 and re.match(r"search\b", e.name, re.I) and "address" not in e.name.lower()), None)


def intended(action, snapshot, words):
    """Turns the model's various ways of managing windows into one exact action. In a browser, closing means
    the current tab unless the user names the window, because "close this" once closed a whole browser."""
    verb, value = action
    keys = value.lower().replace(" ", "") if verb == "key" else ""
    control, tab = control_of(action, snapshot), re.search(r"\btabs?\b", words, re.I)
    if verb == "click" and control and control.kind == "textbox" and "address" in control.name.lower() \
            and win.is_browser(snapshot.title) and not WHOLE_WEB.search(words):
        return verb, search_box(snapshot) or value  # "type song by Arijit Singh" on YouTube once searched Google
    if verb == "click" and control and re.match(r"search (with|by) (your )?voice", control.name, re.I) and not re.search(r"\bvoice\b", words, re.I):
        return verb, search_box(snapshot) or value
    if keys in ("win+down", "win+up") or keys == "f11" and re.search(r"maxim", words, re.I):
        return ("minimize" if keys == "win+down" else "maximize"), None
    if verb == "close" and win.names_a_browser(value) and win.is_browser(snapshot.title):
        return "close", "tab" if tab else "window"
    if keys in ("alt+f4", "ctrl+w", "ctrl+f4") or action in (("close", "window"), ("close", "tab")) or \
            control and win.closes(control, snapshot.elements, snapshot.rect) == "window":
        whole = not tab and (WHOLE.search(words) or not win.is_browser(snapshot.title))
        return "close", "window" if whole else "tab"
    return action


# Words that ask for each kind of risky action.
ASKING = [r"send|submit|post|publish|share|reply", r"delete|remove|erase|discard|empty|clear",
          r"pay|buy|order|purchase|checkout|check out|transfer", r"don'?t save|do not save|without saving|discard",
          r"format", r"uninstall|remove", r"shut ?down|turn off|switch off", r"restart|reboot", r"sign out|log ?out"]


# Buttons that a bare "yes" or "no" may press. "Yes" once pressed a button whose name was a whole question.
ANSWER = re.compile(r"(yes|ok|okay|no|cancel|continue|confirm|allow|accept|agree|not now)\b.{0,20}$", re.I)

# Buttons in pop-ups that decide something for the user, and the words that ask for them.
PROMPTS = {r"close (all|\d+)\b": "all|everything|both|tabs", r"(always )?(allow|accept|agree)\b": "allow|accept|agree|permit",
           r"(always )?(block|deny|reject|decline)\b": "block|deny|reject|decline"}


def not_asked_for(action, snapshot, words):
    """Why a risky action must not run, or None. The model once answered "Open VIT mail" by clicking Send."""
    verb, value = action
    control = control_of(action, snapshot)
    if verb == "close" and not CLOSING.search(words):
        return "didn't close anything: you didn't ask to"
    bare = re.fullmatch(r"\W*((yes|yeah|ok|okay|sure|no|haan?|theek hai)\W*)+(\(.*\))?", words, re.I)
    if bare and (verb == "tap" or verb == "key" and "enter" in value.lower() or control and not ANSWER.match(control.name)):
        return f'didn\'t use "{control.name[:40] if control else value}": say which button you mean'
    if control:
        name = control.name
        if re.match(r"pause\b", name, re.I) and re.search(r"\b(play|resume|chalao|bajao)\b", words, re.I) and not re.search(r"\b(pause|stop|roko)\b", words, re.I):
            return "it is already playing"
        for label, asking in PROMPTS.items():
            if re.match(label, name, re.I) and not re.search(rf"\b({asking}|yes|yeah|ok|okay)\b", words, re.I):
                return f'didn\'t use "{name[:40]}": you didn\'t ask for that'
        what = risky_words(control)
    elif verb == "key":
        name = value
        what = {"ctrl+enter": ["send"], "delete": ["delete"], "shift+delete": ["delete"]}.get(value.lower().replace(" ", ""), [])
    else:
        return None
    for found in what:
        kinds = [kind for kind in ASKING if re.fullmatch(kind, found, re.I)]
        if not any(re.search(rf"\b({kind})", words, re.I) for kind in kinds):
            return f'didn\'t use "{name[:40]}": you didn\'t ask to {found.lower()}'
    return None


class Executor:
    """Runs on one dedicated thread, because it owns a COM scanner."""

    def __init__(self, config):
        self.config = config
        self.scanner = win.Scanner()
        self.apps = win.installed_apps()
        self.undo_stack = []
        self.videos = youtube.Finder()

    def prepare(self, action):
        """Starts work that changes nothing on screen, before the action is allowed to run."""
        if action[0] == "play" and not (self.config.only_window or self.config.dry_run):
            self.videos.start(action[1])

    def run(self, action, snapshot, first=True):
        """Performs one action. Returns (description, time the input was sent)."""
        verb, value = action
        if not self.config.dry_run and win.cursor() == (0, 0):
            raise Refused("stopped: the mouse is in the top-left corner")
        if verb == "open":
            return self._open(value)
        if verb == "play":
            return self._play(value)
        if verb == "undo":
            return self._undo()
        if verb == "volume":
            return self._volume(value)
        if verb == "switch":
            return self._switch(value)
        if verb == "restore" and self.undo_stack and (self.undo_stack[-1][1] or [""])[0] == "restore":
            return self._undo()  # bring back what we just minimized, not the window behind it
        if verb == "close" and value not in ("tab", "window"):
            return self._close_named(value)
        self._check_window(snapshot, first)
        if verb == "close":
            return self._close(value)
        if verb in ("minimize", "maximize", "restore"):
            hwnd = self._window()
            return self._do(lambda: win.show(hwnd, verb), f"{verb}d the window", ("restore", hwnd))
        if verb in ("click", "double", "right"):
            return self._click(verb, value, snapshot)
        if verb == "tap":
            return self._tap(value, snapshot)
        if verb == "type":
            if first and win.is_browser(snapshot.title) and (box := search_box(snapshot)) and self.scanner.focused() == "page":
                self._click("click", box, snapshot)  # no box was selected, so the words would be lost
            replace = self.undo_stack and re.match(r'click textbox "search\b', self.undo_stack[-1][0], re.I)  # not add to the last search
            return self._do(lambda: (replace and win.press("ctrl+a"), win.type_text(value)), f'typed "{value}"', ("backspace", len(value)))
        if verb == "key":
            if value.lower().replace(" ", "") in ("win+l", "ctrl+alt+delete"):
                raise Refused(f"{value} would lock you out of the agent")
            return self._do(lambda: win.press(value), f"pressed {value}", ("key", "ctrl+z") if len(value) == 1 else None)
        if verb == "scroll":
            amount = -5 if value == "down" else 5
            left, top, right, bottom = snapshot.rect

            def scroll():
                win.user32.SetCursorPos((left + right) // 2, (top + bottom) // 2)
                win.scroll(amount)
            return self._do(scroll, f"scrolled {value}", ("scroll", -amount))
        raise Refused(f"unknown action {verb}")

    def _window(self):
        return self.config.watch_window or win.foreground()

    def _do(self, act, description, undo):
        if not self.config.dry_run:
            try:
                act()
            except ValueError as error:
                raise Refused(str(error)) from error
        self.undo_stack.append((description, undo))
        return description, time.perf_counter()

    def _check_window(self, snapshot, first):
        hwnd = self._window()
        if self.config.only_window and self.config.only_window not in win.title(hwnd):
            raise Refused(f"{win.title(hwnd)!r} is not the allowed window")
        # Later actions of one reply may legitimately land in a window the first one opened.
        if first and hwnd != snapshot.hwnd:
            raise TargetChanged("a different window came to the front")

    def _click(self, verb, number, snapshot):
        if not 1 <= number <= len(snapshot.elements):
            raise TargetChanged(f"there is no control {number}")
        wanted = snapshot.elements[number - 1]
        found = wanted
        if not self.scanner.still_at(wanted, self._window()):  # moved, covered or gone: look properly
            now = self.scanner.scan(self._window(), 1000)
            if now is None:
                raise TargetChanged("the app isn't responding")
            found = win.relocate(wanted, now)
        if not found:
            raise TargetChanged(f'{wanted.kind} "{wanted.name}" is gone')
        button, count = ("right", 1) if verb == "right" else ("left", 2 if verb == "double" else 1)
        note = "" if found.center == wanted.center else " (it had moved)"
        return self._do(lambda: win.click(*found.center, button, count),
                        f'{verb} {wanted.kind} "{wanted.name}"{note}', None)

    def _tap(self, point, snapshot):
        left, top, right, bottom = snapshot.rect
        x = left + point[0] * (right - left - 1) // 1000
        y = top + point[1] * (bottom - top - 1) // 1000
        if not self._same_pixels(x, y, snapshot):
            raise TargetChanged("the spot to click looks different now")
        return self._do(lambda: win.click(x, y), f"clicked at {x},{y}", None)

    @staticmethod
    def _same_pixels(x, y, snapshot, radius=24):
        import mss
        left, top, right, bottom = snapshot.rect
        box = (max(left, x - radius), max(top, y - radius), min(right, x + radius), min(bottom, y + radius))
        with mss.MSS() as screen:
            shot = screen.grab(box)
        now = np.frombuffer(shot.raw, np.uint8).reshape(shot.height, shot.width, 4)[:, :, :3].astype(np.int16)
        then = snapshot.pixels[box[1] - top:box[3] - top, box[0] - left:box[2] - left].astype(np.int16)
        return now.shape == then.shape and float(np.abs(now - then).mean()) < 12

    def _allowed(self, hwnd, title):
        return hwnd != self._window() and (not self.config.only_window or self.config.only_window in title)

    def _find(self, name):
        """(window, tab or None) for a spoken name: tabs here first, then windows, then tabs in other browsers."""
        here = self._window()
        tabs = self.scanner.tabs(here)
        if (found := win.best_match(name, [t.name for t in tabs])) is not None:
            return here, tabs[found]
        others = [(h, t) for h, t in win.windows() if self._allowed(h, t)]
        if (found := win.best_match(name, [t for _, t in others])) is not None:
            return others[found][0], None
        for hwnd, title in others:
            if win.is_browser(title):
                tabs = self.scanner.tabs(hwnd)
                if (found := win.best_match(name, [t.name for t in tabs])) is not None:
                    return hwnd, tabs[found]
        raise Refused(f"no open tab or window called {name!r}")

    def _go_to(self, hwnd, tab):
        if hwnd != self._window() and not win.focus(hwnd):
            raise Refused("Windows wouldn't bring that window to the front")
        if tab:
            now = tab if self.scanner.still_at(tab, hwnd) else None
            for _ in range(10):  # a window that was minimized needs a moment to draw its tabs
                if now:
                    break
                time.sleep(0.05)
                tabs = [e for e in self.scanner.scan(hwnd, 1000) or () if e.kind == "tab" and e.name == tab.name]
                now = tabs[0] if tabs and tabs[0].rect[0] > -10000 else None
            if not now:
                raise TargetChanged(f'the tab "{tab.name}" is gone')
            win.click(*now.center)

    def _switch(self, name):
        hwnd, tab = self._find(name)
        return self._do(lambda: self._go_to(hwnd, tab), f'switched to "{tab.name if tab else win.title(hwnd)}"', None)

    def _close(self, what):
        hwnd = self._window()
        if what == "window":
            return self._do(lambda: win.close_window(hwnd), f'closed the window "{win.title(hwnd)[:60]}"', None)
        undo = ("key", "ctrl+shift+t") if win.is_browser(win.title(hwnd)) else None
        return self._do(lambda: win.press("ctrl+w"), f'closed the tab "{win.title(hwnd)[:60]}"', undo)

    def _close_named(self, name):
        hwnd, tab = self._find(name)
        title = win.title(hwnd)
        if not tab and (not win.is_browser(title) or win.names_a_browser(name)):
            return self._do(lambda: win.close_window(hwnd), f'closed the window "{title[:60]}"', None)

        def act():
            self._go_to(hwnd, tab)
            time.sleep(0.08)  # let the browser finish switching tabs
            win.press("ctrl+w")
        return self._do(act, f'closed the tab "{tab.name if tab else title[:60]}"', ("key", "ctrl+shift+t"))

    def _open(self, name):
        if self.config.only_window or self.config.dry_run:
            return self._do(lambda: None, f"opened {name}", ("close", 0) if self.config.dry_run else None)
        launched = time.perf_counter()
        try:
            if not win.find_app(name, self.apps) and (address := win.website(name)):
                win.os.startfile(address)  # always starts with https://, so it can only open the browser
                self.undo_stack.append((f"opened {name}", None))
                return f"opened {name}", launched
            if not win.find_app(name, self.apps):
                return self._switch(name)
            for hwnd, title in win.windows():  # go to an open browser rather than open yet another window
                if win.is_browser(title) and title.lower().endswith(name.lower().strip()):
                    return self._do(lambda: hwnd == self._window() or self._go_to(hwnd, None), f"opened {name}", None)
            hwnd = win.open_app(name, self.apps)
        except (ValueError, OSError) as error:
            raise Refused(str(error)) from error
        self.undo_stack.append((f"opened {name}", ("close", hwnd) if hwnd else None))
        return f"opened {name}", launched

    def _play(self, name):
        if self.config.only_window or self.config.dry_run:
            return self._do(lambda: None, f'played "{name}" on YouTube', None)
        found = self.videos.find(name)
        address = found[0] if found else youtube.results_page(name)
        what = f'played "{found[1][:60]}" on YouTube' if found else f'opened the YouTube results for "{name}"'
        title = win.title(self._window())
        if win.is_browser(title) and re.search(r"(^|- )YouTube - ", title):  # stay in this tab, so "go back" works
            win.press("ctrl+l")
            deadline = time.perf_counter() + 0.5
            while time.perf_counter() < deadline:
                if self.scanner.focused() == "address":
                    # Delete drops anything the browser added to the address by itself.
                    return self._do(lambda: (win.type_text(address), win.press("delete"), win.press("enter")), what, ("key", "alt+left"))
                time.sleep(0.02)
        sent = time.perf_counter()
        win.os.startfile(address)
        self.undo_stack.append((what, None))
        return what, sent

    def _volume(self, change):
        try:
            before = sound.get()
            return self._do(lambda: sound.put(*sound.after(change, *before)), f"volume {change}", ("volume", before))
        except OSError as error:  # includes COM errors, such as no speakers connected
            raise Refused(f"can't change the volume: {error}") from error

    def _undo(self):
        if not self.undo_stack:
            raise Refused("nothing to undo")
        description, how = self.undo_stack.pop()
        if how is None:
            raise Refused(f"can't undo: {description}")
        kind, value = how
        if kind not in ("close", "volume", "restore") and self.config.only_window and self.config.only_window not in win.title(self._window()):
            raise Refused("the allowed window is not in front")
        if not self.config.dry_run:
            if kind == "close":
                win.close_window(value)
            elif kind == "backspace":
                for _ in range(value):
                    win.press("backspace")
            elif kind == "key":
                win.press(value)
            elif kind == "scroll":
                win.scroll(value)
            elif kind == "restore":
                win.show(value, "restore")
                win.focus(value)
            elif kind == "volume":
                sound.put(*value)
        return f"undid: {description}", time.perf_counter()
