# Bolo: a voice computer-use agent for Windows

*Bolo* means "speak" in Hindi.

Say what you want and the agent does it on your Windows desktop. It watches the screen, listens
continuously, and aims to act in **under one second from the moment you stop speaking**.

It runs four loops at the same time (observe, listen, infer, execute) on models hosted by
[Sarvam](https://www.sarvam.ai): `saaras:v4` for speech, `gemma4` for seeing and deciding, and `clef`
for judging whether you have finished speaking.

- [ARCHITECTURE.md](ARCHITECTURE.md): how it works and why
- [BENCHMARKS.md](BENCHMARKS.md): latency against a traditional one-step-at-a-time agent

![The status panel while listening, after an English and a Hindi command, and when it refuses something](docs/panel.png)

## Setup

You need Windows 10 or 11, Python 3.12, a microphone, and a Sarvam API key. No GPU is needed.

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Put your key after `SARVAM_API_KEY=` in `.env`.

## Use

```powershell
.venv\Scripts\python -m agent
```

A small panel in the bottom right corner shows what it hears, what it did and how long that took. It never
takes focus, and clicks pass through it, except on the language tag. Wait for "Bolo is ready", then try:

- "Open notepad"
- "Open the calculator, no wait, open notepad instead"
- "Click the search box and type weather in Delhi"
- "Scroll down", then "more"
- "Increase the volume"
- "Play a song by Arijit Singh" (finds it on YouTube, which can take a little over a second)
- "Switch to the YouTube tab", "close this", then "open it back"

| Option | Effect |
|---|---|
| `--hindi` | Start in Hindi + English, for commands such as "yeh tab band karo". The choice made on the panel is remembered |
| `--dry-run` | Show what it would do without doing it |
| `--only-window TITLE` | Only click and type in windows with TITLE in their name |
| `--wav FILE ...` | Use recordings instead of the microphone |
| `--no-panel` | Hide the status panel |

| Shortcut | Effect |
|---|---|
| Ctrl+Alt+P | Pause or continue listening |
| Ctrl+Alt+L | Switch between English and Hindi + English; clicking the `EN` tag on the panel does the same |
| Ctrl+Alt+Q | Quit (Ctrl+C in the terminal also works) |

You can also say "pause Bolo", "close Bolo", "change language", "speak Hindi" or "switch to English". Once paused it can't hear you, so use the shortcut to
continue. Pausing and the shortcuts need the panel. Moving the mouse to the top-left corner of the screen blocks all actions
while it stays there.

## If it mishears you

Put names it should know, one per line, in a file called `names.txt`: people, websites, songs, your college.
Then compare speech settings on your own voice:

```powershell
.venv\Scripts\python -m bench.my_voice
```

Add `--hindi` to test Hindi and Hinglish commands.

## What leaves your computer

While you speak, audio is sent to Sarvam. When you pause, a screenshot of the **active window**, its
title, the names of its controls and the titles of your other open windows are sent too, along with your last
few commands. The names in `names.txt` and of your main installed apps are sent to improve recognition. Nothing is sent while you are silent, apart from a
small keep-alive message. Close anything private first. Commands and timings are logged locally in
`bench/results/live.jsonl`.

## Tests and benchmarks

```powershell
.venv\Scripts\python -m pytest                        # offline, no key needed
.venv\Scripts\python -m bench.model_latency            # compare models
.venv\Scripts\python -m bench.stt_latency              # speech recognition
.venv\Scripts\python -m bench.end_to_end --no-touch    # whole pipeline, without moving the mouse
.venv\Scripts\python -m bench.live                     # fastest, slowest and average of your own commands
.venv\Scripts\python -m bench.report                   # rebuild the BENCHMARKS.md tables
.venv\Scripts\python -m bench.end_to_end               # the same with real clicks; don't touch the PC
```

## Known limits

- Windows only, and one window at a time.
- English by default. Hindi and Hinglish are optional and new: tested by one person
  only. Other languages aren't supported, because the safety rules only know English and Hindi words.
- It won't press buttons such as Send, Delete or Pay unless you ask for that. It can still press Enter in a
  chat box, so don't leave a private message half written.
- Undo covers opening an app, typing, scrolling, volume, window size and closed browser tabs. A click can't be
  undone. Undo has automated tests but is only partly tested on real apps.
- If you pause for more than about a quarter of a second mid-sentence, it may act on the first half.
- Apps that don't describe their controls to Windows are clicked by screen position, which is less
  reliable.
- Someone else's voice, or a video playing aloud, can be taken as a command.
