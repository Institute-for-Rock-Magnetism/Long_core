# Long Core digital twin: design (draft for user approval, 2026-12-08)

Evidence: `docs/DIGITAL_TWIN_LABVIEW_EVIDENCE.md`. Approved by the operator 2026-12-08 (simulated runs configurable, default 10x). Branch: `feature/digital-twin`,
worktree `D:\Github\Long_core-twin` (baseline commit = snapshot of main's uncommitted WIP).

## What LabVIEW showed, what the twin adds

| LabVIEW (Long Core Control.vi) | Twin |
|---|---|
| `Track Icon` slide + `SQUID/MS/DG/IRM/ARM Icon` slides, flipped per `Home & Tray Ref` | Scaled track schematic: tray with leader/sample/trailer extents, every `Translation Data` station, home + CW/CCW limit switches, flip per home side |
| `Track Position` (cm), `Direction` (CCW), `Motion Stopped` (engine cluster only) | Position in steps **and** cm, target ghost, remaining steps (VG), direction arrow, measured speed (steps/s, cm/s), homed flag, poll code |
| `SQUID Stat` Stand By/DAQ On, X/Y/Z, `SQUID cm` | Same + per-axis lock (LC/LO), range, filter, slew, flux-jump flag/counter |
| `DG Stat` Stand By/Zero/Tracking/Ramp Up/Ramp Down/Unknown, X/Y/Z coil, AF field | Same, drawn on the AF coil with an envelope showing the ramp phase |
| `ARM Stat` Axial ON/Trans. ON, field; `IRM Stat` Stand-By/Firing/Done, field | Same, on the coil glyphs |
| `Program State` string, queue listbox | Queue line i/N + sample, action i/N (LabVIEW action names), sub-phase, DAQ progress |
| Error clusters; no interlocks | Alarm bar: hard limit, not homed, refresh required, stop write failed, stale data, uncalibrated geometry, run error |
| Nothing on provenance | Every panel tagged SIMULATED / LIVE / NO DATA with age; simulated track is hatched |

## Architecture

1. `long_core_gui/domain/twin.py` (Codex, Qt-free, pure):
   - `TrackGeometry` + `Station` (name, kind, position_cm, calibrated) mirroring LabVIEW `Translation Data`:
     Track Length, Scale (steps/cm), Full Tray Length, Home Offset, Tray Offset, SQUID, MS, Stage #1/#2,
     AF Coil center, Bkgnd #1/#2, Load/Unload, IRM Stage, IRM Coil center, home side
     (`Home & Tray Ref`), sensor/degauss/background/load velocities (cm/s). Every value carries
     `calibrated: bool`; defaults are placeholders with `calibrated=False`.
   - Snapshot dataclasses: `Provenance` (SIMULATED/LIVE/NONE), `TrackSample`, `TrackState`,
     `CoilState` (AF/ARM/IRM; LabVIEW status enums; axis; amplitude + unit), `SquidAxisState`,
     `SquidState`, `QueueProgress`, `Alarm`, `InstrumentState`.
   - Pure helpers: `steps_to_cm`, `cm_to_steps`, `interpolate_track(prev, last, now)` (clamped to target,
     no extrapolation past 1.5 poll intervals, then STALE), `derive_alarms(state, now)`.
2. `long_core_gui/services/twin_feed.py` (Codex): thread-safe `InstrumentStateStore`
   (`publish_*`, `snapshot()`, version counter). It holds no transport and offers no command method.
3. Feeds (Codex), all passive:
   - `TrackController(observer=...)`: called with each `TrackSample` that `read_status`/`_monitor`/
     home/stop already read. **Zero added serial exchanges**; test proves identical TX frames
     with and without the observer.
   - `RunEngine(state_store=...)`: a Qt-free `SimulatedInstrument` turns each action into physical
     sub-phases (LabVIEW names: MOVE TO STAGE 1, DG SET AXIS, DG RAMP UP, DG TRACKING?, pass
     through coil, DG RAMP DOWN, DG ZERO?, SQUID DAQ per position...), moves the simulated tray at
     configured velocities with a time-compression factor, publishes at the SMC25 poll cadence
     (0.25 s sim time) so the view's interpolation path is the same as live.
   - Commissioning probe replies (`ZSSA` -> `F1 R1 SE LC`) publish LIVE SQUID status.
4. View `long_core_gui/ui/twin/` (Gemini): `InstrumentTwinPage` + QPainter `TrackSchematic`,
   SQUID/coil/queue/alarm panels in the existing glass theme. A display-rate QTimer only repaints;
   positions come from `interpolate_track` on real sample timestamps. The view never imports
   serial/transport/TrackController. New nav entry "Twin" (WORKSPACE).
5. Tests (sim only): domain math, interpolation clamp/stale, alarm derivation, store thread safety,
   observer adds no frames, sim run publishes a monotonic move then DG phases, UI renders fixtures,
   static check that `ui/twin` has no command paths. `tools/preview_twin.py` renders fixtures at
   1440x900 and 1080x700 incl. a mid-move frame with the AF coil energized.

## Not in scope (follow-ups)
- `ActionBuilder` is coarser than the LabVIEW Action enum (no Bkgnd #2, stage moves, DG phases).
  The simulator expands phases for display only; real fidelity fix is a separate Codex task.
- Measured station positions/scale: the twin shows UNCAL until commissioning records them.


## Units (operator requirement, 2026-12-08)
All human-facing readouts use physical units: tray position, target, remaining travel and station offsets in cm; speed in cm/s; field in the coil's unit. Raw motor steps/pulses appear only as small secondary text for calibration. While Scale (steps/cm) is a placeholder, cm values are shown as approximate and tagged UNCAL. Geometry and velocities are configured in cm and cm/s; steps are derived.

