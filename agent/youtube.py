"""Finds the video for "play ...", so that one spoken command is enough to start it."""
import json
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote_plus

import httpx

FIRST = re.compile(r'"videoRenderer":\{"videoId":"([\w-]{11})".*?"title":\{"runs":\[\{"text":("(?:[^"\\]|\\.)*")')


def results_page(name):
    return "https://www.youtube.com/results?search_query=" + quote_plus(name)


def first_video(page):
    """(address, title) of the first video on a results page, or None."""
    m = FIRST.search(page)
    return (f"https://www.youtube.com/watch?v={m[1]}", json.loads(m[2])) if m else None


class Finder:
    """Searches in the background, so the search can overlap with waiting for the user to finish."""

    def __init__(self):
        self.http = httpx.Client(timeout=4, follow_redirects=True, headers={"accept-language": "en-IN,en"})
        self.thread = ThreadPoolExecutor(1, thread_name_prefix="youtube")
        self.name, self.search = None, None

    def start(self, name):
        if name != self.name or self.search.done() and self.search.exception():
            self.name, self.search = name, self.thread.submit(self._search, name)
        return self.search

    def _search(self, name):
        page = ""
        with self.http.stream("GET", results_page(name)) as response:
            for part in response.iter_text():
                page += part
                if len(page) > 200_000 and (found := first_video(page)):  # no need for the rest of the page
                    return found
        return first_video(page)

    def find(self, name):
        try:
            return self.start(name).result(4)
        except (httpx.HTTPError, TimeoutError, ValueError):
            return None
