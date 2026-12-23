"""Time candidate models on the agent's core step: instruction + screen -> one action.

Modes
  list   the model gets numbered UI elements as text and replies `click <id>`
  image  the model gets a screenshot and replies `click <x> <y>`
  marks  the model gets a screenshot with a number drawn on each button and replies `click <id>`
  done   the model reads a live transcript and says whether the command is complete

Calls to one provider run one after another, so they don't slow each other down.
Providers, and Sarvam models with separate rate limits, run at the same time. Models are interleaved, so drift in
service speed affects all of them alike.

  python -m bench.model_latency            quick look, about a minute
  python -m bench.model_latency --n 30     enough samples for a usable p95
"""
import argparse
import asyncio
import base64
import io
import json
import os
import random
import re
import time
from dataclasses import dataclass, field

import anthropic
import httpx
from PIL import Image, ImageDraw, ImageFont

from bench.common import load_env, ms, percentile, save

W, H = 1280, 720
MODES = ["list", "image", "marks", "done"]
CASES = [
    ("open my downloads", "Downloads"),
    ("save this under a different name", "Save As"),
    ("go back to the previous page", "Back"),
    ("I want to change the settings", "Settings"),
    ("get rid of this file", "Delete"),
    ("send the message", "Send"),
    ("look for something", "Search"),
    ("make a new folder", "New Folder"),
    ("print this document", "Print"),
    ("undo what I just did", "Undo"),
]
# Partial transcripts, and whether the agent should act on them yet.
DONE_CASES = [
    ("open my downloads", "yes"),
    ("open the calculator no wait", "no"),
    ("scroll down", "yes"),
    ("go to settings and", "no"),
    ("close this window", "yes"),
    ("click on the second", "no"),
    ("save this file", "yes"),
    ("type hello in the", "no"),
    ("take a screenshot", "yes"),
    ("search for", "no"),
]
LABELS = [label for _, label in CASES] + ["Save", "Forward", "Copy", "Paste", "Share", "Help"]


@dataclass
class Screen:
    boxes: dict  # label -> (x0, y0, x1, y1)
    jpeg: bytes
    marked: bytes  # the same screen with each button's number drawn on it

    @property
    def listing(self):
        return "\n".join(f"{i} button {label!r}" for i, label in enumerate(self.boxes, 1))


def to_jpeg(image):
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=80)
    return buffer.getvalue()


def make_screen(rng):
    """Buttons land in new places each time, so answers can't be cached or memorised."""
    cells = [(c, r) for c in range(5) for r in range(7)]
    rng.shuffle(cells)
    labels = LABELS[:]
    rng.shuffle(labels)
    image = Image.new("RGB", (W, H), "#f3f4f6")
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=20)
    boxes = {}
    for label, (c, r) in zip(labels, cells):
        x, y = 40 + c * 245, 30 + r * 97
        box = (x, y, x + 170, y + 46)
        draw.rounded_rectangle(box, 8, fill="white", outline="#6b7280", width=2)
        draw.text((x + 85, y + 23), label, fill="#111827", font=font, anchor="mm")
        boxes[label] = box
    plain = to_jpeg(image)
    for i, (x0, y0, _, _) in enumerate(boxes.values(), 1):
        draw.rectangle((x0 - 14, y0 - 12, x0 + 18, y0 + 14), fill="#dc2626")
        draw.text((x0 + 2, y0 + 1), str(i), fill="white", font=font, anchor="mm")
    return Screen(boxes, plain, to_jpeg(image))


def make_prompt(mode, instruction, screen):
    if mode == "list":
        return (f"Screen elements:\n{screen.listing}\n\nUser said: {instruction}\n"
                "Reply with only: click <id>")
    if mode == "marks":
        return (f"Each button in this screenshot has a red number. User said: {instruction}\n"
                "Reply with only the right button's number: click <id>")
    return (f"This screenshot is {W}x{H} pixels. User said: {instruction}\n"
            "Reply with only the pixel position of the centre of the right button: click <x> <y>")


def image_for(mode, screen):
    return {"image": screen.jpeg, "marks": screen.marked}.get(mode)


def grade(mode, text, expected, screen):
    """Returns (correct, correct_if_0_to_1000). The second flags a model that ignores
    the pixel request and answers on a 0-1000 grid, which code can convert."""
    if mode == "done":
        return text == expected, False
    numbers = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", text)]
    if mode in ("list", "marks"):
        ok = len(numbers) == 1 and numbers[0] == list(screen.boxes).index(expected) + 1
        return ok, False
    if len(numbers) != 2:
        return False, False
    x0, y0, x1, y1 = screen.boxes[expected]
    x, y = numbers
    inside = lambda px, py: x0 <= px <= x1 and y0 <= py <= y1
    return inside(x, y), inside(x * W / 1000, y * H / 1000)


async def sse_text(client, url, headers, body, pick):
    async with client.stream("POST", url, headers=headers, json=body) as response:
        if response.status_code != 200:
            detail = (await response.aread()).decode(errors="replace")[:200]
            raise RuntimeError(f"HTTP {response.status_code}: {detail}")
        async for line in response.aiter_lines():
            if line.startswith("data:") and "[DONE]" not in line:
                if text := pick(json.loads(line[5:])):
                    yield text


class Sarvam:
    key = "SARVAM_API_KEY"
    min_gap = 60 / 48  # seconds between calls; pay-as-you-go allows 50 per minute

    def __init__(self):
        self.client = httpx.AsyncClient(timeout=20)
        self.url = os.environ.get("SARVAM_BASE_URL", "https://api.sarvam.ai") + "/v2/chat/completions"

    def stream(self, model, extra, mode, said, screen):
        prompt, jpeg = make_prompt(mode, said, screen), image_for(mode, screen)
        content = [{"type": "text", "text": prompt}]
        if jpeg:
            uri = "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()
            content.insert(0, {"type": "image_url", "image_url": {"url": uri}})
        body = {"model": model, "messages": [{"role": "user", "content": content}],
                "max_tokens": 512, "temperature": 0, "stream": True, **extra}
        pick = lambda d: (d["choices"][0]["delta"].get("content") if d.get("choices") else None)
        return sse_text(self.client, self.url, {"api-subscription-key": os.environ[self.key]}, body, pick)


class Sarvam105B(Sarvam):
    min_gap = 60 / 58  # its own limit: 60 per minute


class SarvamDecisions:
    """Prism and Clef choose from options in one pass and generate no text."""
    key = "SARVAM_API_KEY"
    min_gap = 60 / 115  # its own limit: 120 per minute

    def __init__(self):
        self.client = httpx.AsyncClient(timeout=20)
        self.url = os.environ.get("SARVAM_BASE_URL", "https://api.sarvam.ai") + "/v2/systemone"

    async def stream(self, model, extra, mode, said, screen):
        if mode == "done":
            question = {"type": "noul", "instructions": (
                "This is a live transcript of a voice command to a computer. Is it a complete command "
                "that can be carried out now, rather than one the user is still saying or correcting?")}
        else:
            numbered = enumerate(screen.boxes, 1)
            question = {"type": "choice",
                        "instructions": "Which button should be clicked to do what the user said?",
                        "criteria": {str(i): f"button {label!r}" if mode == "list" else None
                                     for i, label in numbered}}
            if mode == "marks":
                question["instructions"] += " Each button in the screenshot has a red number; choose that number."
        body = {"model": model, "state": f"User said: {said}", "questions": {"q": question}, **extra}
        if jpeg := image_for(mode, screen):
            body["images"] = ["data:image/jpeg;base64," + base64.b64encode(jpeg).decode()]
        response = await self.client.post(self.url, headers={"api-subscription-key": os.environ[self.key]}, json=body)
        if response.status_code != 200:
            raise RuntimeError(f"HTTP {response.status_code}: {response.text[:200]}")
        answer = response.json()["answers"]["q"]
        yield ("yes" if answer["noul"] > 0.5 else "no") if mode == "done" else f"click {answer['choice']}"


class Gemini:
    key = "GEMINI_API_KEY"
    min_gap = 0

    def __init__(self):
        self.client = httpx.AsyncClient(timeout=20)

    def stream(self, model, extra, mode, said, screen):
        prompt, jpeg = make_prompt(mode, said, screen), image_for(mode, screen)
        parts = [{"text": prompt}]
        if jpeg:
            parts.insert(0, {"inlineData": {"mimeType": "image/jpeg", "data": base64.b64encode(jpeg).decode()}})
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:streamGenerateContent?alt=sse"
        body = {"contents": [{"role": "user", "parts": parts}], "generationConfig": extra}

        def pick(d):
            parts = ((d.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
            return "".join(p.get("text", "") for p in parts if not p.get("thought"))

        return sse_text(self.client, url, {"x-goog-api-key": os.environ[self.key]}, body, pick)


class Claude:
    key = "ANTHROPIC_API_KEY"
    min_gap = 0

    def __init__(self):
        # No retries: a hidden retry would show up as a mysteriously slow call.
        self.client = anthropic.AsyncAnthropic(max_retries=0, timeout=20)

    async def stream(self, model, extra, mode, said, screen):
        prompt, jpeg = make_prompt(mode, said, screen), image_for(mode, screen)
        content = [{"type": "text", "text": prompt}]
        if jpeg:
            content.insert(0, {"type": "image", "source": {
                "type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(jpeg).decode()}})
        async with self.client.messages.stream(
            model=model, max_tokens=64, messages=[{"role": "user", "content": content}], **extra
        ) as stream:
            async for text in stream.text_stream:
                yield text
            if (await stream.get_final_message()).stop_reason == "refusal":
                raise RuntimeError("model refused")


@dataclass
class Candidate:
    provider: type
    model: str
    extra: dict = field(default_factory=dict)
    modes: tuple = ("list", "image", "marks")


CANDIDATES = [
    Candidate(Sarvam, "gemma4"),  # reasoning is off unless requested
    Candidate(Sarvam, "deepseekv4.1-flash-1017-interactive", {"reasoning_effort": "none"}),
    Candidate(Sarvam, "deepseekv4.1-flash-1214", {"reasoning_effort": "none"}),
    Candidate(Sarvam, "qwen38-27b", {"reasoning_effort": "none"}),
    Candidate(Sarvam, "glm5.3-flash", {"reasoning_effort": "low"}),  # reasoning can't be turned off
    Candidate(Sarvam105B, "sarvam-105b-conversations", modes=("list",)),  # text only, never reasons
    Candidate(SarvamDecisions, "sarvam-prism", modes=("list", "done")),  # text only
    Candidate(SarvamDecisions, "clef", modes=("list", "marks", "done")),
    Candidate(Claude, "claude-haiku-5-5",
              {"thinking": {"type": "disabled"}, "output_config": {"effort": "low"}}),
    Candidate(Gemini, "gemini-3.5-flash-lite", {"thinkingConfig": {"thinkingLevel": "minimal"}}),
]


async def timed_call(client, candidate, mode, instruction, expected, screen):
    row = {"model": candidate.model, "mode": mode, "instruction": instruction, "expected": expected}
    start = time.perf_counter()
    text, first = "", None
    try:
        async for piece in client.stream(candidate.model, candidate.extra, mode, instruction, screen):
            first = first or time.perf_counter()
            text += piece
        done = time.perf_counter()
        if not text:
            raise RuntimeError("empty reply")
    except (RuntimeError, httpx.HTTPError, anthropic.APIError) as error:
        return row | {"error": f"{type(error).__name__}: {error}"[:300]}
    correct, on_grid = grade(mode, text, expected, screen)
    return row | {"first_ms": (first - start) * 1000, "total_ms": (done - start) * 1000,
                  "reply": text.strip(), "correct": correct, "correct_0_1000": on_grid}


async def run_provider(client, candidates, modes, screens):
    rows = []
    # The first call per model pays for the connection. The agent keeps it open, so drop it.
    working, next_start = [], 0

    async def call(*args):
        """Waits for the rate limit before the clock starts, so the wait is never measured."""
        nonlocal next_start
        await asyncio.sleep(max(0, next_start - time.perf_counter()))
        next_start = time.perf_counter() + client.min_gap
        return await timed_call(client, *args)

    for candidate in candidates:
        warm = await call(candidate, "list", *CASES[0], screens[0])
        if "error" in warm:
            print(f"SKIPPED {candidate.model}: {warm['error']}")
        else:
            working.append(candidate)
    for i, screen in enumerate(screens):
        for mode in modes:
            cases = DONE_CASES if mode == "done" else CASES
            for candidate in working:
                if mode in candidate.modes:
                    rows.append(await call(candidate, mode, *cases[i % len(cases)], screen))
    return rows


def summarise(rows):
    print(f"\n{'model':38}{'mode':7}{'first p50':>10}{'total p50':>10}{'total p95':>10}{'correct':>9}{'0-1000':>8}{'errors':>8}")
    for model, mode in dict.fromkeys((r["model"], r["mode"]) for r in rows):
        group = [r for r in rows if (r["model"], r["mode"]) == (model, mode)]
        good = [r for r in group if "error" not in r]
        first, total = [r["first_ms"] for r in good], [r["total_ms"] for r in good]
        print(f"{model:38}{mode:7}{ms(percentile(first, 50)):>10}{ms(percentile(total, 50)):>10}"
              f"{ms(percentile(total, 95)):>10}{sum(r['correct'] for r in good):>6}/{len(group):<2}"
              f"{sum(r['correct_0_1000'] for r in good):>8}{len(group) - len(good):>8}")
    if errors := {r["error"] for r in rows if "error" in r}:
        print("\nErrors:", *sorted(errors)[:5], sep="\n  ")


async def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--n", type=int, default=4, help="samples per model and mode")
    parser.add_argument("--modes", nargs="+", default=MODES, choices=MODES)
    parser.add_argument("--models", nargs="+", choices=[c.model for c in CANDIDATES], help="default is all")
    parser.add_argument("--seed", type=int, default=1)
    args = parser.parse_args(argv)
    load_env()
    # Drawing screens and opening clients blocks the program for up to a second. Do all of it
    # before any timing starts, or it is added to whichever call is in flight.
    rng = random.Random(args.seed)
    screens = [make_screen(rng) for _ in range(args.n)]
    lanes = []
    chosen = [c for c in CANDIDATES if not args.models or c.model in args.models]
    for provider in dict.fromkeys(c.provider for c in chosen):
        if os.environ.get(provider.key):
            lanes.append((provider(), [c for c in chosen if c.provider is provider]))
        else:
            print(f"SKIPPED {provider.__name__}: {provider.key} is not set")
    rows = [row for group in await asyncio.gather(
        *(run_provider(client, mine, args.modes, screens) for client, mine in lanes)) for row in group]
    if not rows:
        raise SystemExit("No model could be tested. Check the keys in .env.")
    summarise(rows)
    if args.n < 20:
        print("\nWith fewer than 20 samples, p95 is close to the slowest call. Use --n 30 before relying on it.")
    print("Saved", save("models", rows))
    return rows


if __name__ == "__main__":
    asyncio.run(main())
