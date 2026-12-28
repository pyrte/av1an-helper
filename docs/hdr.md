# HDR and SVT-AV1-HDR

[Documentation index](README.md) · [Commands and options](usage.md)

New options use the command-specific `encode`, `vmaf`, `resume`, and
`recover` grammar. The original legacy syntax continues to work for its
existing options. There is no Python dependency beyond the standard library.

## Quick start

Use your existing SvtAv1EncApp build on PATH, e.g. SVT-AV1-HDR 4.3.1:

```sh
python3 av1an_helper.py inspect 'source.mkv'
python3 av1an_helper.py encode 'source.mkv' -o 'movie.av1.mkv' \
  --encoder svt-av1-hdr --preset 4 --crf 24 --tune 6 \
  --hdr auto --crop auto --film-grain 4 --workers auto --threads 2 --dry-run
```

Remove `--dry-run` to encode. The dry run never extracts metadata or writes
files. It probes the input, detects the crop if requested, checks executable
capabilities, and previews the generated Av1an command. Real-run extraction,
frame-count checks and mux verification are still required.

`encode --help` displays common options, `encode --help-all` displays all
options, and `--help-hdr` / `--help-encoder` reveal their respective advanced
groups. `inspect` prints JSON describing the video, color metadata, HDR mode
and audio tracks without requiring encoding settings.

## Encoder selections and tuning

| Encoder | Default preset | Av1an backend |
| --- | --- | --- |
| svt-av1 | 6 | svt-av1 |
| svt-av1-hdr | 4 | svt-av1 (fork of SvtAv1EncApp on PATH) |
| libaom | 4 | aom |

`--preset` aliases `--speed`. The helper checks the executable's advertised
options and preset bounds. It never installs or switches binary builds.
Choose `--tune 0` for visual quality or `--tune 6` for film-grain retention
on a compatible SVT-AV1-HDR build. Omit tune to use the encoder default.
Actual tunes and parameter ranges are build-dependent.

The full advanced help lists validated options, including variance boost,
AC/TX bias, temporal filtering strength, luminance QP bias, quantization
matrices, CDEF, and HDR fork synthetic noise controls. For example:

```sh
--tune 6 --ac-bias 4.0 --variance-boost-curve 3
--encoder-param ac-bias=4.0 --encoder-param tf-strength=1
```

The two styles are interchangeable, but do not repeat the same parameter.
The escape hatch accepts only the helper's curated numeric tuning registry,
not arbitrary shell commands, raw input/output paths or rate-control overrides.
`--temporal-filtering auto|on|off` controls the encoder settings; the old
`--disable-temporal-filtering` remains valid. `--noise`, `--noise-size`,
`--noise-chroma` and `--noise-chroma-from-luma` are build-dependent.
Native `--film-grain` and nonzero synthetic `--noise` cannot be combined.
Tune 6 (preserving original texture) is a separate setting.

## Static HDR

`--hdr auto` is the default. The helper probes stream metadata and a
bounded sample of the beginning of HDR-like video for frame side data.
For HDR10 or HLG, the helper resolves CICP color parameters, mastering
display and content-light metadata when available, requests 10-bit
encoding and verifies final AV1 tags before publication. It never invents
MaxCLL, MaxFALL or mastering metadata when those fields are missing.
Unsupported or ambiguous detected HDR modes fail rather than silently
dropping important signaling. If dynamic metadata appears only much later
and is not flagged in the container, use an explicit mode.

| Mode | Behavior |
| --- | --- |
| auto | Detect source format, preserve supported HDR; reject ambiguous formats |
| hdr10 | Preserve HDR10 from compatible BT.2020 PQ material, explicitly discard Dolby Vision/HDR10+ dynamic metadata |
| hlg | Preserve HLG from compatible HLG source |
| dolby-vision | Experimental single-chunk compatible Dolby Vision workflow |
| hdr10plus | Experimental single-chunk HDR10+ workflow |
| sdr | Require SDR; not a tone mapper |

The HDR pipeline currently requires SVT-AV1 or SVT-AV1-HDR; libaom remains
available for SDR. HDR metadata overrides change signaling only, not pixel
values. For already-correct PQ content whose metadata needs correction,
explicit overrides are available:

```sh
--color-primaries 9 --transfer-characteristics 16 --matrix-coefficients 9 \
--color-range 0 --content-light 449,331 \
--mastering-display 'G(0.17,0.797)B(0.131,0.046)R(0.708,0.292)WP(0.3127,0.329)L(1000,0.0001)'
```

These examples describe one particular mastering display and light-level
pair; do not apply them to unrelated sources.

## Dynamic HDR (experimental)

For a compatible Profile 7 MEL or Profile 8 HEVC MKV source:

```sh
python3 av1an_helper.py encode 'source.mkv' -o 'movie.dv.av1.mkv' \
  --encoder svt-av1-hdr --crf 24 --preset 4 --tune 6 \
  --hdr dolby-vision --dolby-vision-rpu auto --dry-run
```

Automatic RPU extraction requires dovi_tool on PATH and libdovi support in
SvtAv1EncApp. The helper inspects the original RPU, rejects Profile 7 FEL,
uses mode 2 to produce compatible RPU metadata, verifies the metadata count
against decoded source frames and stages the RPU in the retained workdir.
A preconverted Profile 8-compatible RPU can instead be provided using
`--dolby-vision-rpu /path/to/RPU.bin`. The supplied file must actually belong
to the source frames, in presentation order; a matching count alone is not
proof of the metadata's identity. AV1 output must expose HDR10-compatible
Dolby Vision Profile 10.1 signaling and metadata on every decoded frame.
Player compatibility is not guaranteed.

HDR10+ uses `--hdr hdr10plus --hdr10plus-json auto` (hdr10plus_tool on
PATH) or a prepared per-frame HDR10+ JSON file with contiguous
`SequenceFrameIndex` entries. Both need the respective EncApp compiled
metadata support and a current FFprobe capable of reading the AV1 metadata.

Limitations shared by both dynamic modes:

- One CRF pass, one chunk, one worker, MKV output and mkvmerge concatenation.
  The helper enforces `--split-method none --extra-split 0` and verifies the
  saved chunk list. Parallel dynamic metadata splitting is not implemented.
- Dynamic HDR cropping is not implemented. Dolby Vision active-area
  metadata would need to be adjusted and verified for every frame.
- Use an output directory and filename without spaces or quotes for dynamic
  HDR, because metadata paths are embedded in Av1an's parameter string.
  Original source and explicitly supplied metadata paths may contain spaces.
- Do not use FEL without first preparing a properly baked compatible base
  layer. The ordinary conversion does not preserve enhancement-layer pixels.
- Dynamic paths are staged before video encoding, saved in the job manifest
  and checked on resume/recovery. Final frame-level checks prove metadata
  presence and count, not byte-for-byte identity of every source payload.
- This implementation is gated by runtime tool support. End-to-end dynamic
  HDR integration has not yet been validated on a real SVT-AV1-HDR build.

If the source contains both dynamic formats, explicitly choose one. To keep
only the HDR10-compatible base, use `--hdr hdr10` instead.

## Crop and chunking

`--crop 3840:1608:0:276` uses even width, height, x and y for 4:2:0 video.
`--crop auto` checks five distributed two-second samples for black-bar
crop rectangles. If they differ, the helper calculates their smallest
enclosing rectangle (minimum left/top and maximum right/bottom).
This retains every sampled active picture area; a full-frame sample means
no cropping. The helper reports disagreement and the selected crop in the
console. Missing, invalid or out-of-bounds samples still require a manual
crop. Sampling cannot guarantee that variable aspect ratio sequences outside
these samples are safe: confirm the preview before encoding.

`--split-method av-scenechange|none`, `--extra-split FRAMES` (0 disables
extra splits), and `--scenes /path/to/scenes.json` expose Av1an's scene
controls. A scene file is only allowed with a single input; reuse it only
with the exact same source and frame timeline. Cropped dimensions are
verified and the same crop is applied to the reference during VMAF.

## Mixed audio tracks

Track selection is the original zero-based audio-index list in output order.
Per-track overrides refer to the **output order after selection**, not source
stream IDs; these overrides are limited to a single input.

```sh
--audio-tracks 0,1 --audio copy --audio-track-mode 1=opus:192k
```

The first selected track is copied (e.g. TrueHD Atmos), the second becomes
192 kbps Opus. Repeat `--audio-track-mode INDEX=copy|opus[:BITRATE]` for
more tracks. A per-track Opus override without a bitrate uses auto
(64 kbps/channel). To create both copies of the *same* source track,
first remux a separate duplicate track; repeated selection indices remain
unsupported.

## HDR quality analysis

An HDR-capable FFmpeg/libvmaf build and a compatible **user-supplied model
JSON** are required. The helper does not download or invent an HDR model.
It rejects ordinary SDR VMAF on HDR input, validates BT.2020 PQ 10-bit
matching sources, stages the specified model and checks the model and
features before analysis. This path scores base-layer PQ pixels; it does not
apply a Dolby Vision or HDR10+ display rendering.

```sh
python3 av1an_helper.py vmaf source.mkv movie.av1.mkv \
  --metrics vmaf-hdr,cambi,psnr,ssim --vmaf-model /path/to/hdr-model.json \
  --crop 3840:1608:0:276 --threads auto
```

Omit crop if both inputs already share their dimensions. The standalone
comparison accepts a manual reference crop only. For attached analysis,
`encode --metrics vmaf-hdr,cambi,psnr,ssim --vmaf-model PATH`
automatically reuses the encode crop. VMAF is always included; optional
features are added to the libvmaf report. Additional metrics are gated by
the installed libvmaf build. All paired frames are validated and scored in
the same streaming comparison; no raw YUV dumps are created. See
[the VMAF guide](vmaf.md) for timing and report guarantees.

References: [SVT-AV1-HDR](https://github.com/juliobbv-p/SVT-AV1-HDR),
[Av1an parameters](https://rust-av.github.io/Av1an/),
[dovi_tool](https://github.com/quietvoid/dovi_tool),
[hdr10plus_tool](https://github.com/quietvoid/hdr10plus_tool).
