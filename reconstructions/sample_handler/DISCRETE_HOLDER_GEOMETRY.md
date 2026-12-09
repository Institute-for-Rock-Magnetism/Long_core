# Discrete sample-holder geometry: recovered LabVIEW evidence

Read-only analysis of `Labview_source/` (LabVIEW 8.6 VIs), 2026-12-09. No serial
port was opened.

## Summary

- **The VIs do not store the holder geometry.** Every saved default of
  `Center Offset`, `Center Separation` and `Max # of Discrete Samples` is `0`. That
  covers the `Translation Subsystem.ctl` typedef, every front-panel control and
  every data-space constant in all 257 VIs and controls. The other `Translation Data`
  fields are also `0` (Track Length, Track Scale, SQUID Pos, Unload Pos, Full Tray
  Length, Tray Offset, Home Offset and the rest). The real numbers were typed into
  the Set Up wizard and saved in the runtime file `LONG CORE SETUP\LONG CORE.SET UP`
  by `File/Write Long Core Set Up.vi`. That file is not in the repo and not on this
  PC; a search of C:\ and D:\ found only test fixtures.
- **The geometry definition is confirmed** by the picture and caption on the
  `Set Up Sample Handler Discrete.vi` panel. `Center Offset` runs from the tray
  reference point to the centre of holder 1. `Center Separation` is the
  centre-to-centre spacing. Both are in cm.
- **One fixed number is likely:** `Maxium Number of Discrete Samples Allowed` = 8, a
  diagram constant in `Scan/Discrete Sample Selection.vi`.

## Values

| Field | Value recovered | Units | Source / how | Confidence |
|---|---|---|---|---|
| `Center Offset` | none stored (default 0) | cm (caption) | DFDS of `Controls/Translation Subsystem.ctl` and every VI that carries `Translation Data`. The 27-field pattern is found in 36 data fills and all are zero (method below) | confirmed that no value is stored |
| `Center Separation` | none stored (default 0) | cm | same | confirmed that no value is stored |
| `Max # of Discrete Samples` (I32) | none stored (default 0) | holders | same | confirmed that no value is stored |
| `Max Number of Sample Positions` (I32, the Discrete setup panel's own `Discrete Parameters` cluster) | default 0; display format `%.0f` | holders | `Set Up Sample Handler Discrete.vi` DFDS and FPHc | confirmed |
| Hard cap `Maxium Number of Discrete Samples Allowed` | **8** | holders | Labelled I32 diagram constant (VCTP FlatTypeID 169, heap TypeIDs 1039/1040) in `Scan/Discrete Sample Selection.vi` and `_DB.vi`. The value lives in the block-diagram heap (BDHc), which pylabview 0.1.2 cannot decode. "8" is read from the diagram OCR next to the label (`reconstructions/scan/Discrete_Sample_Selection/diagram_page7.txt`, `page20.txt`, `page21.txt`) | likely |
| `Full Tray Length` | none stored (0) | cm | Translation Data DFDS | confirmed that no value is stored |
| `Tray Offset` | none stored (0) | cm | same | confirmed that no value is stored |
| `Home Offset` | none stored (0). Help text: "If you are using the limit switch as a home switch, set this value to 2 cm." | cm | DFDS; help text in `Set Up Sample Handler Configuration.vi` (see `docs/DIGITAL_TWIN_LABVIEW_EVIDENCE.md` §2) | value unknown; 2 cm applies only to limit-as-home |
| `SQUID Pos`, `Unload Pos`, `Track Length` | none stored (0) | cm | Translation Data DFDS | confirmed that no value is stored |
| `Track Scale` (steps/cm) | none stored (0) in Translation Data. The `Global/Scale.vi` panel default is 1.00 | steps/cm | DFDS of `Global/Scale.vi` | confirmed that no real value is stored |
| `Leader length` (in `Measurement Parameters`, not `Translation Data`) | **15** (typedef default). Range 0-50, increment 0.1 | cm | DFDS of `Controls/Measurement Parameters.ctl`: `{Measurement Type 0, Sample interval 1, Leader 15, Trailer 15, Delay after move 1, ...}`. The same default appears in about 40 data fills across the VIs | confirmed (typedef default, not a site value) |
| `Trailer length` | 15, range 0-50 | cm | same | confirmed (typedef default) |
| `Sample interval` | 1, range 0.1-155 | cm | same | confirmed (typedef default) |
| `Delay after move (sec)` | 1, range 0-10 | s | same | confirmed (typedef default) |

The 9.0 cm leader shown in `docs/DIGITAL_TWIN_LABVIEW_EVIDENCE.md` §1e does not
match the typedef default (15). It is presumably a panel value from a run, not a
stored default.

## Geometry definition (confirmed)

`Set Up Sample Handler Discrete.vi` front panel, `FPHc` heap:

- The cluster `Discrete Parameters` holds `Center Offset` (`%.2f`), `Center
  Separation` (`%.2f`) and `Max Number of Sample Positions` (`%.0f`). Its free-label
  caption reads **"As measured from the tray reference point (cm)"** (FPHc offset
  0x3e6).
- The panel instruction text (DFDS string, TypeID 75) says to enter the holder
  Center Offset and Center Separation for the DISCRETE tray. It adds that on a
  multi-tray furnace system every tray must have the same two values.
- The panel picture is a 188x64 EMF in the VI's `WEMF` block. It is the only
  picture on that panel. Rendered, it shows:
  - a tray (horizontal bar) with three holders (boxes);
  - a tall line at the **end of the tray** (the tray reference point), with one
    arrow from it to a line through the **centre of holder 1** (Center Offset);
  - two further arrows between the **centres** of holders 1-2 and 2-3 (Center
    Separation).

So, along the tray, measured from the tray reference point:

```
holder_center(n) = Center Offset + (n - 1) * Center Separation     n = 1 .. N  (cm)
N <= min(Max # of Discrete Samples, 8)
```

The 1-based holder numbering is from the picture (holder 1 is the one nearest the
reference). How LabVIEW indexes its arrays internally (0- or 1-based `Tray #k`
entries) is not recovered.

Which physical end the tray reference point is on is set by the `Home & Tray Ref`
enum (Sample Handler Globals): Left-Hand Home & Left-Hand Tray Reference, Left-Hand
Home & Right-Hand Tray Reference, Right-Hand Home & Right-Hand Tray Reference, or
Right-Hand Home & Left-Hand Tray Reference. So the reference is not necessarily the
home-side end of the tray.

## How a holder becomes a track position (likely)

The diagrams (BDHc heap) cannot be decoded with pylabview 0.1.2. The type table
still shows which fields each diagram actually uses. I counted the heap types
(DTHP slice) whose flat type is the labelled scalar. A count above the
front-panel baseline (1 per typedef instance) means diagram wires or terminals
carry that field (script `heap_all.py`, method below).

| VI | Uses beyond baseline | Does not use |
|---|---|---|
| `Array Build/Build Position Array.vi` | `Center Separation` 29, `Center Offset` 6, `SQUID Pos` 2, `Mag Susc Pos` 11, `Leader/Trailer length` 6, `Max # of Discrete Samples` 2, `Tray #1..#3` and `Tray #k Max`, `Home & Tray Ref` 2 (case constant "Left-Hand Home & Right-Hand Tray Reference"), DAQ Type `Bkgnd #1/Leader/Sample/Trailer/Bkgnd #2/Zero MS`, case `"Discrete"` | `Tray Offset`, `Home Offset`, `Full Tray Length`, `Track Scale` |
| `Sample Handler/2G Sample Handler Position.vi` | `Scale` 31, `SQUID Pos` 8, `Mag Susc Pos` 8, `Home & Tray Ref` 3, `Pos/Neg` 7; outputs `Track Position`, `SQUID Position cm`, `MS Position cm`; constants 16777215 and 8388607 (24-bit two's complement) | `Tray Offset`, `Home Offset`, `Center Offset` |
| `Scan/Discrete Sample Selection.vi` | `Max # of Discrete Samples` (5 uses), constant 8, `Full Tray Length` (1 extra use), listboxes `Tray One/Two/Three` | `Center Offset`, `Center Separation` |
| `Scan/Status & Error Control.vi`, `Top Level/Long Core Control.vi` | `Home Offset` and `Tray Offset` (3 each), track-indicator drawing (`Update Track`) | — |
| Homing VIs (`Find Home*.vi`, `Go Home*.vi`, `Go To Home.vi`, `Go To.vi`) | `Home & Tray Ref`, `Pos/Neg`, `Scale`, `Next Position (step)` | No `Translation Data` and no offset inputs |

The likely reading is below.

1. `Build Position Array.vi` computes the measurement positions of discrete holders
   from `SQUID Pos` (or `Mag Susc Pos` for susceptibility), `Center Offset` and
   `Center Separation`, for the holders selected in `Measurement Data.Tray #k`. The
   sign comes from `Home & Tray Ref`. The likely form is
   `move_to(n) = SQUID Pos ± (Center Offset + (n-1) * Center Separation)`.
   The sign per `Home & Tray Ref` case is **unresolved**.
2. `Tray Offset` and `Home Offset` do not enter holder positions. They feed only
   the motion-indicator drawing and the setup pages.

## Homing and the zero position (likely)

- `Find Home Switch.vi` ends with SMC25 `H1`, which zeroes the position counter at
  the home switch (`reconstructions/SAMPLE_HANDLER_REVERSE_ENGINEERING.md`).
  Homing VIs take no Home Offset or Tray Offset input.
- `Position.vi` converts the 24-bit `VP` count to cm using `Scale`, `Pos/Neg` and
  `Home & Tray Ref` only. So **0 cm = counter 0 = tray in the homed position**.
- The `Set Up Sample Handler Positions.vi` help text supports this. It says all
  positions are measured from the tray reference point, and that the Load/Unload
  position "can be set to zero (at the Home switch)". A station position such as
  `SQUID Pos` is therefore how far the tray (its reference point) has travelled
  from the homed position when the reference point sits at that station.
- `Tray Offset` ("distance from the Home switch to the Tray reference point when
  the tray is in the home position") and `Home Offset` ("distance between the
  limit and home switch") describe the physical layout for the track indicator.
  They are not added to motion targets in any VI seen.

## Unresolved

1. The numeric site values of Center Offset, Center Separation, Max # of Discrete
   Samples, Full Tray Length, Tray Offset, Home Offset, Track Scale and the station
   positions. Get them from the old PC's `LONG CORE SETUP\LONG CORE.SET UP`, a
   screenshot of the old Set Up wizard, or a ruler on the tray.
   - In the setup file the 27-field `Translation Data` cluster is flattened
     big-endian and unpadded, 190 bytes long.
   - Field byte offsets within the cluster: Track Length +0, Track Scale +8, SQUID
     Pos +16, Unload Pos +72, Full Tray Length +80, Tray Offset +88, Home Offset +96,
     **Center Offset +104 (f64)**, **Center Separation +112 (f64)**, **Max # of
     Discrete Samples +120 (i32)**, Bkgnd #1 +124, Bkgnd #2 +132, 1-4 Pos +140..+152
     (i32), velocities +156..+180, Track Icon +188 (u16).
   - Where the cluster starts in the file is not recovered.
2. The sign of the holder offset relative to `SQUID Pos` for each `Home & Tray Ref`
   case, and whether `Tray #k` holds 0- or 1-based holder indices. Both need the
   `Build Position Array.vi` diagram: open it in LabVIEW 8.6 or later, or use a heap
   decoder for `BDHc`.
3. Where Discrete Sample Selection uses `Full Tray Length` (one diagram use).
4. The constant 8 is read from OCR, not from the binary heap.

## Note for the app (`long_core_gui/domain/twin.py`)

The docstring says `holder_offset_cm` is measured "from the top (home-end edge) of
the tray". LabVIEW measures it from the tray reference point, which is the tray end
chosen by `Home & Tray Ref`, not necessarily the home end. The defaults 5.0 cm and
10.0 cm are not LabVIEW values. LabVIEW ships no non-zero default. Default
`holder_count` = 8 matches the LabVIEW cap.

## Method (reproducible)

1. `.\.venv\Scripts\python.exe -m pip install "pylabview==0.1.2"` (the
   pyproject `extract` extra). Then for each VI:
   `python -m pylabview.readRSRC -x -i "<vi>" -m out.xml`. All 257 `.vi`/`.ctl`
   files were extracted into a scratch directory. 11 furnace VIs have no VCTP that
   pylabview can read; none of them carries `Translation Data`.
2. DFDS (default data and data-space constants) values were labelled through
   `VCTP/TopLevel` (TypeID to FlatTypeID). The 27-leaf `Translation Data` pattern
   (15xDBL, I32, 2xDBL, 4xI32, 4xDBL, U16) and the 8-leaf `Measurement Parameters`
   pattern were matched in every VI.
3. Heap usage: for TypeIDs in the `DTHP` slice (`IndexShift`..+`Count`), count
   those whose flat type is a given labelled scalar.
4. Readable strings in `FPHc`/`BDHc` (captions, help text, enum case labels) come
   from plain ASCII runs in the decompressed heap bins.
5. The `WEMF` block of `Set Up Sample Handler Discrete.vi` is a plain EMF (it
   starts with `EMR_HEADER`). It was rendered with .NET
   `System.Drawing.Imaging.Metafile` to PNG.
6. The decompressed `BDHc` bins were scanned for big-endian doubles of plausible
   size. None were found: constants inside the 8.6 heap format are not stored as raw
   f64 values.
