"""Reading single keypresses from the terminal, with the standard library only.

`read()` returns a key name (see the constants below) or a single typed character.
Ctrl+C is left to the operating system, so it still raises KeyboardInterrupt even
while a model is busy writing.
"""

import codecs
import os
import sys
import time

UP, DOWN, LEFT, RIGHT = "up", "down", "left", "right"
HOME, END, PGUP, PGDN, DELETE = "home", "end", "pgup", "pgdn", "delete"
ENTER, NEWLINE, BACKSPACE, TAB, ESC = "enter", "newline", "backspace", "tab", "esc"
CTRL_C, CTRL_U, CTRL_W, CTRL_L = "ctrl-c", "ctrl-u", "ctrl-w", "ctrl-l"
WHEEL_UP, WHEEL_DOWN = "wheel-up", "wheel-down"

# Ask the terminal to report the mouse wheel as wheel events (SGR mouse mode). Without
# this, full-screen terminals turn each wheel notch into arrow keys.
MOUSE_ON = "\x1b[?1000h\x1b[?1006h"
MOUSE_OFF = "\x1b[?1006l\x1b[?1000l"

CONTROL = {
    "\r": ENTER, "\n": NEWLINE, "\x08": BACKSPACE, "\x7f": BACKSPACE, "\t": TAB, "\x03": CTRL_C,
    "\x01": HOME, "\x05": END, "\x15": CTRL_U, "\x17": CTRL_W, "\x0c": CTRL_L,
}
# Escape sequences sent by terminals, without the leading ESC.
VT = {
    "[A": UP, "[B": DOWN, "[C": RIGHT, "[D": LEFT, "[H": HOME, "[F": END, "OA": UP, "OB": DOWN,
    "OC": RIGHT, "OD": LEFT, "OH": HOME, "OF": END, "[1~": HOME, "[4~": END, "[7~": HOME, "[8~": END,
    "[5~": PGUP, "[6~": PGDN, "[3~": DELETE,
}
# The second code msvcrt gives after a 0x00 / 0xE0 prefix on Windows.
WINDOWS = {"H": UP, "P": DOWN, "K": LEFT, "M": RIGHT, "G": HOME, "O": END, "I": PGUP, "Q": PGDN, "S": DELETE}
SEQ_WAIT = 0.05  # how long to wait for the rest of a key code that arrives in pieces


def complete(buf):
    """True when `buf` (starting with ESC) holds a whole escape sequence, or cannot become one."""
    if len(buf) < 2 or buf[0] != "\x1b":
        return len(buf) >= 1 and buf[0] != "\x1b"
    if buf[1] not in "[O":
        return True
    return any("@" <= c <= "~" for c in buf[2:]) or len(buf) > 32


def parse(buf):
    """Split the first key off `buf`. Returns (key or None, characters used)."""
    if not buf:
        return None, 0
    ch = buf[0]
    if ch == "\x1b":
        if len(buf) == 1:
            return ESC, 1
        if buf[1] in "\r\n":
            return NEWLINE, 2  # Alt+Enter
        if buf[1] in "[O":
            for i in range(2, len(buf)):
                if "@" <= buf[i] <= "~":  # the final byte; parameters (digits, ;, <) sit below "@"
                    seq = buf[1:i + 1]
                    if seq.startswith("[<"):  # mouse report: [<button;x;y then M (press) or m (release)
                        button = seq[2:].split(";", 1)[0]
                        return {"64": WHEEL_UP, "65": WHEEL_DOWN}.get(button), i + 1
                    return VT.get(seq), i + 1  # unknown sequences are skipped whole
            return None, len(buf)  # cut short and never finished: drop it, never type it
        return ESC, 1
    if ch in CONTROL:
        return CONTROL[ch], 1
    if ch < " ":
        return None, 1  # other control characters do nothing
    return ch, 1


class _WindowsKeys:
    ENABLE_VIRTUAL_TERMINAL_INPUT = 0x0200

    def __init__(self):
        import msvcrt
        self.m = msvcrt
        self.buf = ""
        self.old_mode = None

    def __enter__(self):
        try:
            import ctypes
            k32 = ctypes.windll.kernel32
            # A program that launched Lyss may have passed down "ignore Ctrl+C". Ctrl+C is the
            # way out of Lyss, so switch it back on for this process.
            k32.SetConsoleCtrlHandler(None, False)
            # Let the terminal send key codes and wheel events as text we can read whole.
            self.handle = k32.GetStdHandle(-10)
            mode = ctypes.c_uint32()
            if k32.GetConsoleMode(self.handle, ctypes.byref(mode)):
                self.old_mode = mode.value
                k32.SetConsoleMode(self.handle, mode.value | self.ENABLE_VIRTUAL_TERMINAL_INPUT)
        except Exception:
            pass
        return self

    def __exit__(self, *exc):
        if self.old_mode is not None:
            import ctypes
            ctypes.windll.kernel32.SetConsoleMode(self.handle, self.old_mode)
        return False

    def _next(self, wait):
        """The next character, waiting up to `wait` seconds in short sleeps so Ctrl+C is noticed."""
        end = time.monotonic() + wait
        while not self.m.kbhit():
            if time.monotonic() >= end:
                return None
            time.sleep(0.005)
        return self.m.getwch()

    def pending(self):
        return bool(self.buf) or self.m.kbhit()

    def read(self, timeout):
        if not self.buf:
            ch = self._next(timeout)
            if ch is None:
                return None
            if ch in ("\x00", "\xe0"):  # Windows' own code for arrows and other special keys
                code = self._next(SEQ_WAIT)
                if code in WINDOWS:
                    return WINDOWS[code]
                ch = ("" if ch == "\x00" else ch) + (code or "")  # 0xE0 alone is a typed "à"
            if ch and "\ud800" <= ch[-1] <= "\udbff":  # emoji: two UTF-16 halves
                ch += self._next(SEQ_WAIT) or ""
                ch = ch.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
            self.buf = ch
        while self.buf.startswith("\x1b") and not complete(self.buf):
            more = self._next(SEQ_WAIT)
            if more is None:
                break
            self.buf += more
        key, used = parse(self.buf)
        self.buf = self.buf[used:]
        return key


class _UnixKeys:
    def __init__(self):
        self.fd = sys.stdin.fileno()
        self.buf = ""
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")

    def __enter__(self):
        import termios
        self.old = termios.tcgetattr(self.fd)
        new = termios.tcgetattr(self.fd)
        new[0] &= ~(termios.ICRNL | termios.IXON)  # Enter stays \r (Ctrl+J is \n); Ctrl+S/Q free
        new[3] &= ~(termios.ICANON | termios.ECHO)  # keys arrive one by one, unechoed; ISIG kept for Ctrl+C
        new[6][termios.VMIN], new[6][termios.VTIME] = 1, 0
        termios.tcsetattr(self.fd, termios.TCSADRAIN, new)
        return self

    def __exit__(self, *exc):
        import termios
        termios.tcsetattr(self.fd, termios.TCSADRAIN, self.old)
        return False

    def _fill(self, timeout):
        import select
        if select.select([self.fd], [], [], timeout)[0]:
            self.buf += self.decoder.decode(os.read(self.fd, 4096))
            return True
        return False

    def pending(self):
        return bool(self.buf) or self._fill(0)

    def read(self, timeout):
        if not self.buf and not self._fill(timeout):
            return None
        while self.buf.startswith("\x1b") and not complete(self.buf):
            if not self._fill(SEQ_WAIT):  # the rest of an escape sequence may still be on its way
                break
        key, used = parse(self.buf)
        self.buf = self.buf[used:]
        return key


def reader():
    return _WindowsKeys() if sys.platform == "win32" else _UnixKeys()
