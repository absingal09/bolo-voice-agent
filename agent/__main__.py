"""Bolo, a voice computer-use agent. python -m agent starts listening. Speak a command. Ctrl+Alt+P pauses, Ctrl+Alt+Q or Ctrl+C stops."""
import argparse
import asyncio
import contextlib
import json
import os
import sys
import time
from pathlib import Path

from agent.config import Config
from agent.core import Agent
from agent.listen import microphone, read_wav, recording
from agent.panel import Panel, friendly
from agent.win import installed_apps, known_names
from bench.common import ROOT, load_env

SETTINGS = ROOT / "settings.json"        # remembers the language chosen on the panel


def saved_hindi():
    try:
        return bool(json.loads(SETTINGS.read_text(encoding="utf-8")).get("hindi"))
    except (OSError, ValueError, AttributeError):
        return False


def describe(trace):
    total = trace.ms("acted")
    did = ", ".join(trace.actions) or "nothing to do"
    return (f"{total} ms from end of speech | " if total else "") + did + (f" | {trace.problems[-1]}" if trace.problems else "")


class Display:
    """Shows what the agent is doing on the panel."""

    def __init__(self, dry_run):
        self.agent, self.state, self.dry_run = None, "starting", dry_run
        self.loop, self.main = asyncio.get_running_loop(), asyncio.current_task()
        from_panel = lambda act: lambda: self.loop.call_soon_threadsafe(act)
        self.panel = Panel(lambda: self.agent.listener.level if self.agent else 0.0, self.resting,
                           from_panel(self.toggle_pause), from_panel(self.main.cancel), from_panel(self.toggle_language),
                           lambda: "EN + \u0939\u093f\u0902" if self.agent and self.agent.config.hindi else "EN")
        self.panel.start()
        self.panel.created.wait(3)

    def resting(self):
        if self.state == "starting":
            return "starting"
        if self.agent.listener.paused:
            return "paused"
        return "ready" if self.agent.listener.connected.is_set() else "offline"

    def show(self, state, words=None, detail="", ms=None):
        self.state = state
        self.panel.show(state, words, detail, ms)

    def ready(self):
        self.show("ready", "Bolo is ready", 'Say a command, or "change language"')

    def toggle_pause(self):
        if self.state == "starting":
            return
        self.agent.pause(not self.agent.listener.paused)
        if self.agent.listener.paused:
            self.show("paused", "Paused", "Not listening. Ctrl+Alt+P to continue")
        else:
            self.ready()

    def toggle_language(self, hindi=None):
        if self.state == "starting":
            return
        hindi = not self.agent.config.hindi if hindi is None else hindi
        if hindi == self.agent.config.hindi:
            return self.switched("Hindi + English" if hindi else "English")
        self.agent.use_hindi(hindi)
        with contextlib.suppress(OSError):
            SETTINGS.write_text(json.dumps({"hindi": hindi}), encoding="utf-8")
        name = "Hindi + English" if hindi else "English"
        self.show("thinking", name, "Switching language")
        self.loop.call_later(0.1, self.switched, name)

    def switched(self, name, tries=50):
        if self.agent.listener.switching:
            if tries:
                self.loop.call_later(0.1, self.switched, name, tries - 1)
            else:
                self.show("problem", name, "Can't reach Sarvam. Still trying")
        elif self.agent.listener.paused:
            self.show("paused", name, "Paused. Ctrl+Alt+P to continue")
        else:
            self.show("ready", name, "Speak either one, or mix them" if self.agent.config.hindi else "Say a command")

    def quiet(self, since):
        """The user stopped talking a moment ago. Short gaps between words don't get this far."""
        if self.agent.quiet_since == since and self.state == "listening":
            if self.agent.plan and not self.agent.plan.done():
                self.show("thinking", None, "Thinking")
            elif time.perf_counter() - since > 2:
                self.show("ready", "", "Ready")  # it was only noise
            else:
                self.loop.call_later(0.2, self.quiet, since)

    def report(self, kind, data):
        if kind == "asked":
            {"pause": self.toggle_pause, "quit": self.main.cancel, "language": self.toggle_language,
             "unsupported": lambda: self.show("problem", None, "Only English and Hindi + English for now"),
             "hindi": lambda: self.toggle_language(True), "english": lambda: self.toggle_language(False)}[data]()
            return
        if (self.agent.listener.paused or self.agent.listener.switching) and kind != "done":
            return
        if kind == "listening":
            self.show("listening", data, "Listening")
        elif kind == "transcript" and data and self.state in ("listening", "thinking"):
            self.show(self.state, data, self.state.capitalize())
        elif kind == "pause":
            self.loop.call_later(0.25, self.quiet, data)
        elif kind == "acting":
            self.show("thinking", data, "Working")
        elif kind == "problem":
            self.show("problem", None, friendly(data))
        elif kind == "done":
            did = ", ".join(friendly(a) if i == 0 else friendly(a)[:1].lower() + friendly(a)[1:] for i, a in enumerate(data.actions))
            failed = data.problems[-1] if len(data.problems) > data.retries else ""  # a retry that worked isn't a failure
            detail = friendly(failed) if failed else ("Preview: " if self.dry_run and did else "") + (did or "Nothing to do")
            self.show("problem" if failed else "done" if did else "ready", data.command, detail, data.ms("acted"))


async def main():
    parser = argparse.ArgumentParser(prog="python -m agent", description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="show what it would do, without doing it")
    parser.add_argument("--only-window", metavar="TITLE", help="only click and type in windows with this in the title")
    parser.add_argument("--no-panel", action="store_true", help="don't show the status panel")
    parser.add_argument("--hindi", action="store_true", help="also understand Hindi and Hinglish (or switch on the panel)")
    parser.add_argument("--wav", type=Path, nargs="+", help="use 16 kHz mono recordings instead of the microphone")
    args = parser.parse_args()
    load_env()
    if not os.environ.get("SARVAM_API_KEY"):
        raise SystemExit("SARVAM_API_KEY is missing. Copy .env.example to .env and add your key.")

    display = None if args.no_panel else Display(args.dry_run)
    log = ROOT / "bench/results/live.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)

    running = asyncio.current_task()

    def report(kind, data):
        if kind == "done":
            print(f"  {data.command!r} -> {describe(data)}")
            with log.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "command": data.command, "dry_run": args.dry_run,
                                    "actions": data.actions, "problems": data.problems, "retries": data.retries,
                                    **{k: data.ms(k) for k in ("transcript", "first_action", "released", "acted")}}) + "\n")
        elif kind == "problem":
            print("  !", data)
        elif kind == "asked":
            print("  You asked the agent to " + (data if data in ("pause", "quit") else "change language" if data == "language" else "use a language it doesn't know" if data == "unsupported" else f"use {data.capitalize()}") + ".")
            if not display and data == "quit":
                running.cancel()
        if display:
            display.report(kind, data)

    own = ROOT / "names.txt"
    own = [line.strip() for line in own.read_text(encoding="utf-8").splitlines() if line.strip()] if own.exists() else []
    names = known_names(installed_apps(), own)
    agent = Agent(Config(dry_run=args.dry_run, only_window=args.only_window, names=names, hindi=args.hindi or saved_hindi()), report,
                  display and display.panel)
    if display:
        display.agent = agent
    await agent.start()
    if display:
        display.ready()
        if not display.panel.has_keys:
            print("Another program uses Ctrl+Alt+P, L or Q, so a shortcut may not work here.")
    print("Bolo is ready. Say a command, or press Ctrl+C to stop.")
    try:
        if args.wav:
            for path in args.wav:
                await agent.listen_to(recording(read_wav(path)))
                if agent.plan:
                    await asyncio.wait([agent.plan], timeout=8)
        else:
            await agent.listen_to(microphone())
    finally:
        calls = agent.brain.calls
        print(f"\n{agent.observer.frames} frames seen, {agent.observer.snapshots} kept, {calls['model']} model calls, "
              f"{calls['decision']} finished-speaking checks, {agent.listener.audio_sent_s:.0f} s of audio sent")
        await agent.stop()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    sys.stdout.flush()
    os._exit(0)  # skips Python's shutdown, which prints a harmless error about the panel's thread
