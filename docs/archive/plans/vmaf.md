> Historical implementation record. Usage and current behavior are documented in the [main documentation](../../../README.md). Counts and source references below describe the original implementation checkpoint.

# VMAF option implementation plan

Status: implemented on 2026-10-08 in the helper; the refactored implementation now lives in `av1an_helper_core/vmaf.py` with both script names as shared launchers. Continuous full-video comparison, live processing progress, final statistics, normal encodes, recovery, and analysis-only workflows are implemented. See [current documentation](../../../README.md) for usage and test_vmaf.py for validation.

Implementation notes: comparison supports progressive SDR 8/10-bit YUV 4:2:0 and uses the shared yuv420p10le format. Every decoded presentation timestamp is checked alongside frame counts. After those checks, corresponding decoded frame indices use a comparison-only AVTB clock (`setpts=N`), preventing both mispairing and premature EOF from harmless container timestamp rounding. Original media timestamps remain unchanged. Analysis-only accepts specific files. Batches with normal encoding use per-output report names rather than one shared custom log path. Complete reports are published with the summary last; failure diagnostics remain in retained working files.

## CLI

| Argument | Proposed behavior |
|---|---|
| `--vmaf` | After encoding and container verification, compare every encoded video frame against the input reference using FFmpeg `libvmaf`. |
| `--vmaf-threads auto|max|N` | Default `auto`: use the explicit encoder worker count multiplied by encoder threads, capped at available logical CPUs. When workers are automatic (`0`), use all available logical CPUs. `max` explicitly selects all available CPUs. A positive integer supplies an explicit override. |
| `--vmaf-log PATH` | Optional human-readable statistics log path. Default: `<output-stem>.vmaf.log` beside the output. Raw frame JSON and a summary JSON use the same base name. |
| `--vmaf-only` (legacy); `vmaf REFERENCE DISTORTED` (current) | Compare `-i` with the existing `-o` without encoding, remuxing, or modifying the video. Implies `--vmaf`; no rate-control or audio-transcode arguments are required. |

Support `--vmaf` with normal encodes and completed-encode recovery. Both helper script names invoke the same package implementation. VMAF-specific arguments require VMAF mode. `--dry-run` prints the planned command, resolved thread count, and report locations without writing files.

Available CPUs: use Linux process affinity when supported, then `os.process_cpu_count()` when available, then `os.cpu_count()`, with a fallback of one CPU. Honor Linux container CPU quotas when detectable. Print the selected count and the reason. For `--workers 7 --threads 2`, auto uses 14 VMAF threads on a host permitting at least 14 logical CPUs. Count logical CPUs rather than promising a fastest thread count. This setting controls libvmaf workers; decoding and filtering also use CPU resources.

## Integration into the helper

1. Retain the original reference path before `prepare_selection()` changes the encoding input. In recovery, `selected-input.mkv` is a valid reference because its video was stream copied.
2. Before expensive video encoding, check that FFmpeg includes `libvmaf` and that the selected default model loads in a short comparison. Validate report paths and collisions. These checks occur only when VMAF is requested.
3. Encode, finalize metadata, and run the existing container checks.
4. Publish the verified encode. Then run VMAF against that final output. An analysis error must leave the completed video available; report clearly that encoding succeeded and VMAF failed.
5. Parse and validate the raw frame report, calculate statistics, print them, and write permanent reports beside the output (or at the requested log location).
6. Keep partial diagnostics and working files on failure or interruption. Treat an incomplete VMAF run as incomplete, never as a completed quality result. Terminate the VMAF process group on Ctrl+C. Completed encodes can be analyzed later with `--vmaf-only`.

`--vmaf-only` uses separate validation so existing output files are accepted and irrelevant audio/container preservation rules do not block a video comparison. It never changes the media file. Existing report files are protected unless `--overwrite` is requested; in this mode that flag applies to reports.

## FFmpeg comparison

Use the user's original/reference first and encoded/distorted video second. Give libvmaf the distorted stream first, reference second. Validate both decoded frame counts and every original presentation timestamp, normalizing starting offsets only for that validation. Then pair validated frames by decoded presentation index on a shared comparison clock, and explicitly use a shared supported pixel format. For the current 8-bit original / 10-bit AV1 case, use `yuv420p10le` for both comparison streams.

Example graph, with the calculated thread count substituted:

```sh
ffmpeg -hide_banner -nostdin -nostats \
  -i original.mkv -i encode.mkv \
  -filter_complex "[0:v:0]settb=AVTB,setpts=N,format=yuv420p10le[ref];[1:v:0]settb=AVTB,setpts=N,format=yuv420p10le[dist];[dist][ref]libvmaf=model=version=vmaf_v0.6.1:n_threads=14:n_subsample=1:log_fmt=json:log_path=vmaf.frames.json:shortest=1:repeatlast=0:ts_sync_mode=nearest[score]" \
  -map '[score]' -an -sn -dn -fps_mode passthrough \
  -progress pipe:1 -stats_period 1 -f null -
```

Run subprocesses with argument lists, not shell interpolation. Use a dedicated working directory and the fixed relative `log_path=vmaf.frames.json` so special characters in source/output paths do not require filter-language path escaping. Preserve FFmpeg stderr in the diagnostics log while parsing stdout progress separately; drain both streams to avoid deadlocks.

Preflight checks include matching dimensions, frame cadence, and compatible color characteristics. Do not silently resize, change FPS, tone-map HDR, or normalize a substantive timing difference. Record all comparison conversions in the report. Starting-PTS normalization addresses container offsets; it does not repair missing or reordered frames. Index alignment is permitted only after the complete original timelines match within the bounded rounding tolerance. Keep `shortest=1:repeatlast=0` to prevent padding, then require the scored count to equal both decoded counts. FFmpeg framesync can otherwise signal secondary EOF one comparison tick after its final timestamp, losing a valid primary final frame that rounds slightly later. Use known trustworthy counts when available; otherwise count decoded frames. Reject incomplete comparisons rather than accepting a plausible mean. Default to the standard `vmaf_v0.6.1` model and all frames (`n_subsample=1`); unsupported HDR/model cases receive an explicit error.

## Statistics

Read finite numeric `frames[*].metrics.vmaf` values from the finalized libvmaf JSON. Require a nonempty, complete sequence of scored frames. Use Python's standard library; no NumPy dependency.

| Statistic | Definition |
|---|---|
| Mean | Arithmetic mean of all scored frames. |
| Standard deviation | Population standard deviation, dividing variance by the scored frame count. |
| Minimum / maximum / median | Minimum, maximum, and median frame scores. |
| Percentiles | P0.1, P1, P5, P10, P50, P95, and P99, using linear interpolation at index `(N - 1) * q`. |
| 0.1%, 1%, and 5% lows | Mean of the lowest `max(1, ceil(N * fraction))` frame scores. These differ from percentile cutoff scores and are labeled separately. |
| Below-threshold percentages | Percentage of scored frames strictly below 95, 90, 80, and 70. |
| Worst frames | Five lowest-scoring frame indices, their scores, and source timestamps where available. |

These statistics are frame weighted. Record the exact definitions and tail sample counts, especially for short clips. Do not average window means without weighting their frame counts. Record source and encoded paths, model, FFmpeg/libvmaf versions, resolved thread count, comparison pixel format, frame count, duration, elapsed analysis time, analysis FPS, and completion status. Check the calculated mean against the raw report's pooled mean within its logging precision.

## Console and log output

The continuous-comparison default shows progress approximately once per second: compared frames, percentage when a reliable total is known, processing FPS, elapsed time, and ETA. Progress counts submitted/processed frames reported by FFmpeg, not scores already available to Python. Avoid implying that pending asynchronous VMAF work has already yielded scores. Non-interactive output uses periodic lines rather than carriage-return-only updates.

On completion, print the quality statistics before the helper exits, and save:

- `<output-stem>.vmaf.frames.json`: original libvmaf per-frame/pooled report.
- `<output-stem>.vmaf.summary.json`: derived statistics and reproducibility metadata.
- `<output-stem>.vmaf.log`: readable summary, comparison command, diagnostics, and progress records.

Reports must survive normal working-directory cleanup. Write complete reports through temporary files and publish only after parsing and validation. Record a clear incomplete/failed status in failure diagnostics; do not overwrite a completed summary with partial statistics.

Agreed display behavior: one continuous full-video comparison with live progress and final statistics. FFmpeg's current libvmaf filter writes score reports in its finalization function, not frame by frame; a JSON tailer cannot obtain a running mean from this command. Do not show fabricated running quality scores. Windowed comparisons and a separate streaming libvmaf backend are outside this implementation's scope.

## Iterative validation

1. Unit tests: known score arrays, population standard deviation, interpolated percentiles, tail means, strict thresholds, one-frame clips, empty/malformed/nonfinite metrics, duplicate/gapped frame indices, report naming/collisions, and thread selection with affinity/CPU count fallbacks.
2. Command tests: reference/distorted order, PTS/time-base normalization, common pixel format, all-frame scoring, no audio/subtitle mapping, progress parsing, paths containing spaces/quotes/brackets, dry-run no writes, and process cancellation.
3. Real FFmpeg/libvmaf checks: identical clips, a deliberately degraded clip, 8-bit reference versus 10-bit encode, nonzero starting timestamps, mismatched dimensions/cadence, dropped/truncated frames, and report mean agreement.
4. Workflow checks: normal encoding plus VMAF, recovery plus VMAF, analysis of an existing encode, missing libvmaf/model caught early, analysis failure retaining an already published encode, report protection, and permanent logs after cleanup.
5. Run the existing 76-test helper suite after implementation to check that adding optional analysis does not regress encoding, grain synthesis, track selection, surround remapping, or recovery.

Grain synthesis is now available in the helper. For comparisons of grain-enabled encodes, retain normal grain application during distorted-video decoding and record the grain settings and decoder behavior in the report. Grain-disabled diagnostic decodes should be labeled separately. Reconstructed statistical texture can differ from the source's pixel noise realization, so metrics support visual evaluation rather than establishing an ideal grain level by themselves.

## Sources and feasibility checks

- [Netflix's FFmpeg VMAF examples](https://github.com/Netflix/vmaf/blob/master/resource/doc/ffmpeg.md): distorted/reference order and timestamp synchronization.
- [FFmpeg's libvmaf implementation](https://github.com/FFmpeg/FFmpeg/blob/master/libavfilter/vf_libvmaf.c): filter options, supported pixel formats, finalization-time pooled scores and report output.
- [FFmpeg progress option](https://ffmpeg.org/ffmpeg.html): machine-readable subprocess progress.
- [Python CPU availability APIs](https://docs.python.org/3/library/os.html): affinity and process CPU-count support.

Local planning checks found the libvmaf filter available in FFmpeg 9.0.1. A six-second, 144-frame synthetic comparison completed using the proposed graph, shared 10-bit comparison format, and 14 libvmaf threads. Progress updates arrived while the JSON file did not yet exist; the report became available at completion and contained all 144 frame scores. This validates the command and the distinction between progress availability and score availability. It is a feasibility check, not an implementation test of a new helper option.
