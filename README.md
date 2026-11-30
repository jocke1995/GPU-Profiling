# GPU Frame Report

Drag a GPU capture onto the program and get a clear report in your browser:
how long the frame takes on the GPU, which passes cost the most, and the most expensive draws
and dispatches. Drag two captures onto it to see what got faster or slower.

Everything happens on your own computer. Nothing is uploaded.

## 1. Download (one time)

1. Open the **Releases** section of this repository (right side of the GitHub page).
2. Download **GPUFrameReport.exe** and put it anywhere, for example on your desktop.

There is nothing to install. The first time you run it, Windows may say it "protected your PC"
because the program isn't signed. Click **More info** and then **Run anyway**.

## 2. Use it

| You want | Do this |
|---|---|
| A report for one capture | Drag the capture file onto `GPUFrameReport.exe` |
| Compare two captures | Select both files and drag them onto `GPUFrameReport.exe` together (the older file counts as "before") |

The report opens in your browser and is saved next to your capture, as
`<capture>.report.html` (or `<capture>.compare.html` for a comparison).

## 3. Which files work

| File | What you need |
|---|---|
| **PIX GPU capture** (`.wpix`) | PIX on Windows installed. The program uses PIX to read the capture, which replays it on your GPU, so the first report for a capture takes a little while. |
| **Nsight GPU Trace** (`.ngfx-gputrace`) | The trace must have been **exported**, see below. Drop the trace file or its export folder. |
| **Exported event list** (`.csv`, `.tsv`, `.xls`) | Nothing. |

### Getting Nsight data

Nsight Graphics trace files can't be read by other programs, so Nsight needs to export the data:

1. In Nsight Graphics, start a **GPU Trace Profiler** activity.
2. Tick **Auto Export** before you capture.
3. Capture. Nsight writes an export folder next to the trace. Drop the trace (or that folder)
   onto `GPUFrameReport.exe`.

(Nsight *frame captures*, `.ngfx-capture`, contain no timing data and can't be used.)

## Your captures stay private

Captures can be confidential, so the program is built to keep them on your machine:

- **No network code.** The program has no code that can connect to the internet. Every build
  runs a check (`tools/check_offline.py`) that stops the build if any networking code appears.
- **The report is a single file** with everything inside it. It loads nothing from the internet,
  and it tells the browser not to either.
- **Files are only written next to your capture.** The report, plus a cached export
  (`<capture>.events.csv`) for PIX captures. Delete them whenever you like.
- **Nothing goes into git.** `.gitignore` excludes captures, exports and reports, so they can't be
  committed to this repository by mistake.
- The `.exe` is built by GitHub from the code in this repository (see the **Actions** tab), so
  what you download is exactly this code.

The optional Claude Code workflow below is different: it lets an AI read your reports. Only use
it with captures you're allowed to share with an AI service.

## Optional: deeper analysis with Claude Code

This repository is also a Claude Code skill (`SKILL.md`). It guides Claude through finding its way
in an unfamiliar renderer, capturing with PIX, and testing optimizations one at a time.
**This sends report contents (pass names, event names, timings) to Anthropic.** Check what your
employer allows before using it on a project's captures.

To use it, copy or link this folder to `%USERPROFILE%\.claude\skills\gpu-profiling\`.
The skill can also use the open-source [pix-mcp](https://github.com/elliotttate/pix-mcp)
server so that Claude can take PIX captures itself.

## For developers

The program is plain Python with no dependencies (3.10+):

```
python scripts/frame_report.py capture.wpix            # same as drag and drop
python scripts/pix_report.py summary capture.wpix      # Markdown report in the terminal
python scripts/pix_report.py diff before.wpix after.wpix
python scripts/pix_report.py --help                    # all options
```

`scripts/examples/` contains made-up data for testing. Every push to `main` rebuilds the `.exe`
and replaces the **latest** release.

Known limits:
- PIX and Nsight column names vary between versions. If a report shows no timings, open
  "Technical details" at the bottom of the report to see which columns were found.
- PIX GPU captures are replays and don't overlap work across queues. Async compute effects show
  up in PIX Timing Captures and Nsight GPU Trace, not in GPU captures.
