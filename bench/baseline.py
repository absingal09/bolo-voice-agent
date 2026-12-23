"""The traditional design: listen, transcribe, look, think, act, strictly one after another.

It uses the same models, prompt, screen reader and executor as the agent. Only the structure
differs, so any difference in latency comes from the structure."""
import asyncio
import io
import os
import time
import wave

import httpx

from agent.core import Trace
from agent.execute import Executor, Refused
from agent.infer import Brain, parse
from agent.listen import CHUNK_MS, RATE
from agent.observe import Observer
from pysilero_vad import SileroVoiceActivityDetector


class Sequential:
    def __init__(self, config, silence_ms=1000):
        self.config, self.silence_ms = config, silence_ms

    async def record(self, source):
        vad, audio, speaking, quiet, last_voice = SileroVoiceActivityDetector(), [], False, 0, 0.0
        async for ended, chunk in source:
            loud = vad(chunk) > self.config.speech_threshold
            audio.append(chunk)
            if loud:
                speaking, quiet, last_voice = True, 0, ended
            elif speaking:
                quiet += CHUNK_MS
                if quiet >= self.silence_ms:
                    return b"".join(audio), last_voice
        return b"".join(audio), last_voice

    async def run(self, source):
        """One command from start to finish. Like a simple script, it opens connections when needed."""
        pcm, last_voice = await self.record(source)
        trace = Trace(speech_end=last_voice, paused=time.perf_counter())
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as f:
            f.setnchannels(1), f.setsampwidth(2), f.setframerate(RATE)
            f.writeframes(pcm)
        async with httpx.AsyncClient(timeout=20) as http:
            response = await http.post(
                "https://api.sarvam.ai/speech-to-text", files={"file": ("a.wav", buffer.getvalue(), "audio/wav")},
                data={"model": "saaras:v4", "language_code": "en-IN"},
                headers={"api-subscription-key": os.environ["SARVAM_API_KEY"]})
        response.raise_for_status()
        trace.command, trace.transcript = response.json()["transcript"], time.perf_counter()

        observer = Observer(self.config)  # the screen is only looked at now
        observer.start()
        await asyncio.to_thread(observer.ready.wait, 5)
        observer.stop()
        snapshot = observer.latest

        trace.infer_start = time.perf_counter()
        brain = Brain(self.config)
        async with brain.http as http:
            response = await http.post(brain.base + "/v2/chat/completions",
                                       json=brain.body(trace.command, snapshot, stream=False))
        response.raise_for_status()
        reply = response.json()["choices"][0]["message"]["content"]
        trace.first_action = trace.released = time.perf_counter()

        def act():
            executor = Executor(self.config)
            for i, action in enumerate(filter(None, map(parse, reply.splitlines()))):
                if action[0] in ("none", "look"):
                    break
                try:
                    description, when = executor.run(action, snapshot, first=i == 0)
                except Refused as problem:
                    trace.problems.append(str(problem))
                    break
                trace.acted = trace.acted or when
                trace.actions.append(description)

        await asyncio.to_thread(act)
        return trace
