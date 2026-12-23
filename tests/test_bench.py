"""Runs both benchmarks against local stand-in servers with known delays."""
import asyncio
import json
import random
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import websockets

from bench import model_latency as models
from bench import stt_latency as stt


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    for module in (models, stt):
        monkeypatch.setattr(module, "load_env", lambda: None)
        monkeypatch.setattr(module, "save", lambda name, payload: tmp_path / name)
    for key in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("SARVAM_API_KEY", "test")


def test_grading():
    screen = models.make_screen(random.Random(1))
    index = list(screen.boxes).index("Undo") + 1
    x0, y0, x1, y1 = screen.boxes["Undo"]
    x, y = (x0 + x1) / 2, (y0 + y1) / 2
    assert models.grade("list", f"click {index}", "Undo", screen) == (True, False)
    assert models.grade("list", f"click {index + 1}", "Undo", screen) == (False, False)
    assert models.grade("image", f"click {x} {y}", "Undo", screen)[0]
    assert models.grade("image", f"click {x / models.W * 1000} {y / models.H * 1000}", "Undo", screen)[1]
    assert models.grade("image", "no idea", "Undo", screen) == (False, False)


def test_model_benchmark(monkeypatch):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if body["model"] == "deepseekv4.1-flash-1214":
                self.send_response(403)
                self.end_headers()
                self.wfile.write(b"bad key")
                return
            if self.path == "/v2/systemone":
                return self.decide(body)
            text = body["messages"][0]["content"][-1]["text"]
            time.sleep(0.10)
            self.send_response(200)
            self.end_headers()
            wanted = next((label for said, label in models.CASES if f"User said: {said}\n" in text))
            lines = [line for line in text.splitlines() if line.endswith(f"button {wanted!r}")]
            answer = f"click {lines[0].split()[0]}" if lines else "click 1 1"
            for piece in (answer[:6], answer[6:]):
                self.wfile.write(f"data: {json.dumps({'choices': [{'delta': {'content': piece}}]})}\n\n".encode())
                self.wfile.flush()
                time.sleep(0.05)
            self.wfile.write(b'data: {"choices": []}\n\ndata: [DONE]\n\n')

        def decide(self, body):
            """Checks the request against Sarvam's documented rules, then answers."""
            question, said = body["questions"]["q"], body["state"].removeprefix("User said: ")
            assert set(question) <= {"type", "instructions", "criteria"}
            assert ("images" in body) <= (body["model"] == "clef")
            time.sleep(0.10)
            if question["type"] == "noul":
                answer = {"noul": 0.9 if dict(models.DONE_CASES)[said] == "yes" else 0.1}
            else:
                assert all(value is None for value in question["criteria"].values()) == ("images" in body)
                button = f"button {dict(models.CASES)[said]!r}"
                answer = {"choice": next((k for k, v in question["criteria"].items() if v == button), "99")}
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"answers": {"q": answer}}).encode())

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("SARVAM_BASE_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setattr(models.Sarvam, "min_gap", 0.25)
    started = time.perf_counter()
    rows = asyncio.run(models.main(["--n", "2"]))
    assert time.perf_counter() - started >= 0.25 * 28  # 5 warm-ups + 24 calls are spaced out
    server.shutdown()
    assert not any("error" in r for r in rows)
    ran = {(r["model"], r["mode"]) for r in rows}
    vision = {"gemma4", "deepseekv4.1-flash-1017-interactive", "glm5.3-flash", "qwen38-27b"}
    assert ran == {(m, mode) for m in vision for mode in ("list", "image", "marks")} | {
        ("sarvam-105b-conversations", "list"), ("sarvam-prism", "list"), ("sarvam-prism", "done"),
        ("clef", "list"), ("clef", "marks"), ("clef", "done")}
    assert len(rows) == 2 * len(ran)
    # The stand-in can't see images, so only text answers can be right.
    assert all(r["correct"] == (r["mode"] in ("list", "done")) for r in rows)
    # Tight on purpose: anything blocking the program mid-run would inflate these.
    assert all(95 <= r["first_ms"] < 200 for r in rows), sorted(r["first_ms"] for r in rows)[-5:]


def test_speech_benchmark(monkeypatch):
    async def run():
        async def handler(ws):
            manual, quiet, heard = "endpointing=manual" in ws.request.path, 0, 0
            async for raw in ws:
                message = json.loads(raw)
                if message["event"] == "audio_input":
                    pcm = stt.base64.b64decode(message["audio"])
                    heard += 1
                    if heard == 5:
                        await ws.send(json.dumps({"event": "transcript.partial", "text": "Open notepad"}))
                    quiet = quiet + 1 if not any(pcm) else 0
                if message["event"] == "speech_end" or (not manual and quiet == 5):
                    await asyncio.sleep(0.08)
                    await ws.send(json.dumps({"event": "transcript.final", "text": "open notepad."}))

        async with websockets.serve(handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            monkeypatch.setenv("SARVAM_WS_URL", f"ws://127.0.0.1:{port}")
            return await stt.main(["--clips", "downloads", "correction"])

    rows = asyncio.run(run())
    assert len(rows) == 4 and not any("error" in r for r in rows)
    # "Open the calculator, no wait, ..." has a 470 ms pause, longer than the 200 ms cutoff.
    assert [(r["clip"], r["mode"]) for r in rows if r["cut_off"]] == [("correction", "vad")]
    rows = [r for r in rows if not r["cut_off"]]
    assert all(r["settled_ms"] < 0 for r in rows)  # the partial came before speech ended
    assert all(70 <= r["final_ms"] < 200 for r in rows if r["mode"] == "manual")
    assert all(270 <= r["final_ms"] < 420 for r in rows if r["mode"] == "vad")
