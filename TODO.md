# TODO

## Photos of closed boulders

On hold until more storage is available. For now only the photo URLs are
stored (`picture_url`, `picture_url_800`, `picture_highlighted_url`,
`picture_zoom_url`).

**What we know (2026-11-27):**

- The photos of closed boulders are still online right after the take-down, and
  so are those of the oldest boulders in the database (opened 2026-08-05).
- Unknown: whether Arkose deletes photos weeks or months after a boulder is
  taken down. No ids of long-closed boulders to test with yet.
- Sizes (average over 8 photos): ~145 KB at 800 px, ~680 KB at full
  resolution. All 3506 current photos: ~0.5 GB at 800 px, ~2.4 GB at full
  resolution. A few hundred boulders close each week: ~50 MB/week at 800 px.

**Options:**

1. **Download the 800 px photo at closure** (recommended). The weekly update
   saves the photos of the boulders it just closed to `data/photos/`
   (git-ignored). The traffic stays close to today's, and it keeps the photos
   of the real training set (`training_set.final = 1`). 800 px is enough for a
   model, which usually works at 224-512 px.
2. **Keep the URLs and monitor.** Each week, the report checks with a few HEAD
   requests that the photos of boulders closed long ago still respond, and
   warns as soon as Arkose starts deleting them. This costs nothing, but photos
   deleted before the warning are lost.
3. **Download everything now** (~0.5 GB), then each new boulder. This puts the
   most load on Arkose's servers, which we wanted to avoid.

Options 1 and 2 can be combined: the monitoring would tell whether the
download can ever be dropped.

Photos belong to Arkose: personal use only, never publish them.
