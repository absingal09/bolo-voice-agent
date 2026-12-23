"""Ties the four loops together and decides when an action may run.

Inference starts as soon as the user pauses, before we know whether they are finished. Its
result is held at a gate until the silence is long enough. If they carry on speaking first,
the work is cancelled and nothing has happened on screen."""
import asyncio
import contextlib
import re
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import httpx

from agent.execute import Executor, Refused, TargetChanged, in_english, intended, is_risky, not_asked_for
from agent.infer import Brain, ModelError
from agent.listen import Listener
from agent.observe import Observer


def words(text):
    return re.sub(r"[^\w\s\u0900-\u097f]", "", text.lower()).split()  # \w leaves out Hindi vowel signs


PAUSE = r"pause ((the |this )?(voice )?(agent|bolo)|yourself|listening)|stop listening|(agent|bolo) (ko )?roko"
QUIT = r"(close|quit|exit|stop|end|shut down) (the |this )?(voice )?(agent|bolo)|(agent|bolo) (ko )?band (karo|kar do)"


LANGUAGE = (r"((change|switch) (the )?language|language (change|switch|badlo)( karo| kar do)?|"
            r"(speak|use|switch to|change to|change (the )?language to)( in)? (?P<to>hindi|english)|(?P<mode>hindi|english) (mode( on)?|(mein |me )?bolo))")


OTHERS = ("french|german|spanish|italian|portuguese|russian|chinese|japanese|korean|arabic|urdu|tamil|telugu|marathi|gujarati|"
          "punjabi|bengali|kannada|malayalam|odia|assamese")
TYPING = re.compile(r"\b(type|write|enter|search|find|look up|dictate|say|likho|likh|dhoondo|dhundo)\b", re.I)


def only_repeats(action, command, before):
    """Whether typing would just copy what was said. The agent once typed "Speak French" into a chat and sent it.
    It is fine right after the user asked to type or search, or clicked a text box."""
    return (action[0] == "type" and words(action[1]) == words(command)
            and not (before and (TYPING.search(before.command) or any("textbox" in a for a in before.actions[-1:]))))


def about_agent(text):
    """"pause", "quit", "hindi", "english", "language" or "unsupported" (another language) if the command is about the agent itself, else None.
    "Close the agent" once closed another app."""
    text = re.sub(r"^((ok|okay|uh|um|now|please) )+| (now|please)$", "", " ".join(words(text)))
    if re.fullmatch(r"(speak|use|switch to|change to|change (the )?language to)( in)? (" + OTHERS + ")", text):
        return "unsupported"
    if m := re.fullmatch(LANGUAGE, text):
        return m["to"] or m["mode"] or "language"
    return "quit" if re.fullmatch(QUIT, text) else "pause" if re.fullmatch(PAUSE, text) else None


@dataclass
class Trace:
    """When each step of one command happened, in seconds on the perf_counter clock."""
    command: str = ""
    speech_end: float = 0.0
    paused: float = 0.0
    transcript: float = 0.0
    infer_start: float = 0.0
    first_action: float = 0.0
    released: float = 0.0
    acted: float = 0.0
    screen_age_ms: float = 0.0
    retries: int = 0
    actions: list = field(default_factory=list)
    problems: list = field(default_factory=list)

    def ms(self, name):
        value = getattr(self, name)
        return round((value - self.speech_end) * 1000) if value else None


class Agent:
    def __init__(self, config, report=lambda kind, data: None, panel=None):
        self.config, self.report = config, report
        self.observer = Observer(config, panel)
        self.brain = Brain(config)
        self.listener = Listener(config, self.heard_speech, self.heard_pause, self.heard_text,
                                 lambda message: report("problem", message))
        self.hands = ThreadPoolExecutor(1, thread_name_prefix="execute")
        self.executor = None
        self.segments, self.finals = {}, set()
        self.first_segment = 0           # where the current command starts
        self.quiet_since = None          # None while the user is speaking
        self.plan, self.planned = None, None
        self.acting = None               # the action being carried out right now
        self.trace = Trace()
        self.recent, self.recent_at = [], 0.0
        self.history = deque(maxlen=config.memory)  # the Trace of each recent command
        self.cancelled = 0
        self.quiet_changed = asyncio.Event()

    # --- events from the listener ---

    def heard_speech(self):
        self.quiet_since = None
        self.cancel()
        self.report("listening", self.command())

    def heard_pause(self, silent_since):
        self.quiet_since = silent_since
        self.trace = Trace(speech_end=silent_since, paused=time.perf_counter())
        self.report("pause", silent_since)
        # Text from before the pause usually lacks the last word. Sarvam sends an updated version
        # within ~50 ms, so we start inference on that (see heard_text) rather than guess now.

    def heard_text(self, index, text, final):
        # The current segment repeats the audio of those from "since" on, so its text replaces theirs.
        repeated = range(self.listener.since, self.listener.segment)
        if index < self.first_segment or index in repeated:
            return
        self.segments = {i: t for i, t in self.segments.items() if i not in repeated} | {index: text}
        if final:
            self.finals.add(index)
        self.report("transcript", self.command())
        self.consider()

    def pause(self, paused):
        """While paused nothing is heard. Words that were not acted on yet are dropped."""
        self.listener.paused = paused
        self.drop()

    def use_hindi(self, on):
        self.config.hindi = on
        self.drop()
        self.listener.reconnect()

    def drop(self):
        self.cancel()
        if self.quiet_since is None:
            self.quiet_since = time.perf_counter()
        self.start_fresh()

    def command(self):
        return " ".join(self.segments[i] for i in sorted(self.segments) if self.segments[i]).strip()

    def all_final(self):
        return self.listener.segment in self.finals

    # --- planning ---

    def cancel(self):
        if self.plan and not self.plan.done():
            self.plan.cancel()
            self.cancelled += 1
            self.brain.replace_connection()
        self.plan = self.planned = None

    def consider(self):
        """(Re)starts inference if the user is quiet and the words have changed."""
        if self.quiet_since is None or self.listener.segment not in self.segments:
            return
        command = self.command()
        if self.all_final():
            self.trace.transcript = self.trace.transcript or time.perf_counter()
            if not words(command):
                return self.cancel()  # noise that turned out not to be speech
        elif self.config.hindi and re.search(r"[\u0900-\u0dff]", command):
            return  # live text is in Hindi script; the final text will be in English letters, so wait for it
        if words(command) and words(command) != self.planned:
            self.cancel()
            self.planned = words(command)
            self.trace.command = command
            self.plan = asyncio.create_task(self.carry_out(command, self.trace))
        self.quiet_changed.set()

    async def gate(self, command, risky, finished, trace):
        """Waits until it is safe to act. Cancelled from outside if the user speaks again."""
        while not self.all_final():  # partial text can be wrong, even for silence
            self.quiet_changed.clear()
            await self.quiet_changed.wait()
        trace.command = self.command() or trace.command  # empty once an earlier action has used the words up
        if risky:
            needed = self.config.risky_ms
        else:
            try:
                needed = self.config.commit_ms if await finished > self.config.finished_above else self.config.unsure_ms
            except (httpx.HTTPError, ModelError):
                needed = self.config.unsure_ms
        await asyncio.sleep(max(0, self.quiet_since + needed / 1000 - time.perf_counter()))

    async def carry_out(self, command, trace):
        finished = asyncio.create_task(self.brain.finished(command))
        finished.add_done_callback(lambda t: t.cancelled() or t.exception())  # read later, or not at all
        if self.acting and not self.acting.done():
            await asyncio.wait([self.acting])  # we may be asked to undo it, so find out what it did
        done = self.recent if time.perf_counter() - self.recent_at < self.config.correction_s else []
        earlier = self.remembered(skip_last=bool(done))
        steps, passed = [], False
        asked = in_english(command) if self.config.hindi else command  # what the safety rules look at
        try:
            if about_agent(command):
                await self.gate(command, False, finished, trace)
                if wish := about_agent(trace.command):  # the final words can differ from the live ones
                    self.start_fresh()
                    self.report("asked", wish)
                    return
            for step in range(self.config.max_steps):
                again, first = False, True
                snapshot = self.observer.latest
                if snapshot is None:
                    raise ModelError(f"no picture of the screen: {self.observer.last_error}")
                if not trace.infer_start:
                    trace.infer_start = time.perf_counter()
                    trace.screen_age_ms = round((trace.infer_start - self.observer.checked_at) * 1000)
                async with contextlib.aclosing(self.brain.actions(command, snapshot, done, steps, earlier)) as stream:
                    async for action in stream:
                        trace.first_action = trace.first_action or time.perf_counter()
                        action = intended(action, snapshot, asked)
                        if action[0] == "none":
                            break
                        if action[0] == "look":
                            again = True
                            break
                        unasked = not_asked_for(action, snapshot, asked)
                        if not steps and only_repeats(action, command, self.history[-1] if self.history else None):
                            unasked = 'didn\'t type that: start with "type" if you want it written'
                        if unasked:
                            trace.problems.append(unasked)
                            self.report("problem", unasked)
                            break
                        self.executor.prepare(action)
                        if not passed or is_risky(action, snapshot):
                            await self.gate(command, is_risky(action, snapshot), finished, trace)
                            trace.released = trace.released or time.perf_counter()
                            if not passed:
                                self.report("acting", command)
                            passed = True
                        try:
                            # Shielded: once input is being sent it can't be recalled, so if the user
                            # interrupts now, the action must still be recorded for a possible undo.
                            self.start_fresh()  # these words are used up now, even if the user interrupts
                            acting = self.acting = asyncio.create_task(self.act(action, snapshot, first, command, trace, steps))
                            acting.add_done_callback(lambda t: t.cancelled() or t.exception())
                            await asyncio.shield(acting)
                        except TargetChanged as problem:
                            trace.problems.append(str(problem))
                            trace.retries += 1
                            again = True  # look again rather than click the wrong thing
                            break
                        except Refused as problem:
                            trace.problems.append(str(problem))
                            self.report("problem", str(problem))
                            if action[0] == "undo":
                                continue  # the user still wants what comes after "no wait"
                            break
                        first = False
                if not again:
                    break
                await self.settle(snapshot)
            else:
                trace.problems.append("stopped after the maximum number of steps")
            if not passed:
                await self.gate(command, False, finished, trace)
        except (httpx.HTTPError, ModelError) as error:
            trace.problems.append(f"{type(error).__name__}: {error}")
            self.report("problem", str(error))
        except Exception as error:  # one bad command must not stop the agent
            trace.problems.append(f"{type(error).__name__}: {error}")
            self.report("problem", trace.problems[-1])
        finally:
            finished.cancel()
        self.start_fresh()
        self.remember(trace)
        self.planned = None
        self.report("done", trace)

    def remember(self, trace):
        if not any(old is trace for old in self.history):
            self.history.append(trace)

    def remembered(self, skip_last):
        """Recent commands and what came of them. The last one is skipped if the model is told about it anyway."""
        now, lines = time.perf_counter(), []
        for trace in list(self.history)[:-1 if skip_last else None]:
            if now - trace.speech_end < self.config.memory_s:
                failed = f" (failed: {trace.problems[-1]})" if trace.problems and not trace.actions else ""
                lines.append(f'"{trace.command}" -> {", ".join(trace.actions) or "nothing"}{failed}')
        return lines

    def start_fresh(self):
        """The next words belong to a new command."""
        self.first_segment = self.listener.segment + (1 if self.quiet_since is not None else 0)
        self.listener.forget()
        self.segments = {i: t for i, t in self.segments.items() if i >= self.first_segment}

    async def act(self, action, snapshot, first, command, trace, steps):
        loop = asyncio.get_running_loop()
        description, when = await loop.run_in_executor(
            self.hands, lambda: self.executor.run(action, snapshot, first))
        trace.acted = trace.acted or when
        trace.actions.append(description)
        self.remember(trace)  # now, in case the user interrupts before the command is finished
        steps.append(description)
        self.recent, self.recent_at = [f'"{command}" -> {s}' for s in steps], time.perf_counter()

    async def settle(self, before, timeout=1.5, still=0.15):
        """Waits for the screen to react and then stop changing."""
        deadline = time.perf_counter() + timeout
        seen, since = self.observer.latest, time.perf_counter()
        while time.perf_counter() < deadline:
            await asyncio.sleep(0.03)
            if self.observer.latest is not seen:
                seen, since = self.observer.latest, time.perf_counter()
            elif seen is not before and time.perf_counter() - since > still:
                return

    # --- lifecycle ---

    async def start(self):
        loop = asyncio.get_running_loop()
        self.observer.start()
        self.executor = await loop.run_in_executor(self.hands, lambda: Executor(self.config))
        self.connection = asyncio.create_task(self.listener.transcribe())
        await asyncio.gather(self.brain.warm_up(), self.listener.connected.wait(),
                             asyncio.to_thread(self.observer.ready.wait, 5))

    async def listen_to(self, source):
        await self.listener.detect(source)

    async def stop(self):
        self.cancel()
        self.connection.cancel()
        self.observer.stop()
        await self.brain.http.aclose()
        self.hands.shutdown(wait=False)
