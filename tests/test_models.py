import pytest

from lyss.models import discover, find, load


def test_discover_folder_of_models_and_single_model(make_model, tmp_path):
    a = make_model("Alpha", "1.0.0")
    make_model("Beta", "0.2.0")
    (tmp_path / "models" / "junk").mkdir()
    bad = tmp_path / "models" / "broken"
    bad.mkdir()
    (bad / "model.json").write_text("{not json")
    found = discover([tmp_path / "models", a, tmp_path / "does-not-exist"])
    assert [m.label for m in found] == ["Alpha 1.0.0", "Beta 0.2.0"]  # a listed twice is found once


def test_find(make_model, tmp_path):
    make_model("Vrel", "0.1.0")
    make_model("Vrel", "0.2.0")
    make_model("Other", "1.0.0")
    models = discover([tmp_path / "models"])
    assert find(models, "2").label == models[1].label
    assert find(models, "vrel 0.1.0").version == "0.1.0"
    assert find(models, "vr").version == "0.2.0"  # newest when several match
    assert find(models, "nope") is None


def test_stats_are_readable(make_model, tmp_path):
    make_model("Vrel", "0.1.0", params=13891584, context=256, val_loss=3.6365)
    m = discover([tmp_path / "models"])[0]
    assert m.stats() == ["13.9M params", "256 token context", "perplexity 38.0"]


def test_two_models_with_the_same_package_name_stay_separate(make_model, tmp_path):
    make_model("Old", "1.0.0", package="vrel", reply="old words")
    make_model("New", "2.0.0", package="vrel", reply="new words")
    models = discover([tmp_path / "models"])
    old, new = find(models, "old"), find(models, "new")
    assert load(new).generate("x") == " new words"
    assert load(old).generate("x") == " old words"
    assert load(new).generate("x") == " new words"


def test_unsupported_kind_is_refused(make_model, tmp_path):
    make_model("Pic", "1.0.0", kind="image-classifier")
    m = discover([tmp_path / "models"])[0]
    assert not m.supported
    with pytest.raises(ValueError, match="cannot run"):
        load(m)


def test_size_on_disk_counts_the_weights_file(make_model, tmp_path):
    folder = make_model("Vrel", "0.3.0", weights="w.pt")
    (folder / "w.pt").write_bytes(b"\0" * 2_500_000)
    m = discover([tmp_path / "models"])[0]
    assert round(m.size_mb, 1) == 2.5
    assert "2.5 MB" in m.facts()  # the picker's facts: the model's stats plus its size
