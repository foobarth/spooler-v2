---
sidebar_position: 15
---

# Storage

**Settings → Storage** is a read-only view of what Spooler keeps on disk, how much free space is left, and whether each printer reports its own storage. It needs the **maintenance** permission; the same summary is added to the diagnostics report for users with that permission.

## Disk space

The page shows the total, used and free space of the filesystem holding Spooler's data folder. Spooler warns when free space is low: below **1 GiB** or **5 % of the filesystem**, whichever is larger.

## Spooler files

Spooler's files are listed by class, with file count, total size and oldest/newest modification time:

- queue files and their preview pictures;
- temporary uploads;
- print pictures (snapshots);
- files attached to print requests;
- failure dataset pictures (zero when no dataset folder is set);
- forensic captures and saved sessions;
- raw debug dumps (only written when `SPOOLER_DEBUG_RAW=1`, owner-only and rotated at 8 MiB per printer);
- logs (Spooler logs to standard output; no log files are counted);
- plugin data and installed plugins;
- backups.

Missing folders count as zero files. Symlinks are not followed, and unreadable entries are counted without stopping the scan.

## Printer storage

For each printer you can see, Spooler shows total, used and free space and file count **only when that printer's protocol can report them**. Until a driver supports it, the page says **Not reported by this printer** instead of guessing or showing zero.

## Read-only for now

Nothing on this page deletes or cleans up files. Cleanup and retention policies are planned separately.
