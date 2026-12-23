"""Every tunable number in one place."""
from dataclasses import dataclass


@dataclass
class Config:
    # Listening (ms)
    pause_ms: int = 96        # silence before we ask for a final transcript and start inference
    commit_ms: int = 250      # silence before a complete command may run
    unsure_ms: int = 800      # silence needed if Clef thinks the user hasn't finished
    risky_ms: int = 1200      # silence needed before anything hard to undo (send, delete, pay...)
    preroll_ms: int = 320     # audio kept from before speech was detected
    speech_threshold: float = 0.5
    language: str = "en-IN"
    hindi: bool = False       # also understand Hindi and Hinglish, written in English letters ("yeh tab band karo")
    names: tuple = ()         # app, site and personal names for Sarvam to listen for (at most 50)
    context_s: float = 12.0   # after a pause, resend up to this much of the command, so it is heard as a whole
    finished_above: float = 0.5  # Clef's "user has finished" probability; tuned with bench/finished.py
    # Seeing
    max_fps: int = 15
    change_threshold: float = 0.002   # share of the shrunken screen that must differ
    image_width: int = 1280
    max_elements: int = 100
    # Thinking
    model: str = "gemma4"
    decision_model: str = "clef"
    hedge_ms: int = 350       # if no action has arrived by now, send a second identical request
    max_steps: int = 4        # extra looks at the screen for one command
    correction_s: float = 4.0  # speech this soon after an action may be correcting it
    memory: int = 8           # earlier commands the model is reminded of...
    memory_s: float = 300     # ...if they are more recent than this
    # Acting
    only_window: str | None = None    # refuse input to any window without this in its title
    dry_run: bool = False             # do everything except send the input
    watch_window: int = 0             # handle of a window to use instead of the active one
