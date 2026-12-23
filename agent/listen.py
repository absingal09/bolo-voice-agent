"""Loop 2: microphone -> local speech detection -> Sarvam live transcription.

We decide locally when the user pauses. Asking Sarvam for a final transcript after only
~100 ms of silence is safe. If the user carries on, the earlier audio of the same command is sent
again with the new part, because short fragments on their own are often misheard."""
import asyncio
import json
import os
import time
import wave
from collections import deque
from urllib.parse import urlencode

import numpy as np
import websockets
from pysilero_vad import SileroVoiceActivityDetector

RATE, CHUNK = 16000, 512               # 32 ms
CHUNK_MS = CHUNK * 1000 // RATE
# Without these, "chalao" was heard as a song from the user's own list of names.
HINDI_WORDS = ("kholo", "chalao", "band karo", "tab par jao", "wapas kholo")


async def microphone():
    """Yields (time the chunk ended, 16-bit PCM)."""
    import sounddevice
    loop, queue = asyncio.get_running_loop(), asyncio.Queue()

    def heard(data, frames, when, status):
        loop.call_soon_threadsafe(queue.put_nowait, (time.perf_counter(), bytes(data)))

    with sounddevice.RawInputStream(RATE, CHUNK, dtype="int16", channels=1, callback=heard, latency="low"):
        while True:
            yield await queue.get()


async def recording(pcm, tail_s=3.0):
    """Plays a clip at real-time speed, followed by silence, as if it came from the microphone."""
    size, audio = CHUNK * 2, pcm + bytes(int(tail_s * RATE) * 2)
    start = time.perf_counter()
    for i in range(0, len(audio) - size + 1, size):
        ended = start + (i + size) / (RATE * 2)
        await asyncio.sleep(max(0, ended - time.perf_counter()))
        yield ended, audio[i:i + size]


def loudness(chunk):
    """0 to 1, on a scale that looks natural for speech."""
    power = float(np.square(np.frombuffer(chunk, np.int16).astype(np.float32)).mean())
    return min(1.0, max(0.0, (10 * np.log10(power + 1) - 32) / 36))


def read_wav(path):
    with wave.open(str(path)) as f:
        assert (f.getframerate(), f.getnchannels(), f.getsampwidth()) == (RATE, 1, 2), f"{path} must be 16 kHz mono"
        return f.readframes(f.getnframes())


class Listener:
    """Calls back on: speech(), pause(silent_since), text(index, text, final)."""

    def __init__(self, config, on_speech, on_pause, on_text, on_error=print):
        self.config = config
        self.on_speech, self.on_pause, self.on_text, self.on_error = on_speech, on_pause, on_text, on_error
        self.outgoing = asyncio.Queue()
        self.segment = -1                # index of the segment being spoken
        self.since = 0                   # the current segment repeats the audio of segments from here on
        self.spoken = []                 # audio of the current command so far
        self.connected = asyncio.Event()
        self.audio_sent_s = 0.0
        self.level = 0.0                 # how loud the microphone is now, for the panel
        self.paused = False
        self.switching = False           # reconnecting with another language; audio is ignored meanwhile
        self.socket = None

    def forget(self):
        """The words so far have been acted on, so what comes next is a new command."""
        self.spoken = []

    def _begin(self, preroll):
        self.segment += 1
        if not self.spoken or len(self.spoken) * CHUNK_MS > self.config.context_s * 1000:
            self.spoken, self.since = [], self.segment
        self.on_speech()
        earlier = b"".join(self.spoken)
        self._send('{"event":"speech_start"}', *(earlier[i:i + 8192] for i in range(0, len(earlier), 8192)), *preroll)
        self.spoken += preroll

    async def detect(self, source):
        vad, preroll = SileroVoiceActivityDetector(), deque(maxlen=max(1, self.config.preroll_ms // CHUNK_MS))
        speaking, voiced, quiet_ms, last_voice = False, 0, 0, 0.0
        async for ended, chunk in source:
            if self.paused or self.switching:  # audio is dropped here, before anything looks at it
                if speaking and not self.switching:
                    self._send('{"event":"speech_end"}')
                speaking, voiced, self.level = False, 0, 0.0
                preroll.clear()
                continue
            self.level = loudness(chunk)
            loud = vad(chunk) > self.config.speech_threshold
            if not speaking:
                preroll.append(chunk)
                voiced = voiced + 1 if loud else 0
                if voiced >= 2:  # one loud chunk is usually a click or a cough
                    speaking, quiet_ms, last_voice = True, 0, ended
                    self._begin(preroll)
                    preroll.clear()
                continue
            self._send(chunk)
            self.spoken.append(chunk)
            if loud:
                quiet_ms, last_voice = 0, ended
            else:
                quiet_ms += CHUNK_MS
                if quiet_ms >= self.config.pause_ms:
                    speaking, voiced = False, 0
                    self._send('{"event":"speech_end"}')
                    self.on_pause(last_voice)

    def _send(self, *messages):
        for message in messages:
            self.outgoing.put_nowait(message)

    def reconnect(self):
        """Connects again, because the language settings can only be chosen when connecting."""
        self.switching = True
        if self.socket:
            self.closing = asyncio.create_task(self.socket.close())

    def _options(self):
        options = {"language_code": self.config.language, "model": "saaras:v4", "stream_type": "fast", "endpointing": "manual"}
        if self.config.hindi:
            # English letters for every language, so app names and the safety rules work the same way.
            options |= {"language_code": "auto", "mode": "translit"}
        names = (*HINDI_WORDS * self.config.hindi, *self.config.names)
        if names:
            options["keyterms"] = json.dumps(names[:50])
        return urlencode(options)

    async def transcribe(self):
        """Keeps one connection open for the whole session, reconnecting if it drops."""
        delay = 0.5
        while True:
            query = self._options()
            url = os.environ.get("SARVAM_WS_URL", "wss://api.sarvam.ai") + f"/speech-to-text-realtime/ws?{query}"
            offset = self.segment + 1 if not self.connected.is_set() else 0
            try:
                async with websockets.connect(
                        url, close_timeout=1,  # a dead connection must not hold up a change of language
                        additional_headers={"api-subscription-key": os.environ["SARVAM_API_KEY"]}) as ws:
                    if query != self._options():
                        continue  # the language was changed again while connecting
                    self.socket, self.switching = ws, False
                    self.connected.set()
                    delay = 0.5
                    sender = asyncio.create_task(self._pump(ws))
                    try:
                        async for raw in ws:
                            message = json.loads(raw)
                            event = message.get("event")
                            if event in ("transcript.partial", "transcript.final"):
                                self.on_text(offset + message["utterance_idx"], message["text"], event.endswith("final"))
                            elif event == "error":
                                self.on_error(f"speech: {message.get('code')}: {message.get('message')}")
                    finally:
                        sender.cancel()
            except (OSError, websockets.WebSocketException) as error:
                self.on_error(f"speech connection: {error}")
            self.connected.clear()
            self.socket = None
            while not self.outgoing.empty():  # half an utterance is useless on a new connection
                self.outgoing.get_nowait()
            if self.switching:
                continue
            await asyncio.sleep(delay)
            delay = min(delay * 2, 8)

    async def _pump(self, ws):
        while True:
            try:
                message = await asyncio.wait_for(self.outgoing.get(), 20)
            except asyncio.TimeoutError:
                message = '{"event":"ping"}'  # Sarvam closes the connection after 60 idle seconds
            if isinstance(message, bytes):
                self.audio_sent_s += len(message) / (RATE * 2)
            await ws.send(message)
