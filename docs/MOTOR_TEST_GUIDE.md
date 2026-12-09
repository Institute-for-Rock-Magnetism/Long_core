# Motor test module: quick guide

The **Motor test** page (left sidebar, under SYSTEM) drives the SMC25 sample-handler motor on COM4 by itself. It sends no SQUID, degauss, IRM or other instrument commands. It covers every command that LabVIEW's `2G Sample Handler Driver.vi` and the `Track Utilities.vi` manual panel could send.

## How the page behaves

- **Connect** opens the port and reads only (`?`, `%`, `V…`). Nothing moves.
  - In hardware mode (desktop shortcut "Long Core MOTOR TEST (hardware)") it opens **COM4**.
  - Without `LONG_CORE_HARDWARE=1` it opens a simulated SMC25, so you can rehearse.
- **Every command that is not a read** opens a confirmation box. The box lists the exact frames, in order (for example `+\r  N200\r  G\r`). Nothing is sent unless you click **Yes**.
- **STOP (Q)** is a ramped stop. **ABORT (.)** stops immediately, like LabVIEW's stop button.
  - Both are sent at once, even in the middle of a move.
  - After either one, press **Refresh status** before the next move.
- **The command tabs stay greyed out until** you are connected, the status has been read, and you tick *Operator at the instrument, track clear…*.
- **The log under the tabs** shows every TX/RX exchange. Each batch is also saved as JSON in `%LOCALAPPDATA%\Institute for Rock Magnetism\Long Core Control\data\probes\`.
- **One motor session at a time.** If the Commissioning page's Track motor panel is open, close it first.
- **The Twin page** follows the motor live while you test (source "motor test").

## LabVIEW command → where it is on the page

| LabVIEW (Driver.vi / Track Utilities.vi) | Frame(s) sent | Motor test page |
|---|---|---|
| Model / ID query, Poll, Position.vi, Verify reads | `?` `%` `VP` `VG` `VN` `VI` `VO` `VA` `VD` `VB` `VM` | **Connect**, **Refresh status** (status grid) |
| Set ADV.vi: acceleration, deceleration, base, velocity | `A<n>` `D<n>` `B<n>` `M<n>` | **Speed & ramps** → Write settings. Read back with VA/VD/VB/VM. |
| Slow jog speed, hold | `J<n>` `CH<n>` | **Speed & ramps** → tick *send J* / *send CH* |
| Set ADV default (A50 D50 velocity 12000) | `A50` `D50` `M12000` | Preset button. M above 6000 needs `motor_test.max_speed` raised in the config. |
| Track Utilities *Go* (velocity 6000) | `M6000` then `P…` `G` | Preset *Track Utilities Go*, then **Stations** → Go to station, or **Move** → Absolute |
| Direction CW/CCW + relative steps + Go | `+`/`-` `N<steps>` `G` | **Move** → Relative move |
| Go & wait | `…` `GF` | Tick *Go & wait (GF)* on any move |
| Track Utilities *Absolute move - P* + *Go - G* | `P<position>` `G` | **Move** → Absolute move (target VP) |
| Station buttons (SQUID, Mag Susc, Bkgnd #1/#2, Stage #1/#2, Load/Unload, IRM) | `P…` `G` | **Stations** tab: select a row → Go to station |
| Station cm fields, *Done* (save) | none (config only) | **Stations** → Set station to current position / Edit cm… |
| Scale (steps per cm) | none (config only) | **Stations** → Scale → Save scale |
| Home / Find Home Switch.vi (A10 D10 velocity 1000, H1) | `A10` `D10` `B50` `M1000` `-` `H1` | **Home & limits** → Home (mode H1 or H0) |
| CW / CCW Limit Switch | `+`/`-` `S` | **Home & limits** → Slew + / Slew - (M must be ≤ 2000) |
| stop button | `.` | **ABORT (.)** |
| Stop (ramped) | `Q` | **STOP (Q)** |
| Set position register | `Z<n>` | **Advanced** → Set position register |
| Select axis/address, Crystal, Wait | `@<n>` `CX` `W` | **Advanced** → Driver.vi frames (for example `@0 CX W`) |

Two things in the LabVIEW Driver enum are not on the page:
- the pin-configuration forms, because their wire format was never recovered;
- the SQUID `Z…`/`S…` strings. On COM4 those would mean set-position and slew, so the transport refuses them.

## Test sequence (about 20 minutes)

Have someone at the instrument with a clear track and a hand on the hardware stop. Make sure nothing else holds COM4: close the Commissioning track panel and any other Long Core window.

1. **Rehearse in simulation (optional, 2 min).**
   - Launch the normal app without hardware mode.
   - Click through steps 3–9 below against the simulator.
2. **Launch hardware mode** with the "Long Core MOTOR TEST (hardware)" shortcut. It opens straight on Motor test.
3. **Connect.**
   - Expect controller *SMC35 rev 106*, Poll *0 normal*, a position VP, and Inputs VI ≈ `11111100`.
   - The log shows `TX ?\r  RX 35\r\n106\r\n` and so on.
   - Tick the operator checkbox.
4. **Gentle profile.**
   - Speed & ramps → preset *Gentle first test (A50 D50 B100 M500)* → **Write settings** → Yes.
   - The status grid shows `50 / 50 / 100 / 500`.
5. **First relative move, 100 steps.**
   - Move → Steps 100, Direction `+` → **Move** → Yes.
   - Watch which way the tray moves and that VP changes by +100.
   - Write down the physical direction of `+`.
   - Repeat with `-` to come back.
6. **Stop tests.**
   - Start a 2000-step move, then press **STOP (Q)** mid-move. The motor ramps down.
   - Press **Refresh status**.
   - Repeat with **ABORT (.)**. The motor stops at once.
7. **Go & wait.** Repeat a 100-step move with *Go & wait (GF)* ticked. The log shows `%` with *no reply (status inhibited)* until the motor stops.
8. **Absolute move.**
   - Move → Absolute → target = current VP + 500 → **Go**.
   - Then go back to the original VP.
9. **Home (H1).**
   - Home & limits → Direction `-`, which should lead toward the home switch: confirm against step 5.
   - **Home** → Yes.
   - The motor seeks the switch at M1000 and VP ends at 0. Reference now reads *homed this session*.
   - If the tray moves away from home, the page aborts after 200 steps. Choose `+` only if you saw that `+` leads home.
10. **Limit switches (optional).**
    - Speed & ramps: M ≤ 2000, for example 1000.
    - **Slew -** (or **+**) → Yes. The motor runs until the hard limit stops it, and the result says *limit reached*.
    - Refresh status, then Home again.
11. **Stations and scale (Track Utilities).**
    - With a ruler: move a known number of steps, measure the cm, and enter *steps ÷ cm* as **Scale** → Save scale.
    - Drive to each station position (Move tab).
    - Select the station row → **Set station to current position**.
    - Afterwards **Go to station** reproduces LabVIEW's station *Go*.
    - Saved values persist in the app config and show on the Twin.
12. **Speed presets.**
    - Optional: try *Track Utilities Go (M6000)* and *Go To Home (M5000)* on a station move.
    - Start with short moves.
13. **Advanced (only if needed).**
    - **Set position register (Z)** overwrites VP, for example 0 at a known mark. It clears the home reference.
    - **Driver.vi frames** sends setters such as `@0`, `CX`, `W`, `J20`, `P1500`, `+` one at a time and shows the poll after each one.
    - Avoid `CX` unless you know the board's crystal setting, because it can rescale every speed.
14. **Finish.**
    - Home the tray, **Disconnect**, close the app.
    - The JSON captures in `data\probes\` are the record of the session.

## If something looks wrong

| Message | What to do |
|---|---|
| "Refresh track status before more motion" | Press **Refresh status** after a STOP, ABORT, limit or error. |
| Poll `1`–`4` (illegal, out of range, invalid while moving, program only) | The controller rejected the last frame. The page stops there. Read the log line. |
| "hard limit encountered before end of move" | The tray hit a limit during a normal move. The page aborts. Refresh, then Home. |
| "moving away from home" | Wrong home direction. Use the other direction. |
| "STOP write failed" | Use the hardware stop, then press ABORT again. |
| Port error on Connect | Another program or window holds COM4. Close it and Connect again. |

Limits live in the config as `motor_test`: `max_speed` (default 6000, maximum 12000), `min_accel_decel` (10), `max_relative_steps` (170000). Edit `%LOCALAPPDATA%\Institute for Rock Magnetism\Long Core Control\config\application.json` to change them.
