"""Speech to click, measured by the window that receives the click.

Clips are played into the pipeline in real time, as if from the microphone. A test window logs
every click it receives, on the same system clock. Latency = click received - end of speech.

  agent       four concurrent loops
  sequential  one step at a time, waiting for 1000 ms of silence (Sarvam's default)
  sequential-fast  the same, with the agent's 250 ms, to separate structure from patience

This moves the mouse, so leave the computer alone while it runs. The agent is only allowed to
touch the test window. With --no-touch it does everything except send the final input, and
latency is measured up to that point instead.

  python -m bench.end_to_end                 one pass
  python -m bench.end_to_end --reps 4        enough for p95
  python -m bench.end_to_end --moving 700    controls jump around every 700 ms
"""
import argparse
import asyncio
import re
import subprocess
import tempfile
import time
from pathlib import Path

from agent import win
from agent.config import Config
from agent.core import Agent
from agent.listen import recording
from bench.baseline import Sequential
from bench.common import ROOT, load_env, ms, percentile, save
from bench.stt_latency import read_speech

# clip -> what the window must receive
EXPECTED = {
    "e2e_downloads": ("click", "Downloads"), "e2e_settings": ("click", "Settings"),
    "e2e_dark": ("click", "Dark mode"), "e2e_saveas": ("click", "Save As"),
    "e2e_type": ("text", "hello world"), "e2e_next": ("click", "Next"), "e2e_refresh": ("click", "Refresh"),
    "e2e_print": ("click", "Print"), "e2e_back": ("click", "Back"), "e2e_help": ("click", "Help"),
    "e2e_correction": ("click", "Downloads"),
}
SYSTEMS = ["agent", "sequential", "sequential-fast"]
TITLE = "Agent Test Window"


class TestWindow:
    def __init__(self, moving, background=False):
        self.background, self.handle = background, 0
        self.log = Path(tempfile.mkdtemp()) / "events.tsv"
        self.process = subprocess.Popen(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "bench/testapp.ps1"),
             "-Log", str(self.log), "-MoveEveryMs", str(moving), *(["-Background"] if background else [])], creationflags=subprocess.CREATE_NO_WINDOW)

    def events(self, since=0.0):
        rows = [line.split("\t") for line in self.log.read_text(encoding="utf-8").splitlines() if line.count("\t") == 2]
        return [(float(t), kind, name) for t, kind, name in rows if float(t) >= since and kind in ("click", "text")]

    async def wait_ready(self):
        for _ in range(100):
            if self.log.exists() and "ready" in self.log.read_text(encoding="utf-8"):
                ready = next(line for line in self.log.read_text(encoding="utf-8").splitlines() if "\tready\t" in line)
                self.handle = int(ready.split("\t")[2])
                await asyncio.sleep(0.4)
                if not self.in_front():  # Windows often denies focus to new programs; a click grants it
                    left, top, right, _ = win.window_rect(self.handle)
                    x, y = (left + right) // 2, top + 15
                    if win.user32.WindowFromPoint(win.wintypes.POINT(x, y)) == self.handle:
                        win.click(x, y)
                        await asyncio.sleep(0.3)
                if not self.in_front():
                    raise SystemExit("The test window isn't in front. Leave the mouse and keyboard alone and rerun.")
                return
            await asyncio.sleep(0.1)
        raise SystemExit("The test window did not open.")

    def in_front(self):
        return self.background or TITLE in win.title(win.foreground())

    def close(self):
        self.process.terminate()


def planned_events(trace):
    """In no-touch mode: what would have been sent, in the same form as the window's log."""
    events = []
    for action in trace.actions if trace else []:
        if match := re.match(r'(?:click|double|right) \S+(?: \S+)? "(.*?)"', action):
            events.append((trace.acted, "click", match[1]))
        elif match := re.match(r'typed "(.*)"', action):
            events.append((trace.acted, "text", match[1]))
    return events


def judge(name, system, events, speech_end, trace, sent):
    kind, wanted = EXPECTED[name]
    acts = [e for e in events if e[1] == "click"] if kind == "click" else [e for e in events if e[1] == "text"]
    same = lambda name: name.casefold() == wanted.casefold()
    hit = next((t for t, k, n in acts if same(n)), None)
    row = {"clip": name, "system": system, "heard": trace.command if trace else "", "received": [e[2] for e in acts][-3:],
           "correct": bool(acts) and same(acts[-1][2]), "clean": hit is not None and (kind == "text" or len(acts) == 1),
           "latency_ms": None if hit is None else (hit - speech_end) * 1000}
    # More clicks than we sent means someone else used the mouse, so the row can't be trusted.
    row["foreign_input"] = len([e for e in events if e[1] == "click"]) > sent
    if trace:
        row |= {"actions": trace.actions, "problems": trace.problems, "retries": trace.retries,
                "screen_age_ms": trace.screen_age_ms,
                "steps_ms": {k: trace.ms(k) for k in ("paused", "transcript", "infer_start", "first_action", "released", "acted")}}
    return row


async def run_system(system, clips, window, config):
    rows, traces = [], []
    agent = None
    if system == "agent":
        agent = Agent(config, lambda kind, data: traces.append(data) if kind == "done" else None)
        await agent.start()
    try:
        for name, pcm in clips.items():
            if not window.in_front():
                raise SystemExit("The test window lost focus, so the run was stopped.")
            traces.clear()
            start = time.perf_counter()
            speech_end = start + len(pcm) / 32000
            if agent:
                playing = asyncio.create_task(agent.listen_to(recording(pcm, tail_s=5)))
                while not playing.done():  # move on once the clip is over and the agent has settled
                    await asyncio.sleep(0.02)
                    if time.perf_counter() > speech_end + 0.35 and agent.plan and agent.plan.done():
                        break
                playing.cancel()
                trace = traces[-1] if traces else None
                agent.recent = []  # each clip is a separate situation
            else:
                trace = await Sequential(config, 1000 if system == "sequential" else 250).run(recording(pcm, tail_s=1.8))
            await asyncio.sleep(0.15)
            events = window.events(start)
            if window.background:
                events = [e for t in (traces if agent else [trace]) for e in planned_events(t)]
            sent = sum(e[1] == "click" for t in (traces if agent else [trace]) for e in planned_events(t))
            rows.append(judge(name, system, events, speech_end, trace, sent))
        if agent:
            print(f"agent: {agent.observer.frames} frames captured, {agent.observer.snapshots} kept, "
                  f"{agent.brain.calls['model']} model calls, {agent.cancelled} cancelled")
    finally:
        if agent:
            await agent.stop()
    return rows


def summarise(rows):
    print(f"\n{'system':17}{'p50':>7}{'p95':>7}{'max':>7}{'<1 s':>8}{'right result':>14}{'no wrong clicks':>17}")
    for system in dict.fromkeys(r["system"] for r in rows):
        group = [r for r in rows if r["system"] == system]
        times = [r["latency_ms"] for r in group if r["latency_ms"] is not None]
        n = len(group)
        print(f"{system:17}{ms(percentile(times, 50)):>7}{ms(percentile(times, 95)):>7}{ms(max(times, default=None)):>7}"
              f"{sum(t < 1000 for t in times):>5}/{n:<2}{sum(r['correct'] for r in group):>11}/{n:<2}"
              f"{sum(r['clean'] for r in group):>14}/{n:<2}"
              + (f"  ({sum(r['foreign_input'] for r in group)} with outside clicks)" if any(r['foreign_input'] for r in group) else ""))


async def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--reps", type=int, default=1)
    parser.add_argument("--systems", nargs="+", choices=SYSTEMS, default=SYSTEMS)
    parser.add_argument("--clips", nargs="+", choices=EXPECTED, default=list(EXPECTED))
    parser.add_argument("--moving", type=int, default=0)
    parser.add_argument("--no-touch", action="store_true", help="never send mouse or keyboard input")
    args = parser.parse_args(argv)
    load_env()
    clips = {name: read_speech(ROOT / "bench/clips" / f"{name}.wav") for name in args.clips}
    window, rows = TestWindow(args.moving, args.no_touch), []
    try:
        await window.wait_ready()
        config = Config(only_window=TITLE, dry_run=args.no_touch, watch_window=window.handle if args.no_touch else 0)
        for _ in range(args.reps):  # take turns, so drift in service speed affects all systems alike
            for system in args.systems:
                rows += await run_system(system, clips, window, config)
    finally:
        window.close()
        if rows:
            summarise(rows)
            print("Saved", save("end-to-end", rows))
    return rows


if __name__ == "__main__":
    asyncio.run(main())
