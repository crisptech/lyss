import json
import textwrap

import pytest

ENGINE = '''
REPLY = {reply!r}


class Runner:
    def __init__(self, path):
        self.path = path

    def generate(self, prompt, max_tokens=200, temperature=0.8, top_k=50, seed=None,
                 on_token=None, should_stop=None):
        out = []
        for i, word in enumerate(REPLY.split(" ")[:max_tokens]):
            if word == "INTERRUPT":
                raise KeyboardInterrupt
            piece = " " + word
            out.append(piece)
            if on_token:
                on_token(piece)
        return "".join(out)


def load(path):
    return Runner(path)
'''


@pytest.fixture
def make_model(tmp_path):
    """Create a fake model folder that follows the model contract."""

    def _make(name="Fake", version="1.0.0", package="fakemodel", reply="one two three", kind="text-generator",
              parent=None, **extra):
        root = parent or tmp_path / "models"
        folder = root / f"{name.lower()}-{version}"
        (folder / package).mkdir(parents=True)
        (folder / package / "__init__.py").write_text("")
        (folder / package / "engine.py").write_text(textwrap.dedent(ENGINE.format(reply=reply)))
        manifest = {"name": name, "version": version, "kind": kind, "entry": f"{package}.engine:load", **extra}
        (folder / "model.json").write_text(json.dumps(manifest))
        return folder

    return _make
