# Reading NVIDIA GPU limiters

Use with PIX hardware counters (when exposed for the installed GPU/driver) or an
Nsight Graphics **GPU Trace** of the same frame. Counter names differ between tools and
architectures; match by meaning, and say which names you mapped.

## The method: speed-of-light (SOL) / "top units"
Every unit reports throughput as % of its peak for the selected range (pass or event).
1. Find the unit with the highest throughput %.
2. **One unit high (roughly > 60-80%)** → that unit is the limiter. Optimize work for that unit.
3. **Everything low (< ~40-50%)** → not throughput-bound: latency, low occupancy, small
   workloads, idle gaps, synchronization (barriers / waits / wait-for-idle), or CPU starvation.
   Check SM occupancy, warp stall reasons, and gaps in the timeline before touching shaders.
4. Re-measure after each change - removing one limiter exposes the next.

## Units → typical causes → typical fixes

| Unit (Nsight names vary) | Means | Common causes | Typical fixes |
|---|---|---|---|
| SM throughput / issue active | ALU/instruction bound in shaders | heavy math, unrolled loops, divergent branches, expensive transcendentals | simplify math, precompute/LUT, FP16 where safe, reduce divergence, move work to lower frequency (vertex/compute, lower res) |
| L1TEX / texture throughput | texture/L1 traffic bound | many samples, anisotropic/trilinear on everything, poor locality, large formats | fewer taps, smaller formats (BC*, R11G11B10), mips, better access patterns, gather, cache in groupshared |
| L2 throughput | L2 traffic bound | random access, atomics, big UAV traffic | improve locality, tile work, reduce atomics (wave-level reduction first) |
| VRAM / DRAM throughput | memory bandwidth bound | fat render targets, overdraw with blending, full-screen passes at full res, poor compression | smaller RT formats, merge full-screen passes, lower res + upsample, depth prepass / early-Z, keep color compression intact |
| CROP / ROP | color output / blending bound | heavy blending, many MRTs, 64-bit formats, overdraw | fewer/smaller MRTs, cut overdraw, sort front-to-back for opaque, avoid needless blending |
| ZROP | depth/stencil test/write bound | huge overdraw, depth writes in many passes | depth prepass done well, coarse culling, avoid disabling early-Z (no discard/depth-write in PS when avoidable) |
| PD / VAF / PES / VPC (primitive pipeline) | geometry front-end bound | high triangle counts, tiny triangles, fat vertex formats, poor index reuse | LODs, culling (frustum/occlusion/cluster), meshlets, compact vertex formats, optimize index order |
| RASTER / PROP | rasterization bound | many tiny or very large triangles, conservative raster | LODs, avoid sub-pixel triangles |
| Low everything, low occupancy | latency bound | high register count, large groupshared, small dispatches (< a few hundred thread groups), long dependent memory chains | lower registers/groupshared, larger/merged dispatches, thread group size a multiple of 32 (warp), more ILP |
| Low everything, gaps between work | sync/CPU bound | barriers causing wait-for-idle, fence waits, tiny submissions, CPU not feeding GPU | batch barriers, remove redundant transitions, fewer larger ExecuteCommandLists, check CPU timing capture |

## Warp stall reasons (Nsight shader profiler / GPU Trace)
- **Long scoreboard**: waiting on memory (L1TEX/VRAM) → improve locality, prefetch, more occupancy.
- **Short scoreboard**: waiting on shared memory / special math → bank conflicts, MUFU-heavy code.
- **Barrier**: `GroupMemoryBarrierWithGroupSync` imbalance → restructure work per group.
- **Math pipe throttle / MIO throttle**: specific pipe saturated → spread instruction mix.
- **Not selected / selected**: healthy, SM is busy - real ALU bound.

## Sanity checks before concluding
- Is the pass even significant (> ~3-5% of frame)? Don't optimize noise.
- Same resolution, settings, clocks as the baseline?
- GPU capture replay serializes queues; overlap effects need a Timing Capture or GPU Trace.
- Ray tracing passes: check BVH build/refit cost separately from trace cost.
