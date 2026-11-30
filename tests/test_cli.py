import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parent.parent / "lyss"
APP = None


@pytest.fixture(autouse=True)
def isolated_app(tmp_path_factory):
    """Run a copy of Lyss from a temp folder, laid out like an installed copy (no pyproject.toml),
    so it uses a temp per-user models folder, never the real project's or the real user's."""
    global APP
    APP = tmp_path_factory.mktemp("app")
    shutil.copytree(SRC, APP / "lyss", ignore=shutil.ignore_patterns("__pycache__"))


def lyss(*args, stdin=""):
    home = APP / "userdata"  # never touch the real per-user models folder
    env = {**os.environ, "PYTHONPATH": str(APP), "LYSS_MODELS": "", "PYTHONIOENCODING": "utf-8",
           "LOCALAPPDATA": str(home), "XDG_DATA_HOME": str(home), "HOME": str(home), "USERPROFILE": str(home)}
    env.pop("NO_COLOR", None)
    r = subprocess.run([sys.executable, "-m", "lyss", *args], input=stdin, capture_output=True, text=True,
                       encoding="utf-8", env=env, cwd=APP, timeout=60)
    return r.returncode, r.stdout + r.stderr


def test_list(make_model, tmp_path):
    make_model("Vrel", "0.1.0", params=13891584)
    code, out = lyss("--list", "--models", str(tmp_path / "models"), "--color", "never")
    assert code == 0 and "Vrel 0.1.0" in out and "13.9M params" in out


def test_one_shot_prompt(make_model, tmp_path):
    make_model(reply="was written")
    code, out = lyss("-p", "This", "--models", str(tmp_path / "models"), "--color", "never")
    assert code == 0
    assert "This was written" in out and "\x1b[" not in out


def test_color_always_uses_escape_codes(make_model, tmp_path):
    make_model(reply="was written")
    code, out = lyss("-p", "This", "--models", str(tmp_path / "models"), "--color", "always")
    assert code == 0 and "\x1b[38;2;" in out


def test_piped_session(make_model, tmp_path):
    make_model(reply="piped through")
    code, out = lyss("--models", str(tmp_path / "models"), "--color", "never", stdin="hello\n/quit\n")
    assert code == 0 and "hello piped through" in out and "Bye." in out  # the end of piped input leaves
    assert "Press Ctrl+C to leave Lyss." in out  # /quit itself does not


def test_bad_option_and_missing_model(tmp_path):
    code, out = lyss("--temp", "9", "--models", str(tmp_path))
    assert code != 0 and "--temp must be from 0 to 2" in out
    code, out = lyss("-p", "hi", "--models", str(tmp_path), "--color", "never")
    assert code == 1 and "No model found" in out


def test_version():
    code, out = lyss("--version")
    assert code == 0 and out.startswith("lyss ")


def test_installed_copy_uses_per_user_models_folder(make_model, tmp_path):
    code, out = lyss("--list", "--color", "never")
    home = APP / "userdata"
    assert code == 0 and "No models found" in out
    found = [p for p in home.rglob("models") if p.is_dir()]
    assert found, "the per-user models folder should be created so people can find it"
    make_model("Vrel", "0.2.0", parent=found[0])
    code, out = lyss("--list", "--color", "never")
    assert code == 0 and "Vrel 0.2.0" in out
