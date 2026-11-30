"""Command line: lyss (or python -m lyss)"""

import argparse
import os
import sys
from pathlib import Path

from . import __version__
from .app import Session
from .models import discover
from .term import Style, enable_vt, setup_stdout, want_color

ROOT = Path(__file__).resolve().parent.parent


def user_models_dir():
    """Where an installed Lyss keeps models: a per-user folder that survives upgrades."""
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "Lyss"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / "Lyss"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "lyss"
    return base / "models"


def models_dir():
    """The models folder: the repo's own models/ when run from a source checkout, else the per-user one."""
    if (ROOT / "pyproject.toml").is_file() and (ROOT / "models").is_dir():
        return ROOT / "models"
    return user_models_dir()


def search_paths(extra):
    paths = list(extra or [])
    paths += [p for p in os.environ.get("LYSS_MODELS", "").split(os.pathsep) if p]
    home = models_dir()
    try:
        home.mkdir(parents=True, exist_ok=True)  # so people can find it and drop models in
    except OSError:
        pass
    paths.append(home)
    return paths


def main(argv=None):
    setup_stdout()
    ap = argparse.ArgumentParser(prog="lyss", description="Lyss: a terminal studio for running our own models.")
    ap.add_argument("--version", action="version", version=f"lyss {__version__}")
    ap.add_argument("-p", "--prompt", help="write once from this prompt and exit")
    ap.add_argument("-m", "--model", help="model to start with: name, 'name version', or list number")
    ap.add_argument("--models", action="append", metavar="PATH",
                    help=f"extra folder to look for models in (repeatable; also LYSS_MODELS). "
                         f"Lyss always looks in {models_dir()}")
    ap.add_argument("--list", action="store_true", help="list the models Lyss can find and exit")
    ap.add_argument("--temp", type=float, default=0.8, help="randomness, 0 to 2 (default 0.8)")
    ap.add_argument("--top-k", type=int, default=50, help="only pick from the k likeliest pieces, 0 = off")
    ap.add_argument("--length", type=int, default=200, help="pieces to write each time (default 200)")
    ap.add_argument("--seed", type=int, default=None, help="fixed seed for repeatable text")
    ap.add_argument("--device", default=None, help="cpu or cuda (default: the model decides)")
    ap.add_argument("--color", choices=["auto", "always", "never"], default="auto")
    ap.add_argument("--plain", action="store_true",
                    help="line-by-line mode in the normal scrollback instead of the full-screen app")
    a = ap.parse_args(argv)

    color = want_color(a.color, sys.stdout)
    if color and not enable_vt() and a.color == "auto":
        color = False
    models = discover(search_paths(a.models))

    if a.list:
        s = Style(color)
        if not models:
            print("No models found. Put model folders in", models_dir(), "or use --models PATH.")
            return 0
        for i, m in enumerate(models, 1):
            facts = " · ".join(m.stats()) if m.supported else f"{m.kind} model, not supported yet"
            print(f" {s.dim(str(i).rjust(2))}  {m.label}  {s.dim(facts)}")
        return 0

    interactive = sys.stdin.isatty() and sys.stdout.isatty()
    session = Session(models, color=color, interactive=interactive, device=a.device, home=models_dir())
    for name, value, lo, hi in (("temp", a.temp, 0, 2), ("top_k", a.top_k, 0, 100000), ("length", a.length, 1, 4000)):
        if not lo <= value <= hi:
            ap.error(f"--{name.replace('_', '-')} must be from {lo} to {hi}")
        setattr(session, name, value)
    session.seed = a.seed
    if a.prompt is not None:
        return session.once(a.prompt, a.model)
    if interactive and color and not a.plain and os.environ.get("TERM") != "dumb":
        from .keys import reader
        from .screen import FullScreen
        FullScreen(session, reader()).run(a.model)
    else:
        session.run(a.model)
    return 0


def entry():
    """Console entry point. Ctrl+C anywhere (even while a model loads) leaves quietly."""
    try:
        return main()
    except KeyboardInterrupt:
        print()
        return 130


if __name__ == "__main__":
    sys.exit(entry())
