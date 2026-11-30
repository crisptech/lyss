"""Terminal drawing, written from scratch: colors, boxes, a spinner and a word-wrapping stream writer.

Uses plain ANSI escape codes. No third-party UI libraries.
"""

import os
import re
import shutil
import sys
import textwrap
import threading
import time

ESC = "\x1b["
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")

# Lyss palette, picked to read well on both dark and light terminal backgrounds.
ACCENT = (139, 124, 246)   # violet: brand, borders, the prompt marker
MODEL = (79, 176, 165)     # teal: the model's writing
WARN = (229, 160, 60)      # amber: warnings
ERROR = (224, 92, 92)      # red: errors


def enable_vt():
    """Turn on ANSI escape handling in the Windows console. Harmless elsewhere."""
    if os.name != "nt":
        return True
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        mode = ctypes.c_uint32()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        return bool(kernel32.SetConsoleMode(handle, mode.value | 0x0004))  # ENABLE_VIRTUAL_TERMINAL_PROCESSING
    except Exception:
        return False


def want_color(mode, stream):
    if mode == "always":
        return True
    if mode == "never" or os.environ.get("NO_COLOR"):
        return False
    return hasattr(stream, "isatty") and stream.isatty()


def visible_len(s):
    return len(ANSI_RE.sub("", s))


def term_width(cap=96):
    cols = shutil.get_terminal_size((80, 24)).columns
    return max(40, min(cap, cols - 2))


class Style:
    def __init__(self, color=True):
        self.color = color

    def _wrap(self, code, s):
        return f"{ESC}{code}m{s}{ESC}0m" if self.color and s else s

    def bold(self, s):
        return self._wrap("1", s)

    def dim(self, s):
        return self._wrap("2", s)

    def italic(self, s):
        return self._wrap("3", s)

    def fg(self, rgb, s, bold=False):
        r, g, b = rgb
        return self._wrap(f"{'1;' if bold else ''}38;2;{r};{g};{b}", s)

    def accent(self, s, bold=False):
        return self.fg(ACCENT, s, bold)

    def model(self, s):
        return self.fg(MODEL, s)

    def warn(self, s):
        return self.fg(WARN, s)

    def error(self, s):
        return self.fg(ERROR, s)


def box(style, title, lines, width):
    """A rounded box with the title set into the top border.

    Each line is plain text, or (text, style_fn). Lines longer than the box wrap
    inside it, so the borders stay straight in narrow terminals.
    """
    inner = width - 4
    if title and len(title) > width - 6:
        title = title[: width - 7] + "…"
    rows = []
    for line in lines:
        text, fn = line if isinstance(line, tuple) else (line, None)
        for piece in textwrap.wrap(text, inner, break_long_words=True, break_on_hyphens=False) or [""]:
            rows.append((piece, fn))
    rows = [(t.replace(" ", " "), fn) for t, fn in rows]  # non-breaking spaces only guide wrapping
    lines = [fn(t) if fn else t for t, fn in rows]
    if title:
        top = (style.accent("╭─ ") + style.accent(title, bold=True)
               + style.accent(" " + "─" * max(0, width - 5 - visible_len(title)) + "╮"))
    else:
        top = style.accent("╭" + "─" * (width - 2) + "╮")
    out = [top]
    for line in lines:
        pad = max(0, inner - visible_len(line))
        out.append(style.accent("│") + " " + line + " " * pad + " " + style.accent("│"))
    out.append(style.accent("╰" + "─" * (width - 2) + "╯"))
    return "\n".join(out)


def rule(style, width):
    return style.dim("─" * width)


class Spinner:
    """Shows an animated line while something slow runs. Does nothing when not on a terminal."""

    FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

    def __init__(self, out, style, message, enabled=True):
        self.out, self.style, self.message = out, style, message
        self.enabled = enabled
        self._stop = threading.Event()
        self._thread = None

    def __enter__(self):
        if self.enabled:
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()
        return self

    def _run(self):
        i = 0
        t0 = time.time()
        while not self._stop.wait(0.08):
            frame = self.style.accent(self.FRAMES[i % len(self.FRAMES)])
            self.out.write(f"\r {frame} {self.message} {self.style.dim(f'{time.time() - t0:.1f}s')}  ")
            self.out.flush()
            i += 1

    def __exit__(self, *exc):
        if self._thread:
            self._stop.set()
            self._thread.join()
            self.out.write("\r" + " " * (visible_len(self.message) + 16) + "\r")
            self.out.flush()
        return False


class StreamWriter:
    """Writes text as it streams in, word-wrapped to the terminal width with an indent.

    Single line breaks are joined into spaces (the training books are hard-wrapped, so
    models learn to wrap at ~70 characters); blank lines are kept as paragraph breaks.
    Words are held back until they are complete so a line never breaks mid-word.
    """

    def __init__(self, out, width, indent=3):
        self.out = out
        self.width = width
        self.indent = indent
        self.col = None  # None = nothing written on this block yet
        self.parts = []  # the word being held back, as [style_fn, text] pieces
        self.word_len = 0
        self.space = False
        self.newlines = 0
        self.chars = 0

    def _start_line(self):
        self.out.write(" " * self.indent)
        self.col = self.indent

    def _flush_word(self):
        if not self.parts:
            return
        if self.col is None:
            self._start_line()
        needed = self.word_len + (1 if self.space and self.col > self.indent else 0)
        if self.col + needed > self.width and self.col > self.indent:
            self.out.write("\n")
            self._start_line()
            self.space = False
        if self.space and self.col > self.indent:
            self.out.write(" ")
            self.col += 1
        for style_fn, text in self.parts:
            self.out.write(style_fn(text) if style_fn else text)
        self.col += self.word_len
        self.parts = []
        self.word_len = 0
        self.space = False

    def write(self, text, style_fn=None):
        for ch in text.replace("\t", " ").replace("\r", ""):
            if ch == "\n":
                self._flush_word()
                self.newlines += 1
                continue
            if self.newlines:
                if self.newlines >= 2 and self.col is not None:
                    self.out.write("\n\n")
                    self._start_line()
                    self.space = False
                else:
                    self.space = True
                self.newlines = 0
            if ch == " ":
                self._flush_word()
                self.space = True
                continue
            # A word can arrive over several tokens, and can change style partway (the prompt ends,
            # the model's text starts); it still wraps as one word. Compare with == because a bound
            # method like style.model is a new object on every access.
            if self.parts and self.parts[-1][0] == style_fn:
                self.parts[-1][1] += ch
            else:
                self.parts.append([style_fn, ch])
            self.word_len += 1
            self.chars += 1
        self.out.flush()

    def finish(self):
        self._flush_word()
        if self.col is not None:
            self.out.write("\n")
        self.out.flush()


def setup_stdout():
    """UTF-8 output so box drawing and curly quotes print on any Windows code page."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
