"""Display helpers: colors, boxes, spinner and ASCII art. No network code here."""

import os
import shutil
import sys
import threading
import time
import unicodedata

USE_COLOR = sys.stdout.isatty() and "NO_COLOR" not in os.environ

RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"
RED = "\033[31m"
GREEN = "\033[32m"
YELLOW = "\033[33m"
BLUE = "\033[34m"
MAGENTA = "\033[35m"
CYAN = "\033[36m"

TYPEWRITER_DELAY_SECONDS = 0.012     # per character of the rationale
TYPEWRITER_MAX_CHARS = 600           # the rest of a longer text is printed at once
DRAMATIC_PAUSE_SECONDS = 1.2         # silence before the verdict is revealed
SPINNER_INTERVAL_SECONDS = 0.15      # how often the spinner redraws (low CPU)
SPINNER_FRAMES = "|/-\\"
DEFAULT_WIDTH = 72

_print_lock = threading.Lock()       # threads must not interleave their lines


def clean(text):
    """Drop control characters (except newlines).

    Names and rationales come from other teams, and could hold escape codes
    that change our colours or clear our screen.
    """
    return "".join(ch for ch in text if ch == "\n" or unicodedata.category(ch) != "Cc")


def color(text, *styles):
    """Clean text and wrap it in ANSI styles (no styles when colours are off)."""
    text = clean(text)
    if not USE_COLOR or not styles:
        return text
    return "".join(styles) + text + RESET


def say(text=""):
    """Print one line safely from any thread."""
    with _print_lock:
        print(text, flush=True)


def screen_width():
    """Width for boxes: the terminal width, capped so boxes stay readable."""
    return min(shutil.get_terminal_size((DEFAULT_WIDTH, 24)).columns, DEFAULT_WIDTH + 8)


def _display_width(text):
    """Columns a string takes on screen (wide East-Asian characters count twice)."""
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in text)


def _wrap(text, width):
    """Split text into lines no wider than width (simple word wrap)."""
    lines = []
    for paragraph in text.splitlines() or [""]:
        line = ""
        for word in paragraph.split(" "):
            candidate = word if not line else line + " " + word
            if _display_width(candidate) <= width:
                line = candidate
            else:
                if line:
                    lines.append(line)
                while _display_width(word) > width:     # a single very long word
                    lines.append(word[:width])
                    word = word[width:]
                line = word
        lines.append(line)
    return lines


def box(title, lines, style=CYAN):
    """Draw a box with a title and the given lines of text (each wrapped to fit)."""
    width = screen_width() - 4
    out = [color("+" + "-" * (width + 2) + "+", style)]
    if title:
        out.append(color("| ", style) + color(title.ljust(width), BOLD) + color(" |", style))
        out.append(color("+" + "-" * (width + 2) + "+", style))
    for raw in lines:
        for line in _wrap(clean(str(raw)), width):
            pad = width - _display_width(line)
            out.append(color("| ", style) + line + " " * max(pad, 0) + color(" |", style))
    out.append(color("+" + "-" * (width + 2) + "+", style))
    say("\n".join(out))


def typewriter(text, delay=TYPEWRITER_DELAY_SECONDS, style=None):
    """Print text one character at a time, like an old terminal."""
    text = clean(text)
    with _print_lock:
        if not USE_COLOR:            # not a real terminal: print at once
            print(text, flush=True)
            return
        if style:
            sys.stdout.write("".join(style))
        for ch in text[:TYPEWRITER_MAX_CHARS]:
            sys.stdout.write(ch)
            sys.stdout.flush()
            time.sleep(delay)
        sys.stdout.write(text[TYPEWRITER_MAX_CHARS:])
        sys.stdout.write((RESET if style else "") + "\n")
        sys.stdout.flush()


def dramatic_pause(seconds=DRAMATIC_PAUSE_SECONDS):
    """A short silence with dots, before the verdict."""
    with _print_lock:
        for _ in range(3):
            sys.stdout.write(color(" .", DIM))
            sys.stdout.flush()
            time.sleep(seconds / 3)
        sys.stdout.write("\n")
        sys.stdout.flush()


class Spinner:
    """Shows "<message> |/-\\ 12s" while a slow operation runs.

    Used as:  with Spinner("The Overseer is thinking"): ...blocking call...
    A background thread redraws every SPINNER_INTERVAL_SECONDS using
    Event.wait(), which sleeps between frames, so it costs almost no CPU.
    """

    def __init__(self, message):
        self.message = message
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._started = 0.0

    def _run(self):
        """Redraw the spinner until __exit__ asks us to stop."""
        frame = 0
        while not self._stop.wait(SPINNER_INTERVAL_SECONDS):
            elapsed = time.monotonic() - self._started
            with _print_lock:
                sys.stdout.write(f"\r{color(self.message, YELLOW)} "
                                 f"{SPINNER_FRAMES[frame % len(SPINNER_FRAMES)]} {elapsed:4.0f}s ")
                sys.stdout.flush()
            frame += 1

    def __enter__(self):
        self._started = time.monotonic()
        if USE_COLOR:
            self._thread.start()
        else:
            say(self.message + "...")
        return self

    def __exit__(self, *exc):
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join()
            with _print_lock:
                sys.stdout.write("\r" + " " * (len(self.message) + 12) + "\r")
                sys.stdout.flush()
        return False


# ---------------------------------------------------------------------------
# ASCII art
# ---------------------------------------------------------------------------
OVERSEER_EYE = r"""
            .-========-.
          .'    ____    '.
         /    .'    '.    \
        |    /   ()   \    |      THE OVERSEER IS WATCHING
         \    '.____.'    /
          '.            .'
            '-........-'
"""

TERMINAL_BANNER = r"""
  ____       _   _               _____                   _             _
 |  _ \ __ _| |_(_) ___  _ __   |_   _|__ _ __ _ __ ___ (_)_ __   __ _| |
 | |_) / _` | __| |/ _ \| '_ \    | |/ _ \ '__| '_ ` _ \| | '_ \ / _` | |
 |  _ < (_| | |_| | (_) | | | |   | |  __/ |  | | | | | | | | | | (_| | |
 |_| \_\__,_|\__|_|\___/|_| |_|   |_|\___|_|  |_| |_| |_|_|_| |_|\__,_|_|
"""

DEPOT_BANNER = r"""
  ____  _____ ____   ___ _____
 |  _ \| ____|  _ \ / _ \_   _|
 | | | |  _| | |_) | | | || |      R A T I O N   D E P O T
 | |_| | |___|  __/| |_| || |      property of the Machine Collective
 |____/|_____|_|    \___/ |_|
"""
