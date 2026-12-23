"""Time Sarvam realtime speech-to-text from the moment speech ends.

Clips are sent at real-time speed, as a microphone would. Two ways to end a turn:
  manual  we send `speech_end` as soon as speech stops (best case for a local detector)
  vad     Sarvam detects the end itself after 200 ms of silence

"cut off" counts clips where a pause inside the sentence was mistaken for its end.

  python -m bench.stt_latency
"""
import argparse
import asyncio
import base64
import json
import os
import re
import time
import wave
from array import array
from urllib.parse import urlencode

import websockets

from bench.common import ROOT, load_env, ms, percentile, save

RATE, FRAME_MS = 16000, 40
FRAME_BYTES = RATE * 2 * FRAME_MS // 1000


def read_speech(path):
    """PCM with leading and trailing silence removed, so its end is the end of speech."""
    with wave.open(str(path)) as f:
        assert (f.getframerate(), f.getnchannels(), f.getsampwidth()) == (RATE, 1, 2), path
        samples = array("h", f.readframes(f.getnframes()))
    limit = max(map(abs, samples)) * 0.02
    loud = [i for i, s in enumerate(samples) if abs(s) > limit]
    return samples[loud[0]:loud[-1] + 1].tobytes()


def words(text):
    return re.sub(r"[^\w\s]", "", text.lower()).split()


async def run_clip(name, expected, pcm, mode):
    query = {"language_code": "en-IN", "model": "saaras:v4", "stream_type": "fast"}
    query |= {"endpointing": "manual"} if mode == "manual" else {"endpointing": "vad", "silence_duration_ms": 200}
    base = os.environ.get("SARVAM_WS_URL", "wss://api.sarvam.ai")
    row = {"clip": name, "mode": mode, "expected": expected}
    partials, ended = [], None
    try:
        async with websockets.connect(f"{base}/speech-to-text-realtime/ws?{urlencode(query)}",
                                      additional_headers={"api-subscription-key": os.environ["SARVAM_API_KEY"]}) as ws:

            async def send():
                nonlocal ended
                if mode == "manual":
                    await ws.send(json.dumps({"event": "speech_start"}))
                silence = b"" if mode == "manual" else bytes(RATE * 2)  # 1 s
                audio, start = pcm + silence, time.perf_counter()
                for i in range(0, len(audio), FRAME_BYTES):
                    # A frame can only be sent once the microphone has heard all of it.
                    due = start + min(i + FRAME_BYTES, len(audio)) / (RATE * 2)
                    await asyncio.sleep(max(0, due - time.perf_counter()))
                    if ended is None and i + FRAME_BYTES >= len(pcm):
                        ended = start + len(pcm) / (RATE * 2)
                    await ws.send(json.dumps({"event": "audio_input",
                                              "audio": base64.b64encode(audio[i:i + FRAME_BYTES]).decode()}))
                if mode == "manual":
                    await ws.send(json.dumps({"event": "speech_end"}))

            async def receive():
                async for raw in ws:
                    message, now = json.loads(raw), time.perf_counter()
                    if message["event"] == "transcript.partial":
                        partials.append((now, message["text"]))
                    elif message["event"] == "transcript.final":
                        return now, message["text"]
                    elif message["event"] == "error":
                        raise RuntimeError(f"{message.get('code')}: {message.get('message')}")
                raise RuntimeError("connection closed before a final transcript")

            sender = asyncio.create_task(send())
            try:
                final_at, final = await asyncio.wait_for(receive(), len(pcm) / (RATE * 2) + 10)
            finally:
                sender.cancel()
    except (OSError, RuntimeError, asyncio.TimeoutError, websockets.WebSocketException) as error:
        return row | {"error": f"{type(error).__name__}: {error}"[:300]}
    if ended is None:
        return row | {"final": final, "cut_off": True}
    # When did the partials first say what the final says? That is when inference could start.
    settled = next((t for t, text in partials if words(text) == words(final)), None)
    return row | {"final": final, "cut_off": False, "exact": words(final) == words(expected), "partials": len(partials),
                  "final_ms": (final_at - ended) * 1000,
                  "settled_ms": None if settled is None else (settled - ended) * 1000}


async def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--clips", nargs="+", help="clip names; default is all")
    args = parser.parse_args(argv)
    load_env()
    if not os.environ.get("SARVAM_API_KEY"):
        raise SystemExit("SARVAM_API_KEY is not set. Add it to .env.")
    clips = json.loads((ROOT / "bench/clips/clips.json").read_text(encoding="utf-8"))
    clips = {name: clips[name] for name in args.clips or clips}
    audio = {name: read_speech(ROOT / "bench/clips" / f"{name}.wav") for name in clips}

    async def run_mode(mode):
        return [await run_clip(name, text, audio[name], mode) for name, text in clips.items()]

    rows = [r for group in await asyncio.gather(run_mode("manual"), run_mode("vad")) for r in group]
    print(f"{'mode':8}{'final p50':>10}{'final max':>10}{'partial ready p50':>19}{'exact text':>12}{'cut off':>9}{'errors':>8}")
    for mode in ("manual", "vad"):
        group = [r for r in rows if r["mode"] == mode]
        heard = [r for r in group if "error" not in r]
        good = [r for r in heard if not r["cut_off"]]
        final = [r["final_ms"] for r in good]
        early = [r["settled_ms"] for r in good if r["settled_ms"] is not None]
        print(f"{mode:8}{ms(percentile(final, 50)):>10}{ms(max(final, default=None)):>10}"
              f"{ms(percentile(early, 50)):>19}{sum(r['exact'] for r in good):>9}/{len(group):<2}{len(heard) - len(good):>9}{len(group) - len(heard):>8}")
    for error in sorted({r["error"] for r in rows if "error" in r})[:5]:
        print("ERROR", error)
    print("Times are ms after speech ended; negative means before it ended.\nSaved", save("stt", rows))
    return rows


if __name__ == "__main__":
    asyncio.run(main())
