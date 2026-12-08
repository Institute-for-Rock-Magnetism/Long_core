# Agent roles for Long Core Control

This repository is worked on by three AI agents with fixed, non-overlapping roles.
Every agent reads this file; tool-specific files (`CLAUDE.md`, `GEMINI.md`) only
add to it.

| Role | Agent | Owns | Does not touch |
|------|-------|------|----------------|
| **Developer** | Codex (`codex`) | `long_core_gui/domain`, `long_core_gui/infrastructure`, `long_core_gui/services`, `tests/`, `tools/`, packaging | Visual design in `long_core_gui/ui` beyond wiring signals/slots |
| **UI** | Gemini (`agy` / Antigravity CLI) | `long_core_gui/ui/**` (pages, widgets, theme, assets), `tools/preview_ui.py`, UI tests in `tests/test_ui.py` | Protocols, serial transports, run engine, calculations |
| **Auditor** | Claude Opus (`claude`) | Reviews every change; writes findings, not features | Does not author feature code. May only fix trivial issues it found (typos, a failing assertion) and says so |

## Workflow

1. Codex or Gemini implements a change on a branch and runs `python -m pytest`.
2. Opus audits the diff (correctness, hardware safety, LabVIEW fidelity, tests)
   and reports findings ranked by severity.
3. The authoring agent fixes the findings; Opus re-checks before merge to `main`.

UI work that needs a new backend capability: Gemini writes the request in the PR
description, Codex implements the service/infrastructure side, Gemini wires it.

## Hardware safety rules (all agents)

- The physical instrument is a 2G U-channel long-core magnetometer at the
  Institute for Rock Magnetism. Serial ports reach the SQUID electronics and the
  SMC25 sample-handler motor through a SystemBase multi-port PCIe serial card.
- Never send motion, degauss, ARM, IRM, furnace, or other high-power commands
  from automated code paths or tests. Read-only probes only, unless a human
  operator explicitly confirms a commissioning step.
- Tests must run in simulation; never open a real COM port in `tests/`.
- Changes to command tables, framing, terminators, or calibration values must
  cite their evidence in `reconstructions/` or a recorded probe capture.
- See `LABVIEW_MIGRATION.md` for the commissioning boundary.

## Verified hardware facts (live probes, 2026-12-08)

SystemBase Enhanced Multi-8/PCI card exposes COM3-COM10. Only two ports are in use:

| Port | Device | Settings | Verified exchange |
|------|--------|----------|-------------------|
| COM3 | 2G SQUID electronics | 1200 baud, 8N1 | `\rZSSA\r` -> `F1 R1 SE LC\r` (filter 1 Hz, range x1, fast slew on, loop closed). A bare `ZSSA\r` gets no reply: send a leading `\r` as RAPID does. Read terminator is `\r` alone. |
| COM4 | 2G SMC25 sample-handler motor | 1200 baud, 8N1 | `?\r` -> `35\r\n106\r\n`; `%\r` -> `1\r\n` |

The SMC25 is an Anaheim Automation SMC25 (ID 35, revision 106). Its read-only verify
commands work: `VP` (position, 24-bit two's complement), `VG`, `VN`, `VI`, `VO`, `VA`,
`VD`, `VB`, `VM`. See `reconstructions/sample_handler/SMC25_PROBE_2026-12-08.md`. Never
baud-scan COM4: bytes at the wrong baud arrive as random characters that the
controller can parse as commands.

Never send SQUID commands to COM4: on the SMC25, `Z` sets the position
register and `S` slews. Live X/Y/Z reads (`ALC`, `ALD`, `<axis>SC`, `<axis>SD`,
value = -(data + count)) work on COM3 and take about 2.8 s per 3-axis sample at
1200 baud.

Known gaps in this codebase versus the hardware: default profiles use 9600
baud and `\r\n` read terminators; `squid.parse_status_reply` expects 12
characters but the status text is 11 characters plus `\r`; the probe plan's
`ZSSA` framing lacks the leading `\r`.

## Commands

```powershell
python -m pip install -e ".[dev]"
python -m pytest
python -m long_core_gui              # simulation
$env:LONG_CORE_HARDWARE = "1"; python -m long_core_gui   # unlocks read-only probes
```
