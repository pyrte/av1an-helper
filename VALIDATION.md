# Validation of the HDR extension

- Unit tests: **152 passed**, including all 134 original test cases and 18
  new HDR, tuning, crop, dynamic metadata, audio and analysis tests. The
  existing VMAF publication fixture was updated to supply valid HDR tags
  and mock the new HDR-specific verification, while continuing to verify
  post-publication error handling.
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
