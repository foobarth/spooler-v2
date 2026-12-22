---
sidebar_position: 16
---

# Help test Klipper and Prusa

Spooler's support for **Klipper (Moonraker)** and **Prusa (PrusaLink)** printers is experimental: it was written against their documented APIs, but hardly anyone has tried it on a real printer yet. If you have one, an hour with the checklist below tells us what works and what doesn't. Report what you find on [issue #19](https://github.com/spooler-v2/spooler-v2/issues/19).

## Before you start

- Install Spooler as described in [Getting started](getting-started.md). A test install on any computer on the same network as the printer is fine; it doesn't have to be the machine you normally use.
- Add the printer under **Settings → Printers**, with the type **Klipper (Moonraker)** or **Prusa (PrusaLink)** and the details from [Add your printers](getting-started.md#add-your-printers).
- Use a print you don't mind losing for the pause, resume and stop steps, and keep an eye on the printer while you test.

Spooler only reads from the printer, except when you press a control, upload a file or start a print.

## What should work

Go through the list and note, for each line, whether it works, doesn't, or works partly (and how).

| What to check | Where | What you should see |
|---|---|---|
| Connection | Printer card | The card shows the printer as online within a few seconds, and comes back by itself after the printer or Spooler restarts |
| State | Printer card | Idle, printing, paused and finished match what the printer shows |
| Temperatures | Printer card | Nozzle and bed, current and target, close to the printer's own display |
| Progress and time left | Printer card, during a print | The progress bar moves; the time left is roughly right |
| Layer | Printer card, during a print | **Klipper only:** current and total layer. Prusa doesn't report layers to Spooler |
| File list | The folder button on the card | The files on the printer's storage, with sizes |
| Upload | Folder button → upload | A small `.gcode` (or `.bgcode` on Prusa) appears in the printer's file list. Try it once without starting it, and once with **start** |
| Start | Folder button → start | The printer starts the file you picked |
| Pause and resume | Printer card, during a print | The printer pauses, and carries on where it stopped |
| Stop | Printer card, during a print | Spooler asks you to confirm, then the printer stops the print |
| Delete | Folder button → delete | The file disappears from the printer's storage |
| History | **Statistics and history** | The finished, stopped or failed print is listed with its file name and duration |

## What isn't there yet

These are known to be missing for both types, so there's no need to report them:

- the camera on the printer card and print pictures;
- the light and **Automatic light**;
- **Advanced control** and calibration;
- the speed control, which shows during a print but only the Centauri Carbon printers act on it.

If one of these would make Spooler useful for your printer, say so in your report: it helps decide what comes next.

## Report what you found

Post a comment on [issue #19](https://github.com/spooler-v2/spooler-v2/issues/19) with:

- the printer model, and its firmware (Prusa) or Klipper and Moonraker versions;
- your Spooler version (shown in the footer) and how you installed it;
- the checklist with what worked, what didn't, and what you saw instead.

When something doesn't work, attach the **diagnostics report**: press **Report bug** in the footer, read the report, then copy or download it. Spooler removes IP addresses, serial numbers, printer names, MAC addresses and access codes from it.

:::warning[Keep your keys out of it]
Leave out your printer's address, your PrusaLink or Moonraker API key, and screenshots that show them. Nobody needs them to help.
:::
