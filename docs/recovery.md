# Saved workdirs, recovery, and compatibility

[Documentation index](README.md) · [Installation](../README.md)

Run the commands below from the repository root, or use the launcher’s full path.

## Saved workdirs and short reuse commands
New encoding workdirs contain a versioned `helper-state.json`. It records resolved paths/settings, exact encoder parameter tokens, selected-track order, source/prepared-input identity and probe signatures, cache location, executable identities, and lifecycle stage. Writes are atomic. Failures retain the last valid state; dry runs write no state. Use `--keep-temp` to retain a successful run's workdir.

```sh
# After all chunks finish, retry concatenation with saved settings.
python3 av1an_helper.py resume '/path/to/retained-workdir' --concat ffmpeg

# If encoded.mkv exists, repair/verify/publish it without encoding.
python3 av1an_helper.py recover '/path/to/retained-workdir' -o repaired.av1.mkv
```

Both commands use the saved destination by default. An output override must retain the original container extension; existing outputs still require `--overwrite`. Add `--vmaf --vmaf-threads 2` to analyze against the saved original reference. Source identity/probe changes, invalid manifests, and incompatible retained settings are rejected before execution. Identity/stat checks detect changes; they are not a full-file cryptographic proof.

`resume` requires every video chunk and cached audio to be complete. It validates the existing av1an state and exact settings; it does not restart unfinished encodes. Keep the retained workdir at its original location because cache records use absolute paths. Neither command deletes or modifies the saved manifest, prepared source, or encoded chunks. Native av1an resume may update concatenation working files. Recovery requires a retained assembled `encoded.<container>` file, which may already have been moved during successful publication; use resume if only complete chunks remain.

Older workdirs, missing manifests, and unsupported manifest versions use the explicit legacy commands below. Reuse does not guess missing settings.

## Legacy compatibility
Existing commands without a subcommand retain their parser and defaults, and use the same skip-existing behavior for fresh encodes:

```sh
python3 av1an_helper.py -i input.mkv -o output.mkv --crf 28
python3 av1an_helper.py -i input.mkv -o output.mkv --mode vbr --video-bitrate 1700
```

This syntax still supports `--input-dir`, `--output-dir`, the original `-o` file/directory inference, `--pix-format yuv420p10le|yuv420p`, `--film-grain-denoise 0|1`, `--vmaf-only`, and both workdir flags. Legacy VBR still requires `--mode vbr`; only the new `encode` command infers mode. There is no scheduled removal of the old syntax. Existing exit codes remain 0 for success, 1 for workflow/validation failure, 130 for interruption, and 2 for argparse syntax errors.

## Recover a completed encode
If av1an completed the video encode but the helper failed during final verification, keep its working directory. The legacy `--recover-workdir` option reuses the completed `encoded` file. It requires only FFmpeg and ffprobe; it does not run av1an, the video encoder, or an audio transcode.

For a retained run that used selected audio:

```sh
encode_work_dir='/path/to/retained-workdir'

python3 av1an_helper.py \
  -i "$encode_work_dir/selected-input.mkv" \
  -o '/path/to/repaired.av1.mkv' \
  --recover-workdir "$encode_work_dir" \
  --audio opus --audio-bitrate 240k --opus-remap-surround
```

Deploy `av1an_helper.py` and the package together. The retained `selected-input.mkv` already contains only the requested audio tracks in their requested order, so leave `--audio-tracks` at its default `all`. If the original run did not create a selected input, use the original source as `-i`. Audio settings must describe the previous run so the helper can verify the resulting codec and layout. No CRF, video bitrate, speed, or worker settings are needed for recovery.

Recovery verifies the saved AV1 file, repairs auxiliary tracks from `-i` if needed, then publishes the requested output. Repairs use stream copying, preserving the already encoded AV1 and Opus data. Matroska audio/video packet interleaving is checked after metadata repairs; severe disorder requires `mkvmerge` for a lossless remux and a repeat check before publication. Recovery uses a new temporary directory and leaves the original encoded file, source remux, logs, and chunk statistics in place. The output must be outside the retained working directory. Append `--dry-run` to check arguments and inspect the recovery plan without creating files. Existing destinations require `--overwrite`, and are replaced only after successful verification. This recovers a completed encode; it does not resume unfinished video chunks.

## Retry concatenation after a locale crash
If all video chunks finished but av1an failed while running mkvmerge, the assembled `encoded.mkv` may not exist. Use **`--resume-workdir`** to reuse av1an's cached video chunks and audio. The helper passes the retained `av1an` directory as `--temp` and includes av1an's native `--resume` flag. It writes the new assembled file into a separate working directory, runs the usual metadata and output checks, then publishes it.

The error `locale::facet::_S_create_c_locale name not valid` indicates that mkvmerge could not construct the requested locale. The shell's `LANG`/`LC_*` settings may name a locale unavailable on the host. Check the environment with `locale` and the installed locale names with `locale -a`. A per-command workaround is the standard `C` locale:

```sh
LC_ALL=C LANG=C mkvmerge --version
```

For the retained SVT-AV1 encode, deploy the updated package and run the legacy command:

```sh
encode_work_dir='/path/to/retained-workdir'

LC_ALL=C LANG=C python3 av1an_helper.py \
  -i "$encode_work_dir/selected-input.mkv" \
  -o '/path/to/repaired.av1.mkv' \
  --resume-workdir "$encode_work_dir" \
  --encoder svt-av1 --speed 3 --mode vbr --video-bitrate 1700 \
  --audio opus --audio-bitrate 240k --opus-remap-surround \
  --workers 7 --threads 2 --pix-format yuv420p10le \
  --chunk-method bestsource --concat mkvmerge
```

The retained `selected-input.mkv` already contains the requested tracks. Do not supply `--audio-tracks` again. Without a retained selected input, supply the same original input used by the failed run. Keep the saved working directory at its original path because chunk records contain absolute paths. Use the original encoder, speed, mode, quality/bitrate, threads, chunk method, pixel format, and audio settings.

The helper refuses missing/invalid state, incomplete video chunks, absent or truncated chunk files, moved cache paths, inconsistent completion counts, and mismatched video settings. It also checks that cached audio matches the requested codec/layout and track metadata. All chunks must already be complete: this option retries concatenation, and does not resume a partially encoded video. With intact state, av1an reports `0 remaining` and performs concatenation using the cached media. The retained chunks, audio, selected input, and progress remain in place; av1an may update its concatenation working files. The original working directory is retained after success. `--keep-temp` controls whether the new assembly working directory is also kept.

The startup and muxing preflights catch many mkvmerge failures before expensive encoding. If mkvmerge still fails under a valid locale, `--concat ffmpeg` provides an alternative for retrying the same completed chunks. Av1an recommends mkvmerge for Matroska because its FFmpeg concatenation method has known seeking limitations. Use a UTF-8 locale listed by `locale -a` for a permanent locale configuration when appropriate; the example above affects only that command.

Sources: [mkvmerge locale handling](https://mkvtoolnix.download/doc/mkvmerge.html#mkvmerge.text_files_and_charsets.unix), [Linux locale environment precedence](https://man7.org/linux/man-pages/man7/locale.7.html), and [av1an resume implementation](https://github.com/rust-av/Av1an/blob/master/av1an-core/src/context.rs).
