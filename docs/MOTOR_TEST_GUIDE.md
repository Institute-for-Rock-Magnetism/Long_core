# Motor page: quick guide

The **Motor** page (left sidebar, under Instrument) drives the SMC25 sample-handler motor on COM4 by itself. It sends no SQUID, degauss or other instrument commands. Everyday moves are in centimetres. The **Expert** tab still covers every command that LabVIEW's `2G Sample Handler Driver.vi` and the `Track Utilities.vi` manual panel could send.

## Page layout

- **Header.**
  - **Connect** opens the port and only reads (`?`, `%`, `V...`). Nothing moves.
  - Chips show the connection (Simulated motor / Live motor on COM4), the motor state (Idle, Moving, At a limit switch, ...), whether the motor is homed, and whether the scale is calibrated.
  - In hardware mode (desktop shortcut "Long Core MOTOR TEST (hardware)") Connect opens **COM4**. Without `LONG_CORE_HARDWARE=1` it opens a simulated SMC25, so you can rehearse.
- **Position panel.** Shows the tray position in cm, the raw step count, and a track bar with the stations and the tray marker.
- **Safety panel.**
  - **Stop** is a ramped stop (`Q`). **Abort immediately** stops at once (`.`), like LabVIEW's stop button. Both are sent at once, even mid-move.
  - **Ready to move**: tick it when you are at the instrument and the track is clear.
- **Control tabs.** They stay locked until you are connected, the status has been read, and Ready to move is ticked. A line above the tabs says what is missing.
- **Confirmations.** Every command that is not a read asks first, in plain words: what will move, how far, and how fast. The exact frames, in order (for example `+\r  N200\r  G\r`), are under **Show Details**. Nothing is sent unless you click **Send**.
- **Activity panel.** Switch between:
  - **Activity**: plain-language results, newest first.
  - **Serial traffic**: every TX/RX exchange. Each batch is also saved as JSON in `%LOCALAPPDATA%\Institute for Rock Magnetism\Long Core Control\data\probes\`.
  - **Controller registers**: VP, VG, VN, VI, VO and A / D / B / M.
- **One motor session at a time.** If the Commissioning page's track motor section is open, close it first.
- **The Twin page** follows the motor live while you test (source "motor test").

## Everyday controls

| Tab | Control | What it sends |
|---|---|---|
| Move | **Speed**: Slow (A50 D50 B100 M500), Normal (A10 D10 B100 M2000), Fast (A10 D10 B100 M6000) | The `A` `D` `B` `M` frames go in front of the move, only when the controller has a different profile |
| Move | **Jog distance** (1 mm, 1 cm, 5 cm, 10 cm, other) then **Toward home** / **Away from home** | `-`/`+` `N<steps>` `G`; steps = cm x scale, rounded to 10 |
| Move | **Station**, then **Go to station** | `P<steps>` `G` |
| Move | **Position** (cm), then **Go to position** | `P<steps>` `G` |
| Home and limits | **Find home** | `A10` `D10` `B50` `M1000` `-` `H1` (Find Home Switch profile) |
| Home and limits | **Run to home-end limit** / **Run to far-end limit** | `-`/`+` `S`, with the speed capped at 2000 steps/s |
| Stations | Scale, **Save scale**; select a row, then **Set to current position** or **Edit position...** | nothing (config only) |

Station and position moves count from the controller's position counter. Run **Find home** first in each session so the positions are real.

## LabVIEW command: where it is on the Expert tab

| LabVIEW (Driver.vi / Track Utilities.vi) | Frame(s) sent | Where |
|---|---|---|
| Model / ID query, Poll, Position.vi, Verify reads | `?` `%` `VP` `VG` `VN` `VI` `VO` `VA` `VD` `VB` `VM` | **Connect**, **Refresh** (Controller registers view) |
| Set ADV.vi: acceleration, deceleration, base, velocity | `A<n>` `D<n>` `B<n>` `M<n>` | Expert: A / D / B / M, **Write settings**. Read back with VA/VD/VB/VM. |
| Slow jog speed, hold | `J<n>` `CH<n>` | Expert: tick *Send J* / *Send CH* |
| Set ADV default (A50 D50 velocity 12000) | `A50` `D50` `M12000` | Preset button. M above 6000 needs `motor_test.max_speed` raised in the config. |
| Track Utilities *Go* (velocity 6000) | `M6000` then `P...` `G` | Move tab with speed Fast, or the Expert preset |
| Direction CW/CCW + relative steps + Go | `+`/`-` `N<steps>` `G` | Expert: Relative steps, **Move steps** |
| Go & wait | `...` `GF` | Expert: tick *Go and wait (GF)*; Stations: *Wait in the controller (GF)* |
| Track Utilities *Absolute move - P* + *Go - G* | `P<position>` `G` | Expert: Absolute target, **Go to VP** |
| Station buttons (SQUID, Bkgnd #1/#2, Stage #1/#2, Load/Unload) | `P...` `G` | Move: **Go to station**, or Stations: **Go to selected** |
| Home / Find Home Switch.vi (A10 D10 velocity 1000, H1) | `A10` `D10` `B50` `M1000` `-` `H1` | Home and limits: **Find home**, or Expert: Home with direction and mode H1/H0 |
| CW / CCW Limit Switch | `+`/`-` `S` | Home and limits: run to a limit |
| stop button | `.` | **Abort immediately** |
| Stop (ramped) | `Q` | **Stop** |
| Set position register | `Z<n>` | Expert: **Set register (Z)** |
| Select axis/address, Crystal, Wait | `@<n>` `CX` `W` | Expert: Driver.vi frames (for example `@0 CX W`) |

Two things in the LabVIEW Driver enum are not on the page:
- the pin-configuration forms, because their wire format was never recovered;
- the SQUID `Z...`/`S...` strings. On COM4 those would mean set-position and slew, so the transport refuses them.

## Test sequence (about 20 minutes)

Have someone at the instrument with a clear track and a hand on the hardware stop. Make sure nothing else holds COM4: close the Commissioning track section and any other Long Core window.

1. **Rehearse in simulation (optional, 2 min).** Launch the normal app without hardware mode and click through steps 3 to 9 against the simulator.
2. **Launch hardware mode** with the "Long Core MOTOR TEST (hardware)" shortcut. It opens on the Motor page.
3. **Connect.**
   - Expect controller *SMC35 rev 106*, status *Idle* and a position. Under Controller registers, Inputs VI is about `11111100`.
   - Serial traffic shows `TX ?\r  RX 35\r\n106\r\n` and so on.
   - Tick **Ready to move**.
4. **First jog.**
   - Move tab: Speed **Slow**, Jog distance **1 mm**, then **Away from home**, then **Send**.
   - Watch which way the tray moves. If *Away from home* moves it toward the home switch, stop here and note it.
   - Then **Toward home** to come back.
5. **Stop tests.**
   - Jog 10 cm, then press **Stop** mid-move. The motor ramps down. Press **Refresh**.
   - Repeat with **Abort immediately**. The motor stops at once.
6. **Find home.**
   - Home and limits: **Find home**, then **Send**. The motor seeks the switch slowly and the position ends at 0 cm. The header chip turns to *Homed*.
   - If the tray moves away from home, the page aborts after 200 steps. In that case use Expert: Home with direction `+`, only if you saw that `+` leads home.
7. **Go and wait (Expert).** Repeat a 100-step move with *Go and wait (GF)* ticked. Serial traffic shows `%` with *no reply (status inhibited)* until the motor stops.
8. **Position move.** Move: Position = current + 5 cm, then **Go to position**. Then go back.
9. **Limit switches (optional).** Home and limits: **Run to home-end limit**. The motor runs until the hard limit stops it. Refresh, then Find home again.
10. **Stations and scale (Track Utilities).**
    - With a ruler: move a known number of steps (Expert) and measure the cm. Enter *steps / cm* as **Scale**, then **Save scale**.
    - Drive to each station position. Select the station row, then **Set to current position**.
    - Afterwards **Go to station** reproduces LabVIEW's station *Go*. Saved values persist in the app config and show on the Twin.
11. **Fast speed (optional).** Try speed **Fast** (M6000, Track Utilities Go) on a short station move.
12. **Expert (only if needed).**
    - **Set register (Z)** overwrites the position counter, for example 0 at a known mark. It clears the home reference.
    - **Driver.vi frames** sends setters such as `@0`, `CX`, `W`, `J20`, `P1500`, `+` one at a time and shows the status after each one.
    - Avoid `CX` unless you know the board's crystal setting, because it can rescale every speed.
13. **Finish.** Find home, **Disconnect**, close the app. The JSON captures in `data\probes\` are the record of the session.

## If something looks wrong

| Message | What to do |
|---|---|
| "Refresh the status before the next move" | Press **Refresh** after a Stop, Abort, limit or error. |
| Status chip shows *Controller refused a command*, *Value out of range* or similar (poll `1` to `4`) | The controller rejected the last frame. The page stops there. Read Serial traffic. |
| "hard limit encountered before end of move" | The tray hit a limit during a normal move. The page aborts. Refresh, then Find home. |
| "moving away from home" | Wrong home direction. Use the other direction. |
| "The stop could not be written" | Use the hardware stop, then press Abort again. |
| "Could not connect" | Another program or window holds COM4. Close it and Connect again. |

Limits live in the config as `motor_test`: `max_speed` (default 6000, maximum 12000), `min_accel_decel` (10), `max_relative_steps` (170000). Edit `%LOCALAPPDATA%\Institute for Rock Magnetism\Long Core Control\config\application.json` to change them.
