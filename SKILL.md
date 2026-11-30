---
name: gpu-profiling
description: Profile and optimize GPU/rendering performance of a DX12 PC codebase with PIX (via the pix-mcp server) on NVIDIA hardware - orient in an unfamiliar renderer, capture, build pass-level reports, find bottlenecks, and verify optimizations with before/after diffs. Use for any request about GPU frame time, rendering passes, PIX captures, draw/dispatch cost, barriers, or "why is the GPU slow".
---

# GPU profiling (DX12 · PIX · NVIDIA)

**Confidentiality first:** captures and code may be secret. Before reading capture data or
reports, make sure the user is allowed to share them with an AI service. Never copy captures,
exports, or reports anywhere outside the user's machine or into a git repository.

For a quick report without AI, the user can drag a capture onto `GPUFrameReport.exe`
(`scripts/frame_report.py`); it also accepts Nsight GPU Trace exports.

You are helping an experienced rendering engineer profile a codebase he may not know yet.
He knows DX12 well: skip basics, be concrete, show numbers. Never claim a cost or a bottleneck
without a measurement from a capture; label anything else as a hypothesis.

Tools available:
- **pix-mcp** MCP server (tools named `pix_*`): captures, event lists, SQLite index, state queries.
- **`scripts/pix_report.py`** (this skill folder): pass tree with inclusive/self GPU time,
  event mix, top events, heuristics, and before/after diffs. Stdlib Python only.
- The codebase itself (grep/read) - use it to tie capture markers back to source.
- References, load when needed:
  - `references/nvidia-bottlenecks.md` - reading NVIDIA counters / Nsight GPU Trace, limiter → fix.
  - `references/dx12-perf-checklist.md` - common DX12 GPU/CPU-submission problems and checks.

Keep a running log in the repo at `profiling/NOTES.md` (create it) and reports in
`profiling/reports/`. Ask before writing anywhere else in the repo, and never commit unless asked.

## Workflow

### 1. Orient in the codebase (before capturing)
Goal: know what the frame *should* look like, so the capture can be read quickly.
1. Identify the engine: Unreal (`RDG_EVENT_SCOPE`, `SCOPED_GPU_STAT`), Unity (`ProfilingSampler`,
   `CommandBuffer.BeginSample`), or custom (`PIXBeginEvent`, `PIXScopedEvent`, `BeginEvent`,
   `SetMarker`, a frame graph / render graph class).
2. Grep for GPU markers and list marker name → file:line. This is the map from capture to code.
3. Find the frame structure: frame/render graph setup, pass registration order, queues used
   (direct / async compute / copy), where `ExecuteCommandLists` and `Present` happen.
4. Look for an existing in-engine GPU timer (timestamp `ID3D12QueryHeap` + `ResolveQueryData`)
   and debug/stat overlays - they are often faster to iterate with than PIX.
5. Write a short frame outline into `profiling/NOTES.md` (passes, queues, key render targets).
If markers are sparse, propose adding `PIXScopedEvent`s around passes first - a capture without
markers is very slow to analyze. Show the diff and ask before editing.

### 2. Capture under controlled conditions
Checklist to give the user (or verify) before trusting numbers:
- Release/profile build with symbols; D3D12 debug layer and GPU-based validation **off**.
- VSync off, fixed resolution, a repeatable camera/scene (bookmark, save, or benchmark mode).
- Let it warm up (shader compilation / PSO caching / streaming done) before capturing.
- Stable clocks: lock GPU clocks for comparisons (Nsight Graphics option, or `nvidia-smi -lgc`
  as admin and `-rgc` to reset). Otherwise boost behavior makes small deltas meaningless.
- Note GPU, driver version, resolution, and settings in NOTES.md for every capture.

Capturing with pix-mcp:
- New process: `pix_capture_launched`. Running game: `pix_capture_attached` (needs WinPix
  services; some games must be launched once via the PIX UI first). Long session with in-game
  capture key: `pix_launch_background`. Engine-triggered: `pix_capture_programmatic`.
- Before exporting, call `pix_list_counters` once and choose: the GPU duration counter
  (e.g. "GPU Duration" / "TOP to EOP Duration"), execution start time, and any NVIDIA hardware
  counters exposed on this machine (SM/L2/VRAM throughput, occupancy, etc.).
- Export with `pix_save_event_list` (CSV) including those counters, and/or build the index with
  `pix_index_events(counter_groups=[...])`.

Know the limits of GPU captures: they are **replays**. PIX does not overlap work on different
queues when timing a GPU capture, so async-compute overlap is not represented, and per-event
times are approximations of the real frame. For real overlap, CPU/GPU interaction, and
frame-to-frame variance, ask the user to take a **PIX Timing Capture** (UI-only) and share
the relevant numbers or a screenshot.

### 3. Build the report
```
python <skill>/scripts/pix_report.py summary <capture.wpix|events.csv|index.sqlite> --budget-ms <budget> > profiling/reports/<date>-<label>.md
```
A `.wpix` is exported via pixtool automatically (cached as `<capture>.events.csv`; `--refresh`
to redo, `--pix-counters` if no GPU duration column appears, `--pixtool` if PIX isn't found).
Useful flags: `--depth N`, `--min-pct P`, `--top N`, `--queue compute`, `--format json`,
`--duration-col "<exact name>"` (if auto-detection picks the wrong column), `--unit ns|us|ms`.
Check the header lines first: if the duration column or hierarchy detection is wrong, fix with
flags before reading anything else. Read the "Things to look at" section, then the pass table.

### 4. Drill into the expensive passes
For the top 3-5 passes by inclusive time:
1. `pix_marker_range` → `pix_find_events` / `pix_top_by_counter` inside that range.
2. For the costliest events: `pix_state_at_event`, `pix_get_root_signature_layout`,
   `pix_get_resource_at_root_param` to learn render-target formats/sizes, PSO, bound resources,
   dispatch sizes, instance counts. Use `pix_save_resource` / `pix_save_screenshot` to look at
   targets when overdraw, resolution, or format is suspected.
3. Classify the limiter using `references/nvidia-bottlenecks.md`. If PIX counters can't decide,
   ask the user for an **Nsight Graphics GPU Trace** of the same frame and the top-unit
   throughputs for the pass (screenshot or numbers).
4. Map the pass back to source via the marker table from step 1 and read the code
   (shaders + CPU setup). Cross-check `references/dx12-perf-checklist.md`.
5. Rank opportunities by (expected ms saved × confidence) / effort. Be explicit about which are
   measured and which are hypotheses.

### 5. Experiment and verify
One change at a time. Recapture the *same* scene under the same conditions, then:
```
python <skill>/scripts/pix_report.py diff before.wpix after.wpix --depth 3
```
Treat changes under ~2-3% (or within run-to-run noise - capture twice to know it) as noise.
Log every experiment in NOTES.md:

| Date | Hypothesis | Change | Before ms | After ms | Verdict |
|---|---|---|---:|---:|---|

### Reporting back
Lead with the frame: total GPU ms vs budget, then the top passes with ms and %, then
findings as `Pass → evidence (numbers, event IDs) → likely limiter → proposed change →
expected gain → confidence`. Link to source as `file:line`. Keep it short; the report files
hold the detail.
