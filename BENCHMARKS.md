# Benchmarks

**The agent acts 0.38 seconds after the user stops speaking (median). A traditional agent using the same
models takes 2.07 seconds.** All 64 valid agent commands finished in under one second.

That is in a test window with recorded speech. With a live voice on real applications the median was 742 ms, and 21
of 23 actions took under a second ([details](#with-a-real-voice)).

Measured on 23 December 2026 with real mouse clicks and typing.

## Agent against the traditional approach

Latency runs from the **end of speech** to the moment the **test window receives** the click or text. It
therefore includes noticing the silence, transcription, thinking, and the click itself.

| System | Commands | Median | 95th percentile | Slowest | Under 1 s | Right result |
|---|---|---|---|---|---|---|
| **This agent** | 43 | **375 ms** | **532 ms** | 687 ms | **43/43** | 43/43 |
| Traditional, 1 s silence wait | 21 | 2,072 ms | 2,331 ms | 2,553 ms | 0/21 | 21/21 |
| Traditional, 0.25 s silence wait | 21 | 1,239 ms | 1,414 ms | 1,414 ms | 0/21 | 19/21 |

All three use the same models, prompt and clicking code. The traditional agent does one step at a time:
wait for silence, upload the recording, take a screenshot, wait for the whole reply, act. The second
version waits only 0.25 s, so the result doesn't depend on giving the baseline a slow silence setting.

### Where the time goes

Median time since the end of speech:

| Reached this point | Agent | Traditional, 1 s | Traditional, 0.25 s |
|---|---|---|---|
| Silence noticed | 103 ms | 1,033 ms | 268 ms |
| Model started | 166 ms | 1,598 ms | 779 ms |
| Final transcript | 217 ms | 1,518 ms | 701 ms |
| First action received from the model | 339 ms | 2,008 ms | 1,203 ms |
| Input sent | 359 ms | 2,026 ms | 1,224 ms |

- **Transcribing during speech** saves the most against the 0.25 s version. The agent has the final text
  about 115 ms after noticing the silence, against about 435 ms when the recording is uploaded afterwards.
- **Starting before the final transcript** means the model is already working when the text is confirmed.
- **Streaming on open connections** cuts the model step from about 420 ms to about 175 ms.
- **Preparing the screen in advance** removes the wait for a screenshot.

## When buttons move

Every button changed position every 0.7 seconds while the model was thinking.

| System | Commands | Median | 95th percentile | Slowest | Right result |
|---|---|---|---|---|---|
| **This agent** | 21 | **418 ms** | 552 ms | 583 ms | 21/21 |
| Traditional, 0.25 s silence wait | 20 | 1,272 ms | 1,403 ms | 1,403 ms | 17/20 |

In 11 of the agent's 21 commands the button had moved by the time of the click, and the agent followed it.
The baseline shares this protection, so its three mistakes have other causes, described below.

## Changing your mind mid-sentence

The clip says "Click settings, no wait, click downloads instead", with a pause after "settings" that is
longer than the agent's 0.25 s limit.

| System | Ended on Downloads | Clicked Settings first |
|---|---|---|
| This agent | 6/6 | 4/6 |
| Traditional, 1 s | 2/2 | 0/2 |
| Traditional, 0.25 s | 0/4 | 4/4, and never heard the rest |

**This is the main cost of acting fast.** After a long enough pause the agent acts on the first half, then
corrects itself. That is fine for actions that can be undone, and risky ones (send, delete, pay) wait
1.2 s of silence instead.

## With a real voice

One person used the agent freely on real applications, mostly a browser, Spotify and Notepad. The first
session showed several problems. The second was run after they were fixed.

| Session on 23 December | Commands heard | Led to an action | Average | Median | Slowest | Under 1 s |
|---|---|---|---|---|---|---|
| First, 09:46 | 50 | 35 | 835 ms | 813 ms | 1,247 ms | 28/35 (80%) |
| **After fixes, 10:42** | 26 | 23 | **778 ms** | **742 ms** | 1,374 ms | **21/23 (91%)** |

Real use is about twice as slow as the test window, mainly because the model takes longer to answer on real
pages. In the first session, 13 of the 35 actions also waited needlessly because the agent wrongly thought the
user hadn't finished.

These times come from the agent's own log, which measures to the moment input is sent. They show speed only:
**accuracy wasn't scored**. Other sessions in between were used to find problems and are not listed.

On ten phrases read aloud by the same person, 53 of 55 words were transcribed correctly, up from 48 before
names and whole sentences were sent to the recogniser. The settings were chosen on these same recordings.

### Hindi and Hinglish

With `--hindi`, the same person read ten Hindi and Hinglish commands. 49 of 51 words were heard correctly, counting
close spellings, and 55 of 55 in their English recordings. The list of Hindi words given to the recogniser was
chosen on these same recordings, so expect somewhat less on new ones.

Played through the whole agent in preview mode, where nothing is clicked, it chose a sensible action for all ten.
Nine led to an action or a decision to undo; the tenth asked to send a mail when none was open. The eight typical
times were 582 to 1,033 ms, and closing a tab took 1,193 ms because of the safety wait. One
live session on real applications also worked, but its times aren't listed because other people were talking.

## Cost of staying aware

- **While idle:** no model calls and no audio sent. Watching the screen and detecting speech are local.
- **Per command:** 1.3 calls to the main model on average (58 calls for 44 commands). The traditional
  agent makes exactly one. The extra calls come from starting early and cancelling.
- **Screens:** each pass captured 275 to 489 frames and kept 7 to 11 while the buttons were still.

## Choosing the models

Picking the right numbered control on a synthetic screenshot, 20 tries each on 10 different commands:

| Model | Median | 95th percentile | Correct |
|---|---|---|---|
| **Gemma 4** (chosen) | 172 ms | **280 ms** | 20/20 |
| Clef | 145 ms | 417 ms | 20/20 |
| DeepSeek V4.1 Flash Interactive | 295 ms | 341 ms | 18/20 |
| Qwen 3.8 27B | 474 ms | 893 ms | 20/20 |

Judging whether the user has finished speaking, 20 tries each:

| Model | Median | 95th percentile | Correct |
|---|---|---|---|
| **Clef** (chosen) | 84 ms | 161 ms | 20/20 |
| Prism | 62 ms | 261 ms | 18/20 |

Speech recognition (`saaras:v4`) returned its final text a median of 155 ms after being told the speech had
ended, over 5 clips.

## How to read these numbers

- **The main comparison uses a synthetic voice.** Its commands are 11 recordings of a Windows voice,
  repeated. Real speech is slower, as shown above, and only one person has been measured.
- **The agent changed after the main comparison.** Speech recognition, memory, and window and tab control were
  improved. The real-click comparison was not repeated. After those changes the
  agent was run 10 more times without real clicks, 110 commands in all. 110 ended right, 107 took under
  a second, and the median was 491 ms (slowest 1,119 ms). In 2 of them it first clicked the button
  the speaker then corrected.
- **The screen is simple.** Commands ran in a test window with 14 controls. Real applications are more
  crowded. On real apps there was one trial: "Open the calculator, no wait, open notepad instead" opened
  only Notepad, with its window visible 631 ms after the end of speech.
- **Undo is only partly tested on real applications.** Reopening closed browser tabs works. Closing an app that was just
  opened has only been checked with automated tests.
- **One laptop, one connection, one night.** Samples are small, so the 95th percentiles are approximate.
- **Six rows were left out,** at most one per system in each pass. The test window didn't always empty its
  search box, so new text was typed into old text. This affected all three systems and is now fixed.
- **One run was cut short.** The main comparison was planned as three passes, but stopped after two agent
  passes and one of each baseline because the test window lost focus. One pass of the agent was added
  before it and one pass of all three after it. That is why the agent has twice as many commands.
- **Two baseline results are unexplained.** Once an extra "Downloads" click was received, possibly from
  someone touching the mouse. Once, with moving buttons, "Turn on dark mode" landed on Back, possibly
  because the buttons moved between the last check and the click. The agent has the same small gap.

## Reproducing

```powershell
.venv\Scripts\python -m bench.report                               # rebuild the tables from the raw data
.venv\Scripts\python -m bench.finished                             # compare finished-speaking questions
.venv\Scripts\python -m bench.end_to_end --reps 3                  # measure again; don't touch the PC
.venv\Scripts\python -m bench.end_to_end --reps 2 --moving 700 --systems agent sequential-fast
```

Raw data is in [docs/results](docs/results). Setup: Intel i5-12500H, 8 GB RAM, Windows 11, 1920x1080,
Python 3.12, models hosted by Sarvam.
