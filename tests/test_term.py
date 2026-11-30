import io
import re

from lyss.term import StreamWriter, Style, box, visible_len

ANSI = re.compile(r"\x1b\[[0-9;]*m")


def stream(chunks, width=30, style=None):
    out = io.StringIO()
    w = StreamWriter(out, width, indent=3)
    for c in chunks:
        w.write(c, style)
    w.finish()
    return out.getvalue()


def test_wraps_within_width_and_never_splits_words():
    text = "the quick brown fox jumps over the lazy dog " * 6
    out = stream([text[i:i + 3] for i in range(0, len(text), 3)])  # arrives in awkward 3-char pieces
    lines = out.rstrip("\n").split("\n")
    assert all(len(l) <= 30 for l in lines)
    assert all(l.startswith("   ") for l in lines)
    assert " ".join(l.strip() for l in lines) == text.strip()


def test_single_newlines_join_paragraphs_stay():
    out = stream(["It was a\nhard-wrapped line.\n\nNew paragraph."], width=80)
    assert out == "   It was a hard-wrapped line.\n\n   New paragraph.\n"


def test_style_change_mid_word_keeps_letters_together():
    s = Style(color=True)
    out = io.StringIO()
    w = StreamWriter(out, 80)
    w.write("The ship", s.bold)
    w.write("s sailed", s.model)
    w.finish()
    assert ANSI.sub("", out.getvalue()) == "   The ships sailed\n"


def test_long_word_does_not_hang_or_vanish():
    out = stream(["x" * 100])
    assert "x" * 100 in out


def test_nothing_written_means_no_output():
    assert stream([]) == ""
    assert stream(["\n\n"]) == ""


def test_style_without_color_is_plain():
    s = Style(color=False)
    assert s.bold("a") == "a" and s.accent("b", bold=True) == "b" and s.model("c") == "c"
    assert "\x1b[" in Style(color=True).model("c")


def test_box_lines_line_up():
    s = Style(color=True)
    lines = box(s, "Vrel 0.1.0", [("13.9M params", s.dim), "plain"], 40).split("\n")
    assert {visible_len(l) for l in lines} == {40}


def test_box_wraps_long_lines_in_a_narrow_terminal():
    s = Style(color=True)
    stats = "13.9M params · 256 token context · perplexity 38.0"
    trained = "trained on public-domain books from Project Gutenberg"
    out = box(s, "A very long model name that will not fit 1.2.3", [stats, (trained, s.dim)], 36)
    lines = out.split("\n")
    assert {visible_len(l) for l in lines} == {36}  # every border lines up
    plain = ANSI.sub("", out)
    assert "perplexity 38.0" in plain and "Gutenberg" in plain  # nothing cut off
    assert len(lines) > 4  # the long lines wrapped


def test_word_split_across_tokens_wraps_as_one_word():
    # The app passes s.model, a bound method, which is a new object on every access.
    # A word that arrives in several tokens ('"' then 'Wow' then '!"') must still wrap as one word.
    s = Style(color=True)
    out = io.StringIO()
    w = StreamWriter(out, 14, indent=3)
    for piece in ["He", " said", ' "', "Wow", '!"', " she", " said."]:
        w.write(piece, s.model)
    w.finish()
    lines = ANSI.sub("", out.getvalue()).splitlines()
    assert lines == ["   He said", '   "Wow!" she', "   said."]
