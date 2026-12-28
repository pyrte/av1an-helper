# Validation of the HDR extension

- Unit tests: **157 passed**, including all 134 original test cases and 23
  new HDR, tuning, crop, dynamic metadata, audio and analysis tests. The
  existing VMAF publication fixture was updated to supply valid HDR tags
  and mock the new HDR-specific verification, while continuing to verify
  post-publication error handling.
- Automatic crop regression: the five Zoolander rectangles resolve to
  1920:816:0:132. Tests also cover different rectangle edges, a full-frame
  sample, invalid bounds and missing detections. A real synthetic 320x192
  FFV1 clip with varying picture areas resolved to 320:144:0:24 using
  FFmpeg 7.1.6. This validates crop detection, not an AV1 encode.
- Documentation: **80 local links checked**, no errors.
- Real-media smoke check with FFmpeg 7.1.6: generated a five-second
  320x192 10-bit HEVC PQ BT.2020 file with mastering display and
  MaxCLL/MaxFALL 449/331. The helper inspected the HDR10 source, detected
  320:144:0:24 crop across five samples, resolved the correct SVT CICP
  parameters, and verified static metadata in the generated test source.
  This did not test an actual AV1 encode.
- Full integration runner: blocked by missing standalone av1an,
  SvtAv1EncApp, aomenc, mkvmerge and the FFmpeg libvmaf filter. Dynamic
  metadata injection, actual HDR AV1 concatenation, and HDR model scoring
  must be tested with the destination machine's installed tools.

Run `python3 tools/test.py` for the unit suite and
`python3 tools/test.py --integration` when all required media tools are installed.
See [the HDR guide](docs/hdr.md) for known limitations.

## Test-scene tool

- **175 unit tests passed** (18 additional test-scene tests), including
  timestamp parsing, keyframe alignment, retry/fail-closed source seek
  verification, non-overlap, selection scores, exact mode and overwrite
  protection. The existing release tests now also check the script and guide.
- **85 local documentation links checked**, no errors.
- FFmpeg 7.1.6 smoke tests used a three-minute synthetic H.264 B-frame
  source with AAC audio: two manual clips with original audio, three
  automatic evenly spaced clips, and four mixed manual/varied clips.
  The resulting nine 30-second stream-copy clips each measured 30.2 seconds
  (including container timestamp offsets); a source and output keyframe
  packet SHA-256 matched. An exact SDR FFV1 clip measured 30.0 seconds.
- A two-second stream-copy clip from the synthetic HEVC HDR10 source
  measured 2.082 seconds and retained the 10-bit pixel format, PQ/BT.2020
  tags, mastering-display side data, and MaxCLL/MaxFALL 449/331.
  A dry run created no output; an existing manifest blocked an accidental
  overwrite. Dolby Vision/HDR10+ metadata preservation was not tested with
  real dynamic-HDR media.

## Main CLI tools command

- **181 unit tests passed**, including six additional CLI tests for top-level
  help, tool help, parser equivalence, direct dispatch and exit status,
  rejection of unrelated encode arguments, and required source validation.
- **86 local documentation links checked**, no errors.
- Ran the main `tools` command by absolute path from another directory
  against the existing synthetic H.264 source. Mixed selection dry run
  created nothing; manual extraction at 43.25 seconds produced the
  keyframe-aligned source clip at 42.021 seconds, with a 30.2-second
  container duration and matching JSON manifest. The compatibility
  launcher also ran from that directory and selected the same timestamp.
- Tagged release smoke checks include the main command's help and the
  compatibility script; both use the shared runtime implementation.

## Concurrent VMAF frame preflight

- **185 unit tests passed**, including four new tests that require both
  frame scans to run concurrently, verify diagnostic separation and ordered
  results, preserve the original error on peer cancellation, and exercise
  Ctrl+C and external subprocess cancellation. Existing frame-count and
  timestamp rejection tests still pass.
- **86 local documentation links checked**, no errors.
- Real FFprobe 7.1.6 smoke check: 300-frame synthetic FFV1 reference and an
  AV1/libaom encode produced identical sequential and parallel decoded
  timelines, and the original strict alignment check passed. The tiny
  low-resolution pair took about 0.66 seconds in either mode; this is
  a correctness check, not evidence of a speedup on Blu-ray sources.
- Full libvmaf scoring was not available in this environment. Scoring and
  alignment validation algorithms are unchanged; only the two preflight
  decodes run concurrently.

## CAMBI feature preflight

- **188 unit tests passed**, including three additional regression tests covering
  the cropped and uncropped comparison sizes, the small standard VMAF
  preflight, and rejection of missing CAMBI results.
- **86 local documentation links checked**, no errors.
- FFmpeg 7.1.6 generated exactly three synthetic 1920x816 YUV420 10-bit frames
  at the geometry of the reported Zoolander comparison. The local FFmpeg
  build does not have libvmaf, so an actual CAMBI score was not available.
  The new cropped-reference CAMBI integration test requires a compatible
  FFmpeg/libvmaf build and has not been run here.

## Multithreaded timing decoders

- **190 unit tests passed**, including thread-budget allocation and verifying
  that the requested video-decoder thread count does not bypass frame decoding
  or change timestamp/duration handling. Existing parallel cancellation and
  strict alignment tests pass with the new allocation.
- **86 local documentation links checked**, no errors.
- Real FFprobe 7.1.6 benchmark: 18-second 1920x1080 23.976 fps synthetic H.264
  reference and SVT-AV1 10-bit encode (432 frames each), with nine available
  logical CPUs. Two full timing scans using one decoder thread per input took
  3.224 seconds on average (two runs); the same scans using four and five
  decoder threads took 1.556 seconds on average (two runs), about 2.07x faster.
  All decoded timestamps, durations, counts, periods and alignment results
  matched across the two configurations. This is a short synthetic benchmark,
  not a guarantee of throughput on full movies or other storage/CPU systems.
- The standalone timing scan and its validation were tested without libvmaf;
  full scoring remains unavailable in this environment.
