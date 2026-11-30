# Changelog

## Unreleased

## 0.2.0 - 2026-11-30

- Model picker: when Lyss finds more than one model it opens on a list of all of them, with each model's parameters, perplexity, size on disk and training data. Up/Down and Enter (or the model's number) load one; Esc starts with the newest. `/model` with nothing after it opens the picker again; `/model NAME` still switches straight away, and `-m NAME` skips the picker at the start.
- Models Lyss cannot run yet are listed in the picker but cannot be picked.
- Tested with Vrel 0.1.0, Vrel 0.2.0 and Vrel Mini 0.3.0 side by side; 56 tests (50 before).

## 0.1.0 - 2026-11-29

First release. Runs Vrel 0.2.0 at about 100 tokens/s with a 1.9 to 2.6 s model load; 50 tests.

- Lyss, a terminal studio for running our own models. Type `lyss` and it opens full screen: the writing scrolls above, an input box stays pinned at the bottom with a status line under it, and your terminal is put back exactly as it was when you leave.
- A line editor of our own: history with Up/Down, multi-line prompts (`\` then Enter, or Ctrl+J), word and line delete, a command menu that opens when you type `/` with Tab to complete, and the mouse wheel or PgUp/PgDn to scroll back (hold Shift to select text with the mouse).
- A model card with the model's stats, your prompt in bold and the model's writing streaming in color, word-wrapped to your terminal, with a status bar showing settings and speed.
- `--plain` keeps the line-by-line mode in the normal scrollback.
- Finds any model folder with a `model.json` (the shared model contract) in its `models` folder, in `LYSS_MODELS`, or in `--models PATH`, and switches between them with `/model`.
- Slash commands: `/models`, `/model`, `/info`, `/temp`, `/topk`, `/length`, `/seed`, `/settings`, `/again`, `/more`, `/save`, `/clear`, `/help`.
- Ctrl+C stops the model mid-sentence and keeps what it wrote; with text typed it clears the box; at an empty prompt it leaves. Ctrl+C works even when Lyss is started by a program that switched it off. Typing /quit or /exit reminds you of that instead of leaving.
- `-p "prompt"` writes once and exits; `--list` shows the models Lyss can find; `--color` and `NO_COLOR` control colors.
- The model card and hints wrap to fit narrow terminals and side panels.
- `pip install .` (or `pipx install .`) adds a `lyss` command: type `lyss` in any terminal to start.
- Installed copies keep models in a per-user folder (`%LOCALAPPDATA%\Lyss\models` on Windows), created on first run.
- A model that needs a missing Python package names it and gives the `pip install` line to fix it.
- No dependencies beyond Python: the terminal drawing is our own.
