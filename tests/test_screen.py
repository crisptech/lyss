import io
import re

from lyss import keys as K
from lyss.app import Session
from lyss.models import discover
from lyss.screen import Editor, FullScreen, Transcript, command_matches, split_visible
from lyss.term import visible_len


class FakeKeys:
    """Plays back keys; once they run out, presses Ctrl+C (which leaves an empty prompt)."""

    def __init__(self, seq):
        self.seq = list(seq)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def pending(self):
        return False

    def read(self, timeout):
        return self.seq.pop(0) if self.seq else K.CTRL_C


def type_(text):
    return list(text)


class Terminal:
    """Just enough of a VT terminal to see what the user would see."""

    def __init__(self, cols, rows):
        self.cols, self.rows = cols, rows
        self.grid = [[" "] * cols for _ in range(rows)]
        self.r = self.c = 0
        self.cursor_visible = True
        self.alt = False

    def feed(self, data):
        i = 0
        while i < len(data):
            m = re.match(r"\x1b\[([0-9;?]*)([A-Za-z])", data[i:])
            if m:
                args, cmd = m.groups()
                if cmd == "H":
                    r, _, c = args.partition(";")
                    self.r, self.c = (int(r) - 1 if r else 0), (int(c) - 1 if c else 0)
                elif cmd == "K":
                    self.grid[self.r][self.c:] = [" "] * (self.cols - self.c)
                elif cmd == "J" and args == "2":
                    self.grid = [[" "] * self.cols for _ in range(self.rows)]
                elif cmd in "hl" and args == "?25":
                    self.cursor_visible = cmd == "h"
                elif cmd in "hl" and args == "?1049":
                    self.alt = cmd == "h"
                i += m.end()
                continue
            ch = data[i]
            if ch == "\r":
                self.c = 0
            elif ch == "\n":
                self.r = min(self.rows - 1, self.r + 1)
            else:
                assert self.c < self.cols, f"line too long at row {self.r}"
                self.grid[self.r][self.c] = ch
                self.c += 1
            i += 1

    def text(self):
        return "\n".join("".join(row).rstrip() for row in self.grid)


def app(models, keys, cols=80, rows=24):
    out = io.StringIO()
    session = Session(models, out=out, color=True, interactive=False)
    screen = FullScreen(session, FakeKeys(keys), out=out, size=lambda: (cols, rows), fps=10_000)
    return screen, out


def frames(raw):
    """Each full redraw starts by hiding the cursor and going home."""
    raw = raw.split("\x1b[?1049l")[0]  # stop where Lyss hands the normal screen back
    return [f for f in raw.split("\x1b[?25l\x1b[H")[1:]]


def last_frame(raw, cols=80, rows=24):
    t = Terminal(cols, rows)
    t.feed("\x1b[?25l\x1b[H" + frames(raw)[-1])
    return t


# ---------------------------------------------------------------------- keys
def test_parse_keys():
    assert K.parse("a") == ("a", 1)
    assert K.parse("\r") == (K.ENTER, 1)
    assert K.parse("\n") == (K.NEWLINE, 1)
    assert K.parse("\x1b[A") == (K.UP, 3)
    assert K.parse("\x1b[5~rest") == (K.PGUP, 4)
    assert K.parse("\x1bOH") == (K.HOME, 3)
    assert K.parse("\x1b\r") == (K.NEWLINE, 2)
    assert K.parse("\x1b") == (K.ESC, 1)
    assert K.parse("\x1b[1;5C") == (None, 6)  # Ctrl+Right: unknown, skipped whole
    assert K.parse("\x7f") == (K.BACKSPACE, 1)
    assert K.parse("\x02") == (None, 1)
    assert K.parse("é") == ("é", 1)
    assert K.parse("\x1b[<64;10;5M") == (K.WHEEL_UP, 11)  # mouse wheel reports
    assert K.parse("\x1b[<65;10;5M") == (K.WHEEL_DOWN, 11)
    assert K.parse("\x1b[<0;10;5M") == (None, 10)  # clicks are ignored
    assert K.parse("\x1b[") == (None, 2)  # a code cut short is dropped, never typed as "["


def test_complete_waits_for_whole_sequences():
    assert not K.complete("\x1b") and not K.complete("\x1b[") and not K.complete("\x1b[<64;10")
    assert K.complete("\x1b[A") and K.complete("\x1b[<64;10;5M") and K.complete("\x1bx") and K.complete("a")


def test_windows_reader_assembles_codes_that_arrive_in_pieces(monkeypatch):
    """The bug behind strange characters on scroll: codes split across reads were typed as text."""
    import time as _time

    class FakeMsvcrt:
        def __init__(self, chars):
            self.chars = list(chars)

        def kbhit(self):
            return bool(self.chars) and self.chars[0] is not None

        def getwch(self):
            return self.chars.pop(0)

        def tick(self):  # a gap: the next piece is late
            if self.chars and self.chars[0] is None:
                self.chars.pop(0)

    late = None  # marks a gap before the next character arrives
    stream = ["\xe0", late, "H", "\x1b", late, "[", late, "A", "\x1b", "[", "<", "6", "5", late, ";", "1", ";", "1", "M",
              "\xe0", "x"]
    m = FakeMsvcrt(stream)
    monkeypatch.setattr(_time, "sleep", lambda s: m.tick())
    r = K._WindowsKeys.__new__(K._WindowsKeys)
    r.m, r.buf, r.old_mode = m, "", None
    got = []
    while m.chars or r.buf:
        k = r.read(1.0)
        if k is not None:
            got.append(k)
    assert got == [K.UP, K.UP, K.WHEEL_DOWN, "à", "x"]


# -------------------------------------------------------------------- editor
def test_editor_editing_and_history():
    e = Editor()
    for k in type_("helo") + [K.LEFT, "l", K.END, "!", K.HOME, ">"]:
        e.handle(k)
    assert (e.text, e.cursor) == (">hello!", 1)
    e.handle(K.CTRL_W)
    assert e.text == "hello!"
    assert e.handle(K.ENTER) == "submit" and e.submit() == "hello!" and e.text == ""
    for k in type_("second"):
        e.handle(k)
    e.submit()
    for k in type_("draft"):
        e.handle(k)
    e.handle(K.UP)
    assert e.text == "second"
    e.handle(K.UP)
    e.handle(K.UP)
    assert e.text == "hello!"
    e.handle(K.DOWN)
    e.handle(K.DOWN)
    assert e.text == "draft"  # what you were typing comes back


def test_editor_multiline():
    e = Editor()
    for k in type_("one\\") + [K.ENTER] + type_("two") + [K.NEWLINE] + type_("three"):
        assert e.handle(k) is None
    assert e.text == "one\ntwo\nthree"
    e.handle(K.UP)  # moves up a line, not through history
    assert e.text[: e.cursor] == "one\ntwo"
    e.handle(K.BACKSPACE)
    e.handle(K.CTRL_U)
    assert e.text == "one\n\nthree"


def test_command_matches():
    assert [c for c, _ in command_matches("/s")] == ["/seed <n|off>", "/settings", "/save [file]"]
    assert command_matches("/temp 1") == [] and command_matches("hello") == []


# ---------------------------------------------------------------- transcript
def test_transcript_lines_carriage_returns_and_clear():
    t = Transcript()
    t.write("a\nb")
    t.write("c\r spin 1\r spin 2\rdone\nx")
    assert t.lines == ["a", "done"] and t.partial == "x"
    t.write("\x1b[2J\x1b[Hfresh\n")
    assert t.lines == ["fresh"] and t.partial == ""


def test_split_visible_keeps_color_across_pieces():
    s = "ab\x1b[1mcdef\x1b[0mgh"
    pieces = split_visible(s, 3)
    assert [visible_len(p) for p in pieces] == [3, 3, 2]
    assert pieces[1].startswith("\x1b[1m")  # bold carries on into the next piece
    assert "".join(re.sub(r"\x1b\[[0-9;]*m", "", p) for p in pieces) == "abcdefgh"


# ------------------------------------------------------------------- screen
def test_full_screen_session(make_model, tmp_path):
    make_model("Vrel", "0.2.0", reply="there was a cat", params=27_795_968)
    keys = type_("Once upon a time") + [K.ENTER]
    screen, out = app(discover([tmp_path / "models"]), keys)
    screen.run()
    raw = out.getvalue()
    assert raw.startswith("\x1b[?1049h") and "\x1b[?1049l" in raw  # alternate screen in, then back out
    assert raw.rstrip().endswith("wrote 1 piece of writing" + "\x1b[0m")

    t = last_frame(raw)
    screen_text = t.text()
    lines = screen_text.split("\n")
    assert "Vrel 0.2.0" in lines[1] or "Vrel 0.2.0" in screen_text
    assert "Once upon a time there was a cat" in screen_text
    assert lines[-4].startswith("╭") and lines[-2].startswith("╰")  # the input box sits at the bottom
    assert lines[-1].startswith(" Vrel 0.2.0 · temp 0.8 · top-k 50 · length 200")


def test_typing_shows_in_the_box_with_the_cursor_after_it(make_model, tmp_path):
    make_model(reply="x")
    seen = {}

    class Peek(FakeKeys):
        def read(self, timeout):
            if not self.seq and "frame" not in seen:
                seen["frame"] = out.getvalue()
            return super().read(timeout)

    out = io.StringIO()
    session = Session(discover([tmp_path / "models"]), out=out, color=True, interactive=False)
    screen = FullScreen(session, Peek(type_("hello")), out=out, size=lambda: (60, 20), fps=10_000)
    screen.run()
    t = Terminal(60, 20)
    t.feed(seen["frame"])
    lines = t.text().split("\n")
    assert lines[-3] == "│ › hello" + " " * 49 + "│"
    assert (t.r, t.c) == (17, 9) and t.cursor_visible  # cursor right after "hello"
    assert "enter to send · ctrl+c to clear" in lines[-1]


def test_ctrl_c_clears_typing_first_then_leaves(make_model, tmp_path):
    make_model(reply="x")
    screen, out = app(discover([tmp_path / "models"]), type_("half a thou") + [K.CTRL_C] + type_("hi") + [K.ENTER])
    screen.run()
    t = last_frame(out.getvalue())
    assert "hi x" in t.text() and "half a thou" not in t.text()


def test_slash_menu_tab_completion_and_commands(make_model, tmp_path):
    make_model(reply="x")
    menu = {}

    class Peek(FakeKeys):
        def read(self, timeout):
            if self.seq and self.seq[0] == K.TAB and "menu" not in menu:
                menu["menu"] = out.getvalue()
            return super().read(timeout)

    out = io.StringIO()
    session = Session(discover([tmp_path / "models"]), out=out, color=True, interactive=False)
    keys = type_("/te") + [K.TAB] + type_("1.2") + [K.ENTER] + type_("/quit") + [K.ENTER]
    FullScreen(session, Peek(keys), out=out, size=lambda: (80, 24), fps=10_000).run()
    t = Terminal(80, 24)
    t.feed(menu["menu"])
    assert "/temp <0-2>  randomness" in t.text()  # the menu shows what matches
    assert session.temp == 1.2  # Tab completed "/te" to "/temp "
    final = last_frame(out.getvalue()).text()
    assert "› /temp 1.2" in final and "Press Ctrl+C to leave Lyss." in final


def test_long_output_scrolls_and_pgup_goes_back(make_model, tmp_path):
    make_model(reply=" ".join(f"w{i}" for i in range(400)))
    screen, out = app(discover([tmp_path / "models"]), type_("go") + [K.ENTER, K.PGUP], cols=50, rows=14)
    screen.run()
    fs = frames(out.getvalue())
    bottom, scrolled = Terminal(50, 14), Terminal(50, 14)
    bottom.feed("\x1b[H" + fs[-3])   # just after writing
    scrolled.feed("\x1b[H" + fs[-2])  # after PgUp
    assert "w199" in bottom.text() and "w199" not in scrolled.text()  # length 200: w0 to w199
    assert "back to the bottom" in scrolled.text()


def test_wheel_scrolls_and_never_claims_to_scroll_past_the_top(make_model, tmp_path):
    make_model(reply=" ".join(f"w{i}" for i in range(400)))
    keys = type_("go") + [K.ENTER, K.WHEEL_UP, K.WHEEL_DOWN] + [K.WHEEL_UP] * 200
    snaps = []

    class Recorder(FakeKeys):
        def read(self, timeout):  # the screen as it stands when each key is about to be read
            snaps.append(out.getvalue())
            return super().read(timeout)

    out = io.StringIO()
    session = Session(discover([tmp_path / "models"]), out=out, color=True, interactive=False)
    FullScreen(session, Recorder(keys), out=out, size=lambda: (50, 14), fps=10_000).run()
    after = {name: snaps[i] for name, i in (("up", 4), ("down", 5), ("top", -1))}  # after keys g,o,Enter,...

    def screen_at(name):
        t = Terminal(50, 14)
        t.feed("\x1b[?25l\x1b[H" + frames(after[name])[-1])
        return t

    up, down, top = screen_at("up"), screen_at("down"), screen_at("top")
    # One notch is 3 lines: the speed line under the story scrolls out of view, then back in.
    assert "200 tokens" not in up.text() and "w199" in up.text() and "back to the bottom" in up.text()
    assert "200 tokens" in down.text() and "back to the bottom" not in down.text()
    assert top.text().startswith("\n lyss")  # stops at the first line


def test_short_writing_cannot_be_scrolled(make_model, tmp_path):
    make_model(reply="short")
    screen, out = app(discover([tmp_path / "models"]), type_("go") + [K.ENTER, K.WHEEL_UP])
    screen.run()
    t = last_frame(out.getvalue())
    assert "back to the bottom" not in t.text()  # nothing to scroll, so the hint does not lie


def test_narrow_terminal_never_overflows(make_model, tmp_path):
    make_model("A-model-with-a-really-long-name", "10.20.30", reply="word " * 50, params=123456789)
    screen, out = app(discover([tmp_path / "models"]), type_("x" * 70) + [K.ENTER], cols=30, rows=12)
    screen.run()
    t = Terminal(30, 12)
    for f in frames(out.getvalue()):
        t.feed("\x1b[H" + f)  # Terminal asserts no row is ever written past column 30


# -------------------------------------------------------------------- picker
def three_models(make_model):
    make_model("Vrel", "0.1.0", package="pkg", reply="from one", params=13_891_584, val_loss=3.637)
    make_model("Vrel", "0.2.0", package="pkg", reply="from two", params=27_795_968, val_loss=1.278,
               trained_on="short stories")
    make_model("Chatty", "1.0.0", package="pkg", kind="chat")  # Lyss cannot run this kind yet


def test_picker_keys_skip_what_cannot_run():
    from lyss.models import ModelInfo
    from lyss.screen import Picker

    a, chat, b = (ModelInfo(None, {"name": n, "version": "1", "kind": k, "entry": "x:y"})
                  for n, k in (("A", "text-generator"), ("Chat", "chat"), ("B", "text-generator")))
    p = Picker([a, chat, b], start=a)
    assert p.handle(K.DOWN) is None and p.selected is b  # the chat model is passed over
    assert p.handle(K.DOWN) is None and p.selected is b  # stops at the end
    p.handle(K.UP)
    assert p.selected is a
    assert p.handle(K.ENTER) == "pick"
    assert p.handle(K.ESC) == "cancel" and p.handle(K.CTRL_C) == "cancel"
    assert p.handle("3") == "pick" and p.selected is b  # a list number picks straight away
    assert p.handle("2") is None and p.selected is b  # but not one that cannot run


def test_picker_opens_at_start_and_loads_the_choice(make_model, tmp_path):
    three_models(make_model)
    models = discover([tmp_path / "models"])
    assert [m.label for m in models] == ["Chatty 1.0.0", "Vrel 0.1.0", "Vrel 0.2.0"]
    seen = {}

    class Peek(FakeKeys):
        def read(self, timeout):
            seen.setdefault("picker", out.getvalue())
            return super().read(timeout)

    out = io.StringIO()
    session = Session(models, out=out, color=True, interactive=False)
    keys = ["2"] + type_("hi") + [K.ENTER]
    FullScreen(session, Peek(keys), out=out, size=lambda: (80, 24), fps=10_000).run()
    t = Terminal(80, 24)
    t.feed(seen["picker"])
    text = t.text()
    assert "Pick a model" in text
    assert "Vrel 0.1.0" in text and "Vrel 0.2.0" in text and "13.9M params" in text and "perplexity 3.6" in text
    assert "trained on short stories" in text
    assert "chat model, not supported yet" in text
    assert "enter to load" in text.split("\n")[-1]
    assert session.info.label == "Vrel 0.1.0"  # pressed 2: the second in the list
    assert "hi from one" in last_frame(out.getvalue()).text()


def test_model_command_opens_the_picker_and_esc_keeps_the_model(make_model, tmp_path):
    three_models(make_model)
    keys = (type_("/model") + [K.ENTER, K.ESC] + type_("a") + [K.ENTER]
            + type_("/model") + [K.ENTER, K.DOWN, K.ENTER] + type_("b") + [K.ENTER])
    screen, out = app(discover([tmp_path / "models"]), keys)
    screen.run("Vrel 0.1.0")  # a model asked for by name skips the picker at the start
    assert [(label, text) for label, _, text in screen.session.history] == [
        ("Vrel 0.1.0", " from one"),  # Esc closed the picker and kept 0.1.0
        ("Vrel 0.2.0", " from two"),  # Down, Enter picked the next one
    ]


def test_one_model_needs_no_picker(make_model, tmp_path):
    make_model("Solo", "1.0.0", reply="x")
    screen, out = app(discover([tmp_path / "models"]), type_("go") + [K.ENTER])
    screen.run()
    assert "Pick a model" not in out.getvalue() and "go x" in last_frame(out.getvalue()).text()


def test_picker_fits_a_narrow_terminal(make_model, tmp_path):
    three_models(make_model)
    make_model("A-model-with-a-really-long-name", "10.20.30", params=123456789, trained_on="a very long story " * 5)
    screen, out = app(discover([tmp_path / "models"]), [K.DOWN, K.UP, K.ENTER], cols=30, rows=10)
    screen.run()
    t = Terminal(30, 10)
    for f in frames(out.getvalue()):
        t.feed("\x1b[H" + f)  # Terminal asserts no row is ever written past column 30
