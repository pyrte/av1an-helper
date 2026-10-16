> Historical implementation record. Usage and current behavior are documented in the [main documentation](../../../README.md). Counts and source references below describe the original implementation checkpoint.

# Preserve video pixel aspect ratio

Status: implemented and verified, 2026-10-09. All six implementation steps are
complete. The four repository suites pass all 170 cases (111 unit tests and 59
real integration tests), with no skips. Results, tool versions, and file hashes
are recorded in [the historical validation report](../validation/2026-10-09.json).

Validation includes SAR `160:177` through fresh encoding, selected audio,
resume, and recovery, with and without VMAF; exact packet hashes and decoded
frame timestamps/counts through MKV, MP4, and WebM repairs; square-pixel
controls; blocked publication after a failed restoration; and unchanged media
on standalone VMAF mismatch followed by successful analysis of a repaired copy.

## Problem and intended behavior

The reported comparison has reference sample aspect ratio (SAR) `160:177`
and encoded SAR `1:1`. `check_comparison()` rejects this before VMAF starts.
The helper currently checks output width and height but does not preserve or
verify SAR. Its finalization remux repairs other metadata without restoring
the original picture proportions.

Every encode, resume, and recovery should preserve a known source SAR before
publishing its output, including when VMAF is disabled. Standalone VMAF should
continue to report genuine aspect-ratio mismatches without changing either file.

## Verified repair mechanism

Compute display aspect ratio (DAR) exactly:

`DAR = Fraction(width, height) * SAR`

When finalization needs to restore SAR, include `-aspect:v:0 NUM:DEN` for this
computed DAR in its existing FFmpeg stream-copy remux. `-aspect` takes DAR,
not SAR; passing `160:177` directly would be incorrect. Do not hardcode `4:3`
or assume the actual Dragon Ball source has a particular stored resolution.

Planning experiment: a three-frame synthetic AV1 clip with stored dimensions
708x480 and SAR 1:1 was remuxed with DAR 4:3 to MKV, MP4, and WebM. All three
outputs probed as SAR 160:177, DAR 4:3, and dimensions 708x480. Every compressed
video packet's SHA-256 hash was unchanged. Temporary experiment files were
removed. This validates the mechanism on the installed FFmpeg build, not every
possible ratio or other build.

FFmpeg documents that `-aspect` with stream copy changes container aspect
information: https://ffmpeg.org/ffmpeg.html#Video-Options

## Implementation sequence

1. **Share exact aspect-ratio parsing in `av1an_helper_core/media.py`.**
   Parse positive `N:D` and `N/D` values into `fractions.Fraction` and compare
   reduced values, so `160:177` equals `320:354`. Treat absent values, `N/A`,
   `unknown`, `unspecified`, and `0:1` as unknown. Reject malformed explicit
   values, negative values, and zero denominators with a useful message.
   Do not reuse or change the floating-point frame-rate helper in `vmaf.py`.
   Parse the original source during input validation, before expensive encoding.
   Unknown source SAR does not trigger a repair or imply square pixels.

2. **Retain the authoritative source SAR through preparation.**
   Use the original video metadata already carried by `EncodeJob.reference_info`
   when finalizing and verifying picture geometry. Audio-selection remuxes must
   not replace the expected SAR with an intermediate file's value. Reuse the
   existing original-source probes for resume and recovery; no manifest version
   change or encoder/chunk setting change is needed.

3. **Repair SAR in the shared finalization remux.**
   Extend `finalize_metadata()` to trigger a remux when a known expected SAR is
   missing or differs in the assembled output. Validate matching stored width
   and height before attempting this repair. Calculate DAR from the original
   dimensions and SAR, then use `-c copy` and `-aspect:v:0` while retaining the
   existing track, chapter, attachment, metadata, and disposition handling.
   Combine SAR restoration with any already-required remux. If the output
   already has the expected SAR and needs no other repair, keep the existing
   fast path. Log the expected and observed SAR and the restoration action.
   Show the possible restoration step in dry-run output.

4. **Verify the result before publication.**
   Extend `verify_output()` to require exact rational SAR equality whenever the
   original source has a known SAR. A missing output SAR is a failure in that
   case. Re-probe the remuxed output and use the original video metadata for
   this check. Preserve the existing staged publication behavior: if the muxer
   drops or approximates the ratio, fail with expected/actual SAR and retain
   diagnostics rather than publish incorrect geometry. Do not add an arbitrary
   floating-point tolerance or silently rescale the picture.

5. **Make VMAF validation and messages specific.**
   Remove SAR from the color-metadata comparison loop and compare known SARs
   using the shared rational parser. Keep known mismatches as errors and report
   `reference SAR 160:177; distorted SAR 1:1` with a stream-copy repair hint.
   Reserve the existing color-normalization wording for color characteristics.
   Preserve the current permissive behavior for unknown aspect information,
   but explicitly record that aspect compatibility could not be established
   in the analysis diagnostics/report. Neither standalone VMAF nor its
   `--overwrite` flag should modify media or silently override SAR.

6. **Document repair of already-published encodes.**
   Update `README.md` to explain automatic preservation and the clearer VMAF
   error. Document probing the original dimensions and SAR, computing DAR,
   stream-copying the existing encode into a new filename with that DAR,
   checking the repaired SAR, and running VMAF against the repaired file.
   Keep this procedure separate from analysis; a new CLI repair command or
   ignore-SAR option is outside this fix. Warn that the metadata repair assumes
   corresponding, unresized pictures and cannot reverse a baked-in stretch.

## Validation

- Unit tests in `test_av1an_helper.py`: exact parsing and reduction, unknown and
  invalid values, DAR calculation, finalization fast path, missing/different SAR
  restoration, combination with existing remux repairs, preservation of original
  SAR across audio selection, and verification failure before publication.
- Unit tests in `test_vmaf.py`: equivalent ratios pass; `160:177` versus `1:1`
  fails with the aspect-specific message; unknown handling is explicit; existing
  dimension, color, cadence, and timing checks still behave as intended.
- Real integration checks: short anamorphic AV1 outputs in MKV, MP4, and WebM;
  square-pixel controls; fresh encoding with and without attached VMAF; one
  audio-selection case; and resume/recovery through the common finalizer.
- On a metadata-only repair, compare compressed video packet hashes and decoded
  frame timestamps/counts before and after. Check retained audio, subtitles,
  attachments, chapters, and dispositions using the existing verification.
- Verify analysis of a deliberately mismatched pair fails without changing media;
  repairing a copy of the distorted file allows the ordinary VMAF run to finish.
- Run the repository unit suites and relevant integration suites. Broaden only
  if failures or shared-workflow changes warrant it.

## Acceptance criteria

1. A known source SAR of `160:177` is preserved in the final output across
   encode, resume, and recovery, whether or not VMAF is requested.
2. A restoration remux changes no compressed video packets and does not change
   picture dimensions or decoded frame timing.
3. New encodes pass VMAF's SAR check; equivalent rational spellings also pass.
4. Existing files with genuinely different known SARs get an actionable aspect
   error and remain unchanged.
5. Failure to preserve a known SAR prevents publication and retains useful
   diagnostics; source and pre-existing destination files remain protected.
