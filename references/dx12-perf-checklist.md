# DX12 performance checklist

Go through the relevant section for a pass under suspicion. Every item is a hypothesis
until a capture or diff confirms it.

## Barriers and synchronization
- Many `ResourceBarrier` calls with 1 barrier each → batch them per pass boundary.
- Transitions back and forth (e.g. SRV → RT → SRV) within a frame without need.
- UAV barriers between independent dispatches (unnecessary serialization).
- Transitions to/from COMMON or GENERIC_READ "just in case" - can cause decompression/flushes.
- Split barriers (BEGIN_ONLY/END_ONLY) or Enhanced Barriers could hide latency where a resource
  is idle for a while.
- Wait-for-idle patterns: gaps in the GPU timeline right after barriers.
- Fence waits on CPU (`WaitForSingleObject` on fence events) inside the frame loop.

## Render targets and bandwidth
- Formats bigger than needed (RGBA16F where R11G11B10F would do; 32-bit depth+stencil when 16/24 fine).
- Full-screen passes that could be merged (read once, do more math).
- Resolution of expensive effects (SSAO, SSR, volumetrics, bloom chain) - half/quarter res?
- Clears vs. discards: use `DiscardResource` or a clear that the hardware can fast-clear;
  clearing to unusual values may defeat fast clears.
- Using UAV access on render targets / depth can disable hardware compression.
- MSAA resolves more often than needed.

## Geometry and draws
- Draw count and state changes: PSO switches, root signature changes, descriptor heap switches
  (`SetDescriptorHeaps` is expensive - should be rare).
- No depth prepass where overdraw is high, or a prepass that costs more than it saves.
- Shaders using `discard`/`clip` or writing SV_Depth in opaque passes (hurts early-Z).
- Missing LODs, culling (frustum, occlusion, small-object), or instancing/merging of tiny draws.
- Shadow cascades rendering too much: casters outside cascade, too high res, no caching of static casters.
- ExecuteIndirect with large max counts and low actual counts.

## Compute
- Thread group size not a multiple of 32; tiny dispatches that can't fill the GPU.
- Heavy atomics on one address; do a wave-level reduction (`WaveActiveSum` etc.) first.
- Groupshared memory bank conflicts; excessive groupshared limiting occupancy.
- Async compute that actually contends with the graphics work it overlaps (verify in a
  timing capture that overlap helps).

## Shaders
- Register pressure (low occupancy) from big unrolled loops or large arrays.
- Divergent branches on per-pixel data in hot shaders.
- Many dependent texture fetches; sampling the same texture repeatedly.
- Precision: FP16 (`min16float` / `-enable-16bit-types`) where quality allows.
- Shader permutations doing dead work (features compiled in but disabled).

## Memory and residency
- VRAM overcommit (check `IDXGIAdapter3::QueryVideoMemoryInfo` budget vs. usage): paging causes
  huge, spiky stalls that look like random slow frames.
- Uploads on the direct queue in the frame instead of a copy queue ahead of time.
- Placed vs. committed resources and heap churn during gameplay (allocation stalls).

## CPU / submission side (when the GPU is idle or starved)
- Command list recording on one thread; few, huge or many, tiny `ExecuteCommandLists`.
- PSO creation at runtime (hitches) - use a PSO cache / pipeline library.
- Frame latency settings (`SetMaximumFrameLatency`, waitable swapchain) causing bubbles.
- Present mode / VSync / fullscreen optimizations affecting measured frame time.
