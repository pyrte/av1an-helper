# Commands and options

[Documentation index](README.md) · [Installation](../README.md)

Run the commands below from the repository root, or use the launcher’s full path.

## Usage
Run these commands from the directory containing the script, or replace the script name with its full path. Quote filenames containing spaces.

Encode a directory using the same settings for every video:

```sh
LC_ALL=C LANG=C python3 av1an_helper.py encode '/path/to/input videos' \
  --output-dir '/path/to/encoded videos' \
  --speed 3 --video-bitrate 1700 \
  --audio opus --audio-tracks 0 --audio-bitrate 240k --opus-remap-surround \
  --workers 7 --threads 2 --chunk-method bestsource
```

`Episode 01.mkv` becomes `Episode 01.av1.mkv` in the output directory. Add `--recursive` to scan subdirectories and preserve their relative folder structure. Use `--output-format webm` or `mp4` to change the directory output container, and `--output-suffix '_svt'` to produce names such as `Episode 01_svt.mkv`. `--output-suffix ''` keeps the original filename stem.

Encode a specific file:

```sh
python3 av1an_helper.py encode 'input.mkv' -o 'output.mkv' --crf 28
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

## Source test scenes

```sh
python3 av1an_helper.py tools 'source.mkv' --auto 5 --strategy varied -o test-scenes
python3 av1an_helper.py tools 'source.mkv' --times 9:15 30:00 -o test-scenes
```

The `tools` command defaults to 30-second, video-only, stream-copy clips
and records timing and selection in one folder. Run
`python3 av1an_helper.py tools --help` for options; see
[the test-scenes guide](test-scenes.md) for the selection strategies, keyframe
alignment, lossless exact mode and HDR limitations.

## HDR and advanced controls

The modern CLI also supports the grouped help menus, SVT-AV1-HDR, explicit
tuning, HDR metadata detection, cropping, scene reuse, and per-track audio
overrides. See [HDR and SVT-AV1-HDR](hdr.md) for the commands and limitations.

## Options
The default `encode --help` shows common settings, including `--workers` and `--threads`; `encode --help-all` includes every option in the table. Advanced options remain usable without a separate enable flag.

| Encoding option | Meaning / default |
|---|---|
| `-o`, `--output` | Explicit `.mkv`, `.webm`, or `.mp4` output file; mutually exclusive with `--output-dir` |
| `--output-dir` | Directory output with automatic naming; created during execution |
| `--crf` / `--video-bitrate` | Choose exactly one: encoder-specific one-pass quality, or two-pass video target in integer **kbps** |
| `--encoder` | `svt-av1` (default), `svt-av1-hdr`, or `libaom`; both SVT builds map to Av1an SVT, libaom maps to `aom` |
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
| `--disable-temporal-filtering` | SVT-AV1 only: pass `--enable-tf 0 --enable-kf-tf 0`; omitted by default so the encoder keeps its existing filtering behavior |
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

## Disabling SVT-AV1 temporal filtering

```sh
python3 av1an_helper.py encode 'input.mkv' -o 'output.no-tf.mkv' \
  --encoder svt-av1 --speed 2 --crf 20 --disable-temporal-filtering
```

This disables temporal filtering of alternate-reference and key frames by passing
`--enable-tf 0 --enable-kf-tf 0` to the native SVT encoder through Av1an's
`--video-params`. It is equivalent to FFmpeg's
`-svtav1-params 'enable-tf=0:enable-kf-tf=0'`; do not pass that FFmpeg option
directly to the helper. The flag works with CRF, two-pass VBR, directory batches,
and legacy `-i` syntax. It does not enable the separate film-grain denoiser.

Compare a short scene first: this may change detail retention, bitrate, and
encoding speed, and is not a guaranteed fix for banding. The helper checks that
the installed SVT build exposes both controls before encoding. Libaom rejects
the flag. Saved manifests retain it for `resume`; manifests created before this
option default to the previous behavior. Use a fresh encode to change filtering;
`resume` and `recover` do not re-encode existing chunks.

## Encoding CPU and memory usage
`--workers` sets the number of chunks encoded simultaneously. The default `auto` passes `--workers 0` to Av1an, which estimates a worker count rather than adjusting it to observed CPU usage. Its current SVT heuristic assumes roughly six logical CPUs per worker and also applies an estimated RAM limit. Thus, 16 available logical CPUs can produce only two workers even when CPU and memory capacity remain unused. The selected count appears in Av1an's `Queue ... Workers ...` output. See [Av1an's worker-selection code](https://github.com/rust-av/Av1an/blob/master/av1an-core/src/lib.rs).

Set both options explicitly to retain your concurrency settings when changing commands. For a 1080p SVT encode in a container with 16 logical CPUs and 12 GB RAM, start by testing `--workers 4 --threads 2`, then increase workers while checking sustained encoding FPS, memory use, and swapping. More workers are useful only while throughput improves. Changing these arguments requires a new invocation; it does not reconfigure an active encode.

For SVT, the helper forwards `--threads N` as `--lp N`. Recent SVT versions use levels 1–6, which control threads and picture buffers together; the value is not a literal thread count or CPU limit. Higher levels can increase both CPU and RAM use. For libaom, `--threads N` maps directly to its thread-count setting. See [SVT's thread-management documentation](https://github.com/AOMediaCodec/SVT-AV1/blob/main/Docs/Parameters.md#1-thread-management-parameters).
