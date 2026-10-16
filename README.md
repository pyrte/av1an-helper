# av1an helper

`av1an_helper.py` encodes a specific video or a directory of videos with av1an and retains your selected audio tracks (all by default). Select SVT-AV1 or libaom, speed, one-pass quality or two-pass VBR, native grain synthesis, audio tracks, audio copying or Opus VBR, and optional full-video VMAF analysis. Directory batches encode files sequentially; workers still parallelize chunks within the current file.

Requires **Python 3.10+**, **av1an**, **FFmpeg**, **ffprobe**, and the selected encoder executable: **SvtAv1EncApp** or **aomenc**. No Python packages need installing. Put the executables on `PATH`. For Matroska output the helper prefers **mkvmerge** when available and otherwise uses FFmpeg. It checks mkvmerge startup before encoding and exercises its muxer in the auxiliary-track preflight. Select `--concat ffmpeg` to use FFmpeg explicitly. Av1an selects an available chunk method; `--chunk-method hybrid` explicitly selects the FFmpeg-based method if VapourSynth source plugins are unavailable.

## Installation and commands

Clone the repository to install the helper and its complete package:

```sh
git clone https://github.com/pyrte/av1an-helper.git
cd av1an-helper
python3 av1an_helper.py --help
```

For a private repository, authenticate Git with a GitHub account or SSH key that has access. Update an existing checkout with `git -C /path/to/av1an-helper pull --ff-only`; this updates both launchers and the package together. Clone into a new directory when replacing a manually copied installation, and retain the old directory until the new checkout has been verified.

Keep either launcher alongside the complete `av1an_helper_core/` directory. Both `av1an_helper.py` and `av1an_helper2.py` call the same package implementation. Copy the launchers and package together when deploying to another machine; copying a launcher alone is insufficient. No third-party Python packages need installing.

```text
av1an_helper.py encode INPUT (-o FILE | --output-dir DIR) (--crf QUALITY | --video-bitrate KBPS)
av1an_helper.py vmaf REFERENCE DISTORTED [--threads auto|max|N]
av1an_helper.py resume WORKDIR [-o FILE] [--concat auto|mkvmerge|ffmpeg]
av1an_helper.py recover WORKDIR [-o FILE]
```

Use `--help` for command summaries and `encode --help-all` for batch and advanced settings. Legacy invocations using `-i` / `-o` still work; see the compatibility notes below. A fresh encode requires exactly one rate-control setting: `--crf` selects one pass, and `--video-bitrate` selects two-pass VBR. Quality, bitrate, audio, grain, and concurrency defaults retain their existing meanings.

## Usage

Run these commands from the directory containing the script, or replace the script name with its full path. Quote filenames containing spaces.

Encode a directory using the same settings for every video:

```sh
LC_ALL=C LANG=C python3 av1an_helper2.py encode '/path/to/input videos' \
  --output-dir '/path/to/encoded videos' \
  --speed 3 --video-bitrate 1700 \
  --audio opus --audio-tracks 0 --audio-bitrate 240k --opus-remap-surround \
  --workers 7 --threads 2 --chunk-method bestsource
```

`Episode 01.mkv` becomes `Episode 01.av1.mkv` in the output directory. Add `--recursive` to scan subdirectories and preserve their relative folder structure. Use `--output-format webm` or `mp4` to change the directory output container, and `--output-suffix '_svt'` to produce names such as `Episode 01_svt.mkv`. `--output-suffix ''` keeps the original filename stem. These commands also work with `av1an_helper.py`; both script names use the same implementation.

Encode a specific file:

```sh
python3 av1an_helper2.py encode 'input.mkv' -o 'output.mkv' --crf 28
```

The positional input accepts an existing file or directory. Use `-o` for an explicit output filename and `--output-dir` for a directory, including new directory names containing a dot. A specific file can also use `--output-dir`, with the same automatic naming rules. Directory inputs require `--output-dir`; videos are not joined into a single output file. Legacy `-o` directory inference is preserved only in the legacy syntax.

Directory discovery recognizes `.mkv`, `.mp4`, `.webm`, `.mov`, `.m4v`, `.avi`, `.mxf`, `.wmv`, `.flv`, `.ts`, `.mts`, `.m2ts`, `.mpg`, `.mpeg`, `.vob`, `.ogv`, `.ogm`, `.3gp`, and `.ivf`, regardless of extension case. Other files and hidden files/directories are ignored. Recursive scanning does not follow directory symlinks. If the output directory is inside the input directory, it is excluded from discovery. A batch requires different input/output roots; a specific file may output to its own parent directory with a different filename.

All output paths are checked before the first encode. Filename collisions, blocked output directories, and outputs that alias any source are rejected. Fresh encodes skip files whose output already exists unless `--overwrite` is set, so rerunning a directory batch continues with the remaining files. Skips are logged and counted separately in the batch summary; they are successful no-ops, including when every output exists or `--fail-fast` is set. Skipped files are not probed, encoded, or analyzed with VMAF, and their outputs and reports are left alone. Each remaining file retains the existing container, metadata, audio-selection, and layout checks. Numeric audio selections adapt across the batch using the reference tracks described below.

By default a batch continues after a file fails, prints the failed inputs and a final summary, and exits with status 1 if any file failed. Use `--fail-fast` to stop on the first failure. Ctrl+C stops the batch immediately with status 130. `--dry-run` previews every planned file without creating outputs. Resume/recovery working-directory options require a specific file rather than a directory batch.

One-pass SVT-AV1 quality with Opus VBR audio:

```sh
python3 av1an_helper.py encode "input.mkv" -o "output.mkv" \
  --encoder svt-av1 --speed 6 \
  --crf 28 \
  --audio opus --audio-bitrate auto
```

Two-pass libaom VBR with a 3000 kbps video target:

```sh
python3 av1an_helper.py encode "input.mkv" -o "output.mkv" \
  --encoder libaom --speed 4 \
  --video-bitrate 3000 \
  --audio opus --audio-bitrate 192k
```

Two-pass SVT-AV1 VBR while copying all audio:

```sh
python3 av1an_helper.py encode "input.mkv" -o "output.mkv" \
  --encoder svt-av1 --speed 8 \
  --video-bitrate 4000 \
  --audio copy
```

Append `--dry-run` to probe tracks and print the av1an command without encoding or creating output files. Audio encoder/muxer compatibility is exercised during a real run before video encoding; a dry run performs structural checks only.

Keep only the first and third audio tracks:

```sh
python3 av1an_helper.py encode "input.mkv" -o "output.mkv" \
  --crf 28 --audio copy --audio-tracks 0,2
```

`--audio-tracks` uses **zero-based audio indices**, counting only audio tracks, rather than the absolute stream IDs shown by ffprobe. The printed track summary shows both numbers. `--audio-tracks 2,0` puts original audio track 2 first and track 0 second in the output; `--audio-tracks none` removes all audio; `--audio-tracks all` is the default. Add `--dry-run` to an ordinary command with the default selection to inspect all available audio tracks before choosing them.

In a directory batch, a numeric selection automatically records a reference from the **first unskipped file that passes probing and input validation**. It records the selected titles and languages in requested order and the complete ordered audio structure (titles, languages, codecs, channel counts/layouts, sample rates, and default/forced flags). Earlier failed files follow the normal batch failure policy. The reference stays fixed even if that file later fails encoding, and lasts only for this batch. Single-file commands, `all`, `none`, resume, and recovery keep their existing selection behavior.

Later files with the same audio structure use the recorded indices. When the structure changes, the helper searches for each selected title, ignoring case and extra whitespace and requiring the recorded language when known. A blank/missing title uses `handler_name` when available. Missing or ambiguous title matches fall back to **all audio tracks in that selection's recorded language**, which may include commentary or alternate mixes. Successful title matches are kept. Each fallback expands in source audio order at its position in the requested list, and duplicate indices are removed while preserving first occurrence. ISO 639-2 language aliases are equivalent. Missing, blank, and `und` languages cannot support fallback; if a title cannot be resolved and no usable language fallback exists, that file fails before encoding.

The printed plan reports the reference file, structure changes, match/fallback reasons, and resolved indices with titles and languages. `--dry-run` performs the same matching without writing files. Kept tracks retain the current file's metadata, and retained job manifests save that file's resolved indices for resume/recovery. Tracks with identical recorded structure cannot be distinguished if their contents are swapped without metadata changes.

Copy/Opus settings apply only to kept tracks. Discarded tracks do not undergo layout or audio-codec compatibility checks. Invalid indices, duplicates, and malformed lists fail before encoding. The original default/forced flags are retained; if you discard the default track, the helper does not assign a new default.

Selecting a list or `none` first creates a **temporary stream-copy remux** with the requested tracks, because av1an does not expose supported audio mapping options. This copies the source video and other retained streams without re-encoding them and requires additional disk space and I/O. The default `all` selection skips this step. When no audio remains, a final stream-copy remux restores source subtitles, attachments, chapters, and global metadata that av1an would otherwise omit.

## Options

The default `encode --help` shows common settings, including `--workers` and `--threads`; `encode --help-all` includes every option in the table. Advanced options remain usable without a separate enable flag.

| Encoding option | Meaning / default |
|---|---|
| `-o`, `--output` | Explicit `.mkv`, `.webm`, or `.mp4` output file; mutually exclusive with `--output-dir` |
| `--output-dir` | Directory output with automatic naming; created during execution |
| `--crf` / `--video-bitrate` | Choose exactly one: encoder-specific one-pass quality, or two-pass video target in integer **kbps** |
| `--encoder` | `svt-av1` (default) or `libaom`; libaom maps to av1an's `aom` |
| `--speed` | SVT preset 0–13, default 6; libaom good-mode speed 0–6, default 4; installed SVT limits are checked |
| `--audio` | `copy` (default) or `opus`; applies only to kept tracks |
| `--audio-tracks` | `all` (default), `none`, or ordered zero-based indices such as `2,0`; batches dynamically match titles/languages, with all tracks of a recorded language as fallback |
| `--audio-bitrate` | Opus bits/s per track: `auto` (64 kbps/channel), `192k`, `0.5m`, or `192000`; requires explicit `--audio opus` |
| `--vmaf` | Analyze every frame after publishing verified media |
| `--dry-run` | Probe and show plans without creating media, reports, directories, or manifests |
| `--overwrite` | Replace existing outputs/reports only after their checks complete |
| `--recursive` | Batch: scan subdirectories and preserve relative structure |
| `--output-format` | Directory container: `mkv` (default), `webm`, or `mp4`; if supplied for a file, must match its extension |
| `--output-suffix` | Directory stem suffix: `.av1` by default; `''` keeps original stems |
| `--fail-fast` | Stop a batch on its first failure; otherwise continue and summarize |
| `--film-grain` | Native encoder-specific grain level `0..50`; default 0/off |
| `--grain-denoise` | Opt in to denoising the encoded base; requires positive grain |
| `--opus-remap-surround` | Explicitly relabel side surround as back surround without mixing; requires Opus |
| `--workers` | Av1an workers: `auto` (default), a positive integer, or `0` as an auto alias |
| `--threads` | Per-worker encoder setting, default 2: SVT `--lp` parallelism level (1–6 on recent versions), or libaom thread count (1–64) |
| `--bit-depth` | YUV 4:2:0 output: `10` (default) or `8` |
| `--chunk-method` | Optional explicit av1an source/chunk method; otherwise automatic |
| `--concat` | `auto` (default), `mkvmerge`, or `ffmpeg`; explicit mkvmerge requires Matroska |
| `--vmaf-threads` | Attached analysis: `auto`, `max`, or positive integer; requires `--vmaf` |
| `--vmaf-log` | Readable report path; JSON reports share its base; custom path requires one input |
| `--keep-temp` | Keep successful workdirs; failed workdirs are always retained |

`vmaf --threads` controls libvmaf threads and defaults to available CPUs. It accepts only analysis, report, dry-run, overwrite, and temp-retention options. `resume` and `recover` load settings from a saved manifest; both accept output override, optional VMAF, and publication controls. Only `resume` exposes `--concat`. Encoder, quality, audio, and grain changes are rejected by the reuse commands.

CRF and speed values are encoder-specific; equal numbers do not imply equal quality or encoding speed. Libaom's public `--crf` option maps to `--end-usage=q --cq-level=...`. Its one-pass quality mode is explicitly selected even though av1an normally defaults aom to two passes.

VBR targets are approximate video averages, not total file bitrate or a maximum. Av1an performs its two passes per chunk; this does not provide the same global bit allocation as a monolithic whole-file two-pass encode. Audio and container overhead increase final file size. Opus uses unconstrained VBR (`-vbr on`), so its actual bitrate can differ from the requested target.

## Encoding CPU and memory usage

`--workers` sets the number of chunks encoded simultaneously. The default `auto` passes `--workers 0` to Av1an, which estimates a worker count rather than adjusting it to observed CPU usage. Its current SVT heuristic assumes roughly six logical CPUs per worker and also applies an estimated RAM limit. Thus, 16 available logical CPUs can produce only two workers even when CPU and memory capacity remain unused. The selected count appears in Av1an's `Queue ... Workers ...` output. See [Av1an's worker-selection code](https://github.com/rust-av/Av1an/blob/master/av1an-core/src/lib.rs).

Set both options explicitly to retain your concurrency settings when changing commands. For a 1080p SVT encode in a container with 16 logical CPUs and 12 GB RAM, start by testing `--workers 4 --threads 2`, then increase workers while checking sustained encoding FPS, memory use, and swapping. More workers are useful only while throughput improves. Changing these arguments requires a new invocation; it does not reconfigure an active encode.

For SVT, the helper forwards `--threads N` as `--lp N`. Recent SVT versions use levels 1–6, which control threads and picture buffers together; the value is not a literal thread count or CPU limit. Higher levels can increase both CPU and RAM use. For libaom, `--threads N` maps directly to its thread-count setting. See [SVT's thread-management documentation](https://github.com/AOMediaCodec/SVT-AV1/blob/main/Docs/Parameters.md#1-thread-management-parameters).

## Full-video VMAF

Append `--vmaf` to a normal encode, recovery, or resume command. The helper checks libvmaf and loads the standard `vmaf_v0.6.1` SDR model with a short synthetic comparison before encoding. It publishes the verified video before analyzing it. If analysis fails or is interrupted, the completed encode remains available and the helper exits with status 1 or 130. Analyze it later with:

```sh
python3 av1an_helper.py vmaf 'original.mkv' 'existing.av1.mkv' --threads auto
```

This mode requires only Python, FFmpeg with libvmaf and framesync `ts_sync_mode` support, and ffprobe. It accepts existing media without CRF, bitrate, audio transcode, or encoding container requirements. `--overwrite` in this mode replaces reports only. Reference and distorted files must differ. Select specific files; directory comparisons are unsupported.

`encode --vmaf-threads auto` uses explicit `--workers * --threads`, capped at available logical CPUs; automatic workers (`0`) use all available CPUs. `max` also selects all available CPUs. An integer overrides the count without capping. CPU detection tries process affinity, `os.process_cpu_count()`, then `os.cpu_count()`, and falls back to one CPU. Detectable Linux cgroup quotas, including inherited limits, cap availability. The console records the count and reason. Decoding and filtering also consume CPU resources.

Both streams use `yuv420p10le`. Comparison currently supports progressive SDR 8/10-bit YUV 4:2:0. Dimensions, known sample aspect ratios (SAR), nominal cadence, and explicit color characteristics must agree. SAR is compared as an exact fraction, so `160:177` and `320:354` are equivalent. A genuine mismatch reports, for example, `reference SAR 160:177; distorted SAR 1:1` with a stream-copy repair hint. Unknown SAR remains permissible, but the log and summary explicitly record that aspect compatibility could not be established. HDR, other pixel formats, interlacing, and substantive timing differences produce an error; no resizing, FPS conversion, deinterlacing, or tone mapping is performed. Missing color tags are assumed compatible and recorded. A full ffprobe decode of both streams checks frame counts and every presentation timestamp before scoring; this adds two decoding passes. Starting offsets and small container timestamp rounding are accepted. Only after those checks pass, corresponding frames are paired by decoded presentation index on a comparison-only AVTB clock (`setpts=N`). This prevents harmless timestamp rounding from mispairing frames or ending analysis before the final pair. Original media timestamps remain unchanged, and the reports retain original source timestamps. Every frame is scored (`n_subsample=1`), padding is disabled, and the final score count must match both decoded counts.

If an older helper reports one fewer scored frame despite matching decoded counts, update the helper and rerun `vmaf` against the existing encode. Re-encoding is unnecessary. The helper still rejects genuinely dropped frames, timing drift, and incomplete score reports; it does not waive the frame-count check.

Progress lines show FFmpeg processed frames, percentage, average processing FPS, elapsed time, and ETA. Scores are available only after FFmpeg finalizes the comparison, so there is no running mean. On completion the console displays arithmetic mean, population standard deviation, min/max/median, interpolated P0.1/P1/P5/P10/P50/P95/P99 cutoffs, separate 0.1%/1%/5% low means with sample counts, percentages strictly below 95/90/80/70, and the five worst frame indices with source timestamps. Statistics are frame weighted and their definitions appear in the reports.

The default permanent reports beside `existing.av1.mkv` are:

- `existing.av1.vmaf.frames.json`: original libvmaf frame and pooled report.
- `existing.av1.vmaf.summary.json`: validated statistics, paths, versions, threads, conversions, duration, analysis time/FPS, and grain decoder behavior.
- `existing.av1.vmaf.log`: readable summary, exact command, progress, FFmpeg diagnostics, and reproducibility metadata.

Use `--vmaf-log '/path/to/quality.log'` to produce `quality.log`, `quality.frames.json`, and `quality.summary.json`. Existing reports require `--overwrite`; aliases of source/output media, symlinks, and colliding report names are rejected. Batches with `--vmaf` use per-output names. Reports are staged and published only after complete frame validation and pooled-mean agreement, with the completion summary published last. Failed/interrupted runs retain the working directory and an explicit incomplete status in `vmaf.log`; existing completed summaries survive analysis failure. Successful reports survive working-directory cleanup. `--dry-run` shows the command, thread count, and paths without writing files or running a model comparison.

Film grain uses normal FFmpeg decoder grain application. Grain settings from the current encode or a validated reuse manifest are recorded. Standalone analysis and legacy recovery without provenance report original encoder settings as unknown. Reconstructed grain may differ from source noise, so use quality metrics alongside visual evaluation.

Implementation references: [Netflix's FFmpeg examples](https://github.com/Netflix/vmaf/blob/master/resource/doc/ffmpeg.md), [FFmpeg libvmaf implementation](https://github.com/FFmpeg/FFmpeg/blob/master/libavfilter/vf_libvmaf.c), [FFmpeg progress documentation](https://ffmpeg.org/ffmpeg.html#toc-Generic-options), and [Python CPU APIs](https://docs.python.org/3/library/os.html#os.process_cpu_count).

## Picture proportions and existing encodes

Encode, resume, and recovery preserve a known original source SAR before publishing, with or without VMAF. If assembly drops or changes it, the shared finalizer restores it in a stream-copy remux, combined with any other required metadata repairs. It checks the original stored dimensions and re-probes the result for exact SAR equality. A muxer that drops or approximates the ratio causes verification to fail before publication; diagnostics remain in `finalization.log` in the retained working directory. Audio-selection intermediates do not replace the original video's expected SAR. Unknown source SAR does not imply square pixels or trigger a repair. Malformed explicit source ratios fail before encoding.

For an already-published encode, repair a separate copy before running analysis. This metadata repair assumes corresponding, unresized pictures; it cannot reverse a stretch baked into the pixels. Probe both files and confirm matching stored width and height and a known original SAR:

```sh
ffprobe -v error -select_streams v:0 \
  -show_entries stream=width,height,sample_aspect_ratio,display_aspect_ratio \
  -of json 'original.mkv'
ffprobe -v error -select_streams v:0 \
  -show_entries stream=width,height,sample_aspect_ratio,display_aspect_ratio \
  -of json 'existing.av1.mkv'
```

Compute the exact display aspect ratio (DAR) from the original metadata: `DAR = width / height * SAR`. FFmpeg's [`-aspect` option](https://ffmpeg.org/ffmpeg.html#Video-Options) takes DAR. For example, **only if** the probe shows 708x480 and SAR 160:177, DAR is 4:3. Compute it for your actual source:

```sh
DAR=$(python3 - 'original.mkv' <<'PY'
import json, subprocess, sys
from fractions import Fraction
from av1an_helper_core.media import parse_aspect_ratio
info = json.loads(subprocess.check_output([
    'ffprobe', '-v', 'error', '-select_streams', 'v:0',
    '-show_entries', 'stream=width,height,sample_aspect_ratio', '-of', 'json', sys.argv[1]]))
video = info['streams'][0]
sar = parse_aspect_ratio(video.get('sample_aspect_ratio'))
if sar is None:
    raise SystemExit('Source SAR is unknown; no repair ratio can be inferred.')
dar = Fraction(video['width'], video['height']) * sar
print(f'{dar.numerator}:{dar.denominator}')
PY
)
```

Run the computation from the helper directory. After it succeeds, stream-copy to a new filename in a container compatible with the retained tracks, check that repaired SAR equals the original exactly, then analyze that copy:

```sh
ffmpeg -nostdin -i 'existing.av1.mkv' -map 0 -map_metadata 0 -map_chapters 0 \
  -c copy -aspect:v:0 "$DAR" -n 'existing.av1.repaired.mkv'
ffprobe -v error -select_streams v:0 \
  -show_entries stream=width,height,sample_aspect_ratio,display_aspect_ratio \
  -of json 'existing.av1.repaired.mkv'
python3 av1an_helper.py vmaf 'original.mkv' 'existing.av1.repaired.mkv'
```

Review audio/subtitle dispositions after a manual remux, especially when no retained audio track is default. Standalone VMAF never repairs media, and its `--overwrite` flag only replaces reports.

## Audio layout and output checks

Opus preserves both channel count and the declared speaker positions. Supported layouts are **mono, stereo, 3.0, quad, 5.0, 5.1, 6.1, and 7.1**. Mono/stereo use Opus mapping family 0; surround uses family 1. Every track is resampled to 48 kHz in Opus mode. Auto bitrates are 64k for mono, 128k for stereo, 384k for 5.1, and 512k for 7.1.

Unknown layouts and unsupported variants such as **`5.1(side)`** are rejected by default before encoding video. They cannot be preserved exactly with this Opus mapping. Use `--audio copy` to keep the original layout, or add **`--opus-remap-surround`** to explicitly map `5.0(side)` → `5.0` and `5.1(side)` → `5.1`. This uses FFmpeg's `channelmap` filter: front-left, front-right, center, and LFE (when present) keep their channels; side-left/right are relabeled as back-left/right. All five or six channels remain separate, with no downmix or mixing. The output speaker labels change, and Opus encoding remains lossy. Other unknown/unsupported layouts are still rejected. The helper does not infer speaker positions solely from channel count or use mapping family 255, which would lose layout information.

## Film grain synthesis

Enable native grain estimation with either encoder, in CRF or two-pass VBR mode:

```sh
python3 av1an_helper2.py encode 'DBZ sample.mkv' -o 'DBZ sample grain.av1.mkv' \
  --encoder svt-av1 --speed 4 --crf 24 \
  --film-grain 8 \
  --audio copy --workers 2 --threads 2 --bit-depth 10
```

`--film-grain 0` is the default and leaves the original video parameters unchanged. A positive level enables modeling of source grain and signaling of AV1 grain parameters for playback. Omitting `--grain-denoise` avoids applying the dedicated grain denoiser to the source frames being encoded; the encoder's other processing remains in effect. Add `--grain-denoise` to encode a denoised base while signaling reconstructed grain. The level is an estimation/denoising control, not a percentage or grain-opacity slider. Equal levels do not promise the same result across encoders or versions.

SVT receives `--film-grain N --film-grain-denoise D`; libaom receives `--denoise-noise-level=N --enable-dnl-denoising=D`. The helper requires the compiled native controls and FFmpeg's AV1 `trace_headers` support. Before the main encode it exercises a short controlled noisy fixture with the requested encoder settings, mode, and bit depth. Unsupported or ignored controls fail before the main video work; failed preflight diagnostics remain in `grain-preflight.log` in the retained working directory. Identical build/settings within a directory batch reuse a successful capability check. `--dry-run` prints the controls and describes the checks without encoding or writing files.

After assembly and any metadata remux, a sample of up to 16 video packets is checked for sequence grain signaling. Active grain can vary by source frame, so frames for which the estimator finds no usable noise model are accepted. The printed sample count is not a full-video grain coverage measurement. `grain-verification.json` records the sample in the working directory; use `--keep-temp` to retain successful diagnostics. Existing metadata, audio, duration, and frame checks still apply.

Manifest-based resume loads the original grain level and denoise setting. Legacy resume requires both to be supplied as before. Changing either setting is rejected. Resume skips the capability encode and reuses completed chunks. Recovery preserves the retained AV1 stream and checks sampled grain signaling through its remux; it cannot apply new grain. Recovery's signaling check also requires FFmpeg's AV1 `trace_headers` support.

For an extremely grainy animation transfer, compare identical short samples with grain off, then levels `4`, `8`, and `12` with denoising off. Separately try denoising at `4` or `8`. Hold speed and CRF constant and inspect moving playback for softened ink lines, lost background texture, exaggerated grain, and changes at cuts. These are trial settings for an unseen source; synthesis reconstructs a statistical texture, and neither exact grain preservation nor a specific size reduction is promised. Check a sample in the actual player with grain application enabled before encoding a directory. Source cadence correction/deinterlacing and external grain tables are outside this option.

References: [SVT parameters](https://gitlab.com/AOMediaCodec/SVT-AV1/-/blob/master/Docs/Parameters.md), [libaom's grain modeling path](https://aomedia.googlesource.com/aom/+/refs/heads/main/av1/encoder/encoder.c). The original design and verification record are in [film grain documentation](#film-grain-synthesis).

## Audio and output verification

For a `5.1(side)` source and a 240 kbps Opus target, use:

```sh
--audio opus --audio-tracks 0 --audio-bitrate 240k --opus-remap-surround
```

Bare bitrate numbers are **bits per second**: `240` is 240 bits/s, while `240k` is 240,000 bits/s (240 kbps).

The input must contain exactly one video stream, with no cover-art video or data streams. Inputs with multiple video streams need to be remuxed to the intended stream first. Inputs without audio are supported.

Before video encoding, a short audio/container preflight checks the requested transcode and metadata. The completed file is probed to check AV1 video, dimensions, audio codec/count/layout, audio language/title/default/forced flags, subtitle codec/count, attachment filenames and SHA-256 content hashes, chapter count, and duration within 0.25 seconds. Attachment order, MIME labels, and codec labels may change during muxing without changing attachment content. For example, mkvmerge can normalize `application/x-truetype-font` to `font/ttf`, changing ffprobe's codec label from `ttf` to unknown. The helper accepts that normalization only when filenames and content hashes still match. Missing or changed attachments and missing subtitles are restored from the input using a final stream-copy remux, then checked again. Av1an's frame-mismatch checks remain enabled. Duration checks catch gross timing errors; they do not prove perceptual A/V synchronization for every source.

The audio sample normally covers 0.25 seconds and extends to 0.25 seconds after the latest selected audio track starts, relative to the container's start time. This includes delayed tracks: a fixed cutoff can leave an E-AC-3 track with only a container header and no packets, causing ffprobe to report no speaker layout. The preflight requires audio packets from every selected track and still verifies the exact layout; it does not infer layouts from channel counts. Only the sample duration changes; source audio timing and final encode settings are preserved. If an older helper fails with `expected speaker layout stereo, got None`, update the helper package and rerun the original encode command.

For Matroska input and `.mkv` output, auxiliary container compatibility is established by the existing Matroska headers. The audio sample omits subtitles and attachments: sparse subtitles and packetless attachments can otherwise cause FFmpeg to scan far beyond the sample duration and hit the 60-second preflight timeout. The final encode retains those streams and verifies them before publication. When no audio is selected, already compatible Matroska auxiliary tracks need no sample. Changes to another container still exercise the auxiliary-track muxer. FFmpeg preflight output, sample duration, and failures are retained in `audio-preflight.log` inside the working directory.

ISO 639-2 language aliases such as `fra`/`fre` are considered equivalent. MP4 audio track titles are written and checked as handler names, using a final stream-copy remux when necessary.

Matroska is the most flexible output for preserving tracks. WebM requires Opus/Vorbis audio and WebVTT subtitles and cannot retain attachments. MP4 rejects attachments and any audio/subtitle/metadata combination the muxer cannot preserve. Incompatible combinations fail the preflight; select `.mkv` to retain more source features.

Fresh encodes skip an existing output unless `--overwrite` is set, including single-file invocations and dry runs. Skipping checks file existence without verifying the existing media. The helper checks again before starting each file, so outputs created while earlier batch files run are also skipped. Encoding occurs in a unique hidden working directory beside the output. The final file is published only after verification. A failed run retains its logs and working files and exits with status 1; Ctrl+C stops av1an's process group on POSIX and exits with status 130. Successful runs clean up working files unless `--keep-temp` is set. Normal publication without `--overwrite` uses an atomic same-filesystem hard link; the destination filesystem must support hard links.

## Saved workdirs and short reuse commands

New encoding workdirs contain a versioned `helper-state.json`. It records resolved paths/settings, exact encoder parameter tokens, selected-track order, source/prepared-input identity and probe signatures, cache location, executable identities, and lifecycle stage. Writes are atomic. Failures retain the last valid state; dry runs write no state. Use `--keep-temp` to retain a successful run's workdir.

```sh
# After all chunks finish, retry concatenation with saved settings.
python3 av1an_helper.py resume '/path/to/retained-workdir' --concat ffmpeg

# If encoded.mkv exists, repair/verify/publish it without encoding.
python3 av1an_helper.py recover '/path/to/retained-workdir' -o repaired.av1.mkv
```

Both commands use the saved destination by default. An output override must retain the original container extension; existing outputs still require `--overwrite`. Add `--vmaf --vmaf-threads 2` to analyze against the saved original reference. Source identity/probe changes, invalid manifests, and incompatible retained settings are rejected before execution. Identity/stat checks detect changes; they are not a full-file cryptographic proof.

`resume` requires every video chunk and cached audio to be complete. It validates the existing av1an state and exact settings; it does not restart unfinished encodes. Keep the retained workdir at its original location because cache records use absolute paths. Neither command deletes or modifies the saved manifest, prepared source, or encoded chunks. Native av1an resume may update concatenation working files. Recovery requires a retained assembled `encoded.<container>` file, which may already have been moved during successful publication; use resume if only complete chunks remain.

Older workdirs, missing manifests, and unsupported manifest versions use the explicit legacy commands below. Reuse does not guess missing settings.

## Legacy compatibility

Existing commands without a subcommand retain their parser and defaults, and use the same skip-existing behavior for fresh encodes:

```sh
python3 av1an_helper.py -i input.mkv -o output.mkv --crf 28
python3 av1an_helper.py -i input.mkv -o output.mkv --mode vbr --video-bitrate 1700
```

This syntax still supports `--input-dir`, `--output-dir`, the original `-o` file/directory inference, `--pix-format yuv420p10le|yuv420p`, `--film-grain-denoise 0|1`, `--vmaf-only`, and both workdir flags. Legacy VBR still requires `--mode vbr`; only the new `encode` command infers mode. There is no scheduled removal of the old syntax. Existing exit codes remain 0 for success, 1 for workflow/validation failure, 130 for interruption, and 2 for argparse syntax errors.

## Recover a completed encode

If av1an completed the video encode but the helper failed during final verification, keep its working directory. The new `--recover-workdir` option reuses the completed `encoded` file. It requires only FFmpeg and ffprobe; it does not run av1an, the video encoder, or an audio transcode.

For the retained Baka and Test encode:

```sh
encode_work_dir='/mnt/transcodes/.Baka and Test S01E01 av1_test TWO_PASS=2mbps.encode-hr7615y2'

python3 av1an_helper2.py \
  -i "$encode_work_dir/selected-input.mkv" \
  -o '/mnt/transcodes/Baka and Test S01E01 av1_test TWO_PASS=2mbps.mkv' \
  --recover-workdir "$encode_work_dir" \
  --audio opus --audio-bitrate 240k --opus-remap-surround
```

Deploy the launcher and package together; either script name works. The retained `selected-input.mkv` already contains only the requested audio tracks in their requested order, so leave `--audio-tracks` at its default `all`. If the original run did not create a selected input, use the original source as `-i`. Audio settings must describe the previous run so the helper can verify the resulting codec and layout. No CRF, video bitrate, speed, or worker settings are needed for recovery.

Recovery verifies the saved AV1 file, repairs auxiliary tracks from `-i` if needed, then publishes the requested output. Repairs use stream copying, preserving the already encoded AV1 and Opus data. If attachments are already intact, no repair remux is needed. Recovery uses a new temporary directory and leaves the original encoded file, source remux, logs, and chunk statistics in place. The output must be outside the retained working directory. Append `--dry-run` to check arguments and inspect the recovery plan without creating files. Existing destinations require `--overwrite`, and are replaced only after successful verification. This recovers a completed encode; it does not resume unfinished video chunks.

## Retry concatenation after a locale crash

If all video chunks finished but av1an failed while running mkvmerge, the assembled `encoded.mkv` may not exist. Use **`--resume-workdir`** to reuse av1an's cached video chunks and audio. The helper passes the retained `av1an` directory as `--temp` and includes av1an's native `--resume` flag. It writes the new assembled file into a separate working directory, runs the usual metadata and output checks, then publishes it.

The error `locale::facet::_S_create_c_locale name not valid` indicates that mkvmerge could not construct the requested locale. The shell's `LANG`/`LC_*` settings may name a locale unavailable on the host. Check the environment with `locale` and the installed locale names with `locale -a`. A per-command workaround is the standard `C` locale:

```sh
LC_ALL=C LANG=C mkvmerge --version
```

For the retained SVT-AV1 encode, deploy the updated package and run the legacy command:

```sh
encode_work_dir='/mnt/transcodes/.Baka and Test S01E01 av1_test TWO_PASS=2mbps svt-av1.encode-2h95qurp'

LC_ALL=C LANG=C python3 av1an_helper2.py \
  -i "$encode_work_dir/selected-input.mkv" \
  -o '/mnt/transcodes/Baka and Test S01E01 av1_test TWO_PASS=2mbps svt-av1.mkv' \
  --resume-workdir "$encode_work_dir" \
  --encoder svt-av1 --speed 3 --mode vbr --video-bitrate 1700 \
  --audio opus --audio-bitrate 240k --opus-remap-surround \
  --workers 7 --threads 2 --pix-format yuv420p10le \
  --chunk-method bestsource --concat mkvmerge
```

The retained `selected-input.mkv` already contains the requested tracks. Do not supply `--audio-tracks` again. Without a retained selected input, supply the same original input used by the failed run. Keep the saved working directory at its original path because chunk records contain absolute paths. Use the original encoder, speed, mode, quality/bitrate, threads, chunk method, pixel format, and audio settings.

The helper refuses missing/invalid state, incomplete video chunks, absent or truncated chunk files, moved cache paths, inconsistent completion counts, and mismatched video settings. It also checks that cached audio matches the requested codec/layout and track metadata. All chunks must already be complete: this option retries concatenation, and does not resume a partially encoded video. With intact state, av1an reports `0 remaining` and performs concatenation using the cached media. The retained chunks, audio, selected input, and progress remain in place; av1an may update its concatenation working files. The original working directory is retained after success. `--keep-temp` controls whether the new assembly working directory is also kept.

The new startup and muxing preflights catch many mkvmerge failures before expensive encoding. If mkvmerge still fails under a valid locale, `--concat ffmpeg` provides an alternative for retrying the same completed chunks. Av1an recommends mkvmerge for Matroska because its FFmpeg concatenation method has known seeking limitations. Use a UTF-8 locale listed by `locale -a` for a permanent locale configuration when appropriate; the example above affects only that command.

Sources: [mkvmerge locale handling](https://mkvtoolnix.download/doc/mkvmerge.html#mkvmerge.text_files_and_charsets.unix), [Linux locale environment precedence](https://man7.org/linux/man-pages/man7/locale.7.html), and [av1an resume implementation](https://github.com/rust-av/Av1an/blob/master/av1an-core/src/context.rs).

## Tests

Keep the launchers, package, and tests together. The suites cover 89 helper cases and 36 VMAF cases. Helper regressions include sparse ASS subtitles with selected FLAC copy/Opus audio, bounded sample I/O, attachment preservation, subtitle/container incompatibility, and retained timeout diagnostics. Aspect-ratio checks cover exact parsing, preservation of the original SAR through selection and reuse, publication failure, MKV/MP4/WebM packet and timing preservation, square-pixel controls, and standalone mismatch/copy repair. VMAF regressions verify that final-frame rounding preserves every score and frame pair, and that real count/timing mismatches fail before scoring. `test_cli.py` adds 15 unit contracts and 6 real workflows for CLI equivalence/scoping, output intent, help, manifest validation/atomicity, both launcher names from another working directory with Unicode paths, no-write dry runs, short reuse without encoding, saved selection/provenance, and published-media protection.

`test_audio_selection.py` adds 24 unit contracts and 2 real batch workflows covering structure changes, title/language matching, ambiguous and missing metadata, fallback ordering/deduplication, first-usable reference capture, failure policies, batch isolation, dry runs, copy/Opus audio content, and saved mappings/resume.

Run all 112 unit tests:

```sh
python3 -m unittest test_av1an_helper.UnitTests test_vmaf.VmafUnits test_cli.CliUnits test_audio_selection.SelectionUnits -q
```

Run all 172 cases, including the 60 real integration cases:

```sh
python3 test_av1an_helper.py --integration
python3 test_vmaf.py --integration
python3 test_cli.py --integration
python3 test_audio_selection.py --integration
```

Without `--integration`, each script runs its units and skips real encoder cases. Synthetic media is created in temporary directories and cleaned up. Grain decode checks require FFmpeg's `libdav1d` and its `filmgrain` option. Linux affinity/cgroup behavior uses mocked fixtures on macOS. See [the historical validation report](docs/archive/validation/2026-10-09.json) for the latest validation runs, prior full-suite baseline, executable versions, and implementation hashes. Other operating systems are not claimed as integration-tested.

The package separates CLI/legacy parsing, immutable requests/options, read-only planning, media verification, encoder policy, subprocesses, storage, retained state, grain, VMAF, and workflows. See [the archived refactoring plan](docs/archive/plans/refactor.md) for the design and implementation stages.
