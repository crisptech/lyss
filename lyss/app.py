"""The interactive Lyss session: header card, streaming output, status bar, slash commands."""

import datetime
import difflib
import sys
import textwrap
import time
from pathlib import Path

from . import __version__
from .models import find, load
from .term import Spinner, StreamWriter, Style, box, rule, term_width

COMMANDS = [
    ("/models", "list the models Lyss found"),
    ("/model [name or number]", "pick a model from a list, or switch straight to one"),
    ("/info", "everything the current model says about itself"),
    ("/temp <0-2>", "randomness: low is safe, high is wild"),
    ("/topk <n>", "only pick from the n likeliest next pieces (0 = no limit)"),
    ("/length <n>", "how many pieces to write each time"),
    ("/seed <n|off>", "same seed and prompt give the same text"),
    ("/settings", "show the current settings"),
    ("/again", "write the last prompt again"),
    ("/more", "keep writing from where it stopped"),
    ("/save [file]", "save this session as a Markdown file"),
    ("/clear", "clear the screen"),
]
LEAVE_WORDS = {"quit", "exit", "q", "bye", "leave", "close"}


class Session:
    def __init__(self, models, out=None, read=input, color=True, width=None, interactive=True, device=None,
                 home=None):
        self.models = models
        self.home = home  # the models folder Lyss always looks in
        self.out = out or sys.stdout
        self.read = read
        self.s = Style(color)
        self.color = color
        self.width = width or term_width()
        self.interactive = interactive
        self.device = device
        self.temp, self.top_k, self.length, self.seed = 0.8, 50, 200, None
        self.info = None
        self.runner = None
        self.last_prompt = None
        self.last_text = ""
        self.history = []  # (model label, prompt, text)
        self.choose = None  # the full-screen app sets this to its model picker: choose(models, start) -> model

    # ------------------------------------------------------------------ output
    def p(self, text=""):
        self.out.write(text + "\n")
        self.out.flush()

    def note(self, msg):
        for line in textwrap.wrap(msg, self.width - 1) or [""]:
            self.p(" " + self.s.dim(line))

    def warn(self, msg):
        self.p(" " + self.s.warn("!") + " " + msg)

    def err(self, msg):
        self.p(" " + self.s.error("x") + " " + msg)

    def brand(self):
        self.p()
        self.p(" " + self.s.accent("lyss", bold=True) + "  " + self.s.dim(f"v{__version__} · run our own models"))
        self.p()

    def model_card(self):
        if not self.info:
            where = f"its models folder ({self.home})" if self.home else "its models folder"
            lines = [(f"Lyss looks for model folders (with a model.json) in {where}, "
                      "in LYSS_MODELS, and in any --models path you give it.", self.s.dim)]
            self.p(box(self.s, "No model loaded", lines, self.width))
            return
        # Non-breaking spaces inside each fact, so a narrow box breaks between facts, not inside one.
        stats = " · ".join(fact.replace(" ", " ") for fact in self.info.stats())
        lines = [stats if stats else ("no stats in model.json", self.s.dim)]
        trained = self.info.manifest.get("trained_on")
        if trained:
            lines.append((f"trained on {trained}", self.s.dim))
        self.p(box(self.s, self.info.label, lines, self.width))
        self.note("Type the start of something and press Enter. /help for commands. "
                  "Ctrl+C stops writing, and leaves Lyss when it is waiting for you.")
        self.p()

    def settings_line(self):
        parts = [f"temp {self.temp:g}", f"top-k {self.top_k or 'off'}", f"length {self.length}",
                 f"seed {self.seed if self.seed is not None else 'random'}"]
        return " · ".join(parts)

    # ------------------------------------------------------------------ models
    def use(self, info):
        try:
            with Spinner(self.out, self.s, f"Loading {info.label}", enabled=self.interactive):
                t0 = time.time()
                runner = load(info, device=self.device)
        except Exception as e:
            self.err(f"Could not load {info.label}: {explain(e)}")
            return False
        self.info, self.runner = info, runner
        self.last_prompt, self.last_text = None, ""
        self.model_card()
        if self.interactive:
            self.note(f"loaded in {time.time() - t0:.1f}s")
            self.p()
        return True

    def pick_initial(self, query=None):
        if not self.models:
            return None
        if query:
            return find(self.models, query)
        usable = [m for m in self.models if m.supported] or self.models
        return max(usable, key=lambda m: (m.path / "model.json").stat().st_mtime)

    # -------------------------------------------------------------- generation
    def generate(self, prompt, more=False):
        writer = StreamWriter(self.out, self.width, indent=3)
        pieces = []

        def on_token(piece):
            pieces.append(piece)
            writer.write(piece, self.s.model)

        self.p()
        if more:
            writer.write("... ", self.s.dim)
            full = self.last_prompt + self.last_text
        else:
            writer.write(prompt, self.s.bold)
            full = prompt
        t0 = time.time()
        stopped = False
        try:
            self.runner.generate(full, max_tokens=self.length, temperature=self.temp, top_k=self.top_k,
                                 seed=self.seed, on_token=on_token)
        except KeyboardInterrupt:
            stopped = True
        except Exception as e:
            writer.finish()
            self.err(f"{self.info.label} failed while writing: {e}")
            return
        writer.finish()
        dt = max(time.time() - t0, 1e-6)
        text = "".join(pieces)
        n = len(pieces)
        stats = [f"temp {self.temp:g}", f"top-k {self.top_k or 'off'}"]
        if self.seed is not None:
            stats.append(f"seed {self.seed}")
        stats += [f"{n} tokens", f"{n / dt:.0f} tok/s", f"{dt:.1f}s"]
        tail = "  " + self.s.dim(" · ".join(stats))
        if stopped:
            tail += self.s.dim(" · ") + self.s.warn("stopped")
        self.p()
        self.p(" " + rule(self.s, self.width - 1))
        self.p(tail)
        self.p()
        if more:
            self.last_text += text
            self.history[-1] = (self.history[-1][0], self.history[-1][1], self.last_text)
        else:
            self.last_prompt, self.last_text = prompt, text
            self.history.append((self.info.label, prompt, text))

    # ---------------------------------------------------------------- commands
    def command(self, line):
        """Run a slash command. Returns False when the session should end."""
        name, _, arg = line[1:].strip().partition(" ")
        name, arg = name.lower(), arg.strip()
        handler = getattr(self, f"cmd_{name}", None) if name.isidentifier() else None
        if name in LEAVE_WORDS:
            self.note("Press Ctrl+C to leave Lyss.")
            return True
        aliases = {"h": "help", "?": "help", "m": "model", "k": "topk",
                   "t": "temp", "top-k": "topk", "len": "length", "a": "again"}
        if handler is None and name in aliases:
            handler = getattr(self, f"cmd_{aliases[name]}")
        if handler is None:
            names = [c[1:].split(" ")[0] for c, _ in COMMANDS]
            close = difflib.get_close_matches(name, names, n=1, cutoff=0.6)
            self.err(f"Unknown command /{name}." + (f" Did you mean /{close[0]}?" if close else " Try /help."))
            return True
        return handler(arg) is not False

    def cmd_help(self, arg):
        w = max(len(c) for c, _ in COMMANDS)
        self.p()
        for cmd, desc in COMMANDS:
            self.p("  " + self.s.accent(cmd.ljust(w)) + "  " + self.s.dim(desc))
        self.p()
        self.note("Anything that does not start with / is a prompt for the model to continue. "
                  "Ctrl+C stops writing; at the prompt it leaves Lyss.")
        self.p()

    def cmd_models(self, arg):
        if not self.models:
            self.warn("No models found.")
            return
        self.p()
        w = max(len(m.label) for m in self.models)
        for i, m in enumerate(self.models, 1):
            mark = self.s.accent("●") if m is self.info else self.s.dim("○")
            facts = " · ".join(m.stats()) if m.supported else f"{m.kind} model, not supported yet"
            self.p(f"  {mark} {self.s.dim(str(i).rjust(2))}  {m.label.ljust(w)}  {self.s.dim(facts)}")
        self.p()

    def cmd_model(self, arg):
        if not arg and not self.choose:
            return self.cmd_models(arg)
        info = find(self.models, arg) if arg else self.choose(self.models, self.info)
        if info is None and not arg:
            return  # the picker was closed without choosing
        if info is None:
            self.err(f"No model matches '{arg}'. /models lists them.")
        elif info is self.info:
            self.note(f"{info.label} is already loaded.")
        else:
            self.use(info)

    def cmd_info(self, arg):
        if not self.info:
            self.warn("No model loaded.")
            return
        lines = [f"{k}: {v}" for k, v in self.info.manifest.items()]
        lines.append(f"folder: {self.info.path.name}")
        self.p(box(self.s, self.info.label, lines, self.width))

    def _number(self, arg, kind, lo, hi, label):
        try:
            v = kind(arg)
        except ValueError:
            self.err(f"{label} must be a number from {lo} to {hi}.")
            return None
        if not lo <= v <= hi:
            self.err(f"{label} must be from {lo} to {hi}.")
            return None
        return v

    def cmd_temp(self, arg):
        v = self._number(arg, float, 0, 2, "Temperature")
        if v is not None:
            self.temp = v
            self.note(f"temperature {v:g}" + (" (always the likeliest word)" if v == 0 else ""))

    def cmd_topk(self, arg):
        v = self._number(arg, int, 0, 100000, "Top-k")
        if v is not None:
            self.top_k = v
            self.note(f"top-k {v or 'off'}")

    def cmd_length(self, arg):
        v = self._number(arg, int, 1, 4000, "Length")
        if v is not None:
            self.length = v
            self.note(f"length {v} tokens")

    def cmd_seed(self, arg):
        if arg.lower() in ("off", "none", "random", ""):
            self.seed = None
            self.note("seed random: every run is different")
            return
        v = self._number(arg, int, 0, 2**31 - 1, "Seed")
        if v is not None:
            self.seed = v
            self.note(f"seed {v}: the same prompt now gives the same text")

    def cmd_settings(self, arg):
        self.note(self.settings_line())

    def cmd_again(self, arg):
        if self._ready_for_rerun():
            self.generate(self.last_prompt)

    def cmd_more(self, arg):
        if self._ready_for_rerun():
            self.generate(None, more=True)

    def _ready_for_rerun(self):
        if not self.runner:
            self.warn("No model loaded.")
            return False
        if self.last_prompt is None:
            self.warn("Nothing written yet. Type a prompt first.")
            return False
        return True

    def cmd_save(self, arg):
        if not self.history:
            self.warn("Nothing to save yet.")
            return
        path = Path(arg) if arg else Path.cwd() / f"lyss-{datetime.datetime.now():%Y%m%d-%H%M%S}.md"
        if path.exists():
            self.err(f"{path} already exists. Give another name: /save <file>")
            return
        body = [f"# Lyss session, {datetime.datetime.now():%Y-%m-%d %H:%M}", ""]
        for label, prompt, text in self.history:
            body += [f"## {label}", "", f"**{prompt}**{text}", ""]
        try:
            path.write_text("\n".join(body), encoding="utf-8")
        except OSError as e:
            self.err(f"Could not save: {e}")
            return
        self.note(f"saved {len(self.history)} pieces of writing to {path}")

    def cmd_clear(self, arg):
        if self.color:
            self.out.write("\x1b[2J\x1b[H")
        self.brand()
        self.model_card()

    def bye(self):
        self.note("Bye.")

    # ------------------------------------------------------------------- loop
    def run(self, initial=None):
        self.brand()
        first = self.pick_initial(initial)
        if initial and first is None:
            self.err(f"No model matches '{initial}'.")
        elif not initial and self.choose and sum(m.supported for m in self.models) > 1:
            first = self.choose(self.models, first) or first  # closing the picker keeps the newest model
        if first is None or not self.use(first):
            self.model_card()
        prompt = " " + self.s.accent("›", bold=True) + " "
        while True:
            try:
                line = self.read(prompt)
            except (EOFError, KeyboardInterrupt):  # Ctrl+C at the prompt, or the end of piped input
                self.p()
                self.bye()
                return
            line = line.strip()
            if not line:
                continue
            if line.startswith("/"):
                if not self.command(line):
                    return
                continue
            if not self.runner:
                self.warn("No model loaded. /models lists what Lyss found.")
                continue
            self.generate(line)

    def once(self, prompt, initial=None):
        """Non-interactive: load, write one continuation, exit. Returns an exit code."""
        info = self.pick_initial(initial)
        if info is None:
            self.err("No model found." if not initial else f"No model matches '{initial}'.")
            return 1
        try:
            self.runner, self.info = load(info, device=self.device), info
        except Exception as e:
            self.err(f"Could not load {info.label}: {explain(e)}")
            return 1
        self.generate(prompt)
        return 0


def explain(e):
    """Turn a load error into something a person can act on."""
    if isinstance(e, ModuleNotFoundError) and e.name:
        pkg = e.name.split(".")[0]
        return f"it needs the Python package '{pkg}', which is not installed. Install it with: pip install {pkg}"
    return str(e)
