# LabVIEW migration record

## Evidence retained

The printed LabVIEW export (`vi_prints/`) was the initial source for the
reverse engineering and is sufficient to reconstruct the application
architecture, operator workflow, data structures, calculations, queue builder,
and semantic action engine. The machine-readable extraction evidence lives
under `reconstructions/` (module reports, per-VI pylabview XML dumps, and OCR
text of every printed diagram). The original VIs, controls, and queue files
under `Labview_source/` are retained as the ground-truth reference; the
printed export itself, generated National Instruments documentation, and all
installers/executables were removed during the repo slim-down. The printed
pages can be re-exported from a LabVIEW installation to regenerate any
missing artifact with `tools/extract_vi.py`.

Primary reports (see `reconstructions/README.md` for the full index):

- `reconstructions/SQUID_REVERSE_ENGINEERING.md`: top-level interface, SQUID
  driver, event loop, and DAQ math.
- `reconstructions/ERROR_CODES_REVERSE_ENGINEERING.md`: state dispatch and the
  complete legacy error catalog.
- `reconstructions/GLOBALS_REVERSE_ENGINEERING.md`: engine, serial, motion,
  and math configuration schema with historical defaults.
- `reconstructions/SERIAL_REVERSE_ENGINEERING.md`: serial layer (VISA,
  dispatch, defaults).
- `reconstructions/MS_REVERSE_ENGINEERING.md`: MS meter (M/Z/C, enums).
- `reconstructions/SAMPLE_HANDLER_REVERSE_ENGINEERING.md`: 2G SMC25 track
  command dictionary.
- `reconstructions/TREATMENT_DRIVERS_REVERSE_ENGINEERING.md`: degauss, ARM,
  IRM, and furnace drivers.
- `reconstructions/QUEUE_REVERSE_ENGINEERING.md`: measurement queue layout and
  sample/metadata handling.

## Recovered behavior

- Event-driven program-state control with initialization, DAQ, utilities,
  queue editing, plots, sample data, files, furnace loading, and shutdown.
- Continuous and discrete measurement modes.
- Never, every-run, and every-queue homing policies.
- Magnetic moment, magnetic susceptibility, and no-measurement queue steps.
- Degauss, ARM, combined degauss/ARM, IRM, furnace, pause, and no-treatment
  recipes, with before/after measurement ordering.
- Semantic actions for movement, background/leader/sample/trailer DAQ,
  treatment, saving, unloading, and completion.
- Intensity, inclination, declination, specimen/geographic rotation, and tilt
  correction calculations.
- Separate TRACK, SQUID, MS, DG, ARM, IRM, and FURNACE serial profiles.
- Atomic primary/backup persistence and structured diagnostic logging.

## Hardware commissioning boundary

The printouts are not all that is needed for live hardware operation. Before a
hardware adapter can be enabled, supply and independently verify:

1. Runtime LabVIEW INI/setup files and actual serial-port assignments.
2. Exact baud/framing/terminator settings for every controller.
3. Complete command-response documentation and representative raw serial logs.
4. Calibrated positions, track scale, velocities, limits, and homing behavior.
5. SQUID response/calibration values and drift/tray correction reference data.
6. Degauss, ARM, IRM, and furnace limits and physical safety interlocks.
7. Known-good input files and expected output files for regression comparison.
8. A supervised commissioning procedure with emergency-stop validation.

Simulation is the only automatic execution mode. The **Commissioning** page
offers read-only probe plans and a supervised **Track motor** panel. Real
serial ports require `LONG_CORE_HARDWARE=1`. Probe captures record transmitted
and received bytes in hex and text.

### Track motor commissioning

Use COM4 at 1200 baud, 8N1, with CR on transmit and CRLF on reply, as recorded
in the [SMC25 probe capture](reconstructions/sample_handler/SMC25_PROBE_2026-12-08.md).
Follow the [operator procedure](docs/MOTOR_COMMISSIONING.md) to check the
identity and status, write and verify the profile, stage and verify `N`,
confirm `G` separately, and then establish home with `H1`.

The service defaults to relative moves of 10–2000 steps in multiples of 10,
acceleration and deceleration settings of at least 20, and maximum speed at
most 2000 pulses/s. The `track_commissioning` configuration can tighten
these limits. The H1 search uses a 1000 pulses/s ceiling, reduced further
if configured, and applies the commissioning ramp limits. The original
`Find Home Switch.vi` used A10/D10 at velocity 1000.

Operator confirmation authorizes exact frames on the open TRACK transport
for up to 120 seconds. Closing the port, STOP (`Q`) and ABORT (`.`) revoke
outstanding authorizations. STOP and ABORT write independently of a
pending poll reply. The worker polls `%`, `VP` and `VG` at 0.25-second
intervals and attempts ABORT on hard limits or failed motion monitoring.
The watchdog uses three times the estimated motion time plus five seconds.
Successful H1 requires poll 5 and VP within one step of zero. Absolute
targets are gated on that home result in the current session. The panel
provides relative staging and H1.

## Rewrite validation (0.3)

The desktop workflow covers queue recipe/metadata editing, action preview,
continuous reading counts, discrete positions/readings, timed pauses,
pause/resume/abort, checkpoints, run history, coordinate transforms, filtered
plots, CSV export, backup recovery, and durable configuration. Regression tests
exercise the worker lifecycle and complete desktop simulation workflow. UI
previews cover every page at two window sizes. Windows packaging uses an ICO;
macOS packaging retains the ICNS.

The eight hardware evidence requirements above still apply to physical
queue execution. Simulation approximates track motion and switch inputs.
Expert raw probes require explicit operator confirmation. Custom probes
targeting TRACK or COM4 accept only the verified read-only frames
`?`, `%`, `VP`, `VG`, `VN`, `VI`, `VO`, `VA`, `VD`, `VB` and `VM`.
