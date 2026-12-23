# Challenges log

Raw notes for the challenges document. Each entry is something that really happened.

## 1. A short silence cutoff cuts off corrections (23 Dec 2026)

- **Problem:** To stay under 1 second we want to treat about 200 ms of silence as the end of a
  command. In our test clip "Open the calculator, no wait, open notepad instead", the speaker
  pauses for 470 ms, so a 200 ms cutoff ends the command after "Open the calculator".
- **How we found it:** The offline check of `bench/stt_latency.py` received a final transcript
  before the clip had finished playing.
- **Options:** A longer cutoff (500 ms or more) uses half the latency budget. The alternative is to
  keep the short cutoff, and cancel or reverse the action if speech resumes.
- **Confirmed live:** With a 200 ms cutoff, Sarvam's own end-of-speech detection returned
  "Open the calculator." as the final transcript for this clip. A "has the user finished?" check
  can't catch this case alone, because "open the calculator" is a complete command by itself.
- **Fix:** Work is cancelled if speech resumes before the action. If it already ran, the model is told
  what was done and can undo it. Risky actions wait for 1.2 s of silence.
- **Result:** In 6 real-click runs the agent always ended on the corrected target, but clicked the
  first one along the way in 4 of them. A click can't be undone, so this trade-off remains.

## 2. The benchmark was slowing down its own measurements (23 Dec 2026)

- **Problem:** Several models are timed at once in one async program. Creating an HTTP client
  blocked that program for 470-835 ms and drawing a test screen for 20-100 ms. Any call in flight
  at that moment looked slower than it was.
- **How we found it:** A stand-in server with a fixed 100 ms delay was sometimes measured at over
  400 ms.
- **Fix:** All clients and screens are prepared before timing starts. A test now fails if the
  100 ms server is ever measured at 200 ms or more.
- **Lesson for the agent:** Screen capture and image encoding must not run on the main async loop,
  or they will delay speech and model events in the same way.

## 3. Half the model calls were wasted, and each one slowed the next (23 Dec 2026)

- **Problem:** We started inference the moment the user paused, using the newest partial text. That
  text usually lacked the last word, so the call was cancelled and restarted: 22 calls for 11
  commands. Cancelling also closes the connection, so the next call paid for a new one.
- **Fix:** Sarvam sends an updated partial within about 50 ms of the pause, so inference starts on
  that. After a cancel, a spare connection is opened in the background. In single test runs, calls
  fell from 22 to 14 and typical latency from 591 to 409 ms (this included the fix in entry 5).

## 4. Numbers drawn on the wrong buttons (23 Dec 2026)

- **Problem:** With buttons moving every 700 ms, "Save this under a different name" chose Help.
  The screenshot was taken first and the controls were read up to 100 ms later. If the layout
  changed in between, the numbers were drawn on the old picture at the new positions.
- **Fix:** The screen is captured again after reading the controls. If it changed, both are redone.
  All 11 commands were then right in the same moving-button test.

## 5. The safety check before clicking was the slowest local step (23 Dec 2026)

- **Problem:** Re-reading every control before each click took about 90 ms.
- **Fix:** Ask Windows only what is under the target point, which takes a few ms. The full
  re-read happens only if that doesn't match, and then the click follows the control if it moved.

## 6. Interrupting while an app was opening repeated the command (23 Dec 2026)

- **Problem:** Speech during a slow action was joined to the command being carried out, so
  "Open the calculator" + "Stop, undo that" opened the calculator again.
- **How we found it:** An automated test that interrupts in the middle of an action.
- **Fix:** Words count as used the moment their action starts. The next command waits for that
  action to finish, so it knows what there is to undo.

## 7. Windows automation failing at random (23 Dec 2026)

- **Problem:** Sometimes the agent started with no picture of the screen, or with an unspecified
  Windows error. Two threads were starting Windows UI Automation at the same moment.
- **Fix:** They now take turns. Reading controls also has a 400 ms limit, and the screenshot is
  used without the list if an app doesn't answer.

## 8. Judging whether the user has finished (23 Dec 2026)

- **Problem:** Asking Clef "is this a complete command that can be carried out now?" rejected short
  commands such as "Rename the file", which added about 500 ms.
- **Fix:** Asking whether the sentence is grammatically complete. With a 0.3 cutoff it judged all 32
  test phrases correctly, against 28 before. The cutoff was chosen on those same phrases, so
  real-world accuracy will be somewhat lower.

## 9. A failed undo threw away the rest of the correction (23 Dec 2026)

- **Problem:** "No wait, open Notepad instead" became undo, then open Notepad. When the undo wasn't
  possible, the agent stopped and never opened Notepad.
- **How we found it:** A dry run of the finished program on the recorded correction.
- **Fix:** A failed undo is reported, and the remaining actions still run. An automated test covers it.

## 10. The transcriber heard a word in silence (23 Dec 2026)

- **Problem:** On pure silence, Sarvam's live text once said "Okay." The final text was empty.
- **Fix:** Live text may start the model early, but no action runs until the final text confirms it.

## 11. The test window itself caused failures (23 Dec 2026)

- **Problem:** Windows often refuses to give focus to a new program, and the test's search box wasn't
  always emptied between commands. Six typing results were spoiled this way.
- **Fix:** The test clicks its own title bar to get focus, empties the box itself, and stops if it loses
  focus. The spoiled rows are left out of the results, and BENCHMARKS.md says so.

## 12. A check tuned on neat sentences failed on real speech (23 Dec 2026)

- **Problem:** In the first live test with a person speaking, the average was 835 ms, and 13 of 35 actions
  waited the full 800 ms although the model had already answered. The finished-speaking check asked
  whether the grammar was complete. Real speech arrives as "Moss. Chip." or "Brave Kol."
- **Fix:** It now asks whether the last word is a natural place to stop, ignoring grammar and mixed
  languages. `bench/finished.py` compares the wordings. Finished real phrases accepted rose from 8 to 14 of
  20, and unfinished phrases wrongly accepted fell from 2 to 1 of 26.
- **Limit:** The wording was chosen on these same phrases. Replaying the 35 commands gives an estimated
  average of 766 ms, but a second live test hasn't been done.

## 13. "Increase the volume" clicked the mute button (23 Dec 2026)

- **Problem:** The agent had no volume action. The model invented a key that doesn't exist, or clicked
  the mute button on a YouTube page.
- **Fix:** Volume up, down, mute and unmute are now actions that set the Windows volume directly, so
  muting twice doesn't unmute, and all four can be undone.

## 14. Short pieces of speech were misheard (23 Dec 2026)

- **Problem:** In live use "Brave" was heard as "Rev" and "Rave", and "Close the other tab" as "Close the.
  Other tab." The agent ended a segment at every 0.1 s gap and transcribed each piece on its own, so the
  recogniser had almost no context.
- **Fix:** When the user carries on after a gap, the earlier audio of the same command is sent again with
  the new part. Sarvam is also given up to 50 names to listen for: the user's own (`names.txt`), common
  sites and installed apps. The model gets the same list, so "Open Rev" still opens Brave.
- **Result:** On five synthetic clips with pauses, 27 of 27 words were right, up from 23. The final text
  took about 30 ms longer. On ten phrases read by the user, 53 of 55 words were right, up from 48.
- **Also tried:** Boosting quiet recordings made no difference. Putting a name first in the list did help.

## 15. The agent pressed Send without being asked (23 Dec 2026)

- **Problem:** In live use, "Open VIT mail" was answered by clicking a Send button. The longer silence for
  risky actions didn't help, because it only checks timing, not whether the user wanted it.
- **Fix:** Buttons that send, delete, pay or similar are refused unless the user's words ask for that kind
  of action. This is a fixed rule in code, so a wrong answer from the model can't get around it.
- **Limit:** It depends on the button's name, so an unnamed icon isn't covered, and neither is pressing
  Enter in a chat box.

## 16. The agent forgot what it was doing (23 Dec 2026)

- **Problem:** Each command was handled almost on its own. The agent knew its last action for only 4 seconds,
  so "more" or "open the first one again" meant nothing to it.
- **Fix:** The model is now reminded of the last 8 commands from the past 5 minutes and what was done for
  each, including requests that came to nothing.
- **Result:** On 14 follow-up commands, 12 were right with memory and 9 without. It added no measurable delay.
  "Now write the same thing in capitals" and "Go back to the video" still failed.

## 17. Closing the browser instead of a tab (23 Dec 2026)

- **Problem:** Every browser tab has a button called just "Close", and so does the window. In live use the
  agent pressed Alt+F4, which closes the whole browser.
- **Fix:** Each Close button is described with what it closes. A fixed rule refuses to close a window if the
  user mentioned a tab, or didn't ask to close anything.
- **Not enough:** In the next live test "Close this" still closed whole windows. See entry 18.

## 18. Bad at managing windows and tabs (23 Dec 2026)

- **Problem:** In a live test, 26 of 59 commands were about switching, closing or resizing windows and tabs, and
  many went wrong. The model improvised with key presses, and it could only see the front window. "Switch to
  Brave" did nothing, "Maximize it" pressed F11, and "Open Brave" could open yet another window.
- **Fix:** Switch, close, minimize, maximize and restore are now exact actions carried out by code. Tabs and
  windows are found by name, including tabs in other or minimized browser windows, and the model is told which
  windows are open. In a browser "close this" always means the tab, and a closed tab can be reopened.
- **Result:** All 13 steps passed in two runs on a real browser with a temporary profile. The model chose
  acceptably on all 20 test phrases, most of them from the failed session. In the
  next live test "close this" closed only the tab.
- **Also fixed:** The guard on risky buttons blocked a window titled "Post | LinkedIn". It now ignores long
  names, which are titles rather than button labels. "Close all" and "Block" in pop-ups need to be asked for.

## 19. Adding Hindi without weakening the safety rules (23 Dec 2026)

- **Problem:** The rules that block an unwanted Send, Delete or Close look for English words in what the user said.
  Hindi would either be refused or need a second set of rules, and the speech model mixes scripts.
- **Options:** Hindi script, English letters, mixed scripts, or translation to English. Translation was the
  simplest, but it turned a clip heard as "ye" into "Yes", so it can invent permission the user never gave.
- **Fix:** English letters for everything, plus a list that maps Hindi command words to the English ones the rules
  know. "Mat bhejo" (don't send) doesn't count as asking to send. The finished-speaking question was adapted too,
  because in Hindi the verb comes last.
- **Result, on generated speech only:** 10 of 12 commands led to the right action in preview mode; the other two were
  misheard. The model chose acceptably on all 20 written phrases. Unfinished sentences wrongly accepted
  fell from 5 to 2 of 14. English scored the same as before.
- **With a real voice:** 47 of 51 words were right at first. "Chalao" (play) was heard as "Love Dose", a song in the
  user's own list of names. Putting five Hindi command words at the front of that list gave 49 of 51.
- **Bug found on the way:** The Hindi word "mat" (don't) was matched at the start of English words, so "match" could
  have allowed a "Don't Save" button. It now has to be the whole word, next to "save".

## 20. Controls that change their own name (23 Dec 2026)

- **Problem:** In a live Hindi test, "start it at one minute" on a YouTube video took 4 seconds. The time slider's name
  contains the current time ("0 Minutes 1 Seconds of 3 Minutes 5 Seconds"), so each time the agent checked that its
  target was still there, it seemed to have vanished.
- **Fix:** The slider gets one fixed name, which also tells the model that clicking it jumps to the middle.
- **Limit:** Jumping to an exact time is still a guess at the position.

## 21. Hindi text drawn wrongly on the panel (23 Dec 2026)

- **Problem:** The drawing library put Hindi vowel signs in the wrong place, so live Hindi text was hard to read.
- **Fix:** Windows' own text engine draws Hindi, and the library draws everything else.

## 22. A bare "yes" pressed the wrong button (23 Dec 2026)

- **Problem:** The user said "Yes" and the agent clicked a button in another app whose label was a question about
  publishing. Nothing was published, but it could have been.
- **Fix:** A bare "yes", "okay" or "no" may only press buttons that are answers, such as Yes, OK, Allow or Cancel. For
  anything else the user has to say which button they mean.

## 23. Typing what was only said (23 Dec 2026)

- **Problem:** With a chat window in front, the user said "Speak French". The agent typed those words into the chat and
  pressed Enter. The model is told to type only when asked, but it doesn't always follow that.
- **Fix:** A rule in code refuses to type an exact copy of what was said, unless the user has just asked to type or search,
  or clicked a text box. Nothing after it runs either, so Enter isn't pressed.

## 24. Songs were searched on Google instead of played on YouTube (23 Dec 2026)

- **Problem:** With YouTube open, "Play a song by Arijit Singh" typed the name into the browser's address bar.
  Later attempts searched YouTube but never started a video.
- **Causes:** YouTube's search box is officially a dropdown, so the address bar was the only control listed as a text box.
  Brave also lists a page's controls slightly after drawing it, and the list was only read when the picture changed, so
  sometimes the search box was missing altogether. And there was no action for playing something by name.
- **Fix:** Dropdowns that accept typing are listed as text boxes. The controls are read again 0.2, 0.6, 1.5 and 3 seconds
  after each change. Code swaps the address bar for the website's own search box unless the user asks for the
  web. A new "play" action looks up the video while the silence is still being timed, then opens it.
- **Result:** On the real YouTube page, in a separate test profile and with commands given as text, six ways of asking
  for a search used the right box, and "play" opened a video each time. The lookup took 0.5 to 1.4 seconds, so
  "play" is often slower than one second.
