# Full-video VMAF

[Documentation index](README.md) · [Installation](../README.md)

Run the commands below from the repository root, or use the launcher’s full path.

## HDR and additional metrics

The standard SDR model remains the default. For matching 10-bit BT.2020 PQ
video, explicitly select `--metrics vmaf-hdr,cambi,psnr,ssim --vmaf-model PATH`
with a compatible HDR model and FFmpeg/libvmaf build. Extra features are
optional. Manual reference cropping is available on standalone comparisons;
attached VMAF uses the resolved encode crop. See [HDR quality analysis](hdr.md#hdr-quality-analysis).
The following SDR defaults and frame validation guarantees still apply.

When CAMBI is requested, the three-frame synthetic feature preflight uses the
actual comparison dimensions after the reference crop. This avoids false
missing-feature errors caused by the old 192x108 preflight input, which was
too small for CAMBI. The preflight log records its geometry. Requested
metrics must still produce finite per-frame scores; a genuinely unsupported
feature or resolution remains an error. Standard VMAF keeps the small
synthetic preflight.

## Full-video VMAF
Append `--vmaf` to a normal encode, recovery, or resume command. The helper publishes the verified video before checking VMAF input compatibility, libvmaf support, and the standard `vmaf_v0.6.1` SDR model with a short synthetic comparison. If these checks or the subsequent analysis fail or are interrupted, the completed encode remains available, diagnostics are retained, and the helper exits with status 1 or 130. Invalid settings and unsafe or conflicting report paths are still rejected before encoding. Analyze the saved video later with:

```sh
python3 av1an_helper.py vmaf 'original.mkv' 'existing.av1.mkv' --threads auto
```

This mode requires only Python, FFmpeg with libvmaf and framesync `ts_sync_mode` support, and ffprobe. It accepts existing media without CRF, bitrate, audio transcode, or encoding container requirements. `--overwrite` in this mode replaces reports only. Reference and distorted files must differ. Select specific files; directory comparisons are unsupported.

`encode --vmaf-threads auto` uses explicit `--workers * --threads`, capped at available logical CPUs; automatic workers (`0`) use all available CPUs. `max` also selects all available CPUs. An integer overrides the count without capping. CPU detection tries process affinity, `os.process_cpu_count()`, then `os.cpu_count()`, and falls back to one CPU. Detectable Linux cgroup quotas, including inherited limits, cap availability. The console records the count and reason. Decoding and filtering also consume CPU resources.

Both streams use `yuv420p10le`. The default SDR model supports progressive SDR 8/10-bit YUV 4:2:0; the explicit HDR model path requires 10-bit PQ BT.2020. Dimensions, known sample aspect ratios (SAR), nominal cadence, and explicit color characteristics must agree. SAR is compared as an exact fraction, so `160:177` and `320:354` are equivalent. A genuine mismatch reports, for example, `reference SAR 160:177; distorted SAR 1:1` with a stream-copy repair hint. Unknown SAR remains permissible, but the log and summary explicitly record that aspect compatibility could not be established. HDR with the default SDR model, other pixel formats, interlacing, and substantive timing differences produce an error; no resizing, FPS conversion, deinterlacing, or tone mapping is performed. Missing color tags are assumed compatible and recorded. Two FFprobe decodes run concurrently to check both streams’ frame counts and every presentation timestamp before scoring. Available logical CPUs (including affinity and detectable cgroup quotas) are automatically divided between the two video decoders, capped at 16 threads per decoder to limit buffering. For example, 16 available CPUs request eight decoder threads per input. The decoder thread count is independent of the libvmaf scoring thread choice and is recorded in the log and summary. No decode shortcuts or frame sampling are used. Both must finish successfully; the helper cancels both checks if interrupted and cancels the other if either fails. This still requires two complete decoding passes, but overlaps them to reduce waiting. Speedup depends on storage bandwidth and available CPU cores. Each check has labeled progress and separate diagnostics merged into the VMAF log; the summary includes the elapsed frame-check time. Starting offsets and small container timestamp rounding are accepted. Only after those checks pass, corresponding frames are paired by decoded presentation index on a comparison-only AVTB clock (`setpts=N`). This prevents harmless timestamp rounding from mispairing frames or ending analysis before the final pair. Original media timestamps remain unchanged, and the reports retain original source timestamps. Every frame is scored (`n_subsample=1`), padding is disabled, and the final score count must match both decoded counts.

If an older helper reports one fewer scored frame despite matching decoded counts, update the helper and rerun `vmaf` against the existing encode. Re-encoding is unnecessary. The helper still rejects genuinely dropped frames, timing drift, and incomplete score reports; it does not waive the frame-count check.

Progress lines show FFmpeg processed frames, percentage, average processing FPS, elapsed time, and ETA. Scores are available only after FFmpeg finalizes the comparison, so there is no running mean. On completion the console displays arithmetic mean, population standard deviation, min/max/median, interpolated P0.1/P1/P5/P10/P50/P95/P99 cutoffs, separate 0.1%/1%/5% low means with sample counts, percentages strictly below 95/90/80/70, and the five worst frame indices with source timestamps. Statistics are frame weighted and their definitions appear in the reports.

The default permanent reports beside `existing.av1.mkv` are:

- `existing.av1.vmaf.frames.json`: original libvmaf frame and pooled report.
- `existing.av1.vmaf.summary.json`: validated statistics, paths, versions, threads, conversions, duration, analysis time/FPS, and grain decoder behavior.
- `existing.av1.vmaf.log`: readable summary, exact command, progress, FFmpeg diagnostics, and reproducibility metadata.

Use `--vmaf-log '/path/to/quality.log'` to produce `quality.log`, `quality.frames.json`, and `quality.summary.json`. Existing reports require `--overwrite`; aliases of source/output media, symlinks, and colliding report names are rejected. Batches with `--vmaf` use per-output names. Reports are staged and published only after complete frame validation and pooled-mean agreement, with the completion summary published last. Failed/interrupted runs retain the working directory and an explicit incomplete status in `vmaf.log`; existing completed summaries survive analysis failure. Successful reports survive working-directory cleanup. `--dry-run` shows the command, thread count, and paths without writing files or running a model comparison.

Film grain uses normal FFmpeg decoder grain application. Grain settings from the current encode or a validated reuse manifest are recorded. Standalone analysis and legacy recovery without provenance report original encoder settings as unknown. Reconstructed grain may differ from source noise, so use quality metrics alongside visual evaluation.

Implementation references: [Netflix's FFmpeg examples](https://github.com/Netflix/vmaf/blob/master/resource/doc/ffmpeg.md), [FFmpeg libvmaf implementation](https://github.com/FFmpeg/FFmpeg/blob/master/libavfilter/vf_libvmaf.c), [FFmpeg progress documentation](https://ffmpeg.org/ffmpeg.html#toc-Generic-options), and [Python CPU APIs](https://docs.python.org/3/library/os.html#os.process_cpu_count).
