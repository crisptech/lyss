"""Finding and loading models that follow the shared model contract.

A model is a folder with a model.json manifest:

    {"name": "Vrel", "version": "0.1.0", "kind": "text-generator",
     "entry": "vrel.generate:load", ...optional stats...}

plus the Python package named in `entry`. Calling the entry function with the folder
returns an object with:

    generate(prompt, max_tokens, temperature, top_k, seed, on_token, should_stop) -> str
"""

import importlib
import inspect
import json
import math
import sys
from dataclasses import dataclass, field
from pathlib import Path

SUPPORTED_KINDS = {"text-generator"}
_active_folder = None


@dataclass
class ModelInfo:
    path: Path
    manifest: dict = field(default_factory=dict)

    @property
    def name(self):
        return self.manifest.get("name") or self.path.name

    @property
    def version(self):
        return self.manifest.get("version", "")

    @property
    def label(self):
        return f"{self.name} {self.version}".strip()

    @property
    def kind(self):
        return self.manifest.get("kind", "unknown")

    @property
    def supported(self):
        return self.kind in SUPPORTED_KINDS and ":" in self.manifest.get("entry", "")

    def stats(self):
        """Short human-readable facts from the manifest, skipping anything missing."""
        m = self.manifest
        parts = []
        if isinstance(m.get("params"), (int, float)):
            p = m["params"]
            parts.append(f"{p / 1e9:.1f}B params" if p >= 1e9 else f"{p / 1e6:.1f}M params" if p >= 1e6 else f"{p:,} params")
        if isinstance(m.get("context"), int):
            parts.append(f"{m['context']} token context")
        if isinstance(m.get("val_loss"), (int, float)):
            parts.append(f"perplexity {math.exp(m['val_loss']):.1f}")
        return parts

    @property
    def size_mb(self):
        """Size on disk: the weights file the manifest names, or the whole folder if it names none."""
        w = self.manifest.get("weights")
        try:
            if isinstance(w, str) and (self.path / w).is_file():
                return (self.path / w).stat().st_size / 1e6
            return sum(f.stat().st_size for f in self.path.rglob("*") if f.is_file()) / 1e6
        except OSError:
            return None

    def facts(self):
        """What the picker shows on a model's first line: its stats plus its size."""
        parts = self.stats()
        size = self.size_mb
        if size:
            parts.append(f"{size:.0f} MB" if size >= 10 else f"{size:.1f} MB")
        return parts


def _read_manifest(folder):
    try:
        data = json.loads((folder / "model.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def discover(search_paths):
    """Each search path may be a model folder itself, or a folder of model folders."""
    found, seen = [], set()
    for raw in search_paths:
        base = Path(raw).expanduser()
        if not base.is_dir():
            continue
        candidates = [base] if (base / "model.json").exists() else sorted(p for p in base.iterdir() if p.is_dir())
        for folder in candidates:
            key = folder.resolve()
            if key in seen or not (folder / "model.json").exists():
                continue
            manifest = _read_manifest(folder)
            if manifest is None:
                continue
            seen.add(key)
            found.append(ModelInfo(folder, manifest))
    return found


def find(models, query):
    """Match by list number (1-based), exact label, or case-insensitive prefix of name or label."""
    q = query.strip().lower()
    if q.isdigit() and 1 <= int(q) <= len(models):
        return models[int(q) - 1]
    for m in models:
        if m.label.lower() == q:
            return m
    hits = [m for m in models if m.label.lower().startswith(q) or m.name.lower().startswith(q)]
    return hits[-1] if hits else None  # newest version wins when several match


def load(info, device=None):
    """Import the model's own code from its folder and call its entry function.

    Two models may ship packages with the same name (say, two versions of vrel), so any
    previously imported copy of that package is dropped first.
    """
    if not info.supported:
        raise ValueError(f"{info.label} is a '{info.kind}' model, which Lyss cannot run yet")
    global _active_folder
    module_name, func_name = info.manifest["entry"].split(":", 1)
    top = module_name.split(".")[0]
    for key in [k for k in sys.modules if k == top or k.startswith(top + ".")]:
        del sys.modules[key]
    if _active_folder in sys.path:  # the previous model's code is no longer needed
        sys.path.remove(_active_folder)
    folder = str(info.path.resolve())
    sys.path.insert(0, folder)  # stays while this model is in use, for any lazy imports it does
    _active_folder = folder
    module = importlib.import_module(module_name)
    entry = getattr(module, func_name)
    if device and "device" in inspect.signature(entry).parameters:
        return entry(info.path, device=device)
    return entry(info.path)
