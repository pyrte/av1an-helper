# Source test scenes

`av1an_helper.py tools` extracts short clips for repeatable encoding experiments.
It requires only Python 3.10+, FFmpeg and ffprobe on PATH; av1an and AV1
encoders are not needed. It defaults to **30 seconds per clip**, five
non-overlapping automatic clips, and video-only Matroska output.

## Quick start

Run from the project directory:

```sh
# Automatic: five evenly spaced 30-second clips
python3 av1an_helper.py tools 'source.mkv' --auto 5 -o test-scenes

# Automatic: choose a mix of dark, bright, high-motion and detailed pictures
python3 av1an_helper.py tools 'source.mkv' --auto 5 --strategy varied -o test-scenes

# Manual: start times in MM:SS, HH:MM:SS or seconds
python3 av1an_helper.py tools 'source.mkv' \
  --times 00:09:15 00:30:00 01:05:20 -o test-scenes

# Mix manual scenes and three automatic scenes
python3 av1an_helper.py tools 'source.mkv' --times 9:15 --auto 3 -o test-scenes
```

Run `python3 av1an_helper.py tools --help` to list options. The compatibility
launcher `tools/test_scenes.py` accepts the same arguments from the full project.

Times are **starts**, not start/end pairs. Fractional seconds are supported
(e.g. `9:15.500`); repeat `--times` if preferred. Automatic clips avoid
overlap with each other and manual clips. Manual clips may overlap each
other but must resolve to distinct starts. The tool rejects starts that
leave too little video and automatic counts that cannot fit.

Use `--dry-run` to preview the selection without creating files. It still
reads the source and, for varied selection, analyzes the samples.

## Automatic selection

- `--strategy even` (default): spread clips across the available timeline.
  It reads packet timestamps to find source keyframes, without decoding the
  entire movie.
- `--strategy varied`: additionally samples short (up to four-second)
  low-resolution grayscale windows around candidate midpoints. It selects
  a mix of relatively dark, bright, high-motion, high-detail, and balanced
  windows, using the central picture to reduce letterbox influence. These
  are heuristic pixel-code-value measurements, not HDR luminance
  measurements or exact shot-boundary detection. It cannot guarantee that
  a whole 30-second clip has the selected characteristics.
- `--candidates N`: adjust the candidate grid density (default:
  max(12, 4 × automatic count), capped at 100; feasible anchors may also
  be added). Higher values make varied selection slower.

## Quality and timing

The default mode **stream-copies the original encoded video**, without
rescaling, cropping, tone mapping, or re-encoding. Cuts begin at the
preceding marked source keyframe (or first available keyframe for a delayed
track). The tool verifies the actual first source packet timestamp before
normalizing clip timestamps; B-frame reordering and packet boundaries
can make the real duration slightly different from 30 seconds. Each clip's
actual container duration is recorded. For unusual sources with unreliable
seeking, the tool fails rather than publish a mismatched clip.

For SDR, `--exact` uses a frame-aligned seek and lossless FFV1 encoding
with the original pixel format. Files may be substantially larger and
the operation takes longer. It does not support copying audio or
HDR/Dolby Vision sources, because transcoding can lose HDR metadata.

The stream-copy mode checks output codec, resolution, pixel format, color
tags that ffprobe reports, audio track selection, duration, and initial
marked keyframe. It checks the Dolby Vision configuration when exposed by
ffprobe; it does **not** independently verify every RPU, enhancement layer,
HDR10+ metadata unit, or playback behavior. Dynamic HDR and unusual
containers should be validated with your normal metadata tools before
using clips as references.

## Output files

By default output is written beside the source under
`SOURCE_STEM-test-scenes/`. Set `-o` or `--output-dir` to choose another
folder. All clips are numbered chronologically, use a consistent timestamp
format, and include the selected source start in the name:

```text
test-scenes/
  scene_001_00-09-14-125.mkv
  scene_002_00-29-58-292.mkv
  scene_003_01-05-19-000.mkv
  scenes.json
```

These timestamps are examples of keyframe-aligned cuts. The JSON manifest
records requested/selected source positions, nominal and actual durations,
selection reasons, source file details, and sampled scores when applicable.

- `--prefix zoo`: use names such as `zoo_001_00-09-14-125.mkv`.
- `--duration 45`: change the target duration in seconds.
- `--audio copy`: include all original audio tracks instead of video-only.
  Subtitles, attachments, data tracks and chapters are omitted.
- `--overwrite`: replace matching filenames and the manifest; other files
  are never deleted. A new directory is recommended for a different run.
  Clips are staged and checked before they are published.

## Encode the test set

```sh
python3 av1an_helper.py encode test-scenes --output-dir encoded-scenes \
  --encoder svt-av1-hdr --speed 2 --tune 0 --crf 24 --crop auto \
  --workers 8 --threads 2
```

Run different configurations against the **same** source test scenes to
compare quality and compression. See [HDR settings](hdr.md) and
[VMAF](vmaf.md) for encoder-specific controls and quantitative comparison.
