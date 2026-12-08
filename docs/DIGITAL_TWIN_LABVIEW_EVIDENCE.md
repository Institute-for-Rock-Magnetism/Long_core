# LabVIEW panel evidence for the Long Core digital twin

Scope: what the original LabVIEW app (Long Core Control, "Version 3.4AllSMC", 2G Enterprises)
showed or held about the instrument's live physical state. Read-only research, 2026-12-08.

## How evidence was obtained

- `R/` = `D:\Github\Long_core\reconstructions\`; `LV/` = `D:\Github\Long_core\Labview_source\`.
- OCR panel/diagram text and the two HTML exports in `R/html_reports/` (cluster field lists).
  The per-VI `*.xml` files cited by the md reports are **no longer in the repo**.
- LabVIEW VIs store front-panel (FP) and block-diagram (BD) heaps zlib-compressed. I inflated
  them (read-only scratch script: scan for `78 01|5E|9C|DA` headers, `zlib.decompress`, print
  ASCII runs >= 3 chars) and quote labels as `file @0xOFFSET` = offset of the compressed stream.
  Labels and enum items are verbatim. Widget **types** come from LabVIEW class names in the BD
  heap (e.g. `Slide (strict)`, `XYGraph (strict)`) or are inferred.
- Confidence: **C** = label/field confirmed verbatim; **I** = inferred (meaning, type or wiring).

## 1. Indicator / control inventory

### 1a. Top-level panel `LV/Top Level/Long Core Control.vi`
FP heap @0x1629c (labels); BD heap @0x1d104 (types, property nodes); string table @0x2978.

| LabVIEW label | Type | Shows | Evidence | Conf |
|---|---|---|---|---|
| `Track Icon` | Slide (strict) indicator | Tray/core position on the "track motion indicator" | BD @0x1d104: `Track Icon \| Slide (strict)`; BD property nodes `Scale.Flipped`, `Scale.Minimum`, `Scale.Maximum` next to `Home & Tray Ref` enum | C (type), I (value = tray position) |
| `SQUID Icon`, `MS Icon`, `DG Icon`, `IRM Icon`, `ARM Icon` | Slide (strict) (x2 each for IRM/ARM) | Station markers on the track indicator, placed at configured positions; read with `Subsystem Status.vi`, so likely hidden if subsystem absent | BD @0x1d104 `MS Icon \| Slide (strict) \| SQUID Icon \| Slide (strict) ...`; setup help: "The AF Coil center position is needed to properly locate the AF icon on the track motion indicator", "The IRM Coil center position is needed to properly locate the IRM icon" (`LV/Set Up/Set Up Sample Handler Positions.vi` @0x520) | C (exist), I (visibility rule) |
| `SQUID light`, `MS Light`, `DG Light`, `IRM Light`, `ARM Light` | Boolean/LED + string | Subsystem connection; strings `SQUID: Connected/Manual/Disconnected`, `Mag Susc: ...`, `AF Demag: ...`, `IRM: ...`, `ARM: ...` | FP @0x1629c; string table @0x2978 | C |
| `SQUID Stat` cluster: `SQUID Status...` (enum `Stand By`/`DAQ On`), `SQUID X..........`, `SQUID Y..........`, `SQUID Z..........`, `SQUID cm........` | cluster of enum + numerics | SQUID busy state, last X/Y/Z reading, core coordinate at the SQUID | `LV/Controls/SQUID status.ctl` @0x388; FP @0x1629c | C |
| `MS Stat`: `MS Status........` (`Stand By`/`DAQ On`) | enum | MS busy | `LV/Controls/MS Stat.ctl` @0x360 | C |
| `DG Stat`: `AF Status ........` (`Stand By`,`Zero`,`Tracking`,`Ramp Up`,`Ramp Down`,`Unknown`), `AF Coil ............` (`X Coil`,`Y Coil`,`Z Coil`), `AF Field ...........` | enums + numeric | Degausser state, active coil/axis, field | `LV/Controls/DG Stat.ctl` @0x33c | C |
| `ARM Stat`: `ARM Status.....` (`Stand By`,`Axial ON`,`Trans. ON`), `ARM Field ......` | enum + numeric | ARM bias state/axis and field | `LV/Controls/ARM Stat.ctl` @0x348 | C |
| `IRM Stat`: `IRM Status......` (`Stand By`/`Stand-By`,`Firing`,`Done`), `IRM Field ........` | enum + numeric | Pulse state and field | `LV/Controls/IRM Stat.ctl` @0x32c | C |
| `Program State` | indicator (string/enum) | Current engine phase text | FP @0x1629c; `R/scan/Status_&_Error_Control/diagram_page25.txt:3,15` (`Update Program State`, `Program State`) | C (label), I (type) |
| `Track?` (`Track Configured`/`Track Not Configured`), `Parameters?`, `Primary Path?`, `Backup Path`, ` NRM Tray?` (`Valid MM Tray Data`/`Invalid ...`), `MS Tray?` | boolean w/ text | Readiness LEDs | FP @0x1629c | C |
| `Drift Corrected.......`, `Tray Corrected......`, `Meas. Type...........`, `Settling Time.........`, `Leader Length.......`, `Trailer Length........`, `Sample Interval......` | numeric/string readouts | Active measurement parameters | FP @0x1629c | C |
| `Measurement Queue` (list of `Measurement Queue Line`) | listbox/table | Queue lines (display text from `Meas Queue Build String.vi`) | FP @0x1629c; `R/QUEUE_REVERSE_ENGINEERING.md:28-41` | C |
| `Intensity`, `Inclination`, `Declination`, `SQUID X/Y/Z` graphs, `Mag Susc/SQUID` selector, `Cursors:` | XY graphs | Results vs position | BD `XYGraph (strict)` x10; `R/scan/Graph_Data/front_panel.txt:13-29` | C |
| `Sample Data Table`, `Sample ID`, `Raw Int (emu/vol)`, `Unc Inc`, `Unc Dec` | table | Per-sample results | string table @0x2978 | C |
| `MEASURE`, `Scan Tray`, `Scan Sample`, `TRAY`, `Halt`, `ABORT`, `Auto Save?`, `Clean Tray`, `Load Furnance`, `View Plots`, `System Utilities`, `Parameter Editor`, `Meas. Queue Editor`, `Quit` | buttons | Operator controls | FP @0x1629c | C |
| `Error` (x6 on FP), event list | error cluster/string | Error/alarm display | FP @0x1629c; `R/scan/Status_&_Error_Control/front_panel.txt:13,23` | C |

### 1b. Engine runtime state `Long Core Engine Data Out.ctl` (fed to the status clusters)
`LV/Controls/Long Core Engine Data Out.ctl` @0x528; also `R/scan/Long_Core_Engine/front_panel.txt`.

| Field | Type | Meaning | Conf |
|---|---|---|---|
| `Track Position` | numeric | Tray position (cm, see Position.vi) | C |
| `Direction` (bool, true text `CCW`) | boolean | Last commanded motion direction | C (label), I (semantics) |
| `Motion Stopped (T)` (texts `Stopped`/`Moving`) | boolean | Motion state | C |
| `SQUID Position`, `MS Position` | numeric | Core coordinate at SQUID / at MS coil | C (label), I (meaning) |
| `SQUID X`, `SQUID Y`, `SQUID Z`, `SQUID Status` | numerics + enum | Last reading, `Stand By`/`DAQ On` | C |
| `MS Data`, `MS Status` | numeric + enum | Last MS reading | C |
| `DG Status`, `DGCoil` | enums | Degausser state / active coil | C |
| `ARM Status`, `ARM Gauss` | enum + numeric | ARM state / field (G) | C |
| `IRM Status`, `IRM Oe` | enum + numeric | IRM state / field (Oe) | C |
| `Program State`, `Action Index`, `Data Index`, `Start Time` | misc | Phase, action pointer, DAQ pointer, timer | C |

Mapping to panel (`R/scan/Status_&_Error_Control/diagram_page16.txt:5-79`, case `Update Track`):
`SQUID Stat.SQUID X/Y/Z`, `MS Data -> MS Stat`, `DG mT -> DG Stat.AF Field`,
`DGCoil -> DG Stat.AF Coil`, `ARM Gauss -> ARM Stat.Field`, `IRM Oe`, `SQUID Position -> SQUID Stat.SQUID cm`,
`MS Position -> MS Stat.MS cm` (OCR "NMS Stat.hiS cm"; `MS Stat.ctl` in repo has no cm field, so I).
Page 20 (`Update Track`) branches on `Home & Tray Ref` and uses `Core Length` to set the track slide. The
`Status Cluster` fields are `Tray #`, `Info`, `Error`, `SQUID Stat`, `MS Stat`, `IRM Stat`, `DG Stat`,
`ARM Stat`, `Track` (`LV/Scan/Long Core Engine Init.vi` @0x1ee0). Status & Error Control modes:
`User Abort | Error | Update Status | Update Track | Update Queue | Update Program State` (`LV/Scan/Status & Error Control.vi` @0x814c).

### 1c. Sample handler (track) indicators

| Label | Type | Where | Evidence | Conf |
|---|---|---|---|---|
| `Track Position`, `SQUID Position cm`, `MS Position cm`, `Motion Stopped` | numerics, bool | `2G Sample Handler Position.vi` (event text "Monitoring move") | `R/sample_handler/2G_Sample_Handler_Position/front_panel.txt:1-21`; `LV/Sample Handler/2G Sample Handler Position.vi` @0x37d0 | C |
| Position decode: 24-bit counter (`16777215`), `Positive Position`/`Negative Position`, `Round To 10th.vi`, `Scale.vi`, `Pos/Neg`, `Home & Tray Ref` | logic | Position.vi BD | `R/.../2G_Sample_Handler_Position/diagram_page0.txt:57-87`; `LV/...Position.vi` @0x4c4c | C |
| `Move Complete (T)`, `Wait Complete (T)`, `Limit Switch Encountered (T)`, `Motion In Progress(T)`, `SCM 25 Error(T)` | booleans | `2G Sample Handler Poll.vi` (subVI, not on main panel) | `R/sample_handler/2G_Sample_Handler_Poll/front_panel.txt:9-23` | C |
| `Track Position (cm)`, `Track Position (steps)` | numerics | `Track Utilities.vi` ("Sample Handler Utilities") | `R/html_reports/Full_Intialize_System.txt:2757,2775` | C |
| `SQUID`/`MS`/`Bkgnd #1`/`Stage #1`/`Stage #2`/`Load`/`Bkgnd #2`/`IRM` each as `... IN`, `... cm`, `... steps`; buttons `Set SQUID`, `Set MS`, `Set Background #1/#2`, `Set Stage #1/#2`, `Set Load / Unload`, `Set IRM Stage` | numerics + buttons | Track Utilities: teach positions at current location | `R/sample_handler/Track_Utilities/front_panel.txt:1-35`; `diagram_page1.txt:9-37`; `LV/Sample Handler/Track Utilities.vi` @0x4178 | C (labels), I (`IN` = inches) |
| `Find Home`, `Find CW Limit Switch`, `Find CCW Limit Switch`, `CW Limit Switch`, `CCW Limit Switch`, `Direction` (CCW), `Speed` (`Slow`/`Fast`), `Mode` (`Move Relative`/`Move Absolute`), `Steps`, `Go`, `STOP`, `Done`, `Cancel` | controls | Track Utilities jog/home | same; `Velocity 6000` constant `diagram_page16.txt:5` | C |
| `Acceleration`, `Deceleration`, `Velocity`, `Distance`, `Direction`, `Move Mode` (`Absolute`/`Relative`) | controls | `2G Sample Handler Set ADV.vi` | `R/sample_handler/2G_Sample_Handler_Set_ADV/front_panel.txt:1-27`; defaults A/D 50, V 12000 (`R/SAMPLE_HANDLER_REVERSE_ENGINEERING.md:74-77`) | C |
| `Move To`, `Steps`, `Calculate Next Move Only (T)`; states `Move To Positive Position`, `At Positive Position`, `Move To Negative Position`, `At Negative Position` | controls/state | `2G Sample Handler Go To.vi` | `R/sample_handler/2G_Sample_Handler_Go_To/front_panel.txt`; `LV/...Go To.vi` @0x449c | C |
| `Home Switch Type` (`Right-hand Limit Switch`, `Left-hand Limit Switch`, `Right-hand Home Switch`, `Left-hand Home Switch`; global form `Home Switch`/`Limit Switch`) | enum | Find Home / Scale / Utilities | `LV/Sample Handler/2G Sample Handler Scale.vi` @0x27cc | C |
| `Home Initialized(T)`, `Homimg (T)`, `Next Position (step)`, `Pos/Neg` (`negative`/`positive`), `Furnace Home Init(T)`, `Furnace Location` (`Load`) | globals | `Sample Handler Globals.vi` | `R/html_reports/Case_Control.txt:1242-1260`; `R/GLOBALS_REVERSE_ENGINEERING.md:128-140` | C |
| `CW - & CCW+ (T)`, `Track Configured? (T)`, `Abort In Progress? (T)`, `Abort(T)` | globals | `System Globals.vi` | `LV/Scan/Status & Error Control.vi` @0xb400; `R/GLOBALS_REVERSE_ENGINEERING.md:74-79` | C |

### 1d. Treatment / sensor subVI panels (dialogs and state)

| Label | Shows | Evidence | Conf |
|---|---|---|---|
| Degausser `Degauss axis` (`X-axis`/`Y-axis`/`Z-axis`), `Amplitude`, `Reply string`, `Verify Failed` | Driver panel | `R/degauss/Degausser_Driver/front_panel.txt:1-33` | C |
| `Ramp Rate` (DCR1/3/5/7/9), `Delay Parameter` (dwell DCD1..9), `Status`, `Amplitude`, `Active Coil`, `Min`, `Max`, `X/Y/Z Cal` | `Degauss Data` cluster | `R/html_reports/Full_Intialize_System.txt:7-27`; `R/TREATMENT_DRIVERS_REVERSE_ENGINEERING.md:14-24` | C |
| `Degauss: Wait On TRACK`: `Tracking (T)`, `Start time`, `Time`, `Amplitude`; dialog "Waiting for the degausser to track has timed out! Check the TRACK indicator on the degausser's control panel..." with `- Time remaining: %d seconds`, `Abort`/`Continue` | Wait-on-track progress + timeout | `R/degauss/Degauss_Wait_On_Track/front_panel.txt:1-31`; `LV/Degauss/Degauss Wait On Track.vi` @0x5b0 | C |
| `Degauss Wait On Zero`: `Zero(T)`, `Start Time`, `time`, `ZERO` | Wait-on-zero | `R/degauss/Degauss_Wait_On_Zero/front_panel.txt:1-31` | C |
| `DG Status`, `Tracking Start Time` (power-up 30 s limit, error 6411) | Power-up timeout | `R/degauss/Degauss_Power_Up_Time_Out/front_panel.txt`; `R/ERROR_CODES_REVERSE_ENGINEERING.md:87` | C |
| Setup: `Tracking Timeout (sec)`, `Character Delay`, `Minimum`, `Maximum`, `X/Y/Z Coil Calibration`; help "Coil Constant = max. Thumbwheel switch value / (unit / Oe)" | DG limits | `R/html_reports/Full_Intialize_System.txt:1785-1803`; `LV/Set Up/Set Up Degauss Configuration.vi` @0x5a8 | C |
| `Track Type` (`Standard`/`Furnance`), `DG Type` (`High Field`/`Low Field`), `DSS length`, `DSS reply` (`w/ DSS`/`w/o DSS`), `AF Degauss Timeout` | Global | `R/GLOBALS_REVERSE_ENGINEERING.md:62-70`; string table @0x2978 (`High Field Degausser`, `Low Field Degausser`, `Standard System`, `Furnance System`) | C |
| ARM `Axis` (`Axial`/`Transverse`), `Field`, `Status` (`Normal`/`Overrange`/`Unknown`), `Mode` (`Computer`/`Manual`) | `ARM Data` cluster | `LV/Scan/Abort Subsystens.vi` @0x27ac; `R/TREATMENT_DRIVERS_REVERSE_ENGINEERING.md:71-74` | C |
| IRM `IRM: Fired`: `Fired(T)`, `Field`, `Start Time` | Fire wait | `R/irm/IRM_Fired/front_panel.txt:1-15`; `LV/IRM/IRM Fired.vi` @0x1b90 | C |
| MS `MS Measure`: `Position`, `DAQ Type`, `# DAQs`; `MS Get Data`: `MS mode` | MS DAQ | `R/ms/MS_Measure/front_panel.txt:13-27`; `R/MS_REVERSE_ENGINEERING.md:45-66` | C |
| SQUID config per axis: `SQUID-X/Y/Z filter data` (`Wide band`, + 1/10/100 Hz), `range data` (`1x`,`10x`,`100x`,`Extended range`), `slew data` (`Enable/Disable fast slew`), `feedback data` (`Open`/`Close feedback loop`, `Pulse reset the feedback loop`), `Calib`, `Responce` | Setup only (not live) | `R/html_reports/Full_Intialize_System.txt:29-65`; `SQUID_REVERSE_ENGINEERING.md:37-43` | C |
| `Subsystem Status.vi`: `SH?`,`SQUID?`,`MS?`,`DG?`,`ARM?`,`IRM?`,`FUR?`,`COOL?` = `Connected`/`Manual`/`Disconnected` | Enable flags | `R/html_reports/Case_Control.txt:32-50` | C |
| `Bkgnd.vi`: `NRM Bkg #1/#2 X/Y/Z`, `NRM Bkg #1/#2 time`, `MS Bkg #1/#2`, `NRM X/Y/Z meter`, `Drift tol (%)`, `N Remeas`, `i Remeas`, `Save/Abort` | Background + drift globals | `LV/Global/Bkgnd.vi` @0x478; `R/GLOBALS_REVERSE_ENGINEERING.md:103-114` | C |
| Furnace: `Furnace Cooling Temp (DegC)` 30, `Furnace Hold Time (Min)` 0, `Furnace Fan Temp (Deg C)` 51; `CN76 Data` (`Set point`, `Alarm #1/#2`, `Setpoint Upper/Lower Limit`...); queue editor `Hold Time`, `Safe to Measure Temp`, `Start Fan Temp` | Furnace config only | `LV/Global/Furnace Globals.vi` @0x344; FP @0x1629c; `R/html_reports/Case_Control.txt:1384-1388` | C |
| Tray cleaning: `Tray Cleaning (T)`, `Deaguss Levell` | Clean-tray degauss | `R/html_reports/Case_Control.txt:1266-1272` | C |
| User pause: `Queue Index`, `Instrument` (`DTech AF`, `Schoenstedt AF`, `ASC Pulse Magnetizer`, `2G Core Pulse Magnetizer`, `Schoenstedt Furnace`, `ASC Furnace`), `RESUME`, `Comments (80 characters max)`; text "Remove samples from the tray and process offline." | Offline-treatment pause | `LV/Scan/User's Pause.vi` @0x3c30 | C |
| Abort: `Check Demag Responce`; dialog "AF Degausser is not reponding! -Turn the CREST AUDIO amplifier down. -Switch the Degausser System Controller to MANUAL -Press the RAMP DOWN button" | Abort path | `LV/Scan/Abort Subsystens.vi` @0x4a4; `R/scan/Abort_Subsystens/front_panel.txt:3` | C |
| `Halt Reset`, `USER ABORT (T)`, `Abort Save Data? (T)`, `Stop DAQ (F)` | Abort/halt | `R/scan/Status_&_Error_Control/front_panel.txt:11,35`; `R/scan/Long_Core_Engine/front_panel.txt` | C |
| Error list groups `None`, `Sample Handler 810`, `SQUIDs`, `Degauss 600`, `IRM 670`, `ARM 615` (2G model numbers) | Error source | `LV/Scan/Status & Error Control.vi` @0x814c; `R/ERROR_CODES_REVERSE_ENGINEERING.md:25-26` | C |

### 1e. Run/tray data that the twin can draw on the tray

| Field | Cluster | Evidence | Conf |
|---|---|---|---|
| `Sample interval` (1.00), `Leader length` (9.0), `Trailer length` (15.0), `Delay after move (sec)` (0), `Measurement Type` (`Continuous`/`Discrete`), `Homing` (`No`/`Yes - Every Run`/`Yes - Every Que`), `Drift Corrected`, `Tray Corrected` | `Measurement Parameters.ctl`, `Tray data.vi` (NRM and MS copies) | `R/html_reports/Case_Control.txt:844-864`; `R/GLOBALS_REVERSE_ENGINEERING.md:86-101` | C |
| `Core Length`, `Missing Top` (40.00), `Depth`, `Area`, `Orientation` (`Normal: +X +Y`/`Flipped: -X -Y`), `Measurement Mode` (`Sample`/`Tray`), `Run #`, `Sample/Tray Time Stamp`, `Continuous Sample ID`, `Tray #1..#3`, `Tray #1..#3 Max`, `Core Offset` | `Measurement Data.ctl` | `R/html_reports/Case_Control.txt:733-774` | C |
| `Top of Section Missing`, `Orientation` (Section Information dialog) | Section info | `R/html_reports/Full_Intialize_System.txt:4969-5057` | C |
| `Current Tray #` | `TRAY.CTL` (furnace multi-tray) | `LV/Controls/TRAY.CTL` @0x2ec | C |
| `Ignore Leader/Trailer (T)`, `Strip Leader & Trailer (T)`, `Save Leader/Trailer Data?` | Position array / processing | `R/html_reports/Case_Control.txt:1141`; `LV/Scan/Long Core Engine.vi` @0x12f14 | C |

## 2. Station / position model

Configuration lives in `Translation Data` (`Translation Subsystem.ctl`, rev 28), edited by
`Set Up Sample Handler Configuration.vi` and `Set Up Sample Handler Positions.vi`, taught with
`Track Utilities.vi`. Field list (`R/html_reports/Case_Control.txt:780-838`):

| Field | Setup label | Meaning (setup help text) |
|---|---|---|
| `Track Length` | `Track Length (cm)` | "the distance between limit switches" |
| `Track Scale` | `Scale (steps/cm)` | steps per cm; `Scale.vi` global; panel default `1.00` only |
| `Full Tray Length` | `Full Tray Length (cm)` | "measured from the opposite edges of the tray" |
| `Home Offset` | `Home Offset (cm)` | "distance between the limit and home switch. If you are using the limit switch as a home switch, set this value to 2 cm." |
| `Tray Offset` | `Tray Offset (cm)` | "distance from the Home switch to the Tray reference point when the tray is in the home position" |
| `SQUID Pos`, `Mag Susc Pos` | `SQUID`, `Magnetic Susceptibility` | "set where the maximum sensor reading is measured" |
| `Degauss stage #1 Pos`, `Degauss stage #2 Pos` | `Degauss stage#1`, `Degauss stage #2` | where the core waits while the coils ramp up; 3-axis (or single) runs start at stage #1, 2-axis runs start at stage #2 |
| `AF Coil Pos` | `DG Coil center` | locates the AF icon on the track motion indicator |
| `Bkgnd #1 Pos`, `Bkgnd #2 Pos` | `Background stage #1/#2` | wait positions for background DAQ; "always go to stage #1 first" |
| `Unload Pos` | `Load / Unload` | load/unload position; "can be set to zero (at the Home switch)" |
| `IRM Stage Pos`, `IRM Coil Pos` | `IRM Stage`, `IRM Coil center` | IRM wait position; coil center locates the IRM icon |
| `Center Offset`, `Center Separation`, `Max # of Discrete Samples` | `Set Up Sample Handler Discrete.vi` | discrete sample holder geometry |
| `1 Pos`..`4 Pos` | (none seen) | I: furnace multi-tray positions (`Move To #1..#3`, `Move To Load`) |
| `Sensor Velocity`, `Degauss Velocity`, `Background Velocity`, `Load/Unload Velocity` | `Sensor/Degauss/Background/Load Velocity` | "Set the maxium velocities (cm/sec) for each of type of move" |
| `Track Icon` | (none) | Type unknown |

Help text sources: `LV/Set Up/Set Up Sample Handler Positions.vi` @0x520 ("All positions are measured from the
tray refrence point") and `LV/Set Up/Set Up Sample Handler Configuration.vi` @0x4cc.
Track Utilities exposes stations `SQUID`, `Mag. Susc.`, `Bkgnd #1`, `Stage #1`, `Stage #2`, `Load / Unload`,
`Bkgnd #2`, `IRM Stage` in `IN`, `cm` and `steps`. The ARM has no station: ARM is applied in the AF coil
(`ARM ON`/`ARM OFF` actions; treatments `Degauss ... - ARM axial`).

Default values: none recoverable. No runtime setup/INI file is in the repo
(`LABVIEW_MIGRATION.md:56-59`), and the ctl default data did not yield readable doubles or singles.
Engine velocity mapping (`R/scan/Long_Core_Engine/diagram_page*.txt`): `MOVE TO STAGE 1/2` use
`Degauss Velocity` (pages 14-15). `MOVE TO POS x` picks `Background Velocity` for `Bkgnd #1`, `Bkgnd #2`
and `Zero MS`, and `Sensor Velocity` for `Leader`, `Sample` and `Trailer` (pages 16-22).
`MOVE TO UNLOAD` uses `Load/Unload Velocity` (page 24). `MOVE DONE?` reads Position.vi (page 25) and
waits `Delay after move (sec)` x 1000 ms (page 26:43). Subroutine constants: Set ADV A/D 50, V 12000;
Find Home Switch A10/D10, V 1000, then `H1`; Go To Home V 5000; Track Utilities V 6000.

Sign and home conventions:
- `Home & Tray Ref` enum: `Left-Hand Home & Left-Hand Tray Reference`, `Left-Hand Home & Right-Hand Tray
  Reference`, `Right-Hand Home & Right-Hand Tray Reference`, `Right-Hand Home & Left-Hand Tray Reference`.
  Position.vi, Go To.vi, CM to STEP.vi and Status & Error Control (`Update Track`) branch on it. The top
  panel flips the track slides with `Scale.Flipped` (C). The exact per-case sign formula is not legible (I).
- `Pos/Neg` global default `negative` and `CW - & CCW+ (T)` system flag (C). The `Direction` boolean true
  means `CCW` (C).
- Live COM4: `VP` = `16777215` (-1 step) at rest (`R/sample_handler/SMC25_PROBE_2026-12-08.md:12`). The
  commissioning procedure expects home in the `-` direction with VP decreasing toward 0
  (`docs/MOTOR_COMMISSIONING.md:28-40`). Not yet verified on the hardware.
- Home switch vs limit switch homing (`Home Switch Type`). Errors 6505-6512 encode switch-order faults
  (`R/ERROR_CODES_REVERSE_ENGINEERING.md:101-108`). The VI input word was 252 = `11111100`; the pin mapping
  is unverified (`R/SAMPLE_HANDLER_REVERSE_ENGINEERING.md:86-88`).

## 3. Engine sequence (what "current queue step and phase" should show)

The engine executes an `Action Array` of `Action Cluster`s (`LV/Controls/Action Cluster.ctl` @0x3f0, fields
`Action Type` (`Measurement`/`Treatment`), `Action`, `Move To`, `Axis` (`Transverse`/`Axial`),
`DAQ Type` (`Bkgnd #1`,`Leader`,`Sample`,`Trailer`,`Bkgnd #2`,`Zero MS`), `# DAQs`, `Amplitude`, `Temp`,
`Queue Index`, `Furnace Action`, `Current Tray #`). The `Action` enum, verbatim and in order:
`ABORT, MOVE TO HOME, MOVE TO STAGE 1, MOVE TO STAGE 2, MOVE TO POS x, MOVE TO UNLOAD, MOVE DONE?,
SQUID DAQ, MS DAQ, DG SET AXIS, DG RAMP UP, DG RAMP DOWN, DG ZERO?, DG TRACKING?, ARM SET AXIS, ARM ON,
ARM OFF, IRM SET AMP, IRM TRIGGER, IRM DONE?, FURNANCE, SAVE DATA, DONE`.
Status strings (`LV/Scan/Long Core Engine.vi` @0x1f9c): `SQUID Background #1`, `SQUID Leader`,
`SQUID Sample`, `SQUID Trailer`, `SQUID Background #2`, `MS Leader`, `MS Sample`, `MS Trailer`, `MS Zero`,
`Setup Degausser @ ... Gauss`, `Degausser ramping up to`, `Waiting On Tracking State @`,
`Degausser ramping down`, `Waiting On Zero State`, `Setup ARM`, `ARM ON`, `ARM OFF`, `Setup IRM`,
`Trigger IRM`, `Waiting for IRM to fire`, `Furnace`, `Saving Data`, `Pause`, `Done`, `Move to Home`,
`Looking for Home Switch`, `Move to Stage #1`, `Moving to Stage #1`, `Move to Stage #2`, `Moving to Stage #2`,
`Moving to IRM position`, `Moving to next sample position`, `Move to Load/Unload`,
`Moving to the Load/Unload position`. SQUID/MS DAQ add `Measuring background #1|leader|sample|trailer|
background #2` (`LV/SQUID/SQUID Measure.vi` @0xeb4; MS spells it `traler`).

Builders: `Build Action Array.vi`, `Build Measurement Array.vi`, `Build Position Array.vi`,
`Treatment Array.vi`, `Random Axis Selection.vi` (`Axis 1..3`). Reconstructed order per queue line:

1. Homing when `Homing` is `Yes - Every Que` (once) or `Yes - Every Run`: `MOVE TO HOME`, then `MOVE DONE?`
   ("Move to Home", "Looking for Home Switch"). (I: placement)
2. Measurement, magnetic moment (C actions; I order follows enum and DAQ Type order):
   `MOVE TO POS x`(Bkgnd #1) -> `MOVE DONE?` -> `SQUID DAQ`(Bkgnd #1; pulses feedback, waits 4000 ms,
   captures meter offsets, `SQUID_REVERSE_ENGINEERING.md:101-106`) -> for each leader / sample / trailer
   position at `Sample interval` over `Core Length`: `MOVE TO POS x` -> `MOVE DONE?` -> `SQUID DAQ`
   (`# DAQs` averaged) -> `MOVE TO POS x`(Bkgnd #2) -> `SQUID DAQ`(Bkgnd #2). Leader/trailer are skipped if
   `Ignore Leader/Trailer (T)`. One X/Y/Z sample takes about 2.8 s at 1200 baud (AGENTS.md).
3. Measurement, MS: `Zero MS` at a background position (`MS Zero`), then `MS DAQ` for Leader/Sample/Trailer
   at positions relative to `Mag Susc Pos`, then Bkgnd #2 (`R/MS_REVERSE_ENGINEERING.md:45-61`). (C labels, I order)
4. AF degauss, per axis (`Degauss X, Y, & Z`: X, Y, Z; `X & Y`; `Z`; optional `Randomize DG Axis`):
   `MOVE TO STAGE 1` (stage 2 first for 2-axis) -> `DG SET AXIS` (DCC/DCA) -> `DG RAMP UP` (DERU) ->
   `DG TRACKING?` (Wait On Track, `T` poll, `Tracking Timeout (sec)`) -> move through the AF coil to the
   other stage at `Degauss Velocity` -> `DG RAMP DOWN` (DERD) -> `DG ZERO?` (Wait On Zero, `Z` poll).
   C: actions, messages, velocity. I: the core passes through the coil while the field is held. Error 6411
   text ("problem with the sample handler or the tray is moving to slowly") supports this.
5. ARM variants: `ARM SET AXIS` (axial/transverse, field), `ARM ON` before or within the DG ramp, `ARM OFF`
   after ramp-down. (I: placement; `Treatment Array.vi` BD not decoded)
6. IRM: `MOVE TO POS x` (IRM Stage; "Moving to IRM position") -> `IRM SET AMP` (PCA) -> `IRM TRIGGER` (PET)
   -> `IRM DONE?` (IRM Fired.vi waits for DONE; error 6202 on timeout).
7. `Pause`: User's Pause dialog (offline treatment, RESUME). `FURNANCE`: "Not Used In Version 3.3"
   (`LV/Top Level/Long Core Control.vi` BD: "In Version 3.3 all code related to the operation of the Wyomig
   furnace has been removed!").
8. `SAVE DATA` ("Saving Data"; Save Yes-No / AutoSave_Drift with drift tolerance and remeasure), then
   `MOVE TO UNLOAD` -> `DONE`.
Treatments run before or after measurement per queue line (the queue display text and treatment type set
the order).

For the twin's phase readout use: Queue line = `Queue Index` + queue string
(`Meas Queue Build String.vi`); Action = `Action Index` + `Action` enum; sub-phase = `DAQ Type` /
`Axis` / `DGCoil`; status text = `Program State`; DAQ progress = `Data Index` / `Data Array Size`.

Divergence note: the Python `ActionBuilder` (`long_core_gui/domain/actions.py:127-262`) emits a coarser list.
It has a single `BACKGROUND` DAQ (no Bkgnd #2), one `MEASURE` move (no per-position moves), no
stage-1/stage-2 moves, and one `DG` opcode per treatment (no set-axis, ramp, tracking or zero phases).
A LabVIEW-fidelity twin needs the finer actions above.

## 4. What the LabVIEW panel did not show (twin opportunities)

- No live home- or limit-switch state and no raw input bits (`VI`). Switches appear only as Poll.vi
  booleans and as errors 6505-6512.
- No raw step count, remaining steps (`VG`), speed, acceleration or direction on the main panel.
  `Direction` and `Motion Stopped` are engine-cluster fields only. Steps appear only in Track Utilities.
- No home-established indicator (`Home Initialized(T)` is a hidden global).
- SQUID: only `Stand By`/`DAQ On` and X/Y/Z values are shown. Range, filter, slew and feedback-lock state,
  flux counter and flux jumps are never displayed live (setup/verify only).
- Degausser: no ramp progress, ramp rate, dwell or elapsed tracking time. The countdown appears only in
  the timeout dialog. No coil current.
- IRM: no charge level or pulse confirmation beyond `Firing`/`Done`.
- No background or drift trend, although `Bkgnd.vi` holds Bkg #1/#2 values and times.
- No sample/leader/trailer extents on the tray. Only the `Track` slide and station icons appear.
- No ETA, elapsed time or action timeline. `Program State` is a single string.
- No safety interlocks in software. Abort relies on operator actions (CREST AUDIO amp down, MANUAL,
  RAMP DOWN) and the physical stop. No E-stop or port-health indicator.
- No furnace temperature (furnace code removed in v3.3). No cooling/fan state despite `COOL?`.
- No serial traffic or last-reply view per port.

## 5. Open questions and uncalibrated values

1. Station positions, `Track Length`, `Full Tray Length`, offsets and velocities have no values in the repo.
   `Scale (steps/cm)` default is only `1.00`. The scale must be measured (`docs/MOTOR_COMMISSIONING.md:41-44`).
2. Is the `IN` column in Track Utilities inches? It sits beside `cm` and `steps`; no conversion constant is legible.
3. Home side and sign: which `Home & Tray Ref` case applies at IRM? Confirm `Pos/Neg`=`negative` and the
   `CW - & CCW+` value, and map VI bits 0/1 (both low at rest) to the switches.
4. Units differ between sources. AF field: `DG mT` on the status path vs `Gauss` in the engine/queue strings
   and `AF Field Gauss` in pause. ARM: `ARM Gauss` vs `ARM uT`. IRM: `IRM Oe` vs `IRM mT`.
5. The exact ordering inside `Treatment Array.vi` (ARM ON/OFF placement, axis loop direction, whether the
   core returns through the coil between axes) is not decoded.
6. Meaning of `1 Pos`..`4 Pos` and of `Track Icon` in Translation Data.
7. Does `MS Stat` include an `MS cm` field? The OCR suggests it; the repo `.ctl` does not.
8. Is the IRM pulse applied at `IRM Stage Pos` or at `IRM Coil Pos`? Only the coil center is said to place the icon.
9. How do velocities in cm/s convert to SMC25 pulses/s? This depends on the scale and the commissioning cap
   (max 2000 pulses/s, `LABVIEW_MIGRATION.md:78-83`).
10. Degausser and ARM status reply layouts (`[AC]`, `[OF]`), the MS 6-byte reply, and the IRM DONE reply
    need live traces (`R/TREATMENT_DRIVERS_REVERSE_ENGINEERING.md:112-118`, `R/MS_REVERSE_ENGINEERING.md:85-92`).
