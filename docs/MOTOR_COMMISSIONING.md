# SMC25 track motor commissioning

Use the **Track motor** panel on the **Commissioning** page. At the instrument,
clear the track and locate the physical stop. Start Long Core Control with
`LONG_CORE_HARDWARE=1` for COM4 at 1200 baud, 8N1. Without the flag the panel
uses the simulator.

0. **Read status.** Click **Refresh** and check for ID 35, revision 106, on
   this instrument. Record the position (VP), poll, remaining steps, input
   bits and profile. Inspect the track before proceeding if the position,
   switches or idle status are unexpected. A refresh consumes the pending
   poll code. [Live COM4 capture](../reconstructions/sample_handler/SMC25_PROBE_2026-12-08.md)
1. **Set a slow profile.** Tick **Operator at the instrument, track clear,
   ready to press STOP**. Set A=50, D=50, B=100 and M=200 pulses/s for the
   first test, subject to the configured limits. Confirm **Set profile**
   and check all four readbacks.
2. **Stage 100 steps away from home.** Verify clear travel in the `+`
   direction, select `+` in **Move direction**, enter 100 steps and confirm
   **Stage move**. Check that VN reads 100 and VP is
   unchanged. Staging writes direction and distance without issuing GO.
3. **Move 100 steps.** Check the signed travel and `G\r` in the **GO**
   confirmation. Keep a hand near STOP while it moves. Verify that the
   first `+` move increased VP by exactly 100 steps. Use **STOP (Q)**
   for a ramped stop or **ABORT (.)** for an immediate stop. Use the physical
   stop if the controller does not respond or motion is unsafe.
4. **Move back in the `-` direction.** Stage and verify another 100 steps,
   then confirm GO. Check that VP returns to its starting value.
5. **Establish home.** If the track is clear in the `+` direction, stage,
   verify and execute moves totaling 1000–2000 steps in that direction to
   give the `-` home a visible approach. Keep each move within the configured
   commissioning limits. Check that **Home direction (toward home switch)**
   is set to the expected direction, `-`. Selecting `+` requires a separate
   confirmation. In the **Home (H1)** confirmation, check the current VP
   and that VP should decrease toward 0 for `-`. H1 starts immediately
   and may travel much farther than the test move. Watch the switch and
   keep the stop within reach. After a hard limit or a moving-away abort,
   click **Refresh** and check the status before any further motion.
   Check the completion message for poll 5 and VP 0. The
   service accepts a one-step VP tolerance. A subsequent refresh may show
   poll 0 because the worker already read poll 5.
6. **Measure steps/cm.** With a ruler fixed alongside the track, record
   initial and final ruler positions and VP readings over safe, staged
   moves. Divide the absolute change in VP by the measured centimeters.
   Repeat in both directions and record the measured scale and direction.

Close the track session when finished. The workspace `probes/` folder
contains the command and reply captures. The input-bit mapping and scale
remain instrument measurements. [LabVIEW reconstruction](../reconstructions/SAMPLE_HANDLER_REVERSE_ENGINEERING.md)

## Calibrate the track

This step measures LabVIEW's **Set Up Sample Handler Configuration** values
(**Scale**, **Track Length**, **Home Offset**, **Pos/Neg**) and the Track
Utilities station positions. Until you finish it, those values are
placeholders: the **Track setup** page lists them, the Motor page refuses
**Go to** targets that depend on them, and a run on the instrument is refused
with that list.

Every position is the position of the **tray reference point**, the tray edge
at the home end. LabVIEW measures every station and holder from it: Center
Offset is "As measured from the tray reference point (cm)"
([evidence](../reconstructions/sample_handler/DISCRETE_HOLDER_GEOMETRY.md)).

Start Long Core Control with `LONG_CORE_HARDWARE=1`. Open **Motor**, connect,
read the status and tick **Operator at the instrument, track clear, ready to
press STOP**. Then open the **Calibrate track** tab. Press the steps in order.
Each move shows its exact SMC25 frames and asks first. Nothing runs on its
own, and **STOP (Q)**, **ABORT (.)** and the physical stop stay live
throughout.

1. **Read inputs here.** With the tray away from every switch, read VP and
   the VI input word. This is read-only. Its bits are the baseline for the
   switch mapping.
2. **Scale.** Fix a ruler beside the track. Choose a step count (1000 by
   default) and press **Move away from home**. Read the travel off the ruler,
   enter it and press **Record ruler reading**. Do the same with **Move
   toward home**. The Scale is the step count divided by the measured cm,
   averaged over both directions. The tab warns until both directions are
   recorded.
3. **Find home (H1).** The controller counts from VP 0 at the home switch
   (Find Home.vi dispatches on Home Switch Type).
4. **Run to home-end limit.** The SMC25 slews (`S`) until the limit switch
   stops it (poll 7, HARD_LIMIT). The tab records the VP as VP_near, together
   with the VI word.
5. **Run to far-end limit.** As step 4, in the other direction. The tab
   records VP_far.

   For the most precise limit reading, do what LabVIEW's Find LS.vi does:
   jog about 1 cm back, set Slow speed and run to the same limit again. The
   tab keeps the latest reading (Find LS.vi: A50 D50 V2000, then back up 1000
   steps at A20 D20 V1000 and slew again at A10 D10 V1000;
   [evidence](../reconstructions/sample_handler/2G_Sample_Handler_Find_LS/)).
   If it reports Wrong LS (6507) or Both LS Open, stop and inspect the
   switches.
6. **Results.** The tab shows:
   - **Track Length** = |VP_far − VP_near| / Scale, "the distance between
     limit switches".
   - **Home Offset** = |VP_home − VP_near| / Scale, "the distance between the
     limit and home switch".
   - **Pos/Neg**: VP_far > VP_near means VP grows away from home, which
     LabVIEW calls "negative" (Position.vi). The opposite reads "positive".
     The tab takes the sign from the readings, so a home-end limit below
     VP 0 is handled.
   - **Switch bits**: the VI bit that changed at home, at the home-end limit
     and at the far-end limit. A bit is saved only when exactly one bit
     changed and no other switch shares it. With home on a limit switch, the
     bits stay unmapped and you enter them by hand.

   **Save to Translation Data** asks first. It then stores the values as
   measured, with the date and the VP readings as their source, and the
   twin redraws at once. Placeholder stations keep their fraction of the new
   length. A taught station beyond the new length refuses the save until you
   teach it again. A rehearsal saved from the simulated SMC25 is marked
   *simulated* and still counts as missing for the instrument.

**Teach the stations.** Find home again first, so positions count from the
home switch. Open the **Stations** tab. Jog the tray until its reference
point sits at the station: start with the SQUID, where the sensor reading of
a point source is largest. Select the row and press **Set SQUID here** (the
button names the selected station). This stores the current VP as cm. It
sends nothing to the motor. The table shows IN (cm / 2.54, as Track Utilities
does), cm, steps and Placeholder/Taught/Simulated. Teaching is refused before
Find home, and for a position beyond a limit switch.

**Track setup page** (the **Track setup** button on the Motor page, or Go > Track setup).
Every LabVIEW Set Up value has its LabVIEW label,
unit, an **Entered** tick and a status: Placeholder, Site record, Measured,
Entered or Simulated. Velocities show the SMC25 speed (cm/s × Scale),
capped at `motor_test.max_speed`. LabVIEW's last move left M 5235 steps/s in
the controller
([probe](../reconstructions/sample_handler/SMC25_PROBE_2026-12-08.md)), so
one velocity × Scale should give about that. The holder layout (5.0 / 20.0 /
8) is inferred from the IRM database and marked **Site record: verify**.
Measure it with a ruler before you tick it
([evidence](../reconstructions/sample_handler/SITE_SETUP_VALUES.md)).

**Out-of-travel targets are refused, not clamped.** A move, a holder at the
SQUID or a Go to position that needs the tray reference beyond a limit
switch stops with a message naming the target and the travel. This holds in
the simulator and on the instrument. The simulated SMC25 puts its home and
limit switches where the Translation Data says, so the whole procedure can
be rehearsed without the instrument.

Field meanings:
[DIGITAL_TWIN_LABVIEW_EVIDENCE.md](DIGITAL_TWIN_LABVIEW_EVIDENCE.md),
section 2. Station names and units:
[Track Utilities](../reconstructions/sample_handler/Track_Utilities/front_panel.txt).
Holder gaps: [Truncate Tray Array.vi](../reconstructions/scan/Truncate_Tray_Array/diagram_page0.txt).
