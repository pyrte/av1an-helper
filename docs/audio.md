# Audio, picture geometry, and output verification

[Documentation index](README.md) · [Installation](../README.md)

Run the commands below from the repository root, or use the launcher’s full path.

## Audio layout and output checks
Opus preserves both channel count and the declared speaker positions. Supported layouts are **mono, stereo, 3.0, quad, 5.0, 5.1, 6.1, and 7.1**. Mono/stereo use Opus mapping family 0; surround uses family 1. Every track is resampled to 48 kHz in Opus mode. Auto bitrates are 64k for mono, 128k for stereo, 384k for 5.1, and 512k for 7.1.

Unknown layouts and unsupported variants such as **`5.1(side)`** are rejected by default before encoding video. They cannot be preserved exactly with this Opus mapping. Use `--audio copy` to keep the original layout, or add **`--opus-remap-surround`** to explicitly map `5.0(side)` → `5.0` and `5.1(side)` → `5.1`. This uses FFmpeg's `channelmap` filter: front-left, front-right, center, and LFE (when present) keep their channels; side-left/right are relabeled as back-left/right. All five or six channels remain separate, with no downmix or mixing. The output speaker labels change, and Opus encoding remains lossy. Other unknown/unsupported layouts are still rejected. The helper does not infer speaker positions solely from channel count or use mapping family 255, which would lose layout information.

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
