"""python -m bench.my_voice   Records you reading ten commands, then compares speech settings on them.

With --hindi the commands are in Hindi and Hinglish. The recordings stay in bench/my_voice (ignored by git) and are sent only to Sarvam for transcription."""
import argparse
import array
import asyncio
import difflib
import time
import wave

from agent import win
from agent.config import Config
from agent.listen import RATE, Listener, microphone, read_wav, recording
from bench.common import ROOT, load_env, percentile

FOLDER = ROOT / "bench/my_voice"
PHRASES = ["Open Brave", "Open YouTube in another tab", "Go to YouTube and play Love Dose by Yo Yo Honey Singh",
           "Open VIT mail", "Tell me the Suzlon share price", "Close the other tab", "Increase the volume",
           "Open the calculator, no wait, open notepad", "Type hello, how are you", "Scroll down and click on the first video"]
HINDI = ["Brave kholo", "Yeh tab band karo", "YouTube par Arijit Singh ka gaana chalao", "Awaaz thodi kam karo",
         "Calculator kholo, nahi ruko, notepad kholo", "Neeche scroll karo", "YouTube wale tab par jao", "Yeh mail bhej do",
         "Jo tab abhi band kiya wo wapas kholo", "Search box mein Delhi ka mausam type karo"]
SETTINGS = {"as before": dict(names=(), context_s=0), "current": {}, "current, auto language": dict(language="auto")}


def words(text):
    return "".join(c if c.isalnum() else " " for c in text.lower()).split()


def count_right(expected, heard):
    """Hindi in English letters has no fixed spelling (wapas, vaapas), so close matches count."""
    heard, right = words(heard), 0
    for word in words(expected):
        if close := difflib.get_close_matches(word, heard, 1, 0.6):
            heard.remove(close[0])
            right += 1
    return right


def level(pcm):
    samples = sorted(map(abs, array.array("h", pcm)))
    return samples[int(len(samples) * 0.98)] / 32768  # ignores single clicks


async def record(phrases, folder):
    folder.mkdir(parents=True, exist_ok=True)
    print("Speak as you normally would. Each recording stops one and a half seconds after you stop.\n")
    for number, phrase in enumerate(phrases):
        await asyncio.to_thread(input, f'{number + 1}/{len(phrases)}  Press Enter, then say:  "{phrase}" ')
        chunks, state = [], {"spoke": False, "quiet": None}
        listener = Listener(Config(), lambda: state.update(spoke=True, quiet=None), lambda t: state.update(quiet=time.perf_counter()),
                            None)
        source = microphone()

        async def tap():
            started = time.perf_counter()
            async for ended, chunk in source:
                chunks.append(chunk)
                yield ended, chunk
                if (state["quiet"] and time.perf_counter() - state["quiet"] > 1.5) or time.perf_counter() - started > 12:
                    break
        await listener.detect(tap())
        await source.aclose()
        pcm = b"".join(chunks)
        with wave.open(str(folder / f"{number}.wav"), "wb") as f:
            f.setparams((1, 2, RATE, 0, "NONE", ""))
            f.writeframes(pcm)
        loud = level(pcm)
        note = "very quiet: move closer or raise the mic level" if loud < 0.03 else "too loud, distorted" if loud > 0.95 else "good level"
        print("      " + (note if state["spoke"] else "no speech detected"))


async def transcribe(options, clips):
    """Plays each recording through the real listener and returns what the agent would have understood."""
    heard, waits, paused, result = {}, [], [0.0], {}

    def text(index, words_, final):
        if not listener.since <= index < listener.segment:
            heard[index] = words_
        if final:
            waits.append((time.perf_counter() - paused[0]) * 1000)

    listener = Listener(Config(**options), lambda: None, lambda t: paused.__setitem__(0, t), text, lambda e: print("  !", e))
    connection = asyncio.create_task(listener.transcribe())
    await asyncio.wait_for(listener.connected.wait(), 10)
    for number, pcm in clips.items():
        listener.forget()
        first = listener.segment + 1
        await listener.detect(recording(pcm, tail_s=0.6))
        replaced = range(listener.since, listener.segment)
        result[number] = " ".join(t for i, t in sorted(heard.items()) if i >= first and i not in replaced)
    connection.cancel()
    return result, waits


async def main():
    parser = argparse.ArgumentParser(prog="python -m bench.my_voice", description=__doc__)
    parser.add_argument("--reuse", action="store_true", help="compare again using the recordings you already made")
    parser.add_argument("--hindi", action="store_true", help="test Hindi and Hinglish commands instead")
    args = parser.parse_args()
    load_env()
    phrases, folder = (HINDI, FOLDER / "hindi") if args.hindi else (PHRASES, FOLDER)
    settings = {"with --hindi": dict(hindi=True), "English only": {}} if args.hindi else SETTINGS
    if not args.reuse:
        await record(phrases, folder)
    clips = {n: read_wav(folder / f"{n}.wav") for n in range(len(phrases)) if (folder / f"{n}.wav").exists()}
    if not clips:
        raise SystemExit("No recordings yet. Run this without --reuse first.")
    print("\nComparing settings. This takes about a minute...")
    own = ROOT / "names.txt"
    own = own.read_text(encoding="utf-8").split("\n") if own.exists() else []
    names = win.known_names(win.installed_apps(), [n.strip() for n in own if n.strip()])
    results = await asyncio.gather(*(transcribe({"names": names} | options, clips) for options in settings.values()))
    for number in clips:
        print(f'\n"{phrases[number]}"')
        for setting, (texts, _) in zip(settings, results):
            print(f"  {setting:24} {texts[number]}".encode("ascii", "backslashreplace").decode())
    print("\nWords heard correctly:")
    for setting, (texts, waits) in zip(settings, results):
        right = sum(count_right(phrases[n], texts[n]) if args.hindi else sum(
            m.size for m in difflib.SequenceMatcher(None, words(phrases[n]), words(texts[n])).get_matching_blocks()) for n in clips)
        print(f"  {setting:24} {right}/{sum(len(words(phrases[n])) for n in clips)}   final text {percentile(waits, 50):.0f} ms after you stop")


if __name__ == "__main__":
    asyncio.run(main())
