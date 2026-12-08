# Sample Handler (2G SMC25 track) reverse-engineering report

## Result

The command enum in `2G Sample Handler Driver.vi` identifies the controller
operations. The Anaheim SMC25 reference and the
[2026-12-08 read-only capture](sample_handler/SMC25_PROBE_2026-12-08.md)
resolve the wire formats and numeric ranges used for commissioning.

## SMC25 command dictionary

COM4 uses 1200 baud, 8 data bits, no parity, and one stop bit. TX is ASCII
`<command>\r`. RX lines end in `\r\n`, including the `%` reply. `?\r`
returns two lines (`35\r\n106\r\n`). Driver.vi accepts first-line IDs 25,
35 and 36, and uses error 6511 for an ID mismatch.

Numeric setters use plain decimal, without zero padding.

| Frame | Meaning |
|---|---|
| `A<n>`, `D<n>` | Acceleration and deceleration, 0–127. Higher values give slower ramps. |
| `B<n>`, `M<n>` | Base rate 50–5000 and maximum speed 50–12000 pulses/s. |
| `N<n>`, `P<n>` | Relative distance and absolute target, 0–16777215. Use multiples of 10 for `N` on 2G handlers to avoid creep. |
| `J<n>`, `CH<n>` | Slow jog speed 0–255 and hold setting 0–127. |
| `+`, `-` | Direction, sent as its own frame. |
| `G`, `GF` | Start the programmed move. `GF` inhibits status until motion stops. |
| `H0`, `H1` | Start seeking home immediately in the last direction and zero the position counter at home. |
| `S` | Slew after a separate direction frame, until a hard limit or stop. |
| `Q`, `.` | Ramped stop and immediate abort, respectively. |
| `VP`, `VG`, `VN` | Position, remaining steps and programmed relative distance. `VG` reads remaining steps. Bare `G` starts motion. |
| `VI`, `VO`, `VA`, `VD`, `VB`, `VM` | Read inputs, outputs, acceleration, deceleration, base and maximum speed. |
| `@`, `Z<n>`, `CX`, `W` | Address select, destructive counter write, crystal setting and wait. Only the Motor test page's Advanced tab sends these, each after operator confirmation. |

The LabVIEW enum also lists pin configuration forms. Only the `VI` and
`VO` reads are verified. The unit answers without address selection.

Position.vi decodes a 24-bit signed counter. The capture includes
`VP\r` → `16777215\r\n`, which represents −1 step.

| Poll code | Meaning |
|---|---|
| `0` | Normal |
| `1`–`4` | Illegal command, out of range, invalid while moving, program only. LabVIEW maps these to 6501–6504. |
| `5`, `6` | End of move, end of wait |
| `7`, `8` | Hard limit stop, end of program |
| `G` | Still indexing |

Each `%` read consumes the pending message. Poll.vi reports Move Complete,
Limit Switch Encountered and Motion In Progress.

Units enum: `SI` / `CGS`. Direction enum: `CW` / `CCW`.

## Motion state machines

`2G Sample Handler Go To.vi` / `Go To Home.vi` / `Find Home.vi` / `Move to
Load.vi` share the recovered state enums:

- Position references: `#1`, `#2`, `#3`, `Load`, `Home Switch`,
  `Limit Switch`, `Absolute`, `Home & Tray Reference` variants
  (`Left-Hand Home & Left-Hand Tray Reference`, `Left-Hand Home & Right-Hand
  Tray Reference`, `Right-Hand Home & Left-Hand Tray Reference`,
  `Right-Hand Home & Right-Hand Tray Reference`), home switch sides
  (`Left-hand Home Switch`, `Right-hand Home Switch`), limit switch sides,
  and direction `negative` / `positive`.
- `Find Home` outcomes: `Both Switches Open`, `Far Limit Switch Found`,
  `Find Home In Opposite Direction`, `Finished`.
- `Move to Load` steps: `Move`, `Move Done?`, `Poll`, `Finished`,
  `Handle Errors`.
- `Check Load` compares the measured position: `Compare Furnace Load
  Postion`, `Compare Tray Load Postion` (legacy spellings).
- `Set ADV.vi` performs the acceleration/deceleration/velocity setup with
  `Absolute` / `Relative` modes and `SI`/`CGS` units; its diagram strings
  include `A`, `B`, `D`, `M`, `N`, `P` and `+,`/`-,` separators.
- `Set ADV.vi` defaults to acceleration and deceleration 50 and velocity
  12000. `Find Home Switch.vi` uses A10/D10 and velocity 1000 followed by H1.
  `Go To Home.vi` uses velocity 5000. The commissioning profile is capped
  separately. LabVIEW homing and switch-search routines send `.` on user stop.
- `Scale.vi` (global) converts between steps and centimeters.

The switch routines use 6506/6507 for the wrong switch, 6508 when both
switches are open, 6509 when motion stops without finding a switch, and
6512 for a limit before the end of a move. Serial timeout is 9001.

## Uncertainties

- The live `VI` value was 252 (`11111100`). The installed pin mapping,
  switch polarity and home direction require supervised verification.
- Position scaling constants (steps per cm) are in `Scale.vi`, whose panel
  default is `1.00` only.

## Evidence

- `reconstructions/sample_handler/` — XML string tables and diagram OCR.
- `Labview_source/Sample Handler/` — original VIs.
- [Anaheim command reference reproduced in the 2G800 protocol document](https://www.cs.helsinki.fi/group/squid/docs/Automated%20Sample%20Handler%20System%20-%20Protocol.txt)

## Python implementation

- Exact builders: `long_core_gui/infrastructure/protocols.py`
  (`SampleHandlerCommands`)
- Commissioning worker and simulator are exercised by `tests/test_track.py`.
