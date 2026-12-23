"""python -m bench.finished   Compares ways of asking Clef whether the user has finished speaking.

"real" phrases are from a live test with a person speaking, exactly as Sarvam heard them, errors included."""
import argparse
import asyncio

import httpx

from agent.config import Config
from agent.infer import FINISHED, Brain
from bench.common import load_env

DONE = {
    "clean": ["Close this tab.", "Open Chrome.", "Rename the file.", "Play the next song.", "Make the text bigger.", "Copy that.",
              "Go home.", "Show me my photos.", "Zoom in.", "Reply to this email.", "Download the report.", "Turn the volume down.",
              "I want to see my calendar.", "Share this with someone.", "Start a new document.", "Mute it."],
    "real": ["Type hello.", "Now type it here.", "Type it. Type hello here.", "Love dose.", "Increase the volume.", "Unmuted.",
             "Moss. Chip.", "Mosche. Share price.", "Tell me Idea share price.", "Tell me Suzlon share price.", "To close this tab.",
             "Brave Kol.", "He wala tab close karte.", "Aur cooking video chalu kar.", "S U Z L O A N.", "Now type. Idea.",
             "Okay, and now tell me the share price of. Sujlon.", "Just idea, remove everything.", "Play it.", "I can't hear it."]}
NOT_DONE = {
    "clean": ["Close the", "Open Chrome and", "Rename the file to", "Play the next", "Make the text", "Go to", "Turn the volume",
              "Send an email to", "Open the, um,", "Close this tab, no wait,", "Click on the third", "Search for", "Actually,",
              "Type dear", "Move this to the", "Set the timer for"],
    "real": ["Increase the.", "I have.", "Okay, and now tell me the share price of.", "Now type.", "uh.", "uh, song. by",
             "Okay, play a video. Their.", "Increase the. I have.", "Brave Goal aur.", "Close this uh"]}
OTHERS = {
    "grammar": "Is this a grammatically complete sentence? Short commands such as 'Print it.' are complete. "
               "It is incomplete if it stops before an expected word, or ends with a hesitation or 'no wait'.",
    "nothing_missing": "This is a rough speech transcript with mistakes. Could the speaker have finished here? Answer no only if the "
                       "last words clearly need more after them, such as 'open the', 'price of', 'and', 'uh' or 'no wait'."}


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--errors", action="store_true", help="list each wrong answer at the best cutoff")
    args = parser.parse_args()
    load_env()
    brain, slots = Brain(Config()), asyncio.Semaphore(4)

    async def ask(question, text):
        async with slots:
            for _ in range(4):
                try:
                    return await brain.ask_finished(text, question)
                except (httpx.HTTPError, RuntimeError):
                    await asyncio.sleep(3)
            raise SystemExit("Sarvam keeps refusing requests; try again in a minute.")

    for name, question in {"current": FINISHED, **OTHERS}.items():
        phrases = [(t, True, k) for k in DONE for t in DONE[k]] + [(t, False, k) for k in NOT_DONE for t in NOT_DONE[k]]
        scores = await asyncio.gather(*(ask(question, t) for t, _, _ in phrases))
        rows = [(s, *p) for s, p in zip(scores, phrases)]
        print(f"\n{name}: accepted, by cutoff")
        for cut in (.2, .3, .4, .5, .6, .7, .8):
            count = lambda done, kind: f"{sum(s > cut for s, _, d, k in rows if d == done and k == kind)}/{sum(d == done and k == kind for _, _, d, k in rows)}"
            print(f"  {cut}: finished clean {count(True, 'clean')} real {count(True, 'real')} | unfinished clean {count(False, 'clean')} real {count(False, 'real')}")
        if args.errors:
            print("  lowest finished:   ", [(round(s, 2), t) for s, t, d, _ in sorted(rows) if d][:7])
            print("  highest unfinished:", [(round(s, 2), t) for s, t, d, _ in sorted(rows, reverse=True) if not d][:7])
    await brain.http.aclose()


if __name__ == "__main__":
    asyncio.run(main())
