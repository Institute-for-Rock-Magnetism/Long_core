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
