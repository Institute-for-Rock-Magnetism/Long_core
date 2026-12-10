# Long-core site setup values: surviving evidence

Read-only research, 2026-12-09. No COM port was opened and no instrument command
was sent. The IRM database was read with SELECT only. Goal: find the real values
that the LabVIEW Set Up wizard saved in `LONG CORE SETUP\LONG CORE.SET UP`, so the
new app can match the old setup one to one.

## Bottom line

- No copy of `LONG CORE.SET UP` survives on this PC. Every file with that name is
  a 2- or 3-byte pytest fixture.
- The IRM database holds the best evidence. It stores **real LabVIEW output** from
  the long-core magnetometer (instrument code 27, 2009-2025), including five raw
  LabVIEW `.DAT` run files.
  - Every discrete-tray measurement since 2009 sits at **5, 25, 45, ..., 145 cm**.
    So Center Offset = 5 cm, Center Separation = 20 cm, 8 holders.
  - The raw files carry the SQUID configuration and the run parameters of 2009.
- The VIs' saved defaults hold two sets of site constants: the SQUID calibrations
  (already known) and the **AF coil calibration constants**.
- The SMC25 registers read on 2026-12-08 still hold LabVIEW's last motion profile:
  A 50, D 50, B 1000, M 5235, last index distance 167316 steps.
- Track length, scale, offsets, switch types, station positions and velocities
  were not found in any source. They need measurement, or the old PC's setup file.
- The old LabVIEW PC was `\\Porkbuns` (data under `\\Porkbuns\C\LONG CORE DATA\`,
  from `irm_2g_scans.filename`). `LongCore.aliases` names `192.168.0.101`. If that
  PC or its disk still exists, look for `LONG CORE SETUP\LONG CORE.SET UP` next to
  the LabVIEW program there.

## Values

Confidence: **confirmed** = read directly from a real file or record;
**inferred** = derived from real records by a stated argument; **default** = a
value saved in the VIs (it may or may not be the site value); **not found**.

### Sample handler geometry (Translation Data)

| Field | Value | Units | Source | Confidence |
|---|---|---|---|---|
| Center Offset | **5.0** | cm from tray reference | IRM DB `irm_remanence_measurements`, `Instrument_code=27`. All discrete rows use only the positions 5, 25, 45, 65, 85, 105, 125, 145. 5,782 rows have these positions and `N_measurements` set (2009-07-21 to 2025-01-27). Example run 2023-12-12 10:45:36-10:47:28: holders 1-8 at 5...145. | inferred (strong): position of holder 1 = Center Offset |
| Center Separation | **20.0** | cm | same: the step between consecutive holders is always 20.0 | inferred (strong) |
| Max # of Discrete Samples | **8** | holders | same: there are never more than 8 distinct positions per tray run. Matches the diagram constant 8 in `Scan/Discrete Sample Selection.vi` (`DISCRETE_HOLDER_GEOMETRY.md`) | inferred (strong) |
| Full Tray Length | about **150** (not stored) | cm | 8 holders at 5...145 cm sit symmetrically on a 150 cm tray (5 cm from each end). Continuous scans reach sample position 150-160 cm (2019: -10...160 cm). | inferred (weak) |
| Track Length (between limit switches) | not found | cm | — | not found |
| Scale | not found. Constraint: Scale x (velocity of LabVIEW's last move) = 5235 pulses/s (see SMC25 below). If that move was the Load/Unload move at an integer cm/s: 5 cm/s gives 1047 steps/cm, 15 cm/s gives 349 steps/cm (5235 = 3 x 5 x 349) | steps/cm | `SMC25_PROBE_2026-12-08.md` (`VM` 5235) | not found (constraint only) |
| Home Offset | not found (help text: 2 cm if the limit switch is the home switch) | cm | `Set Up Sample Handler Configuration.vi` help | not found |
| Tray Offset | not found | cm | — | not found |
| Home Switch Type, Home & Tray Ref | not found. The VI defaults are enum 0, which is not a site value | enum | `Global/Sample Handler Globals.vi` DFDS all zero | not found |
| SQUID Pos, MS Pos, Bkgnd #1, Stage #1, Stage #2 / AF Coil Pos, Load/Unload, Bkgnd #2, IRM Stage, IRM Coil Pos | not found. LabVIEW stores each as IN/cm/steps (Track Utilities) | cm | Translation Data DFDS all 0 | not found |
| Distance of LabVIEW's last move | **167316** steps (`VN`). If the last run ended normally with the move to Load/Unload at about 0, this is the Bkgnd #2 (or last station) position in steps. Position after it: `VP` = -1 step | steps | `SMC25_PROBE_2026-12-08.md` | confirmed (register value); meaning inferred |
| Sensor / Degauss / Background / Load-Unload Velocity | not found. Panel defaults are 1 cm/s with limits 1-30 cm/s. Weak timing estimate: in 2011 a 20 cm holder-to-holder step with 1 reading took 7 s, against about 4.2 s for a 1 cm continuous step. That puts the effective sensor speed at about 7 cm/s or more (acceleration included) | cm/s | `Set Up Sample Handler Positions.vi` DFDS (TypeIDs 102/105/108/111 = 1, ranges [1, 30]); DB row timestamps | not found (default limits confirmed) |

### Measurement parameters (as LabVIEW actually ran them)

| Field | Value | Units | Source | Confidence |
|---|---|---|---|---|
| Leader / trailer length | 15.0 / 15.0 in all 2009 runs (one 2009 series used 0.0 / 0.0). Later DB scans start at -10, -15 or -20 cm, so leaders of 10, 15 and 20 cm were all used | cm | DB `irm_2g_scans` blobs 47-65 (`Leader length`, `Trailer length` columns); `irm_remanence_measurements` minimum positions per run | confirmed (per-run choices, not fixed site constants) |
| Sample interval | 0.5 (2009 `.DAT`); 0.1, 0.2, 0.5 and 1.0 in later DB runs | cm | same | confirmed (per run) |
| Settling time (Delay after move) | **2.0** in every 2009 run | s | `.DAT` column `Settling time` | confirmed (2009) |
| Drift corrected / Tray corrected | YES / YES | — | `.DAT` | confirmed (2009) |
| Discrete readings per holder (`# DAQs`) | 1 (2009-2017), 5 (2023-2024) | — | DB `N_measurements` | confirmed |
| Core Offset | 0 in every record that has it (18,701 rows) | cm | DB `core_offset[cm]` | confirmed |

### SQUID configuration

| Field | Value | Source | Confidence |
|---|---|---|---|
| Calibration X / Y / Z (current) | 8.21E-5 / 8.34E-5 / 4.32E-5 (the app uses -8.21 / -8.34 / -4.32 with range factor 1E-5) | DFDS of `Controls/SQUID Subsystem.ctl` (cluster TypeID 9) and `Set Up/Set Up SQUID Configuration.vi`; `C:\Users\user\.rapidpy_vrm_config.json`; `docs/TEST_DAY_2026-12-09.md` | default (same as the values in use) |
| Calibration X / Y / Z (2009) | 2.46E-5 / 2.39E-5 / 1.75E-5 | every row of the 2009 `.DAT` files (DB `irm_2g_scans` keys 47, 48, 49, 64, 65) | confirmed for 2009. Superseded: the SQUIDs or electronics probably changed since |
| Response X / Y / Z | 7.44 / 7.18 / 7.77 (2009). VI default is 0 | 2009 `.DAT` | confirmed for 2009 |
| Filter / Range / Slew / Feedback | 1 Hz / 1x / Slow / Close (2009). The live probe on 2026-12-08 reported fast slew on (`SE`) | 2009 `.DAT`; `AGENTS.md` | confirmed for 2009; slew differs today |

### AF degausser

| Field | Value | Source | Confidence |
|---|---|---|---|
| X / Y / Z Coil Calibration | **4.4921348314609997 / 4.714622641509 / 1.5789889415480001** | DFDS of `Set Up/Set Up Degauss Configuration.vi`: panel controls (TypeIDs 71/74/77) and the `Degauss Data` cluster (TypeIDs 17/32) | default, very likely the site values. They equal 1999/445, 1999/424 and 1999/1266, which is the help text's formula "Coil Constant = max thumbwheel value (1999) / (units/Oe)". So the site's units/Oe are 445 (X), 424 (Y), 1266 (Z). The typedef `Degauss Subsystem.ctl` has 1/1/1 |
| Amplitude, Min, Max, Ramp | Degauss Data cluster defaults: Amplitude 10, two I32 fields 2 and 30. The Max-type control's range is 30-1700. Field mapping is not certain | same VI DFDS (TypeIDs 57, 60, 61) | default, mapping unresolved |
| Communication delays | 50 ms and 20 ms (U32), 500 ms wait | same VI DFDS (TypeIDs 80, 83, 96) | default |

### ARM and IRM

No non-zero constants in `Controls/ARM Subsystem.ctl`, `Controls/IRM Subsystem.ctl`,
`ARM/ARM Driver.vi` or the IRM VIs' DFDS. The 2009 data show the ARM used then
("Degauss Z - ARM axial", ARM 1.00 G, AF Z 1000), but these are treatment
settings, not coil constants. **Not found.**

### SMC25 motor profile (registers left by LabVIEW)

| Register | Value | Meaning | Source | Confidence |
|---|---|---|---|---|
| `VA` / `VD` | 50 / 50 | acceleration / deceleration (0-127, higher is slower). Same as the `Set ADV.vi` defaults | `SMC25_PROBE_2026-12-08.md` | confirmed |
| `VB` | 1000 | base rate, pulses/s | same | confirmed |
| `VM` | 5235 | maximum speed of the last move, pulses/s. It is not a LabVIEW constant (those are 1000, 5000, 6000, 12000), so it was computed as velocity (cm/s) x scale | same | confirmed value, inferred origin |
| `VN` | 167316 | last index distance, steps | same | confirmed |

These are valid as "what LabVIEW last used" only if nothing moved the motor
between LabVIEW's last run and the 2026-12-08 probe.

## Sources checked

1. **Setup files.** I walked C:\ and D:\ (excluding Windows system folders) for
   names matching `*set up*`, `*.set`, `*long core*`, `*.que`, `*labview*`, `*2G*`
   and similar.
   - Every `LONG CORE.SET UP` / `long core.set up` is a pytest fixture of 2-3 bytes
     (`raw`, `00 01`) under `%TEMP%\pytest-of-user\...` or the scratchpad. **None is
     real.**
   - The four `.QUE` files in `Labview_source/Top Level/MEAS QUEUE/` are real queue
     files, but they hold no Translation Data (`reconstructions/QUEUE_REVERSE_ENGINEERING.md`).
   - No LabVIEW installation is on this PC and no LabVIEW data folders exist. There
     are no 2G manuals (no PDF/DOC files under `C:\Users` or `D:\`), and the two
     files in `Pictures\Screenshots` show the new app.
2. **Other LabVIEW-era material.**
   - `reconstructions/html_reports/*.txt` list the field names only, with no values.
   - The OCR `front_panel.txt` files of `Track_Utilities` and the Set Up VIs show
     labels only.
   - The extracted DFDS of all 257 VIs gave the SQUID and AF constants above and
     zero for every Translation Data field.
   - `D:\LongCore_data` and `vrm_logs/` are 2026 VRM baselines with no positions.
   - `D:\Github\RAPID` (`VB6\settings\Paleomag_v3.INI`, `uchannel.py`) belongs to
     the separate RAPID magnetometer and does not apply.
3. **IRM database** (DSN `irmdb`, dev server `cse-mysql-irmdb-dev-01`, database
   `irm_dbview`, login `IRM`, read-only).
   - `irm_instruments` row 27 is "IRM_U-channel_magnetometer, 2G 755, 3-axis DC-SQUID
     long-core magnetometer".
   - `irm_2g_scans` holds 5 rows with raw LabVIEW `.DAT` blobs (keys 47, 48, 49, 64,
     65; 2009-02/03; from `\\Porkbuns\C\LONG CORE DATA\mike\...` and `...\Ioan\...`).
     They give the 2009 SQUID configuration and run parameters.
   - `irm_remanence_measurements` holds 20,183 rows with `Instrument_code=27`. Their
     `measurement_position[cm]` values give the holder geometry; the timestamps give
     the timing.
   - `irm_dbhelpfiles` holds only deconvolution-software help and no setup values.
     Nothing in the database stores track, scale or station values.
4. **Git history.**
   - `git log --all -S` for "Center Offset", "Center Separation", "Track Length",
     "Tray Offset", "Home Offset", "SQUID Pos" and "steps/cm" finds only the
     evidence docs and the original VI import (`f6366cc`).
   - No branch records a measured value. The app defaults (`twin.py`:
     `track_length_cm` 170, `steps_per_cm` 1000, `holder_offset_cm` 5.0,
     `holder_spacing_cm` 10.0) are placeholders. **`holder_spacing_cm` 10.0
     disagrees with the 20.0 cm found here.**

## How to reproduce the database findings (read-only)

```sql
SELECT `measurement_position[cm]`, COUNT(*) FROM irm_remanence_measurements
 WHERE Instrument_code = 27 AND YEAR(Date) >= 2020 GROUP BY 1 ORDER BY 1;
-- 5, 25, 45, 65, 85, 105, 125, 145 only

SELECT `key`, filename, LENGTH(datafile) FROM irm_2g_scans;   -- raw LabVIEW .DAT files
```

The `.DAT` files are tab-separated with one header row. The columns used were
`Position`, `Meas. type`, `Data type`, `Leader length`, `Trailer length`,
`Settling time`, `X/Y/Z calib`, `X/Y/Z responce` (sic), `X filter`, `X range`,
`X slew` and `X feedback`.

## Still needs a physical measurement (or the old PC's setup file)

- Scale (steps/cm) and the sign of motion. Check it against `VM` 5235 and `VN` 167316.
- Track Length between the limit switches, Home Offset, and Home Switch Type.
- Home & Tray Ref (which end the home switch and the tray reference are on) and Tray Offset.
- Full Tray Length (about 150 cm expected).
- Station positions: SQUID, MS, Bkgnd #1, Stage #1, Stage #2 / AF coil centre,
  Load/Unload, Bkgnd #2, IRM stage / coil.
- Sensor, degauss, background and load velocities (cm/s, 1-30). One of them times
  the scale should give 5235.
- Confirm Center Offset 5 cm / Center Separation 20 cm with a ruler on the discrete
  tray, measured from the tray reference point to the centre of holder 1.
- SQUID response values (0 in the VIs, 7.44/7.18/7.77 in 2009) and whether 1999/445,
  1999/424, 1999/1266 still match the AF coils.
- ARM and IRM coil constants: not recorded anywhere found.

## Tray types

Added 2026-12-09 at the operator's request ("there are several different trays").
Same rules applied: read-only, SELECT only, no COM port.

### What LabVIEW knows about trays

- **LabVIEW stores one tray geometry only.** `Translation Data` holds a single
  `Center Offset`, `Center Separation`, `Max # of Discrete Samples`,
  `Full Tray Length` and `Tray Offset`. There is no tray-type enum and no per-tray
  geometry table. The `Set Up Sample Handler Discrete.vi` help says that on a
  multi-tray (furnace) system every tray must have the same two values.
- **Up to three trays, by number.** `Measurement Data.ctl` holds `Tray #1..#3`
  (selected holder lists) and `Tray #1..#3 Max`.
  - `Scan/Discrete Sample Selection.vi` has `Selection Mode` = `Tray One` /
    `Tray Two` / `Tray Three` and the prompt "Place samples in Tray and then click
    GO". It also has `Datalog File Names #1..#3`.
  - `Scan/Truncate Tray Array.vi` fails with "A GAP was found in the sample list
    for the tray(s): #1/#2/#3". So holders must be filled from holder 1 with no gaps.
  - `Global/Track Type.vi` has `Track Type` = `Standard` / `Furnance` [sic], plus
    `DG Type` = `High Field` / `Low Field` and `DSS` = `w/ DSS` / `w/o DSS`. The
    three-tray mode belongs to the furnace track.
  - The data show at most 8 holders per run, so this instrument ran as a single-tray
    `Standard` track.
- **Continuous vs discrete is a run setting, not a tray type.** `Measurement Type`
  is `Continuous` / `Discrete` and `Measurement Mode` is `Sample` / `Tray`. The
  `.DAT` column `Meas. type` writes them as `SAMPLE/CONTINUOUS` or
  `SAMPLE/DISCRETE`; a tray run would read `TRAY/...`.
- **Tray correction works on an empty-tray scan.**
  - `Top Level/Tray Information.vi` prompts "Clean tray and then click GO" and
    measures `ALL` trays or `Tray #1`. It shows `TRAY POS:`, `Tray Offset` and
    `Full Tray Length`, and stamps `Tray Measurement Time Stamp`.
  - `Top Level/Tray Clean.vi` ("Clean Tray", "When ready click GO") AF-cleans the
    tray at `Degaussing Level` (global `Clean Tray.vi`: `Tray Cleaning (T)`,
    `Deaguss Levell` [sic]).
  - The result is stored per tray number in `Global/Tray data.vi`: `NRM Tray
    #1..#3` and `MS Tray #1..#3` (X/Y/Z tray arrays), `NRM/MS Valid Tray (T)`, and
    the `Measurement Parameters` used for the tray scan.
  - `Scan/Long Core Tray Correction.vi` subtracts the arrays of `Current Tray #`
    (`X tray`, `Y tray`, `Z tray` minus `X/Y/Z corr`) when `Tray Corrected` = YES.
  - Tray scans live in memory and no tray file name is recoverable; the
    `Datalog File Names #1..#3` purpose is unresolved. The 2009 `.DAT` files carry
    the tray scan's `Tray Timestamp`: 2009-02-03 11:32:50, 2009-02-09 10:25:43,
    2009-02-18 14:56:24 and 2009-03-02 13:19:23. All 2009 runs were tray-corrected.
    A tray scan taken on 2009-02-18 corrected both discrete and continuous runs on
    2009-02-19. The DB columns `tray_date` / `tray_time` are empty in all 20,183 rows.

### Tray signatures in the IRM database (instrument 27)

Method: I ordered the 20,183 rows by date and time, and split them into runs at a
change of date, measurement code or AF step, at a gap of 150 s or more, or where
the position restarts. A run with several specimens at distinct positions is
discrete. A run with one specimen and stepped positions is continuous. Each run
was then joined to `irm_specimens` for description, volume, length and area.

**Discrete runs.** Every one uses the same holder layout:

| Holder set used | Runs | Dates |
|---|---|---|
| all 8 (5, 25, …, 145) | 639 | 2011-04-12 to 2024-01-25 |
| first 7 | 32 | — |
| first 4 | 12 | — |
| first 3 | 39 | — |
| first 2 | 2 | — |
| holder 1 only (5 cm) | 64 | 2010-04-20 to 2025-01-27 |

No other pitch or offset appears, and the filled holders are always contiguous
from holder 1. There is one outlier: two rows on 2014-01-08 put the
`ATM40_SRM_standard` (0.1 cc epoxy cube) at **7.0 cm**. That is either a manual
position or a briefly different Center Offset; it is unexplained.

**Continuous runs.**

| Specimen (description) | Length / area | Scan range | Interval | Dates |
|---|---|---|---|---|
| `u-channel test 1.5` ("1.5 m length") | 150 cm / 3.5 cm² | -10 … 160 cm | 1.0 cm | 2019-08-20 |
| `Dap Cement Channel` (u-channel cut into 2-cm pieces and reassembled) | 27.3 cm / 3.5 (3.42 in the 2009 `.DAT`) | -15 … 42; -20 … 47.2 | 0.5, 1.0, 0.1 | 2009-02-19 to 2017-12-13 |
| `CF-vacuum shroud` (coldfinger) | 53 cm / 3.92 | -10 … 63 | 1.0 | 2011-04-19 |
| `uchannel 2d grid` (Hiro Oda's response-function grid) | 40 cm / 4.0 | 0 … 40, 53 runs, comments "position 1..27 ±x/y/z" | 0.5 | 2018-12-06/07 |
| `Dap cement minicore` (in u-channel) | 5 cm / 3.5 | -15 … 20 | 0.2 | 2017-12-06 |
| `Dap cement c22` (in a 23.32-mm OD box, 8 cc) | 2 cm / 4.0 | -15 … 17 | 0.1 | 2017-12-04/06 |
| `Dap Cement Channel segment 14` | 1.86 cm / 3.5 | -20 … 21.8 | 0.1 | 2017-12-12/13 |
| **blank Specimen_ID, area 0** | — | **-20 … 169.8** (1,899 points) | 0.1 | 2017-12-12 22:32 to 12-13 01:08 |

The blank-ID scan is **an empty-tray (tray-correction) scan**, inferred:
- It has no specimen ID and an area of 0.
- Its moment is noise-level: mean 3.4E-11 Am², max 1.1E-10 Am². A real
  specimen is 1E-8 to 1E-5 Am².
- It was taken after AF 100 mT (`Measurement_code` 2), which fits `Tray Clean`.
- It ran overnight, between the sample's ARM scans.

Its range has a 20 cm leader and 20 cm trailer around a 0 … 149.8 cm body, so the
tray body is **150 cm** long. That agrees with the 1.5 m u-channel scan and the
symmetric 5 … 145 cm holder layout.

### Tray types: summary

| Tray type | Purpose | Holders | Center Offset | Center Separation | Full length | Specimen shapes seen | Dates in DB | Evidence | Confidence |
|---|---|---|---|---|---|---|---|---|---|
| **Discrete tray** (8-holder) | discrete specimens, NRM/AF/ARM demag series | **8** | **5.0 cm** | **20.0 cm** | about **150 cm** | 2 cm cubes, 8 cc (`A is for AF demag`, 444 specimens 2023-24); 1 cc cubes (2013); 0.1 cc epoxy cubes of synthetic magnetite / TM40 / TM60 standards (2011-2025); chips 0.01-0.4 cc; epoxy dot in "P1 box"; 1-mm crystal pyramid; grease + diamond powder blank | 2010-04-20 to 2025-01-27 | holder sets above (722 multi-holder runs + 64 holder-1 runs); LabVIEW cap 8 | inferred (strong) for 8 / 5 / 20; length inferred |
| **U-channel tray** (continuous) | pass-through scans of u-channels and other long objects | n/a (continuous) | n/a | n/a | about **150 cm** (scan body 0-150 cm) | u-channels of about 2 x 2 cm (area 3.42-4.0 cm²) up to 150 cm long; coldfinger 53 cm; 40 cm calibration grid; single boxes or short pieces placed in the channel | 2009-02-19 to 2019-08-20 | continuous rows above; empty-tray scan to 169.8 cm with 20 cm leader/trailer | inferred (strong) that it exists; length inferred |
| **Empty tray (tray correction)** | background of the tray itself, subtracted when `Tray Corrected` = YES | — | — | — | 150 cm body | none (empty, AF-cleaned at 100 mT) | 2017-12-12/13 in DB; tray scans also taken 2009-02-03, -09, -18 and 2009-03-02 | blank-ID rows; `.DAT` `Tray Timestamp`; LabVIEW `Tray Information` / `Tray Clean` / `Tray data` | inferred |
| Trays #2 and #3 (furnace track) | multi-tray furnace system in LabVIEW | must match tray 1 | same as tray 1 | same | same | — | never seen in the data | `Discrete Sample Selection.vi`, `Track Type.vi` (`Standard` / `Furnance`) | supported by the software, no evidence of use |

**Not answerable from the records.** Whether the discrete and u-channel trays are
two physical trays or one tray with removable holders, and the other trays the
operator has in mind, cannot be told from the DB. LabVIEW had one geometry, and the
DB never shows a second holder layout or a second continuous tray length.

### Still to measure, per tray

- **Every physical tray.**
  - Its name.
  - Overall length.
  - Which end is the tray reference point. The `Home & Tray Ref` case and the
    `Tray Offset` follow from it.
  - Holder count, pocket size and the centre position of every pocket, measured
    from the reference end.
  - Its own background: run an AF-cleaned empty-tray scan.
- **Discrete tray.** Confirm 5.0 cm to the centre of holder 1 and a 20.0 cm pitch
  with a ruler. Check that 8 holders and about 150 cm are right. Find out what
  holds 0.1 cc and 1 cc cubes and chips (inserts in the 8 cc pockets?).
- **U-channel tray.** Length (about 150 cm expected). Where the u-channel's 0 cm
  sits relative to the tray reference: LabVIEW used `Core Offset` = 0, and scans
  start at sample position 0. Channel cross-section (about 2 x 2 cm).
- **Any other tray** (e.g. a short or high-field tray). Nothing in LabVIEW or the
  DB describes one, so it needs a full measurement. Also check whether the
  2014-01-08 7.0 cm position came from such a holder.
