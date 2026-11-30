"""The full-screen Lyss app: writing scrolls above, an input box stays pinned at the bottom.

It wraps the same Session the plain mode uses. The session writes into a Transcript
instead of stdout and reads its lines from the Editor, so every command works the same
in both modes. Everything is drawn with plain ANSI codes on the terminal's alternate
screen, which is put back exactly as it was when Lyss closes.
"""

import shutil
import sys
import textwrap
import threading
import time

from . import keys as K
from .app import COMMANDS
from .term import ANSI_RE, visible_len

RESET = "\x1b[0m"
MAX_INPUT_ROWS = 6
TRANSCRIPT_LIMIT = 5000  # lines kept for scrolling back


def split_visible(s, width):
    """Cut a styled line into pieces of at most `width` visible characters, keeping colors."""
    if width <= 0:
        return [s]
    pieces, cur, n, active = [], "", 0, ""
    i = 0
    while i < len(s):
        m = ANSI_RE.match(s, i)
        if m:
            code = m.group()
            cur += code
            if code.endswith("m"):
                active = "" if code in (RESET, "\x1b[m") else active + code
            i = m.end()
            continue
        if n == width:
            pieces.append(cur + (RESET if active else ""))
            cur, n = active, 0
        cur += s[i]
        n += 1
        i += 1
    pieces.append(cur)
    return pieces


class Transcript:
    """A file-like object the session writes to. Keeps finished lines plus the one being written."""

    def __init__(self, on_change=lambda: None, limit=TRANSCRIPT_LIMIT):
        self.lines, self.partial = [], ""
        self.on_change, self.limit = on_change, limit
        self.lock = threading.RLock()

    def write(self, s):
        with self.lock:
            if "\x1b[2J" in s:  # the session's /clear
                self.lines, self.partial = [], ""
                s = s.split("\x1b[2J", 1)[1].replace("\x1b[H", "", 1)
            parts = s.split("\n")
            for i, part in enumerate(parts):
                if "\r" in part:  # a carriage return starts the line again (the loading spinner)
                    part = part.rsplit("\r", 1)[1]
                    self.partial = ""
                self.partial += part
                if i < len(parts) - 1:
                    self.lines.append(self.partial)
                    self.partial = ""
            if len(self.lines) > self.limit:
                del self.lines[: len(self.lines) - self.limit]
        self.on_change()

    def flush(self):
        pass

    def rows(self, need, width):
        """The last `need` screen rows (or all of them, if there are fewer)."""
        with self.lock:
            src = self.lines + ([self.partial] if self.partial else [])
        out = []
        for line in reversed(src):
            out[:0] = split_visible(line, width)
            if len(out) >= need:
                break
        return out


class Editor:
    """The text in the input box: cursor movement, editing and history."""

    def __init__(self):
        self.text, self.cursor = "", 0
        self.history, self.index, self.draft = [], 0, ""

    def set(self, text):
        self.text, self.cursor = text, len(text)

    def insert(self, s):
        self.text = self.text[: self.cursor] + s + self.text[self.cursor:]
        self.cursor += len(s)

    def _line_bounds(self):
        start = self.text.rfind("\n", 0, self.cursor) + 1
        end = self.text.find("\n", self.cursor)
        return start, len(self.text) if end == -1 else end

    def submit(self):
        text = self.text
        if text.strip() and (not self.history or self.history[-1] != text):
            self.history.append(text)
        self.index, self.draft = len(self.history), ""
        self.set("")
        return text

    def handle(self, key):
        """Apply one key. Returns "submit" when Enter sends the text, else None."""
        if key == K.ENTER:
            if self.text[: self.cursor].endswith("\\"):  # a trailing backslash continues on a new line
                self.text = self.text[: self.cursor - 1] + self.text[self.cursor:]
                self.cursor -= 1
                self.insert("\n")
                return None
            return "submit"
        if key == K.NEWLINE:
            self.insert("\n")
        elif key == K.BACKSPACE and self.cursor:
            self.text = self.text[: self.cursor - 1] + self.text[self.cursor:]
            self.cursor -= 1
        elif key == K.DELETE:
            self.text = self.text[: self.cursor] + self.text[self.cursor + 1:]
        elif key == K.LEFT:
            self.cursor = max(0, self.cursor - 1)
        elif key == K.RIGHT:
            self.cursor = min(len(self.text), self.cursor + 1)
        elif key == K.HOME:
            self.cursor = self._line_bounds()[0]
        elif key == K.END:
            self.cursor = self._line_bounds()[1]
        elif key == K.CTRL_U:
            start = self._line_bounds()[0]
            self.text, self.cursor = self.text[:start] + self.text[self.cursor:], start
        elif key == K.CTRL_W:
            left = self.text[: self.cursor].rstrip(" ")
            cut = left.rfind(" ") + 1
            self.text, self.cursor = self.text[:cut] + self.text[self.cursor:], cut
        elif key in (K.UP, K.DOWN):
            self._move_line_or_history(-1 if key == K.UP else 1)
        elif isinstance(key, str) and len(key) == 1 and key >= " ":
            self.insert(key)
        return None

    def _move_line_or_history(self, step):
        start, end = self._line_bounds()
        col = self.cursor - start
        if step < 0 and start > 0:  # up a line inside a multi-line prompt
            prev_start = self.text.rfind("\n", 0, start - 1) + 1
            self.cursor = min(prev_start + col, start - 1)
            return
        if step > 0 and end < len(self.text):  # down a line
            next_end = self.text.find("\n", end + 1)
            next_end = len(self.text) if next_end == -1 else next_end
            self.cursor = min(end + 1 + col, next_end)
            return
        if not self.history:
            return
        if self.index == len(self.history):
            self.draft = self.text
        self.index = max(0, min(len(self.history), self.index + step))
        self.set(self.history[self.index] if self.index < len(self.history) else self.draft)


def command_matches(text):
    """Commands to suggest while a slash command is being typed."""
    if not text.startswith("/") or " " in text or "\n" in text:
        return []
    word = text[1:].lower()
    return [(c, d) for c, d in COMMANDS if c[1:].split(" ")[0].startswith(word)]


class Picker:
    """The model picker: every model Lyss found, one highlighted, chosen with the arrow keys and Enter."""

    def __init__(self, models, start=None, current=None):
        self.models = models
        self.current = current  # the loaded model, if any, marked in the list
        usable = [m for m in models if m.supported]
        self.selected = start if start in usable else (usable[0] if usable else None)

    def handle(self, key):
        """Apply one key. Returns "pick", "cancel", or None to keep picking."""
        if key in (K.ESC, K.CTRL_C):
            return "cancel"
        if key == K.ENTER:
            return "pick" if self.selected else "cancel"
        if key in (K.UP, K.DOWN, K.HOME, K.END):
            usable = [m for m in self.models if m.supported]
            if usable:
                i = usable.index(self.selected)
                i = {K.UP: i - 1, K.DOWN: i + 1, K.HOME: 0, K.END: len(usable) - 1}[key]
                self.selected = usable[max(0, min(len(usable) - 1, i))]
        elif isinstance(key, str) and key.isdigit() and 1 <= int(key) <= len(self.models):
            m = self.models[int(key) - 1]
            if m.supported:
                self.selected = m
                return "pick"
        return None

    def lines(self, s, width, height):
        """The picker as screen rows, scrolled so the highlighted model is in view."""
        rows, sel = ["", " " + s.accent("Pick a model", bold=True) + "  " + s.dim(f"{len(self.models)} found"), ""], (0, 0)
        wrap = max(10, width - 7)
        for i, m in enumerate(self.models, 1):
            first = len(rows)
            chosen = m is self.selected
            mark = s.accent("›", bold=True) if chosen else " "
            label = s.accent(m.label, bold=True) if chosen else (m.label if m.supported else s.dim(m.label))
            tag = s.dim(" · loaded") if m is self.current else ""
            rows.append(f" {mark} {s.dim(str(i).rjust(2))}  {label}{tag}")
            detail = " · ".join(m.facts()) if m.supported else f"{m.kind} model, not supported yet"
            trained = m.manifest.get("trained_on") if m.supported else None
            for text in (detail, f"trained on {trained}" if trained else ""):
                rows += ["       " + s.dim(part) for part in textwrap.wrap(text, wrap)]
            rows.append("")
            if chosen:
                sel = (first, len(rows) - 1)
        top = max(0, min(sel[0] - 1, sel[1] - height + 1)) if sel[1] >= height else 0
        return [split_visible(r, width)[0] for r in rows[top:top + height]]


class FullScreen:
    def __init__(self, session, key_reader, out=None, size=None, fps=30):
        self.session = session
        self.keys = key_reader
        self.out = out or sys.stdout
        self.size = size or (lambda: tuple(shutil.get_terminal_size((80, 24))))
        self.s = session.s
        self.editor = Editor()
        self.picker = None  # set while the model picker is open
        self.transcript = Transcript(self.request_draw)
        self.busy = True  # True whenever the session, not the person, has the turn
        self.scroll = 0
        self.lock = threading.RLock()
        self.min_gap, self.last_draw, self.dirty = 1.0 / fps, 0.0, False
        self.last_size = None
        session.out = self.transcript
        session.read = self.read_line
        session.choose = self.pick
        session.interactive = True
        self._fit()

    # ------------------------------------------------------------------ layout
    def _fit(self):
        cols, rows = self.size()
        self.last_size = (cols, rows)
        self.session.width = max(30, min(96, cols - 2))

    def _input_rows(self, inner):
        """The input text as screen rows, plus the cursor's (row, column) among them."""
        rows, cur, pos = [], (0, 0), 0
        for n, line in enumerate(self.editor.text.split("\n")):
            chunks = [line[i:i + inner] for i in range(0, len(line), inner)] or [""]
            if pos <= self.editor.cursor <= pos + len(line):
                r, c = divmod(self.editor.cursor - pos, inner)
                if r == len(chunks):  # just after a full row: the cursor starts the next one
                    chunks.append("")
                cur = (len(rows) + r, c)
            for j, chunk in enumerate(chunks):
                rows.append(("› " if n == 0 and j == 0 else "  ") + chunk)
            pos += len(line) + 1
        return rows, cur

    def bottom(self, cols):
        """Everything under the transcript: command menu, input box, status line."""
        s, width = self.s, cols - 1  # one spare column, so no terminal wraps the border
        inner = width - 6
        lines = []
        matches = [] if self.busy else command_matches(self.editor.text)
        if matches:
            w = max(len(c) for c, _ in matches[:6])
            for c, d in matches[:6]:
                lines.append(split_visible("  " + s.accent(c.ljust(w)) + "  " + s.dim(d), width)[0])
        border = s.dim if self.busy else s.accent
        lines.append(border("╭" + "─" * (width - 2) + "╮"))
        if not self.editor.text and not self.busy:
            rows, cur = ["› " + s.dim("Write the start of something, or / for commands"[:inner])], (0, 0)
        else:
            rows, cur = self._input_rows(inner)
        first = max(0, min(cur[0] - MAX_INPUT_ROWS + 1, len(rows) - MAX_INPUT_ROWS))
        shown = rows[first:first + MAX_INPUT_ROWS]
        box_top = len(lines)
        for r in shown:
            mark = r[:2]
            mark = s.accent(mark, bold=True) if mark.strip() else mark
            body = r[2:]
            pad = max(0, inner - visible_len(body))
            lines.append(border("│") + " " + mark + body + " " * pad + " " + border("│"))
        lines.append(border("╰" + "─" * (width - 2) + "╯"))
        lines.append(self.status(width))
        cursor = (box_top + cur[0] - first, 4 + cur[1])  # past the border, a space and "› "
        return lines, cursor

    def status(self, width):
        s, ses = self.s, self.session
        if ses.info:
            facts = [ses.info.label, f"temp {ses.temp:g}", f"top-k {ses.top_k or 'off'}", f"length {ses.length}"]
        else:
            facts = ["no model loaded"]
        if self.picker:
            right = "↑↓ to choose · enter to load · esc to cancel "
        elif self.busy:
            right = "ctrl+c to stop "
        elif self.scroll:
            right = "esc: back to the bottom "
        elif self.editor.text:
            right = "enter to send · ctrl+c to clear "
        else:
            right = "/ for commands · scroll to read back · ctrl+c to leave "
        # The key hints matter most, so settings drop off the left before the hints are cut.
        left = " " + " · ".join(facts)
        while len(facts) > 1 and len(left) + len(right) + 1 > width:
            facts.pop()
            left = " " + " · ".join(facts)
        if len(left) + len(right) + 1 > width:
            right = right[: max(0, width - len(left) - 1)]
        gap = max(1, width - len(left) - len(right))
        return s.dim((left + " " * gap + right)[:width])

    # ------------------------------------------------------------------ drawing
    def request_draw(self):
        now = time.monotonic()
        if now - self.last_draw < self.min_gap:
            self.dirty = True
            return
        self.draw()

    def draw(self):
        with self.lock:
            cols, rows = self.size()
            cols, rows = max(cols, 24), max(rows, 8)
            if self.picker:
                status = self.status(cols - 1)
                view = self.picker.lines(self.s, cols - 1, rows - 1)
                screen = view + [""] * (rows - 1 - len(view)) + [status]
                self.out.write("\x1b[?25l\x1b[H" + "\r\n".join(line + RESET + "\x1b[K" for line in screen))
                self.out.flush()
                self.last_draw, self.dirty = time.monotonic(), False
                return
            bottom, (crow, ccol) = self.bottom(cols)
            height = max(1, rows - len(bottom))
            got = self.transcript.rows(height + self.scroll, cols - 1)
            limit = max(0, min(self.scroll, len(got) - height))  # cannot scroll past the first line
            if limit != self.scroll:
                self.scroll = limit
                bottom, (crow, ccol) = self.bottom(cols)  # the status line depends on it
            view = got[max(0, len(got) - height - self.scroll): len(got) - self.scroll]
            view += [""] * (height - len(view))
            screen = (view + bottom)[-rows:]
            frame = "\x1b[?25l\x1b[H" + "\r\n".join(line + RESET + "\x1b[K" for line in screen)
            if not self.busy:
                frame += f"\x1b[{rows - len(bottom) + crow + 1};{ccol + 1}H\x1b[?25h"
            self.out.write(frame)
            self.out.flush()
            self.last_draw, self.dirty = time.monotonic(), False

    # ------------------------------------------------------------------ input
    def pick(self, models, start=None):
        """Open the model picker over the writing. Returns the chosen model, or None if cancelled."""
        self.picker = Picker(models, start=start, current=self.session.info)
        self.draw()
        try:
            while True:
                try:
                    key = self.keys.read(0.05)
                except KeyboardInterrupt:
                    key = K.CTRL_C
                if key is None:
                    if self.size() != self.last_size:
                        self._fit()
                        self.draw()
                    continue
                done = self.picker.handle(key)
                if done:
                    return self.picker.selected if done == "pick" else None
                self.draw()
        finally:
            self.picker = None
            self.draw()

    def read_line(self, prompt=None):
        """Called by the session when it wants the next prompt or command."""
        self.busy = False
        self.draw()
        try:
            while True:
                try:
                    key = self.keys.read(0.05)
                except KeyboardInterrupt:
                    key = K.CTRL_C
                if key is None:
                    if self.size() != self.last_size:
                        self._fit()
                        self.draw()
                    elif self.dirty:
                        self.draw()
                    continue
                if key == K.CTRL_C:
                    if self.editor.text:
                        self.editor.set("")  # first Ctrl+C clears what you typed, like a shell
                    else:
                        raise KeyboardInterrupt  # at an empty prompt it leaves
                elif key == K.PGUP:
                    self.scroll += max(1, self.size()[1] - 8)
                elif key == K.PGDN:
                    self.scroll = max(0, self.scroll - max(1, self.size()[1] - 8))
                elif key == K.WHEEL_UP:
                    self.scroll += 3
                elif key == K.WHEEL_DOWN:
                    self.scroll = max(0, self.scroll - 3)
                elif key == K.ESC:
                    self.scroll = 0
                elif key == K.CTRL_L:
                    self.out.write("\x1b[2J")
                elif key == K.TAB:
                    matches = command_matches(self.editor.text)
                    if matches:
                        self.editor.set(matches[0][0].split(" ")[0] + " ")
                elif key == K.ENTER and self.keys.pending():
                    self.editor.insert("\n")  # more keys already waiting: this Enter is part of a paste
                elif self.editor.handle(key) == "submit":
                    text = self.editor.submit()
                    if not text.strip():
                        continue
                    self.scroll = 0
                    if text.strip().startswith("/"):
                        self.transcript.write(" " + self.s.dim("› " + text.strip()) + "\n")
                    return text
                self.draw()
        finally:
            self.busy = True
            self.draw()

    # ------------------------------------------------------------------ run
    def run(self, initial=None):
        # The alternate screen leaves your scrollback untouched; wheel reporting makes the
        # mouse wheel scroll the writing (hold Shift to select text with the mouse).
        self.out.write("\x1b[?1049h\x1b[2J" + K.MOUSE_ON)
        try:
            with self.keys:
                self.session.run(initial)
        finally:
            self.out.write(RESET + K.MOUSE_OFF + "\x1b[?25h\x1b[?1049l")
            self.out.flush()
        n = len(self.session.history)
        done = f"wrote {n} piece{'s' if n != 1 else ''} of writing" if n else "Bye."
        self.out.write(" " + self.s.accent("lyss", bold=True) + "  " + self.s.dim(done) + "\n")
        self.out.flush()
