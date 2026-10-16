# Film grain synthesis

[Documentation index](README.md) · [Installation](../README.md)

Run the commands below from the repository root, or use the launcher’s full path.

## Film grain synthesis
Enable native grain estimation with either encoder, in CRF or two-pass VBR mode:

```sh
python3 av1an_helper.py encode 'DBZ sample.mkv' -o 'DBZ sample grain.av1.mkv' \
  --encoder svt-av1 --speed 4 --crf 24 \
  --film-grain 8 \
  --audio copy --workers 2 --threads 2 --bit-depth 10
```

`--film-grain 0` is the default and leaves the original video parameters unchanged. A positive level enables modeling of source grain and signaling of AV1 grain parameters for playback. Omitting `--grain-denoise` avoids applying the dedicated grain denoiser to the source frames being encoded; the encoder's other processing remains in effect. Add `--grain-denoise` to encode a denoised base while signaling reconstructed grain. The level is an estimation/denoising control, not a percentage or grain-opacity slider. Equal levels do not promise the same result across encoders or versions.

SVT receives `--film-grain N --film-grain-denoise D`; libaom receives `--denoise-noise-level=N --enable-dnl-denoising=D`. The helper requires the compiled native controls and FFmpeg's AV1 `trace_headers` support. Before the main encode it exercises a short controlled noisy fixture with the requested encoder settings, mode, and bit depth. Unsupported or ignored controls fail before the main video work; failed preflight diagnostics remain in `grain-preflight.log` in the retained working directory. Identical build/settings within a directory batch reuse a successful capability check. `--dry-run` prints the controls and describes the checks without encoding or writing files.

After assembly and any metadata remux, a sample of up to 16 video packets is checked for sequence grain signaling. Active grain can vary by source frame, so frames for which the estimator finds no usable noise model are accepted. The printed sample count is not a full-video grain coverage measurement. `grain-verification.json` records the sample in the working directory; use `--keep-temp` to retain successful diagnostics. Existing metadata, audio, duration, and frame checks still apply.

Manifest-based resume loads the original grain level and denoise setting. Legacy resume requires both to be supplied as before. Changing either setting is rejected. Resume skips the capability encode and reuses completed chunks. Recovery preserves the retained AV1 stream and checks sampled grain signaling through its remux; it cannot apply new grain. Recovery's signaling check also requires FFmpeg's AV1 `trace_headers` support.

For an extremely grainy animation transfer, compare identical short samples with grain off, then levels `4`, `8`, and `12` with denoising off. Separately try denoising at `4` or `8`. Hold speed and CRF constant and inspect moving playback for softened ink lines, lost background texture, exaggerated grain, and changes at cuts. These are trial settings for an unseen source; synthesis reconstructs a statistical texture, and neither exact grain preservation nor a specific size reduction is promised. Check a sample in the actual player with grain application enabled before encoding a directory. Source cadence correction/deinterlacing and external grain tables are outside this option.

References: [SVT parameters](https://gitlab.com/AOMediaCodec/SVT-AV1/-/blob/master/Docs/Parameters.md), [libaom's grain modeling path](https://aomedia.googlesource.com/aom/+/refs/heads/main/av1/encoder/encoder.c).
