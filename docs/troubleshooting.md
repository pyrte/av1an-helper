# Troubleshooting

[Documentation index](README.md)

## Missing tools or capabilities

Run `python3 av1an_helper.py --help` to check the Python entry point. Then check
`av1an --version`, `ffmpeg -version`, `ffprobe -version`, and the selected
encoder’s help/version output. All executables must be on `PATH` in the same
shell or container as the helper. VMAF needs FFmpeg’s `libvmaf` filter; grain
checks need AV1 `trace_headers`. Capability checks run only for requested features.
If source plugins are unavailable, try the explicit `--chunk-method hybrid`.

## Audio preflight reports a missing speaker layout

An older helper’s fixed 0.25-second audio sample could end before a delayed
E-AC-3 track began, producing `expected speaker layout stereo, got None`.
Update the complete package and rerun the original encode command. Current
preflight extends the sample past the latest selected track’s start, requires
packets from every selected track, and retains strict codec/layout checks.
See [audio preflight](audio.md#audio-and-output-verification).

A current `no audio packets in the preflight sample` error needs inspection of
source timestamps and the retained `audio-preflight.log`. Do not infer a layout
from channel count or disable verification to bypass it.

## Unsupported Opus layout

Keep `--audio copy` to preserve the original layout, or explicitly use
`--opus-remap-surround` for supported side-to-back relabeling. Remapping changes
speaker labels without mixing channels. See [layout checks](audio.md#audio-layout-and-output-checks).

## mkvmerge locale failure

For `locale::facet::_S_create_c_locale name not valid`, inspect `locale` and
`locale -a`, then try `LC_ALL=C LANG=C` for the command. `--concat ffmpeg` is an
alternative muxer. If chunks already completed, follow [resume guidance](recovery.md)
instead of restarting video encoding.

## Existing output or interrupted encode

Existing outputs are successful skips unless `--overwrite` is supplied. A failed
run retains its hidden workdir; inspect the printed path and logs. A new run’s
manifest records settings for `resume` or `recover`. Resume requires completed
chunks; recovery requires an assembled `encoded.<container>`. Keep saved workdirs
at their original location. See [recovery](recovery.md).

## VMAF rejects the comparison

The helper rejects incompatible dimensions, known SAR, cadence, explicit color
characteristics, HDR/interlacing, and missing or retimed frames. It does not resize,
tone-map, or repair timing to obtain a score. See [VMAF](vmaf.md) and
[picture proportions](audio.md#picture-proportions-and-existing-encodes).
If post-encode analysis fails, the verified published video remains available;
rerun the standalone `vmaf` command against it after addressing the error.

## Reporting a problem

Include the helper commit (`git rev-parse HEAD`), Python and executable versions,
the full command, console error, and relevant retained logs. Replace personal
paths and unrelated media metadata before sharing. State the expected behavior,
actual behavior, container, and audio configuration. Synthetic reproductions are
preferred; tests create their own media rather than downloading video fixtures.
