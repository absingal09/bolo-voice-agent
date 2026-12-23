"""The rules that keep a fast agent from doing the wrong thing. No network, microphone or mouse."""
import asyncio
import time
from types import SimpleNamespace

import httpx
import numpy as np
import pytest

from agent import core, execute, infer, listen, observe, win, youtube
from agent.config import Config
from agent.execute import Refused, TargetChanged, is_risky
from agent.observe import Snapshot


def screen(*names):
    elements = tuple(win.Element("button", name, (i * 100, 0, i * 100 + 80, 40)) for i, name in enumerate(names))
    return Snapshot(1, 7, "Test", (0, 0, 800, 600), elements, b"jpeg", 0.0)


class FakeBrain:
    def __init__(self, replies, sure=1.0, delay=0.02):
        self.replies, self.sure, self.delay, self.asked = replies, sure, delay, []

    async def actions(self, words, snapshot, done=(), steps=(), earlier=()):
        self.asked.append((words, list(done), list(steps)))
        self.earlier = list(earlier)
        await asyncio.sleep(self.delay)
        for action in self.replies(words, done, steps):
            yield action

    async def finished(self, words, latest=None):
        return self.sure

    def replace_connection(self):
        pass


class FakeExecutor:
    def __init__(self, slow=0.0, fail_first=False):
        self.done, self.slow, self.fail_first = [], slow, fail_first

    def prepare(self, action):
        pass

    def run(self, action, snapshot, first):
        time.sleep(self.slow)
        if self.fail_first:
            self.fail_first = False
            raise TargetChanged("moved")
        self.done.append(action)
        return f"{action[0]} {action[1]}", time.perf_counter()


@pytest.fixture
def make(monkeypatch):
    monkeypatch.setenv("SARVAM_API_KEY", "test")

    def build(replies, executor=None, sure=1.0, names=("Save", "Delete"), **config):
        agent = core.Agent(Config(commit_ms=60, unsure_ms=250, risky_ms=400, **config))
        agent.observer = SimpleNamespace(latest=screen(*names), checked_at=time.perf_counter(), last_error=None)
        agent.brain, agent.executor = FakeBrain(replies, sure), executor or FakeExecutor()
        agent.settle = lambda before: asyncio.sleep(0)
        return agent
    return build


def say(agent, text, final=True):
    agent.listener.segment += 1
    agent.listener.since = agent.listener.segment
    agent.heard_speech()
    agent.heard_pause(time.perf_counter())
    agent.heard_text(agent.listener.segment, text, False)
    if final:
        agent.heard_text(agent.listener.segment, text, True)


def test_runs_a_command_once(make):
    async def run():
        agent = make(lambda *_: [("click", 1)])
        say(agent, "Click save.")
        await asyncio.sleep(0.2)
        assert agent.executor.done == [("click", 1)]
        assert len(agent.brain.asked) == 1  # the final text matched, so no second model call
    asyncio.run(run())


def test_speaking_again_cancels_before_anything_happens(make):
    async def run():
        agent = make(lambda words, *_: [("click", 2 if "downloads" in words else 1)], names=("Settings", "Downloads"))
        say(agent, "Click settings.")
        await asyncio.sleep(0.03)  # inference is done, but the silence is still too short
        say(agent, "No wait, click downloads.")
        await asyncio.sleep(0.2)
        assert agent.executor.done == [("click", 2)]
        assert agent.brain.asked[-1][0] == "Click settings. No wait, click downloads."
    asyncio.run(run())


def test_correction_after_the_action_knows_what_was_done(make):
    async def run():
        agent = make(lambda words, done, _: [("undo", None), ("open", "notepad")] if done else [("open", "calculator")])
        say(agent, "Open the calculator.")
        await asyncio.sleep(0.2)
        say(agent, "No wait, open notepad.")
        await asyncio.sleep(0.2)
        assert agent.executor.done == [("open", "calculator"), ("undo", None), ("open", "notepad")]
        assert agent.brain.asked[-1][:2] == ("No wait, open notepad.", ['"Open the calculator." -> open calculator'])
    asyncio.run(run())


def test_correction_continues_when_undo_is_impossible(make):
    class CannotUndo(FakeExecutor):
        def run(self, action, snapshot, first):
            if action[0] == "undo":
                raise Refused("can't undo a click")
            return super().run(action, snapshot, first)

    async def run():
        agent = make(lambda *_: [("undo", None), ("click", 1)], executor=CannotUndo())
        say(agent, "No wait, click save.")
        await asyncio.sleep(0.2)
        assert agent.executor.done == [("click", 1)]
    asyncio.run(run())


def test_interrupting_mid_action_still_records_it(make):
    async def run():
        agent = make(lambda words, *_: [("open", "calculator"), ("type", "5")] if "calculator" in words else [("undo", None)],
                     executor=FakeExecutor(slow=0.1))
        say(agent, "Open the calculator.")
        await asyncio.sleep(0.12)  # the window is opening right now
        say(agent, "Stop, undo that.")
        await asyncio.sleep(0.4)
        assert agent.executor.done == [("open", "calculator"), ("undo", None)]  # never typed
    asyncio.run(run())


def test_remembers_earlier_commands(make):
    async def run():
        agent = make(lambda words, *_: [("none", None)] if "Go to" in words else [("click", 1)], correction_s=0.0)
        for words in ("Click save.", "No, go. Go to.", "Uh YouTube."):
            say(agent, words)
            await asyncio.sleep(0.2)
        assert agent.brain.earlier == ['"Click save." -> click 1', '"No, go. Go to." -> nothing']
        agent.config.memory_s = 0
        assert agent.remembered(False) == []
        agent.config.memory_s, agent.config.correction_s = 300, 4
        say(agent, "No wait.")  # the last action is described as just done, so it isn't listed twice
        await asyncio.sleep(0.2)
        assert len(agent.brain.earlier) == 2
    asyncio.run(run())


def test_closing_means_the_tab_in_a_browser():
    tab = win.Element("tab", "YouTube", (0, 0, 200, 40))
    on_tab, on_window = win.Element("button", "Close", (170, 10, 190, 30)), win.Element("button", "Close", (760, 0, 800, 30))
    everything = win.Element("button", "Close all", (300, 300, 400, 330))
    view = lambda title: Snapshot(1, 7, title, (0, 0, 800, 600), (tab, on_tab, on_window, everything), b"", 0.0)
    brave, notepad = view("YouTube - Brave"), view("Untitled - Notepad")
    assert '2 button "Close" (on tab "YouTube")' in infer.describe(brave)
    assert '3 button "Close" (closes the whole window)' in infer.describe(brave)
    for action in (("key", "alt+f4"), ("click", 3), ("close", "window"), ("close", "tab")):
        assert execute.intended(action, brave, "Close this.") == ("close", "tab")
        assert execute.intended(action, brave, "Close the browser.") == ("close", "window")
        assert execute.intended(action, notepad, "Close this.") == ("close", "window")
        assert execute.intended(action, notepad, "Close this tab.") == ("close", "tab")
    assert execute.intended(("click", 2), brave, "Close it.") == ("click", 2)
    assert execute.intended(("close", "Brave"), brave, "Close the browser.") == ("close", "window")
    refused = lambda action, words: bool(execute.not_asked_for(action, brave, words))
    assert refused(("close", "tab"), "Go back to the video.") and not refused(("close", "tab"), "Close it.")
    assert refused(("click", 4), "Close.") and not refused(("click", 4), "Close all of them.")
    assert is_risky(("close", "window"), brave) and not is_risky(("close", "tab"), brave)


def test_titles_are_not_risky_buttons():
    long = "Post | LinkedIn - Brave - 3 running windows pinned"
    assert execute.not_asked_for(("click", 1), screen(long), "Open the first one.") is None
    assert execute.not_asked_for(("click", 1), screen("Block"), "Switch to the YouTube tab.")


def test_finding_tabs_and_windows_by_name():
    titles = ["Spotify - Web Player", "(playing) The Scientist - YouTube", "Inbox (896) - VIT Mail"]
    assert win.best_match("YouTube tab", titles) == 1 and win.best_match("playing", titles) == 1
    assert win.best_match("spotifi", titles) == 0 and win.best_match("the VIT mail", titles) == 2
    assert win.best_match("Notepad", titles) is None
    assert win.clean_name("tab", "Song - YouTube - Audio playing - Memory usage - 401 MB") == "(playing) Song - YouTube"


def test_never_acts_on_partial_text_or_noise(make):
    async def run():
        agent = make(lambda *_: [("click", 1)])
        say(agent, "Okay.", final=False)
        await asyncio.sleep(0.15)
        agent.heard_text(agent.listener.segment, "", True)  # Sarvam decides it was only noise
        await asyncio.sleep(0.15)
        assert agent.executor.done == []
    asyncio.run(run())


@pytest.mark.parametrize("sure, action, earliest", [(1.0, ("click", 1), 0.06), (0.0, ("click", 1), 0.25), (1.0, ("click", 2), 0.4)])
def test_waits_longer_when_unsure_or_risky(make, sure, action, earliest):
    async def run():
        agent = make(lambda *_: [action], sure=sure)
        start = time.perf_counter()
        say(agent, "Delete it.")
        await agent.plan
        assert earliest <= time.perf_counter() - start < earliest + 0.12
        assert agent.executor.done == [action]
    asyncio.run(run())


def test_looks_again_if_the_target_changed(make):
    async def run():
        agent = make(lambda *_: [("click", 1)], executor=FakeExecutor(fail_first=True))
        say(agent, "Click save.")
        await asyncio.sleep(0.2)
        assert agent.executor.done == [("click", 1)] and len(agent.brain.asked) == 2
    asyncio.run(run())


def test_relocate():
    save = win.Element("button", "Save", (0, 0, 80, 40))
    moved = win.Element("button", "Save", (500, 300, 580, 340))
    assert win.relocate(save, [moved]) == moved
    assert win.relocate(save, [win.Element("button", "Delete", save.rect)]) is None
    blank = win.Element("button", "", (0, 0, 80, 40))
    assert win.relocate(blank, [win.Element("button", "", (300, 0, 380, 40))]) is None  # may be another control
    assert win.relocate(save, [moved, win.Element("button", "Save", (700, 0, 780, 40))]) is None  # ambiguous


def test_resumed_speech_is_heard_as_one_sentence(make, monkeypatch):
    monkeypatch.setattr(listen, "SileroVoiceActivityDetector", lambda: lambda chunk: float(any(chunk)))
    loud, quiet = b"\x01" * 1024, bytes(1024)

    async def run():
        agent = make(lambda *_: [("click", 1)])
        listener = agent.listener

        async def source():
            for chunk in [loud] * 5 + [quiet] * 6 + [loud] * 5 + [quiet] * 4:
                yield time.perf_counter(), chunk
        await listener.detect(source())
        sent = []
        while not listener.outgoing.empty():
            sent.append(listener.outgoing.get_nowait())
        second = sent[sent.index('{"event":"speech_end"}') + 1:]
        assert b"".join(m for m in second if isinstance(m, bytes)).count(b"\x01") == 10 * 1024  # both halves
        agent.heard_text(1, "Open VIT mail.", False)
        agent.heard_text(0, "Open.", True)  # the short piece arrives late and is ignored
        assert agent.command() == "Open VIT mail."
        agent.start_fresh()
        assert listener.spoken == []
        agent.cancel()
    asyncio.run(run())


@pytest.mark.parametrize("name, words, allowed", [
    ("Send", "Open VIT mail.", False), ("Send", "Send it.", True), ("Don't Save", "uh, don't save it.", True),
    ("Don't Save", "Don't take this.", False), ("Delete", "Remove this one.", True), ("Inbox", "Open mail.", True)])
def test_risky_buttons_need_to_be_asked_for(name, words, allowed):
    assert (execute.not_asked_for(("click", 1), screen(name), words) is None) == allowed


def test_websites_only_open_the_browser():
    assert win.website("YouTube") == "https://youtube.com"
    assert win.website("youtube.com/results?search_query=love+dose").startswith("https://youtube.com/")
    for name in ("file:///c:/x", "..\\x.exe", "C:\\Windows\\x.exe", "notepad", "a b.com"):
        assert win.website(name) is None


def test_volume_can_be_undone(monkeypatch):
    now = [(0.95, True)]
    monkeypatch.setattr(execute.sound, "get", lambda: now[0])
    monkeypatch.setattr(execute.sound, "put", lambda *state: now.__setitem__(0, state))
    monkeypatch.setattr(execute.win, "cursor", lambda: (5, 5))
    monkeypatch.setattr(execute.win, "Scanner", lambda: None)  # Windows ties it to a dedicated thread
    executor = execute.Executor(Config())
    executor.run(("volume", "up"), screen())
    assert now[0] == (1.0, False)  # louder also means audible
    executor.run(("volume", "mute"), screen())
    executor.run(("volume", "mute"), screen())
    assert now[0] == (1.0, True)  # muting twice doesn't unmute
    for _ in range(3):
        executor.run(("undo", None), screen())
    assert now[0] == (0.95, True)


def test_risky_actions():
    assert is_risky(("click", 2), screen("Save", "Delete"))
    assert not is_risky(("click", 1), screen("Save", "Delete"))
    assert is_risky(("key", "alt+F4"), screen())


@pytest.mark.parametrize("line, action", [
    ("click 12", ("click", 12)), ("- click [3]", ("click", 3)), ("type hello world", ("type", "hello world")),
    ('type "hi"', ("type", "hi")), ("tap 500 20", ("tap", (500, 20))), ("tap 5000 20", None), ("click save", None),
    ("scroll sideways", None), ("volume Up", ("volume", "up")), ("volume 50", None), ("switch YouTube", ("switch", "YouTube")), ("close", ("close", "tab")),
    ("play Tum Hi Ho", ("play", "Tum Hi Ho")), ("play", ("key", "playpause")),
    ("minimize window", ("minimize", None)), ("undo everything", None), ("undo", ("undo", None)), ("Sure! I will click", None), ("", None)])
def test_parse(line, action):
    assert infer.parse(line) == action


def test_slow_reply_is_raced_by_a_second_request(monkeypatch):
    monkeypatch.setenv("SARVAM_API_KEY", "test")

    async def run():
        requests = []

        async def reply(request):
            requests.append(request)
            await asyncio.sleep(2 if len(requests) == 1 else 0.05)
            return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"click 1\\nkey enter"}}]}\n\ndata: [DONE]\n')

        brain = infer.Brain(Config(hedge_ms=100))
        brain.http = httpx.AsyncClient(transport=httpx.MockTransport(reply))
        start = time.perf_counter()
        assert [a async for a in brain.actions("go", screen("A"))] == [("click", 1), ("key", "enter")]
        assert time.perf_counter() - start < 0.5 and len(requests) == 2
    asyncio.run(run())


def test_pausing_hears_nothing_and_drops_unfinished_words():
    async def run():
        sent, heard = [], []
        agent = core.Agent(Config())
        agent.listener._send = lambda *m: sent.extend(m)
        agent.listener.segment, agent.segments = 0, {0: "delete every"}  # the user is in the middle of a sentence
        agent.pause(True)
        agent.heard_text(0, "delete everything", True)                   # a late transcript of it
        assert agent.command() == "" and agent.plan is None

        async def loud():
            for i in range(20):
                yield i * 0.032, np.full(512, 9000, np.int16).tobytes()
        await agent.listener.detect(loud())
        assert sent == [] and agent.listener.level == 0.0
        agent.pause(False)
        assert not agent.listener.paused
    asyncio.run(run())


def test_the_panel_is_not_a_change_on_screen():
    from agent.observe import Observer, changed
    panel = SimpleNamespace(rect=(700, 500, 780, 540), small_rect=(700, 500, 780, 540), area=(300, 400, 800, 600))
    observer, screen_now = Observer(Config(), panel), np.zeros((600, 800, 3), np.uint8)
    with_panel = screen_now.copy()
    with_panel[420:560, 320:780] = 255
    same = lambda a, b: not changed(observer._comparable(a, (0, 0, 800, 600)), observer._comparable(b, (0, 0, 800, 600)), 0.002)
    assert same(screen_now, with_panel)
    elsewhere = screen_now.copy()
    elsewhere[50:150, 50:250] = 255
    assert not same(screen_now, elsewhere)
    assert observer._hide(with_panel, (0, 0, 800, 600))[520, 720, 0] == 128


def test_panel_wording():
    from agent import panel
    assert panel.friendly('click button "Save"') == "Clicked Save"
    assert panel.friendly('closed the tab "YouTube"') == "Closed the tab YouTube"
    face = panel.font(18)
    assert panel.fit("open the calculator and the notepad", face, 180, keep_end=True).endswith("the notepad")
    assert panel.fit("short", face, 500) == "short"


def test_hindi_words_reach_the_safety_rules():
    from agent.execute import in_english, intended, not_asked_for
    send, dont_save, everything = screen("Send"), screen("Don't Save"), screen("Close all")
    asked = lambda view, words: not_asked_for(("click", 1), view, in_english(words)) is None
    assert asked(send, "Yeh mail bhej do.") and asked(send, "Isko bhejo") and not asked(send, "Mail kholo.")
    assert not asked(send, "Isko mat bhejo.") and not asked(send, "Abhi bhejna mat.")
    assert asked(dont_save, "Band karo, save mat karo.") and asked(dont_save, "Bina save kiye band karo")
    assert not asked(dont_save, "Isko save karo.") and not asked(dont_save, "Open the match")
    assert asked(everything, "Sab band karo") and not asked(everything, "Band karo")
    brave = Snapshot(1, 7, "YouTube - Brave", (0, 0, 800, 600), (), b"", 0.0)
    assert intended(("close", "window"), brave, in_english("Isko band karo")) == ("close", "tab")
    assert not_asked_for(("close", "tab"), brave, in_english("Isko band karo")) is None
    assert not_asked_for(("close", "tab"), brave, in_english("Isko band mat karo"))
    assert in_english("Open the calculator") == "Open the calculator"


def test_hindi_text_is_compared_with_its_vowels():
    assert core.words("\u0915\u093e.") != core.words("\u0915\u0940.")


def test_commands_about_the_agent_itself():
    about = core.about_agent
    assert about("Close the agent.") == about("Okay, quit the agent please") == about("Agent band karo.") == "quit"
    assert about("Close Bolo.") == about("Bolo ko band karo.") == "quit" and about("Pause Bolo") == "pause"
    assert about("Hindi mein bolo.") == "hindi" and about("YouTube band karo.") is None
    assert about("uh Pause the agent.") == about("Stop listening.") == "pause"
    for other in ("Pause.", "Pause it.", "Pause the video.", "Close this.", "Close the agent tab.", "Stop.", "Open the agent."):
        assert about(other) is None, other


def test_switching_language_reconnects_and_ignores_half_a_command(monkeypatch):
    import json
    import websockets
    paths, sockets = [], []

    async def server(ws):
        paths.append(ws.request.path)
        sockets.append(ws)
        started = 0
        async for message in ws:
            if isinstance(message, str) and "speech_end" in message:
                await ws.send(json.dumps({"event": "transcript.final", "utterance_idx": started, "text": f"text {len(paths)}"}))
                started += 1

    async def run():
        async with websockets.serve(server, "127.0.0.1", 0) as s:
            monkeypatch.setenv("SARVAM_WS_URL", f"ws://127.0.0.1:{s.sockets[0].getsockname()[1]}")
            monkeypatch.setenv("SARVAM_API_KEY", "test")
            agent, heard = core.Agent(Config()), []
            agent.listener.on_text = lambda index, text, final: heard.append((index, text))
            listener = agent.listener
            connection = asyncio.create_task(listener.transcribe())
            await asyncio.wait_for(listener.connected.wait(), 5)
            speak = lambda: (listener._begin([bytes(1024)]), listener._send('{"event":"speech_end"}'))
            speak()
            await asyncio.sleep(0.2)
            listener._begin([bytes(1024)])   # the user is in the middle of a sentence
            agent.use_hindi(True)
            assert listener.switching
            started = time.perf_counter()
            while listener.switching:
                assert time.perf_counter() - started < 3
                await asyncio.sleep(0.01)
            listener.forget()
            speak()
            await asyncio.sleep(0.2)
            connection.cancel()
            return heard, listener.segment
    heard, last = asyncio.run(run())
    assert len(paths) == 2 and "translit" not in paths[0] and "translit" in paths[1]
    assert heard == [(0, "text 1"), (last, "text 2")]  # the unfinished sentence never came back


def test_video_time_does_not_change_the_name():
    name = lambda text: win.clean_name("button", text)
    assert name("0 Minutes 1 Seconds of 3 Minutes 5 Seconds") == name("2 Minutes 0 Seconds of 3 Minutes 5 Seconds")
    assert name("5 Minutes of fame") == "5 Minutes of fame"


def test_changing_language_by_voice():
    about = core.about_agent
    assert about("Language change.") == about("Change the language") == about("Language badlo.") == "language"
    assert about("Speak Hindi.") == about("Okay, switch to Hindi") == about("Hindi mode") == "hindi"
    assert about("Switch to English.") == about("Change language to English") == "english"
    for other in ("Hindi songs", "Search for Hindi", "Switch to the English tab", "Change the language in settings"):
        assert about(other) is None, other


def test_a_bare_yes_only_presses_an_answer_button():
    from agent.execute import in_english
    asked = lambda label, words: execute.not_asked_for(("click", 1), screen(label), words) is None
    assert not asked("Shall I commit this and publish it as a public repo now?", "Yes.") and not asked("Publish it", "Okay.")
    assert not asked("Publish it", in_english("Haan.")) and not asked("Settings", "Yes yes.")
    assert execute.not_asked_for(("key", "enter"), screen("Send"), "Yes.") and execute.not_asked_for(("tap", (5, 5)), screen("Send"), "Yes.")
    assert asked("Yes", "Yes.") and asked("OK", "Okay.") and asked("Allow", "Yes.") and asked("Cancel", "No.")
    assert asked("Settings", "Yes, open settings.")


def test_spoken_words_are_not_typed_unless_asked():
    said = lambda command, *actions: core.Trace(command=command, actions=list(actions))
    assert core.only_repeats(("type", "Speak French"), "Speak French.", None)
    assert core.only_repeats(("type", "VIT mail"), "VIT mail", said("Open Brave.", "opened Brave"))
    assert not core.only_repeats(("type", "hello"), "Type hello.", None)
    assert not core.only_repeats(("type", "Dua Lipa"), "Dua Lipa.", said("Search on Spotify.", "opened Spotify"))
    assert not core.only_repeats(("type", "Dua Lipa"), "Dua Lipa.", said("Click the box", 'click textbox "Search"'))
    assert core.about_agent("Speak French.") == "unsupported" and core.about_agent("Play French songs.") is None


def test_search_boxes_are_text_boxes():
    """YouTube's search box is officially a dropdown, so songs were once typed into the address bar."""
    def control(kind, editable=False, readonly=False):
        values = {win.UIA.UIA_IsTextPatternAvailablePropertyId: editable, win.UIA.UIA_ValueIsReadOnlyPropertyId: readonly}
        return SimpleNamespace(CachedControlType=kind, GetCachedPropertyValue=values.get)
    assert win.kind_of(control(50003, editable=True)) == "textbox" and win.kind_of(control(50003)) == "dropdown"
    assert win.kind_of(control(50030, True, readonly=True)) is None  # a web page
    assert win.kind_of(control(50030, True)) == "document"           # Notepad


def test_play_opens_the_first_video(monkeypatch):
    page = '"videoRenderer":{"videoId":"abc-DEF_123","thumbnail":{},"title":{"runs":[{"text":"Tum \\"Hi\\" Ho"}]}}'
    assert youtube.first_video(page) == ("https://www.youtube.com/watch?v=abc-DEF_123", 'Tum "Hi" Ho')
    assert youtube.first_video("nothing here") is None
    opened, sent, title = [], [], ["Inbox - Brave"]
    monkeypatch.setattr(win, "Scanner", lambda: SimpleNamespace(focused=lambda: "address"))
    monkeypatch.setattr(win, "cursor", lambda: (5, 5))
    monkeypatch.setattr(win, "title", lambda hwnd: title[0])
    monkeypatch.setattr(win, "press", sent.append)
    monkeypatch.setattr(win, "type_text", sent.append)
    monkeypatch.setattr(win.os, "startfile", opened.append)
    executor = execute.Executor(Config())
    executor.videos.find = lambda name: youtube.first_video(page)
    executor.run(("play", "Tum Hi Ho"), screen())
    assert opened == ["https://www.youtube.com/watch?v=abc-DEF_123"] and not sent
    title[0] = "(3) Arijit Singh - YouTube - Brave"  # already on YouTube: stay in the tab
    executor.run(("play", "Tum Hi Ho"), screen())
    assert len(opened) == 1 and sent == ["ctrl+l", opened[0], "delete", "enter"]
    sent.clear()
    executor.undo_stack.append(('click textbox "Search"', None))
    for text in ("new search", "more"):
        executor.run(("type", text), screen(), first=False)
    assert sent == ["ctrl+a", "new search", "more"]  # replaces an old search, but nothing else
    title[0] = "Inbox - Brave"
    executor.videos.find = lambda name: None  # no connection, or YouTube changed its page
    assert executor.run(("play", "Tum Hi Ho"), screen())[0].startswith("opened the YouTube results")
    assert opened[-1].endswith("search_query=Tum+Hi+Ho")


def test_typing_on_a_website_uses_its_own_search_box():
    boxes = tuple(win.Element("textbox", name, (0, i * 50, 400, i * 50 + 40)) for i, name in enumerate(("Address and search bar", "Search")))
    chosen = lambda words, page="YouTube - Brave", found=boxes: execute.intended(
        ("click", 1), Snapshot(1, 7, page, (0, 0, 800, 600), found, b"", 0.0), words)
    assert chosen("Type song by Arijit Singh.") == ("click", 2)
    assert chosen("Search Google for Arijit Singh.") == ("click", 1) and chosen("Click the address bar.") == ("click", 1)
    assert chosen("Type hello.", found=boxes[:1]) == ("click", 1)  # a page without a search box
    voice = boxes + (win.Element("button", "Search with your voice", (500, 50, 540, 90)),)
    for words, number in (("Type song by Arijit Singh.", 2), ("Search with my voice.", 3)):
        assert execute.intended(("click", 3), Snapshot(1, 7, "YouTube - Brave", (0, 0, 800, 600), voice, b"", 0.0), words) == ("click", number)
    pause = Snapshot(1, 7, "YouTube - Brave", (0, 0, 800, 600), (win.Element("button", "Pause (k)", (0, 0, 40, 40)),), b"", 0.0)
    assert execute.not_asked_for(("click", 1), pause, "Play a song.") and not execute.not_asked_for(("click", 1), pause, "Pause the video.")


def test_controls_that_appear_late_are_noticed(monkeypatch):
    """Brave lists a page's controls after the picture has stopped changing."""
    early = [win.Element("textbox", "Address and search bar", (0, 0, 100, 20))]
    late = early + [win.Element("textbox", "Search", (0, 40, 100, 60))]
    scans = []

    def scan(hwnd, limit):
        scans.append(time.perf_counter())
        return early if scans[-1] - scans[0] < 0.4 else late
    monkeypatch.setattr(win, "Scanner", lambda: SimpleNamespace(scan=scan))
    monkeypatch.setattr(win, "window_rect", lambda hwnd: (0, 0, 200, 200))
    monkeypatch.setattr(win, "windows", lambda: [])
    watcher = observe.Observer(Config(watch_window=7))
    monkeypatch.setattr(watcher, "_grab", lambda screen, rect: np.zeros((200, 200, 3), np.uint8))  # never changes
    watcher.start()
    assert watcher.ready.wait(3) and len(watcher.latest.elements) == 1
    time.sleep(1.0)
    assert [e.name for e in watcher.latest.elements][-1] == "Search" and watcher.snapshots == 2
    watcher.stop()
