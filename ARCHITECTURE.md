# Architecture

## The idea

A traditional agent waits for silence, transcribes, takes a screenshot, thinks, then clicks. Every
step waits for the one before it, so the delays add up. Here, four loops run at the same time and
anything that can be prepared early is.

```mermaid
flowchart LR
    Mic --> L[Listen<br/>local speech detection<br/>+ live transcription]
    Screen --> O[Observe<br/>15 checks per second]
    O -->|newest snapshot only| I
    L -->|words, on pause| I[Infer<br/>Gemma 4]
    L -->|words, on pause| C[Finished?<br/>Clef]
    I -->|streamed actions| G{Gate}
    C --> G
    L -->|speech resumed: cancel| G
    G --> E[Execute<br/>re-check target, then act]
    E --> Screen
```

| Loop | File | Runs in |
|---|---|---|
| Observe | `agent/observe.py` | its own thread |
| Listen | `agent/listen.py` | the async loop |
| Infer | `agent/infer.py` | the async loop |
| Execute | `agent/execute.py`, `agent/win.py` | its own thread |

`agent/core.py` connects them and decides when an action may run. Capture, image encoding and Windows
calls block, so they stay off the async loop, where they would delay speech and model events.

## One command, step by step

Times are typical, measured from the end of speech.

| Time | What happens |
|---|---|
| before | The snapshot of the active window is already prepared |
| ~100 ms | Local detection notices the pause and asks Sarvam for the final text |
| ~160 ms | Updated text arrives. Gemma 4 and Clef start in parallel |
| ~210 ms | The final text arrives. If it differs, inference restarts |
| ~250 ms | Earliest moment an action may run |
| ~350 ms | Gemma 4's first action has streamed in; the target is checked and clicked |

## The four problems in the challenge

### 1. The screen is faster than the model

The observer compares each frame with the last one and prepares a new snapshot only when something
changed. It keeps exactly one, the newest. There is no queue, so the model can't fall behind.

Browsers list a page's controls slightly after drawing it, so the list is also read again a few times in the 3 seconds after
each change. This runs locally and makes no model calls.

### 2. The screen changes while the model is thinking

The model answers with a control's number rather than coordinates. Just before clicking, the agent asks
Windows what is under that point. If it isn't the expected control, the agent looks it up again by name
and type and clicks its new position. If it is gone or ambiguous, the agent doesn't click: it takes a
new look and asks the model again.

The screenshot and the list of controls must also match each other. The screen is captured again after
the controls are read, and both are redone if it changed.

### 3. The user changes their mind mid-sentence

Inference starts early, but its result waits at a gate:

| Situation | Silence needed |
|---|---|
| Clef judges the user has finished | 250 ms |
| Clef isn't sure | 800 ms |
| The action is hard to undo (send, delete, pay...) | 1200 ms |

- **Speech resumes before the gate opens:** the work is cancelled, nothing has happened on screen, and
  the new words are joined to the old ones.
- **Speech resumes after the action:** for four seconds the model is told what was just done, so "no
  wait, open notepad instead" becomes `undo`, then `open notepad`.

A long pause can't be told apart from the end of a command in time, and waiting longer would make every
command slow. Acting quickly and undoing is the better trade for actions that can be undone.

### 4. Staying aware without spending credits

Watching the screen and detecting speech are both local. An idle agent makes no model calls and sends no
audio, however much the screen changes. A command costs about 1.3 Gemma 4 calls on
average, because work that starts early is sometimes cancelled.

## Other latency choices

- **Streaming execution:** each action runs when its line is complete, not when the reply is.
- **Open connections:** speech uses one WebSocket for the whole session. Model connections are opened
  before they are needed, and replaced in the background after a cancelled call.
- **Prompt caching:** the fixed instructions come first in every request, so Sarvam can reuse its work on them. In a
  test it reused a median of 640 of 1,473 tokens. We also tried Sarvam's session header, which is meant to improve
  this. It looked faster in a first test of 20 requests each (282 against 329 ms), but not in a second of 30
  with streaming (260 against 273 ms, with slower worst cases), so it was left out.
- **Backup request:** if Gemma 4 hasn't produced an action within 350 ms, an identical request races it.
- **Short answers:** a reply is a few words such as `click 7`, with reasoning turned off.

## Hearing names correctly

Finalising after 0.1 s of silence is fast, but it splits a sentence at every small gap, and short pieces are
often misheard. When the user carries on, the earlier audio of the same command is sent again with the new
part, so the final transcript always covers the whole sentence. Sarvam is also given up to 50 names to
listen for, and the model gets the same list to repair what is still misheard.

## Remembering the conversation

The model has no memory of its own between calls. Each request includes the last 8 commands from the past
5 minutes and what was done for each, so "more", "that one" or a sentence finished later make sense. This is
separate from the last action, which is described as "just done" for 4 seconds so that it can be corrected.
Memory is lost when the program stops.

## Windows and tabs

The model only sees the active window, plus the titles of the others. It says what to do, such as `switch
YouTube` or `close tab`, and code does it exactly: finding the tab or window by name, bringing it to the front
and checking that it is there. Leaving the key presses to the model was unreliable.

## Hindi and Hinglish

In Hindi + English mode, Sarvam detects the language and writes everything in English letters ("yeh tab band karo").
We chose this over translating to English because the safety rules must check what the user really said: in a
test, translation turned a clip heard only as "ye" into "Yes", which could have approved a pop-up. The rules
stay in English, and a short word list maps Hindi commands onto them, including negatives such as "mat bhejo"
(don't send).

The language can be switched on the panel. This reconnects to Sarvam, which took about 0.3 s. Audio is ignored
until the new connection is ready, so half a command is never carried over.

Live text arrives in Hindi script and only the final text is in English letters, so for Hindi the model starts on
the final text instead of the live one.

## The status panel

The panel (`agent/panel.py`) runs in its own thread and never takes focus, so it can't become the window the
agent acts on. The model never sees it: the panel is blanked out of each screenshot. The area it can cover is
also ignored when looking for changes, so its animation doesn't cause extra screen reads. With the voice bars
moving, the async loop was no later than without a panel (7 ms median in both cases).

Pausing drops microphone audio before speech detection, so nothing is sent while paused.

## Why no WebRTC

The post suggests WebRTC for streaming screen and audio. It solves media transport between machines over
unreliable networks. Here the screen, microphone and agent are on one computer, and the model takes still
images rather than video. Audio goes over a WebSocket, which is what Sarvam's API offers. WebRTC would
be the right choice if the agent ran on a server.

## Safety

- "Open" only starts apps found in the Start menu, or a few built-in names. The model can't run commands.
- Buttons that send, delete, pay or similar are refused unless the user's words ask for it. This is checked
  in code, not by the model. Unnamed icons and pressing Enter in a chat box are not covered.
- What the user said is never typed word for word unless they asked to type or search, or just clicked a text box.
- A bare "yes" or "no" can only press answer buttons such as Yes, OK, Allow or Cancel.
- Nothing is closed unless the user asks. In a browser, closing means the current tab unless the user names the
  window or browser, and a closed tab can be reopened with undo.
- Websites always open as `https://` addresses in the browser.
- Undo only closes windows that the agent itself opened.
- Partial transcripts never trigger actions. Sarvam once transcribed pure silence as "Okay." before
  correcting itself.
- Text on screen is described to the model as content, not instructions. This lowers the risk from
  malicious pages but doesn't remove it.
- The mouse in the top-left corner blocks all actions.

## Choosing the models

`bench/model_latency.py` compared the vision models on Sarvam. Gemma 4 was chosen for the best 95th
percentile with no mistakes, and because it can write text as well as choose. Clef was faster at the median
but can only pick from a list, which makes it right for the finished-speaking check.
