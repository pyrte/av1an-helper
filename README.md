# av1an helper

Encode files or directories with av1an while preserving selected audio tracks,
subtitles, attachments, chapters, and metadata. Choose SVT-AV1, SVT-AV1-HDR or libaom,
one-pass quality or two-pass VBR, optional grain synthesis, and full-video VMAF.
Directory batches process videos sequentially; av1an workers parallelize chunks
within each video.

## HDR and advanced encoding

See [HDR and SVT-AV1-HDR](docs/hdr.md) for auto HDR metadata preservation,
tunes, crop detection, scene reuse, mixed audio, experimental single-chunk
Dolby Vision/HDR10+, and custom-model HDR VMAF. Use
`encode --help-hdr`, `encode --help-encoder` or `encode --help-all` for controls.
New features use the command-specific CLI; legacy options remain supported.

## Requirements

- Python **3.10+**; no third-party Python packages are required at runtime.
- **av1an**, **FFmpeg**, and **ffprobe** on `PATH`.
- **SvtAv1EncApp** for SVT-AV1 or SVT-AV1-HDR (compatible build) or **aomenc** for libaom.
- Optional **mkvmerge** (MKVToolNix) for preferred Matroska concatenation;
  required to repair severely misinterleaved Matroska output if detected.
- FFmpeg with **libvmaf** for VMAF analysis.

Capabilities are checked when the selected operation needs them. Analysis and
completed-encode recovery require fewer tools than a fresh encode. See
[troubleshooting](docs/troubleshooting.md) for missing capabilities and locale errors.

## Install and update

```sh
git clone https://github.com/pyrte/av1an-helper.git
cd av1an-helper
python3 av1an_helper.py --help
```

For a private repository, authenticate Git using an account or SSH key with
access. Update an existing checkout with:

```sh
git -C /path/to/av1an-helper pull --ff-only
```

Keep the launcher alongside the **complete `av1an_helper_core/` directory**.
Copying a launcher alone is insufficient. Tagged release downloads, when
available, contain the launcher and the complete runtime package.

## Encode one video

```sh
python3 av1an_helper.py encode 'input.mkv' -o 'output.av1.mkv' \
  --encoder svt-av1 --speed 6 --crf 28 --audio copy
```

Choose exactly one of `--crf` (one-pass quality) or `--video-bitrate` (two-pass
video target in kbps). For example, replace `--crf 28` with
`--video-bitrate 3000`. Quality and speed values are encoder-specific.
Audio defaults to copying all tracks; `--audio opus` selects Opus VBR.

For SVT-AV1, add `--disable-temporal-filtering` to disable temporal filtering of
alternate-reference and key frames. See the [filtering guide](docs/usage.md#disabling-svt-av1-temporal-filtering)
for details and a comparison example.

## Encode a directory

```sh
LC_ALL=C LANG=C python3 av1an_helper.py encode '/path/to/input videos' \
  --output-dir '/path/to/encoded videos' \
  --encoder svt-av1 --speed 2 --crf 20 \
  --workers 8 --threads 2 --audio copy --audio-tracks all
```

`Episode 01.mkv` becomes `Episode 01.av1.mkv`. Existing outputs are skipped unless
`--overwrite` is set, so rerunning a batch continues with the remaining files.
Use `--recursive` to preserve a directory tree. Quote paths containing spaces.

Append `--dry-run` to preview without creating outputs. Use
`encode --help-all` for all batch and advanced options.

## Create 30-second source test scenes

```sh
python3 av1an_helper.py tools 'source.mkv' --auto 5 --strategy varied -o test-scenes
python3 av1an_helper.py tools 'source.mkv' --times 9:15 30:00 1:05:20 -o test-scenes
```

Run `python3 av1an_helper.py tools --help` for all options. The former
standalone `tools/test_scenes.py` command still works from the full project.

Clips use the original video stream by default and are saved in one folder
with chronological names and a JSON timing manifest. Manual and automatic
selection can be combined; see the [test-scenes guide](docs/test-scenes.md)
for keyframe alignment, HDR limitations, and all options.

## Analyze or reuse a completed run

```sh
python3 av1an_helper.py vmaf 'original.mkv' 'encoded.av1.mkv'
python3 av1an_helper.py resume '/path/to/retained-workdir' --concat ffmpeg
python3 av1an_helper.py recover '/path/to/retained-workdir' -o 'repaired.av1.mkv'
```

Resume requires all chunks and cached audio to be complete. Recovery reuses a
retained assembled encode. Both load saved settings from a new run’s manifest;
[legacy commands](docs/recovery.md#legacy-compatibility) remain supported.

## Documentation

| Topic | Guide |
| --- | --- |
| Commands, options, batches, audio selection, CPU use | [Usage](docs/usage.md) |
| Audio layouts, preflight, metadata, picture proportions | [Audio and verification](docs/audio.md) |
| Source test clips, automatic and manual selection | [Test scenes](docs/test-scenes.md) |
| Full-video scoring, timing checks, reports | [VMAF](docs/vmaf.md) |
| Native grain estimation and playback signaling | [Film grain](docs/film-grain.md) |
| Saved workdirs, resume, recovery, legacy syntax | [Recovery](docs/recovery.md) |
| Errors, tool capabilities, locales, diagnostics | [Troubleshooting](docs/troubleshooting.md) |
| Module responsibilities | [Architecture](docs/architecture.md) |
| Tests and contributions | [Contributing](CONTRIBUTING.md) |
| Project changes | [Changelog](CHANGELOG.md) |

Failed workdirs retain diagnostics. Successful outputs are published only after
verification. See [output verification](docs/audio.md#audio-and-output-verification)
for the checks and their limits, and the [documentation index](docs/README.md)
for historical implementation records.

For Matroska output with audio, encode, resume, and recovery scan audio/video
packet timestamps after metadata repairs. If the file order jumps backwards by
more than 10 seconds, the helper losslessly remuxes with `mkvmerge` and checks
again before publishing. This prevents a muxing problem that can delay playback
while preserving the encoded streams. The scan adds a full-file read; repair
needs extra disk space. If repair is needed but `mkvmerge` is unavailable, the
output is not published and the working files are retained. See
[recovery](docs/recovery.md) to reuse an assembled encode. Existing files are
not changed by this check. The timestamp threshold detects severe ordering
problems; it does not guarantee playback compatibility or catch every possible
timing issue.
