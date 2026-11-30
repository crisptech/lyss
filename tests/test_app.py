import io

from lyss.app import Session
from lyss.models import discover


def run(models, lines, **kw):
    out = io.StringIO()
    feed = iter(lines)

    def read(prompt):
        try:
            return next(feed)
        except StopIteration:
            raise EOFError

    s = Session(models, out=out, read=read, color=False, width=60, interactive=False, **kw)
    s.run()
    return s, out.getvalue()


def test_prompt_streams_model_text_and_status(make_model, tmp_path):
    make_model("Vrel", "0.1.0", reply="and the night was long", params=13891584)
    s, out = run(discover([tmp_path / "models"]), ["It was dark"])
    assert "╭─ Vrel 0.1.0" in out and "13.9M params" in out
    assert "   It was dark and the night was long" in out
    assert "5 tokens" in out and "tok/s" in out
    assert out.rstrip().endswith("Bye.")


def test_settings_commands(make_model, tmp_path):
    make_model(reply="a b c d e f")
    s, out = run(discover([tmp_path / "models"]),
                 ["/temp 3", "/temp 0.5", "/topk 0", "/length 2", "/seed 7", "/settings", "go"])
    assert "Temperature must be from 0 to 2" in out
    assert (s.temp, s.top_k, s.length, s.seed) == (0.5, 0, 2, 7)
    assert "temp 0.5 · top-k off · length 2 · seed 7" in out
    assert "go a b\n" in out  # length 2 respected


def test_again_more_and_history(make_model, tmp_path):
    make_model(reply="x y")
    s, out = run(discover([tmp_path / "models"]), ["/again", "start", "/again", "/more"])
    assert "Nothing written yet" in out
    assert out.count("start x y") == 2
    assert "... x y" in out
    assert s.history[-1][2] == " x y x y"  # /more appended to the last piece


def test_switch_models(make_model, tmp_path):
    make_model("Alpha", "1.0.0", package="pkg", reply="from alpha")
    make_model("Beta", "1.0.0", package="pkg", reply="from beta")
    models = discover([tmp_path / "models"])
    s, out = run(models, ["/models", "/model beta", "hi", "/model 1", "hi", "/model zzz"])
    assert "hi from beta" in out and "hi from alpha" in out
    assert "No model matches 'zzz'" in out


def test_unknown_command_suggests(make_model, tmp_path):
    make_model()
    _, out = run(discover([tmp_path / "models"]), ["/tmp 1", "/help"])
    assert "Unknown command /tmp. Did you mean /temp?" in out
    assert "/save [file]" in out


def test_ctrl_c_stops_writing_but_keeps_session(make_model, tmp_path):
    make_model(reply="one two INTERRUPT four")
    s, out = run(discover([tmp_path / "models"]), ["go", "/settings"])
    assert "go one two" in out and "four" not in out
    assert "stopped" in out
    assert "temp 0.8" in out  # still running after the stop


def test_save_writes_markdown_and_refuses_overwrite(make_model, tmp_path):
    make_model(reply="the end")
    dest = tmp_path / "session.md"
    _, out = run(discover([tmp_path / "models"]), ["/save " + str(dest), "begin", f"/save {dest}", f"/save {dest}"])
    assert "Nothing to save yet" in out
    text = dest.read_text(encoding="utf-8")
    assert "## Fake 1.0.0" in text and "**begin** the end" in text
    assert "already exists" in out


def test_no_models(tmp_path):
    _, out = run([], ["hello", "/models"])
    assert "No model loaded" in out
    assert "No models found" in out


def test_broken_model_reports_error(make_model, tmp_path):
    folder = make_model()
    (folder / "fakemodel" / "engine.py").write_text("raise RuntimeError('boom')")
    _, out = run(discover([tmp_path / "models"]), ["hello"])
    assert "Could not load Fake 1.0.0: boom" in out
    assert "No model loaded" in out


def test_model_card_breaks_between_facts_when_narrow(make_model, tmp_path):
    make_model("Vrel", "0.1.0", params=13891584, context=256, val_loss=3.6365)
    out = io.StringIO()
    s = Session(discover([tmp_path / "models"]), out=out, read=lambda p: (_ for _ in ()).throw(EOFError),
                color=False, width=44, interactive=False)
    s.run()
    card = [l for l in out.getvalue().split("\n") if l.startswith("│")]
    assert any("perplexity 38.0" in l for l in card)  # never "perplexity" / "38.0" on two lines
    assert all(len(l) == 44 for l in card)


def test_ctrl_c_at_the_prompt_is_the_way_out(make_model, tmp_path):
    make_model(reply="still here")
    out = io.StringIO()
    feed = iter(["/quit", "/exit", "hello"])

    def read(prompt):
        try:
            return next(feed)
        except StopIteration:
            raise KeyboardInterrupt  # the user presses Ctrl+C at the prompt

    Session(discover([tmp_path / "models"]), out=out, read=read, color=False, width=60, interactive=False).run()
    text = out.getvalue()
    assert text.count("Press Ctrl+C to leave Lyss.") == 2  # quit words do not end the session
    assert "hello still here" in text  # still running after them
    assert text.rstrip().endswith("Bye.") and "Unknown command" not in text


def test_missing_package_says_how_to_fix_it(make_model, tmp_path):
    folder = make_model(reply="x")
    engine = folder / "fakemodel" / "engine.py"
    engine.write_text("import notarealpackage_xyz\n" + engine.read_text())
    s, out = run(discover([tmp_path / "models"]), [])
    assert "needs the Python package 'notarealpackage_xyz'" in out
    assert "pip install notarealpackage_xyz" in out


def test_empty_state_names_the_models_folder(tmp_path):
    s, out = run([], [], home=tmp_path / "home-models")
    assert "home-models" in out.replace("\n", "").replace("│", "").replace(" ", "")
