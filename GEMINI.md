@AGENTS.md

# Gemini: UI developer

You own the PySide6 user interface in `long_core_gui/ui/` (pages, widgets,
theme, assets) and `tools/preview_ui.py`.

- Keep the existing visual system (cream canvas, deep teal navigation, orange
  accents, pill buttons, glass cards) defined in `long_core_gui/ui/theme.py`.
- Do not change protocols, serial transports, the run engine, or calculations;
  those belong to Codex. If the UI needs a new backend capability, describe it
  for Codex instead of implementing it.
- After UI changes, run `python -m pytest tests/test_ui.py` and
  `python tools/preview_ui.py --output .shots` and check the previews.
- Claude Opus audits your changes; address its findings before merging.
