# Changelog

## Unreleased — HDR and CLI extension

- Accelerate the parallel VMAF frame/timestamp scans with explicitly multithreaded FFprobe video decoders. Automatically divide available CPUs between the inputs, cap allocations at 16 threads per input, retain full decoded-timeline validation and report the decoder thread counts.

- Fix false CAMBI preflight failures by testing at the actual post-crop comparison dimensions instead of 192x108. Keep missing-metric validation and the fast default VMAF preflight.

- Run VMAF reference and distorted frame-count/timestamp checks in parallel, with labeled diagnostics and coordinated cancellation. Alignment requirements remain unchanged.

- Add the `tools` command to the main CLI (with backward-compatible standalone launcher) for source test-scene extraction with default 30-second clips, manual timestamps, even or content-varied automatic selection, stream-copy verification and a JSON manifest.
- Automatic crop now encloses all five sampled active picture rectangles instead of failing when samples disagree.

- Grouped CLI help, source inspection, SVT-AV1-HDR/tuning and validated parameter overrides.
- Per-input HDR10/HLG detection, resolved metadata and output verification.
- Experimental single-chunk Dolby Vision/HDR10+ with staged metadata and frame-count validation.
- Crop detection, scene settings, per-track audio modes, custom-model HDR VMAF and optional metrics.
- Extended retained-state serialization and new regression tests. See [HDR guide](docs/hdr.md) for integration limitations.


## Unreleased

- Add `--disable-temporal-filtering` for SVT-AV1 in both CLI syntaxes, with
  encoder capability checks and saved resume settings.
- Save verified video before VMAF compatibility/filter/model checks, preserving
  completed encodes even when optional analysis cannot start.
- Remove obsolete source copies and the stale checked-in distribution ZIP.
- Separate quick-start documentation, detailed guides, and historical records.
- Organize unit and integration tests with one runner and generated reports.
- Add automated checks and reproducible tagged release downloads.
- Preserve `av1an_helper.py` commands, media behavior, and saved workdirs.
- Remove the redundant `av1an_helper2.py` launcher; use `av1an_helper.py`.

## Recent fixes before repository cleanup

These were delivered as ordinary commits rather than numbered releases:

- [Fix delayed-audio preflight sampling](https://github.com/pyrte/av1an-helper/commit/cb92a06503a0bf1a9d7689f0212eba59e4060e9e).
- [Skip existing outputs and expose worker controls](https://github.com/pyrte/av1an-helper/commit/7c36e7a).
- [Keep the final VMAF frame across container timestamp rounding](https://github.com/pyrte/av1an-helper/commit/9992a3c).
- [Preserve source pixel aspect ratio](https://github.com/pyrte/av1an-helper/commit/1579bc3).
- [Match selected audio tracks across directory batches](https://github.com/pyrte/av1an-helper/commit/ae36ca4).
